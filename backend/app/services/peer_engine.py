"""
FinSight AI — Sector Peer Comparison Engine
============================================
Calculates sector-relative valuation multiples, operating margins, returns on equity,
and YoY growth rates for a target company against its top sector peers in Neon Postgres,
including the official Sector Median benchmark row.
"""

from typing import Dict, Any, List, Optional, Tuple
import math
import statistics
import logging
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from datetime import datetime, timezone
import yfinance as yf
from sqlalchemy.orm import Session, load_only
from sqlalchemy import func, or_
from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.financial.metrics import calculate_net_debt, calculate_ev_to_ebitda
from app.core.sanitizer import sanitize_floats
from app.services.sector_taxonomy import (
    get_flagship_peers_for,
    is_generic_label,
    resolve_company_display_name,
    resolve_peer_subgroup,
    resolve_sector_and_industry,
)

logger = logging.getLogger(__name__)

# Fast memory cache for peer comparison payloads (TTL 15 minutes)
_PEER_PAYLOAD_CACHE: Dict[str, Dict[str, Any]] = {}


def _calculate_median(values: List[Optional[float]]) -> Optional[float]:
    """Calculates median for non-null floats."""
    clean = [v for v in values if v is not None and isinstance(v, (int, float))]
    if not clean:
        return None
    return round(float(statistics.median(clean)), 2)


def _fetch_yfinance_peer_info(symbol: str) -> Dict[str, Any]:
    """Pure network fetch for peer info (thread-safe, does not touch DB)."""
    try:
        t = yf.Ticker(symbol)
        info = t.info or {}
        price = info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose")
        market_cap = info.get("marketCap")
        pe_ratio = info.get("trailingPE") or info.get("forwardPE")
        opm = info.get("operatingMargins")
        pm = info.get("profitMargins")
        roe = info.get("returnOnEquity")
        rev_growth = info.get("revenueGrowth")
        ev_to_ebitda = info.get("enterpriseToEbitda")
        ebitda_m = info.get("ebitdaMargins")
        pb = info.get("priceToBook")

        tot_debt_yf = info.get("totalDebt")
        tot_cash_yf = info.get("totalCash")
        yf_ebitda = info.get("ebitda")
        ni_common = info.get("netIncomeToCommon")
        if pe_ratio is None and market_cap and ni_common and float(ni_common) > 0:
            pe_ratio = float(market_cap) / float(ni_common)

        if (price is None or market_cap is None) and hasattr(t, "fast_info"):
            try:
                fi = t.fast_info
                if price is None:
                    price = getattr(fi, "last_price", None) or getattr(fi, "previous_close", None)
                if market_cap is None:
                    market_cap = getattr(fi, "market_cap", None)
            except Exception:
                pass

        if market_cap and yf_ebitda and yf_ebitda > 0:
            nd_yf = calculate_net_debt(tot_debt_yf, tot_cash_yf)
            calc_ev_eb = calculate_ev_to_ebitda(market_cap, nd_yf, yf_ebitda)
            if calc_ev_eb is not None:
                ev_to_ebitda = calc_ev_eb

        if ebitda_m is None and yf_ebitda and info.get("totalRevenue") and float(info["totalRevenue"]) > 0:
            ebitda_m = float(yf_ebitda) / float(info["totalRevenue"])

        yf_name = info.get("longName") or info.get("shortName")

        return {
            "name": yf_name,
            "price": round(float(price), 2) if price is not None else None,
            "market_cap": round(float(market_cap), 2) if market_cap is not None else None,
            "pe_ratio": round(float(pe_ratio), 2) if pe_ratio is not None else None,
            "opm_pct": round(float(opm) * 100, 2) if opm is not None else None,
            "net_margin_pct": round(float(pm) * 100, 2) if pm is not None else None,
            "roe_pct": round(float(roe) * 100, 2) if roe is not None else None,
            "revenue_growth_pct": round(float(rev_growth) * 100, 2) if rev_growth is not None else None,
            "ev_to_ebitda": round(float(ev_to_ebitda), 2) if ev_to_ebitda is not None else None,
            "ebitda_margin_pct": round(float(ebitda_m) * 100, 2) if ebitda_m is not None else None,
            "price_to_book": round(float(pb), 2) if pb is not None else None,
            "total_debt": round(float(tot_debt_yf), 2) if tot_debt_yf is not None else None,
            "net_debt": round(float(calculate_net_debt(tot_debt_yf, tot_cash_yf)), 2) if (tot_debt_yf is not None or tot_cash_yf is not None) else None,
            "revenue": round(float(info.get("totalRevenue")), 2) if info.get("totalRevenue") is not None else None,
            "ebitda": round(float(yf_ebitda), 2) if yf_ebitda is not None else None,
            "beta": round(float(info.get("beta")), 3) if info.get("beta") is not None else None,
        }
    except Exception as e:
        logger.debug(f"yfinance fetch error for {symbol}: {e}")
        return {}


def _extract_metrics_for_company(company: Company, periods: List[FinancialPeriod]) -> Dict[str, Any]:
    """Extracts comparison metrics from already-queried DB company and its periods."""
    symbol = (company.symbol or company.ticker or "").strip().upper()
    meta = company.metadata_json or {}
    quote = meta.get("quote", {})
    cached = meta.get("peer_metrics")

    now_ts = datetime.now(timezone.utc).timestamp()
    resolved_cached_name = resolve_company_display_name(symbol, company.company_name)
    has_complete_pm = bool(
        cached
        and (now_ts - cached.get("_cached_at", 0)) < 3600
        and all(cached.get(k) is not None for k in ("price", "market_cap", "pe_ratio", "ev_to_ebitda", "ebitda_margin_pct", "price_to_book", "roe_pct", "revenue", "ebitda"))
        and not is_generic_label(resolved_cached_name)
        and resolved_cached_name.upper() != symbol
    )
    if has_complete_pm:
        return {
            "symbol": symbol,
            "name": resolved_cached_name,
            "price": cached.get("price"),
            "market_cap": cached.get("market_cap"),
            "pe_ratio": cached.get("pe_ratio"),
            "opm_pct": cached.get("opm_pct"),
            "net_margin_pct": cached.get("net_margin_pct"),
            "roe_pct": cached.get("roe_pct"),
            "revenue_growth_pct": cached.get("revenue_growth_pct"),
            "ev_to_ebitda": cached.get("ev_to_ebitda"),
            "ebitda_margin_pct": cached.get("ebitda_margin_pct"),
            "price_to_book": cached.get("price_to_book"),
            "total_debt": cached.get("total_debt"),
            "net_debt": cached.get("net_debt"),
            "revenue": cached.get("revenue"),
            "ebitda": cached.get("ebitda"),
            "beta": cached.get("beta"),
            "currency": company.currency or ("INR" if symbol.endswith(".NS") else "USD")
        }

    price = quote.get("current_price") or quote.get("regularMarketPrice") or quote.get("previousClose")
    market_cap = quote.get("market_cap") or quote.get("marketCap")
    pe_ratio = quote.get("trailing_pe") or quote.get("trailingPE")
    opm_pct = None
    net_margin_pct = None
    roe_pct = None
    revenue_growth_pct = None
    ev_to_ebitda = quote.get("enterpriseToEbitda")
    ebitda_margin_pct = (quote.get("ebitdaMargins") * 100) if quote.get("ebitdaMargins") is not None else None
    price_to_book = quote.get("priceToBook")
    total_debt_val = quote.get("totalDebt")
    net_debt_val = None
    revenue_val = None
    ebitda_val = quote.get("ebitda")
    beta_val = quote.get("beta")

    if periods:
        latest = periods[-1]
        lp = latest.metrics_json or {}
        if not price and lp.get("share_price"):
            price = lp.get("share_price")
        if not pe_ratio and price and lp.get("eps") and float(lp["eps"]) > 0:
            try:
                pe_ratio = round(float(price) / float(lp["eps"]), 2)
            except Exception:
                pass
        if not pe_ratio and market_cap and lp.get("net_income") and float(lp["net_income"]) > 0:
            try:
                pe_ratio = round(float(market_cap) / float(lp["net_income"]), 2)
            except Exception:
                pass
        if not pe_ratio and lp.get("pe_ratio"):
            pe_ratio = lp.get("pe_ratio")
        if lp.get("opm_pct") is not None:
            opm_pct = lp.get("opm_pct")
        elif lp.get("revenue") and lp.get("operating_income"):
            try:
                opm_pct = round((lp["operating_income"] / lp["revenue"]) * 100, 2)
            except Exception:
                pass

        if lp.get("revenue") and lp.get("net_income"):
            try:
                net_margin_pct = round((lp["net_income"] / lp["revenue"]) * 100, 2)
            except Exception:
                pass

        if lp.get("total_equity") and lp.get("net_income") and lp["total_equity"] > 0:
            try:
                roe_pct = round((lp["net_income"] / lp["total_equity"]) * 100, 2)
            except Exception:
                pass

        # EBITDA and Valuation Multiples from period
        revenue_val = lp.get("revenue")
        if lp.get("total_debt") is not None:
            total_debt_val = lp.get("total_debt")
        ebitda_val = lp.get("ebitda")
        if ebitda_val is None and (lp.get("operating_income") is not None or lp.get("ebit") is not None):
            op = lp.get("operating_income") if lp.get("operating_income") is not None else lp.get("ebit")
            da = abs(lp.get("depreciation_amortization") or 0.0)
            ebitda_val = op + da

        if ebitda_margin_pct is None and ebitda_val and lp.get("revenue") and lp["revenue"] > 0:
            ebitda_margin_pct = round((ebitda_val / lp["revenue"]) * 100, 2)
        elif lp.get("ebitda_margin_pct") is not None:
            ebitda_margin_pct = lp.get("ebitda_margin_pct")

        # Compute unified Net Debt and EV/EBITDA via shared helper
        nd_calc = calculate_net_debt(lp.get("total_debt"), lp.get("cash_and_equivalents"))
        if nd_calc is not None:
            net_debt_val = nd_calc
        computed_ev_to_ebitda = calculate_ev_to_ebitda(market_cap, nd_calc, ebitda_val)
        if computed_ev_to_ebitda is not None:
            ev_to_ebitda = computed_ev_to_ebitda
        elif lp.get("ev_to_ebitda") is not None:
            ev_to_ebitda = lp.get("ev_to_ebitda")

        if price_to_book is None and lp.get("price_to_book") is not None:
            price_to_book = lp.get("price_to_book")
        elif price_to_book is None and market_cap and lp.get("total_equity") and lp["total_equity"] > 0:
            price_to_book = round(float(market_cap) / float(lp["total_equity"]), 2)

        if len(periods) >= 2:
            prev = periods[-2]
            pp = prev.metrics_json or {}
            if lp.get("revenue") and pp.get("revenue") and pp["revenue"] > 0:
                try:
                    revenue_growth_pct = round(((lp["revenue"] - pp["revenue"]) / abs(pp["revenue"])) * 100, 2)
                except Exception:
                    pass

    return {
        "symbol": symbol,
        "name": resolve_company_display_name(symbol, company.company_name),
        "price": round(float(price), 2) if price is not None else None,
        "market_cap": round(float(market_cap), 2) if market_cap is not None else None,
        "pe_ratio": round(float(pe_ratio), 2) if pe_ratio is not None else None,
        "opm_pct": round(float(opm_pct), 2) if opm_pct is not None else None,
        "net_margin_pct": round(float(net_margin_pct), 2) if net_margin_pct is not None else None,
        "roe_pct": round(float(roe_pct), 2) if roe_pct is not None else None,
        "revenue_growth_pct": round(float(revenue_growth_pct), 2) if revenue_growth_pct is not None else None,
        "ev_to_ebitda": round(float(ev_to_ebitda), 2) if ev_to_ebitda is not None else None,
        "ebitda_margin_pct": round(float(ebitda_margin_pct), 2) if ebitda_margin_pct is not None else None,
        "price_to_book": round(float(price_to_book), 2) if price_to_book is not None else None,
        "total_debt": round(float(total_debt_val), 2) if total_debt_val is not None else None,
        "net_debt": round(float(net_debt_val), 2) if net_debt_val is not None else None,
        "revenue": round(float(revenue_val), 2) if revenue_val is not None else None,
        "ebitda": round(float(ebitda_val), 2) if ebitda_val is not None else None,
        "beta": round(float(beta_val), 3) if beta_val is not None else None,
        "currency": company.currency or ("INR" if symbol.endswith(".NS") else "USD")
    }


def _is_sub_industry_match(
    target_ind: str,
    cand_ind: str,
    target_sym: str,
    cand_sym: str,
    cand_name: str,
    target_sec: str = "",
    cand_sec: str = "",
    target_name: str = "",
) -> bool:
    """Checks granular sub-industry match across Banks, IT, Energy, Materials, Wealth/AMC, etc."""
    t_ind = (target_ind or "").strip().lower()
    c_ind = (cand_ind or "").strip().lower()

    if t_ind and c_ind and t_ind == c_ind and not is_generic_label(t_ind):
        return True

    target_grp = resolve_peer_subgroup(target_sym, target_sec, target_ind, target_name)
    cand_grp = resolve_peer_subgroup(cand_sym, cand_sec, cand_ind, cand_name)
    if target_grp and cand_grp and target_grp == cand_grp:
        return True

    return False


def get_sector_peers(symbol: str, db: Session) -> Dict[str, Any]:
    """
    Main entry point for Sector Peer Comparison:
    1. Finds target company in DB.
    2. Identifies its sector and granular sub-industry.
    3. Ranks candidates strictly within the same currency:
       Priority 1: Granular sub-industry match first, then same sector.
       Priority 2: Prefer peers with populated financials (non-null P/E, OPM, ROE).
       Priority 3: Closest Market Capitalization (ABS(peer.market_cap - active.market_cap) ASC).
       NEVER sorted alphabetically!
    4. Computes target and peer metrics including EV/EBITDA, EBITDA Margin %, and P/B.
    5. Calculates Sector Median row across all returned companies.
    """
    clean_sym = symbol.strip().upper()
    now_ts = datetime.now(timezone.utc).timestamp()

    # Fast in-memory cache check
    if clean_sym in _PEER_PAYLOAD_CACHE:
        cache_entry = _PEER_PAYLOAD_CACHE[clean_sym]
        if (now_ts - cache_entry.get("_cached_at", 0)) < 900:  # 15 minutes TTL
            return cache_entry["data"]

    # 1. Look up target company
    target_orm = db.query(Company).filter(
        or_(
            func.upper(Company.symbol) == clean_sym,
            func.upper(Company.ticker) == clean_sym
        )
    ).first()

    if not target_orm:
        from app.services.auto_fetcher import fetch_company_data, TickerNotFoundError
        try:
            ds = fetch_company_data(clean_sym)
            resolved_name = resolve_company_display_name(clean_sym, ds.company_name)
            resolved_sector, resolved_industry = resolve_sector_and_industry(
                clean_sym,
                company_name=resolved_name,
                sector=ds.raw_metadata.get("sector"),
                industry=ds.raw_metadata.get("industry"),
            )
            target_orm = Company(
                symbol=clean_sym,
                ticker=clean_sym,
                company_name=resolved_name,
                exchange=ds.raw_metadata.get("exchange"),
                currency=ds.raw_metadata.get("currency", "INR" if clean_sym.endswith(".NS") else "USD"),
                sector=resolved_sector,
                industry=resolved_industry,
                metadata_json={"quote": ds.raw_metadata}
            )
            db.add(target_orm)
            db.commit()
            db.refresh(target_orm)
        except TickerNotFoundError:
            raise
        except Exception as e:
            logger.warning(f"Failed to auto-fetch company for peer lookup ({clean_sym}): {e}")
            raise TickerNotFoundError(f"Company with symbol '{clean_sym}' not found or unreachable.")

    # 2. Determine Sector, Industry and Currency (hydrate generic rows cleanly)
    target_currency = (target_orm.currency or ("INR" if clean_sym.endswith(".NS") else "USD")).strip().upper()
    target_meta = target_orm.metadata_json or {}
    target_quote = target_meta.get("quote", {})
    target_pm = target_meta.get("peer_metrics", {})

    resolved_name = resolve_company_display_name(clean_sym, target_orm.company_name)
    raw_sector = None if is_generic_label(target_quote.get("sector")) else target_quote.get("sector")
    if not raw_sector and not is_generic_label(target_orm.sector):
        raw_sector = target_orm.sector
    raw_industry = None if is_generic_label(target_quote.get("industry")) else target_quote.get("industry")
    if not raw_industry and not is_generic_label(target_orm.industry):
        raw_industry = target_orm.industry

    sector, industry = resolve_sector_and_industry(
        clean_sym,
        company_name=resolved_name,
        sector=raw_sector,
        industry=raw_industry,
    )

    if is_generic_label(sector) or is_generic_label(industry):
        exec_info = ThreadPoolExecutor(max_workers=1)
        try:
            fut_info = exec_info.submit(lambda: yf.Ticker(clean_sym).info or {})
            t_info = fut_info.result(timeout=4.0)
            sector, industry = resolve_sector_and_industry(
                clean_sym,
                company_name=t_info.get("longName") or t_info.get("shortName") or resolved_name,
                sector=t_info.get("sector") or raw_sector,
                industry=t_info.get("industry") or raw_industry,
            )
            if is_generic_label(target_orm.company_name) or (target_orm.company_name or "").strip().upper() == clean_sym:
                resolved_name = resolve_company_display_name(clean_sym, t_info.get("longName") or t_info.get("shortName"))
        except Exception:
            pass
        finally:
            exec_info.shutdown(wait=False)

    orm_dirty = False
    if resolved_name and resolved_name != target_orm.company_name:
        target_orm.company_name = resolved_name
        orm_dirty = True
    if not is_generic_label(sector) and sector != target_orm.sector:
        target_orm.sector = sector
        orm_dirty = True
    if not is_generic_label(industry) and industry != target_orm.industry:
        target_orm.industry = industry
        orm_dirty = True
    if orm_dirty:
        try:
            db.commit()
        except Exception:
            db.rollback()

    target_mcap = target_pm.get("market_cap") or target_quote.get("market_cap") or target_quote.get("marketCap")
    if not target_mcap:
        exec_mcap = ThreadPoolExecutor(max_workers=1)
        try:
            fut_mc = exec_mcap.submit(lambda: getattr(yf.Ticker(clean_sym).fast_info, "market_cap", None))
            mc_val = fut_mc.result(timeout=3.0)
            if mc_val:
                target_mcap = float(mc_val)
        except Exception:
            pass
        finally:
            exec_mcap.shutdown(wait=False)

    # 3. Hydrate existing flagship peers in DB immediately and seed missing peers only when DB lacks sector coverage
    flagship_peers = get_flagship_peers_for(
        clean_sym,
        sector=sector,
        industry=industry,
        company_name=resolved_name,
        currency=target_currency,
    )
    if flagship_peers:
        existing_flagships = {
            (c.symbol or c.ticker or "").upper(): c
            for c in db.query(Company).filter(
                func.upper(Company.symbol).in_(flagship_peers)
            ).all()
        }
        for candidate_sym, cand_comp in existing_flagships.items():
            c_name = resolve_company_display_name(candidate_sym, cand_comp.company_name)
            c_sec, c_ind = resolve_sector_and_industry(
                candidate_sym,
                company_name=c_name,
                sector=cand_comp.sector,
                industry=cand_comp.industry,
            )
            if c_sec != cand_comp.sector or c_ind != cand_comp.industry or c_name != cand_comp.company_name:
                cand_comp.sector = c_sec
                cand_comp.industry = c_ind
                cand_comp.company_name = c_name
        try:
            db.commit()
        except Exception:
            db.rollback()

        missing_flagships = [s for s in flagship_peers if s.upper() not in existing_flagships]
        if missing_flagships and len(existing_flagships) < 3:
            needed = max(0, 3 - len(existing_flagships))
            to_seed = missing_flagships[:needed]
            try:
                from app.services.auto_fetcher import fetch_company_data
                seeded_datasets = []
                seed_exec = ThreadPoolExecutor(max_workers=min(len(to_seed), 3))
                try:
                    futs = {seed_exec.submit(fetch_company_data, sym): sym for sym in to_seed}
                    for fut, sym in futs.items():
                        try:
                            seeded_datasets.append((sym, fut.result(timeout=6.0)))
                        except Exception as e:
                            logger.debug(f"Could not seed peer {sym}: {e}")
                finally:
                    seed_exec.shutdown(wait=False)

                for candidate_sym, ds in seeded_datasets:
                    c_name = resolve_company_display_name(candidate_sym, ds.company_name)
                    c_sec, c_ind = resolve_sector_and_industry(
                        candidate_sym,
                        company_name=c_name,
                        sector=ds.raw_metadata.get("sector"),
                        industry=ds.raw_metadata.get("industry"),
                    )
                    db.add(Company(
                        symbol=candidate_sym,
                        ticker=candidate_sym,
                        company_name=c_name,
                        exchange=ds.raw_metadata.get("exchange", "NSE" if target_currency == "INR" else "NASDAQ"),
                        currency=target_currency,
                        sector=c_sec,
                        industry=c_ind,
                        metadata_json={"quote": ds.raw_metadata},
                    ))
                db.commit()
            except Exception as seed_err:
                db.rollback()
                logger.debug(f"Flagship seed batch skipped for {clean_sym}: {seed_err}")

    # 4. Query top candidate peers within exact same currency without pulling all 2,000+ rows
    candidate_cols = load_only(
        Company.id,
        Company.symbol,
        Company.ticker,
        Company.company_name,
        Company.sector,
        Company.industry,
        Company.currency,
        Company.metadata_json,
    )

    base_filter = [
        Company.id != target_orm.id,
        func.upper(Company.symbol) != clean_sym,
        func.upper(Company.ticker) != clean_sym,
        func.upper(Company.currency) == target_currency,
    ]

    sector_or_clauses = []
    if not is_generic_label(sector):
        sector_or_clauses.append(func.lower(Company.sector).like(f"%{sector.lower()}%"))
        if "financial" in sector.lower():
            sector_or_clauses.append(func.lower(Company.sector).like("%financial%"))
    if not is_generic_label(industry):
        sector_or_clauses.append(func.lower(Company.industry).like(f"%{industry.lower()}%"))
        if "bank" in industry.lower():
            sector_or_clauses.append(func.lower(Company.industry).like("%bank%"))
    if flagship_peers:
        sector_or_clauses.append(func.upper(Company.symbol).in_(flagship_peers))

    all_candidates: List[Company] = []
    if sector_or_clauses:
        all_candidates = (
            db.query(Company)
            .options(candidate_cols)
            .filter(*base_filter, or_(*sector_or_clauses))
            .limit(80)
            .all()
        )

    # Only fall back outside sector if NO sector/sub-industry peers exist at all
    if not all_candidates:
        fallback_cands = (
            db.query(Company)
            .options(candidate_cols)
            .filter(*base_filter, Company.metadata_json.isnot(None))
            .limit(40)
            .all()
        )
        all_candidates.extend(fallback_cands)

    if not all_candidates:
        broad_cands = (
            db.query(Company)
            .options(candidate_cols)
            .filter(*base_filter)
            .limit(40)
            .all()
        )
        all_candidates.extend(broad_cands)

    # Priority Ranking Function
    def _rank_candidate(c: Company) -> Tuple[int, int, float]:
        sym = (c.symbol or c.ticker or "").upper()
        name = resolve_company_display_name(sym, c.company_name)
        c_meta = c.metadata_json or {}
        c_quote = c_meta.get("quote", {})
        c_pm = c_meta.get("peer_metrics", {})

        raw_c_sec = None if is_generic_label(c_quote.get("sector")) else c_quote.get("sector")
        if not raw_c_sec and not is_generic_label(c.sector):
            raw_c_sec = c.sector
        raw_c_ind = None if is_generic_label(c_quote.get("industry")) else c_quote.get("industry")
        if not raw_c_ind and not is_generic_label(c.industry):
            raw_c_ind = c.industry
        c_sec, c_ind = resolve_sector_and_industry(sym, name, raw_c_sec, raw_c_ind)

        # Priority 1: Sub-industry match (0) vs Same-sector match (1) vs Cross-sector (2)
        if _is_sub_industry_match(industry, c_ind, clean_sym, sym, name, sector, c_sec, resolved_name):
            ind_score = 0
        elif (
            not is_generic_label(sector)
            and not is_generic_label(c_sec)
            and (sector.lower() in c_sec.lower() or c_sec.lower() in sector.lower())
        ):
            ind_score = 1
        elif flagship_peers and sym in flagship_peers:
            ind_score = 0
        else:
            ind_score = 2

        # Priority 2: Populated financials (0 if has profitability/valuation metrics, 1 otherwise)
        has_fin = bool(
            (c_pm.get("pe_ratio") is not None or c_quote.get("trailing_pe") is not None or c_quote.get("trailingPE") is not None)
            or (c_pm.get("market_cap") is not None or c_quote.get("market_cap") is not None or c_quote.get("marketCap") is not None)
        )
        fin_score = 0 if has_fin else 1

        # Priority 3: Log-scale Market Cap proximity (symmetric across multiples of size)
        cand_mcap = c_pm.get("market_cap") or c_quote.get("market_cap") or c_quote.get("marketCap")
        if cand_mcap and float(cand_mcap) > 0 and target_mcap and float(target_mcap) > 0:
            mcap_diff = abs(math.log10(float(cand_mcap)) - math.log10(float(target_mcap)))
        elif cand_mcap and float(cand_mcap) > 0:
            mcap_diff = 100.0 - math.log10(float(cand_mcap))
        else:
            mcap_diff = 1000.0

        return (ind_score, fin_score, mcap_diff)

    ranked_candidates = sorted(all_candidates, key=_rank_candidate)
    if not is_generic_label(sector):
        same_sector_ranked = [c for c in ranked_candidates if _rank_candidate(c)[0] < 2]
        if same_sector_ranked:
            ranked_candidates = same_sector_ranked
    selected_peers: List[Company] = ranked_candidates[:5]

    all_companies = [target_orm] + selected_peers
    comp_ids = [c.id for c in all_companies]

    # Pre-fetch periods for all selected companies
    all_periods = db.query(FinancialPeriod).filter(
        FinancialPeriod.company_id.in_(comp_ids),
        FinancialPeriod.statement_type.in_(["annual_combined", "annual"])
    ).order_by(FinancialPeriod.fiscal_year.asc()).all()

    periods_by_comp: Dict[int, List[FinancialPeriod]] = {}
    for p in all_periods:
        periods_by_comp.setdefault(p.company_id, []).append(p)

    # Extract metrics from DB first
    initial_metrics: List[Dict[str, Any]] = []
    need_yf_symbols: List[str] = []

    for comp in all_companies:
        m = _extract_metrics_for_company(comp, periods_by_comp.get(comp.id, []))
        initial_metrics.append(m)
        if any(m.get(k) is None for k in ["price", "market_cap", "pe_ratio", "ev_to_ebitda", "ebitda_margin_pct", "price_to_book", "roe_pct", "revenue", "ebitda"]):
            need_yf_symbols.append(m["symbol"])

    # Concurrent yfinance fetch only for missing core metrics (4s budget)
    if need_yf_symbols:
        yf_map: Dict[str, Dict[str, Any]] = {}
        executor = ThreadPoolExecutor(max_workers=min(len(need_yf_symbols), 6))
        try:
            future_to_sym = {executor.submit(_fetch_yfinance_peer_info, sym): sym for sym in need_yf_symbols}
            for fut, sym in future_to_sym.items():
                try:
                    yf_map[sym] = fut.result(timeout=4.0)
                except (FuturesTimeoutError, Exception) as yf_err:
                    logger.debug(f"Peer yfinance timeout/error for {sym}: {yf_err}")
                    yf_map[sym] = {}
        finally:
            executor.shutdown(wait=False)

        for m in initial_metrics:
            sym = m["symbol"]
            if sym in yf_map:
                yf_data = yf_map[sym]
                if (not m.get("name") or m["name"].upper() == sym or m["name"].upper() == sym.split(".")[0]) and yf_data.get("name"):
                    m["name"] = resolve_company_display_name(sym, yf_data["name"])
                for key in ["price", "market_cap", "pe_ratio", "opm_pct", "net_margin_pct", "roe_pct", "revenue_growth_pct", "ev_to_ebitda", "ebitda_margin_pct", "price_to_book", "total_debt", "net_debt", "revenue", "ebitda", "beta"]:
                    if m.get(key) is None and yf_data.get(key) is not None:
                        m[key] = yf_data[key]
                if m.get("ebitda_margin_pct") is None and m.get("ebitda") is not None and m.get("revenue") and float(m["revenue"]) > 0:
                    m["ebitda_margin_pct"] = round((float(m["ebitda"]) / float(m["revenue"])) * 100.0, 2)
                if m.get("ev_to_ebitda") is None and m.get("market_cap") and m.get("ebitda") and float(m["ebitda"]) > 0:
                    m["ev_to_ebitda"] = calculate_ev_to_ebitda(m["market_cap"], m.get("net_debt"), m["ebitda"])

    # Save to company metadata_json for fast reuse
    try:
        metrics_by_sym = {m["symbol"]: m for m in initial_metrics}
        for comp in all_companies:
            sym = (comp.symbol or comp.ticker or "").strip().upper()
            if sym in metrics_by_sym:
                m_data = metrics_by_sym[sym]
                if m_data.get("name") and (is_generic_label(comp.company_name) or (comp.company_name or "").strip().upper() == sym):
                    comp.company_name = m_data["name"]
                meta_dict = dict(comp.metadata_json or {})
                meta_dict["peer_metrics"] = {**m_data, "_cached_at": now_ts}
                comp.metadata_json = meta_dict
        db.commit()
    except Exception as db_e:
        logger.debug(f"Failed saving peer metrics cache to DB: {db_e}")

    target_metrics = initial_metrics[0]
    peer_metrics_list = initial_metrics[1:]

    # 5. Compute Sector Median across target and all peers
    all_metrics = [target_metrics] + peer_metrics_list
    sector_median = {
        "symbol": "MEDIAN",
        "name": f"{sector} Sector Median",
        "price": _calculate_median([m.get("price") for m in all_metrics]),
        "market_cap": _calculate_median([m.get("market_cap") for m in all_metrics]),
        "pe_ratio": _calculate_median([m.get("pe_ratio") for m in all_metrics]),
        "opm_pct": _calculate_median([m.get("opm_pct") for m in all_metrics]),
        "net_margin_pct": _calculate_median([m.get("net_margin_pct") for m in all_metrics]),
        "roe_pct": _calculate_median([m.get("roe_pct") for m in all_metrics]),
        "revenue_growth_pct": _calculate_median([m.get("revenue_growth_pct") for m in all_metrics]),
        "ev_to_ebitda": _calculate_median([m.get("ev_to_ebitda") for m in all_metrics]),
        "ebitda_margin_pct": _calculate_median([m.get("ebitda_margin_pct") for m in all_metrics]),
        "price_to_book": _calculate_median([m.get("price_to_book") for m in all_metrics]),
        "currency": target_metrics.get("currency", "INR")
    }

    result = sanitize_floats({
        "target": target_metrics,
        "peers": peer_metrics_list,
        "sector_median": sector_median,
        "sector": sector,
        "count": len(peer_metrics_list) + 1
    })

    _PEER_PAYLOAD_CACHE[clean_sym] = {"data": result, "_cached_at": now_ts}
    return result
