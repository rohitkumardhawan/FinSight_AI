from decimal import Decimal
from typing import List, Optional, Dict, Any
from datetime import datetime, timezone
import logging
import asyncio
import threading
import time
import yfinance as yf
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session, selectinload, load_only
from sqlalchemy import select, func, or_
from app.core.limiter import limiter
from app.db.session import get_db, SessionLocal
from app.models.company import Company
from app.models.financial_statement import FinancialStatement
from app.models.financial_ratio import FinancialRatio
from app.models.dataset import FinancialPeriod
from app.schemas.company import CompanyCreate, CompanyUpdate, CompanyResponse
from app.schemas.statement import FinancialStatementCreate, FinancialStatementResponse
from app.schemas.ratio import FinancialRatioCreate, FinancialRatioResponse
from app.schemas.dataset import AskQuestionRequest, AskQuestionResponse
from app.financial.metrics import calculate_all_ratios, calculate_net_debt, calculate_ev_to_ebitda
from app.core.sanitizer import sanitize_floats
from app.services.ticker_search import search_tickers
from app.services.auto_fetcher import fetch_company_data, TickerNotFoundError
from app.services.rag_service import index_company_chunks, ask_company_question
from app.services.dcf_engine import calculate_dcf, DCFRequest, DCFResponse
from app.services.risk_engine import calculate_risk_intelligence, RiskIntelligenceResponse
from app.services.report_generator import generate_pdf_report, get_report_preview_data
from app.services.excel_exporter import generate_financial_model_xlsx
from app.services.csv_exporter import generate_company_dataset_csv
from app.services.peer_engine import get_sector_peers
from app.services.news_engine import get_company_news
from app.services.ownership_engine import get_company_ownership, _OWNERSHIP_CACHE
from app.services.recommendation_engine import calculate_recommendation, _RECOMMENDATION_CACHE

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/companies", tags=["Companies"])

# Fast in-memory TTL caches (eliminates repeated Neon DB round-trips & compute)
_ANALYSIS_CACHE: Dict[str, tuple[Dict[str, Any], float]] = {}
_DCF_DEFAULT_CACHE: Dict[str, tuple[Any, float]] = {}
_RISK_CACHE: Dict[str, tuple[Any, float]] = {}
_REPORT_PREVIEW_CACHE: Dict[str, tuple[Dict[str, Any], float]] = {}
_COMPACT_DIR_CACHE: Dict[str, Any] = {"data": None, "ts": 0.0}
_FAST_CACHE_TTL = 300.0  # 5 minutes


def invalidate_company_caches(symbol: Optional[str] = None) -> None:
    """Clears in-memory endpoint caches for a symbol (or all if symbol is None)."""
    _COMPACT_DIR_CACHE["data"] = None
    _COMPACT_DIR_CACHE["ts"] = 0.0
    if not symbol:
        _ANALYSIS_CACHE.clear()
        _DCF_DEFAULT_CACHE.clear()
        _RISK_CACHE.clear()
        _REPORT_PREVIEW_CACHE.clear()
        _OWNERSHIP_CACHE.clear()
        _RECOMMENDATION_CACHE.clear()
        return
    sym_key = symbol.strip().upper()
    _ANALYSIS_CACHE.pop(sym_key, None)
    _DCF_DEFAULT_CACHE.pop(sym_key, None)
    _RISK_CACHE.pop(sym_key, None)
    _REPORT_PREVIEW_CACHE.pop(sym_key, None)
    _OWNERSHIP_CACHE.pop(sym_key, None)
    _RECOMMENDATION_CACHE.pop(sym_key, None)


def _build_compact_verdict(company: Company, orm_periods: List[FinancialPeriod], symbol_clean: str) -> Optional[Dict[str, Any]]:
    """Fast (<5ms) compact verdict + score summary for Overview banner, strictly synced to /dcf."""
    try:
        now_mono = time.monotonic()
        cached_rec = _RECOMMENDATION_CACHE.get(symbol_clean)
        if cached_rec and (now_mono - cached_rec[1]) < _FAST_CACHE_TTL:
            rec = cached_rec[0]
        else:
            rec = calculate_recommendation(company, orm_periods, db=None, include_live_ownership=False)

        cached_dcf = _DCF_DEFAULT_CACHE.get(symbol_clean)
        if cached_dcf and (now_mono - cached_dcf[1]) < _FAST_CACHE_TTL:
            dcf_iv = cached_dcf[0].intrinsic_value
            dcf_upside = cached_dcf[0].upside_downside_pct
        else:
            dcf_iv = rec.get("dcf_intrinsic_value")
            dcf_upside = rec.get("dcf_upside_pct")

        consensus = rec.get("analyst_consensus") or {}
        return sanitize_floats({
            "verdict": rec.get("verdict"),
            "rating": rec.get("rating"),
            "rating_color": rec.get("rating_color"),
            "quantitative_signal": rec.get("quantitative_signal"),
            "signal_color": rec.get("signal_color"),
            "score": rec.get("score"),
            "dcf_intrinsic_value": dcf_iv,
            "dcf_upside_pct": dcf_upside,
            "street_target_mean": consensus.get("target_mean"),
            "analyst_count": consensus.get("analyst_count"),
        })
    except Exception as exc:
        logger.debug(f"Compact verdict helper warning for {symbol_clean}: {exc}")
        return None


def _sync_scenarios_with_dcf(
    company: Company,
    orm_periods: List[FinancialPeriod],
    scenarios_dict: Any,
    symbol_clean: str,
) -> Dict[str, Any]:
    """Anchors /analysis scenarios card on the exact same live DCF/BFSI Excess Return engine as /dcf and /report/preview."""
    synced = dict(scenarios_dict) if isinstance(scenarios_dict, dict) else {}
    try:
        now_mono = time.monotonic()
        cached_dcf = _DCF_DEFAULT_CACHE.get(symbol_clean)
        if cached_dcf and (now_mono - cached_dcf[1]) < _FAST_CACHE_TTL:
            dcf_obj = cached_dcf[0]
        else:
            dcf_obj = calculate_dcf(company, orm_periods)
            _DCF_DEFAULT_CACHE[symbol_clean] = (dcf_obj, now_mono)

        base_price = round(float(dcf_obj.intrinsic_value), 2)
        sens_vals: List[float] = []
        sens_obj = getattr(dcf_obj, "sensitivity_matrix", None)
        if sens_obj and getattr(sens_obj, "matrix", None):
            for row in sens_obj.matrix:
                for val in row:
                    if val is not None:
                        try:
                            fv = float(val)
                            if fv > 0:
                                sens_vals.append(fv)
                        except (TypeError, ValueError):
                            pass

        worst_price = round(min(sens_vals), 2) if sens_vals else round(base_price * 0.85, 2)
        best_price = round(max(sens_vals), 2) if sens_vals else round(base_price * 1.20, 2)
        cmp_price = float(getattr(dcf_obj, "current_price", 0.0) or 0.0)

        synced["base_case_price"] = base_price
        synced["worst_case_price"] = worst_price
        synced["best_case_price"] = best_price
        if cmp_price > 0:
            synced["upside_best_pct"] = round(((best_price - cmp_price) / cmp_price) * 100.0, 2)
            synced["downside_worst_pct"] = round(((worst_price - cmp_price) / cmp_price) * 100.0, 2)
        synced["valuation_model"] = getattr(dcf_obj, "valuation_model", "FCFF_DCF")
        synced["is_bfsi"] = synced["valuation_model"] == "BANK_EXCESS_RETURN"
        if getattr(dcf_obj, "historical_cagr", None) is not None and "base_case" not in synced:
            synced["base_case"] = {"fair_value": base_price}
        elif isinstance(synced.get("base_case"), dict):
            synced["base_case"] = {**synced["base_case"], "fair_value": base_price}
    except Exception as exc:
        logger.debug(f"Scenario DCF sync warning for {symbol_clean}: {exc}")
    return synced


def _bg_refresh_quote(symbol_clean: str) -> None:
    """Non-blocking background quote refresh for stale-while-revalidate cached companies."""
    if SessionLocal is None:
        return
    db = SessionLocal()
    try:
        t = yf.Ticker(symbol_clean)
        fast_info = getattr(t, "fast_info", None)
        last_price = getattr(fast_info, "last_price", None) if fast_info else None
        if not last_price:
            return
        company = db.execute(
            select(Company).where(
                or_(
                    func.upper(Company.symbol) == symbol_clean,
                    func.upper(Company.ticker) == symbol_clean,
                )
            )
        ).scalar_one_or_none()
        if company and company.metadata_json:
            meta = dict(company.metadata_json)
            quote = dict(meta.get("quote", {}))
            quote["current_price"] = float(last_price)
            quote["quote_updated_at"] = datetime.now(timezone.utc).isoformat()
            meta["quote"] = quote
            company.metadata_json = meta
            db.commit()
            invalidate_company_caches(symbol_clean)
    except Exception as exc:
        logger.debug(f"Background quote refresh error for {symbol_clean}: {exc}")
    finally:
        db.close()


def _bg_index_rag_chunks(company_id: int, parsed: Any) -> None:
    """Non-blocking background pgvector embedding & RAG chunk indexing."""
    if SessionLocal is None:
        return
    db = SessionLocal()
    try:
        index_company_chunks(db, company_id, parsed)
    except Exception as e:
        logger.error(f"Background RAG indexing failed for company {company_id}: {e}")
    finally:
        db.close()

@router.get("/search")
async def search_company_tickers(
    q: Optional[str] = Query(None, description="Company name or ticker query"),
    limit: int = Query(15, ge=1, le=25),
    db: Session = Depends(get_db)
):
    """
    Autocomplete search for companies across Indian (NSE .NS, BSE .BO)
    and US/Global exchanges via Yahoo Finance merged with Neon Postgres cached companies.
    - If q is empty or not provided: Returns top 8-10 featured NSE companies with live cached prices.
    - If q is provided: Searches Neon DB first, then Yahoo Finance.
    """
    return await search_tickers(q, limit=limit, db=db)

@router.get("", response_model=List[CompanyResponse])
def list_companies(
    skip: int = Query(0, ge=0, description="Offset for pagination"),
    limit: int = Query(20, ge=1, le=100, description="Page limit"),
    q: Optional[str] = Query(None, description="Search ticker, company name, or sector"),
    compact: bool = Query(False, description="Strip heavy nested payloads from metadata_json for fast directory loads"),
    db: Session = Depends(get_db)
):
    """List companies with pagination and optional search filter."""
    now_ts = time.monotonic()
    if compact and not q and skip == 0 and limit == 100:
        if _COMPACT_DIR_CACHE["data"] is not None and (now_ts - _COMPACT_DIR_CACHE["ts"]) < 120.0:
            return _COMPACT_DIR_CACHE["data"]

    query = select(Company)
    if q and q.strip():
        search_term = f"%{q.strip().lower()}%"
        query = query.where(
            or_(
                func.lower(Company.ticker).like(search_term),
                func.lower(Company.company_name).like(search_term),
                func.lower(Company.sector).like(search_term),
            )
        )
    query = query.order_by(Company.ticker.asc()).offset(skip).limit(limit)
    rows = db.execute(query).scalars().all()

    if not compact:
        return rows

    compact_out = []
    for c in rows:
        meta = c.metadata_json or {}
        quote = meta.get("quote") or {}
        slim_meta = {
            "quote": {
                "current_price": quote.get("current_price"),
                "change_percent": quote.get("change_percent"),
                "market_cap": quote.get("market_cap") or meta.get("market_cap"),
            }
        }
        compact_out.append({
            "id": c.id,
            "ticker": c.ticker,
            "symbol": c.symbol,
            "company_name": c.company_name,
            "exchange": c.exchange,
            "sector": c.sector,
            "industry": c.industry,
            "country": c.country,
            "currency": c.currency,
            "data_source": c.data_source,
            "last_synced_at": c.last_synced_at,
            "metadata_json": slim_meta,
            "created_at": c.created_at,
            "updated_at": c.updated_at,
        })

    if not q and skip == 0 and limit == 100 and compact_out:
        _COMPACT_DIR_CACHE["data"] = compact_out
        _COMPACT_DIR_CACHE["ts"] = now_ts
    return compact_out

@router.get("/ticker/{ticker}", response_model=CompanyResponse)
def get_company_by_ticker(ticker: str, db: Session = Depends(get_db)):
    """Retrieve a single company by ticker symbol."""
    company = db.execute(
        select(Company).where(
            or_(
                func.upper(Company.ticker) == ticker.strip().upper(),
                func.upper(Company.symbol) == ticker.strip().upper()
            )
        )
    ).scalar_one_or_none()
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Company with ticker '{ticker.strip().upper()}' not found."
        )
    return company

@router.get("/{symbol}/analysis")
def get_or_fetch_company_analysis(
    symbol: str,
    refresh: bool = Query(False, description="Force live re-fetch ignoring cache"),
    db: Session = Depends(get_db)
):
    """
    Cache-first company analysis (24h TTL in Neon PostgreSQL):
    - If cached and fresh (<24h), returns stored financial periods and insights immediately.
    - If not cached or refresh=True, auto-fetches live financials (yfinance + SEC EDGAR),
      computes deterministic ratios and valuation scenarios, indexes pgvector chunks,
      and returns the unified payload.
    """
    symbol_clean = symbol.strip().upper()
    now_utc = datetime.now(timezone.utc)
    now_mono = time.monotonic()

    if refresh:
        invalidate_company_caches(symbol_clean)
    else:
        cached_entry = _ANALYSIS_CACHE.get(symbol_clean)
        if cached_entry and (now_mono - cached_entry[1]) < _FAST_CACHE_TTL:
            return cached_entry[0]

    # 1. Check if Company exists in Neon DB (eager-load only periods, never rag_chunks/documents)
    company = db.execute(
        select(Company)
        .options(selectinload(Company.periods))
        .where(
            or_(
                func.upper(Company.symbol) == symbol_clean,
                func.upper(Company.ticker) == symbol_clean
            )
        )
    ).scalar_one_or_none()

    # 2. Check 24-hour cache validity & FX currency conversion status
    should_refetch = bool(refresh)
    if company and not should_refetch and company.last_synced_at and company.metadata_json:
        quote_meta = (company.metadata_json or {}).get("quote", {})
        fin_curr = (quote_meta.get("financial_currency") or quote_meta.get("financialCurrency") or "").upper()
        curr = (company.currency or quote_meta.get("currency") or quote_meta.get("trading_currency") or "").upper()
        fx_conv = quote_meta.get("fx_converted_from") or (company.metadata_json or {}).get("fx_converted_from")

        # Invalidate if currencies differ but FX was never applied
        if fin_curr and curr and fin_curr != curr and not fx_conv:
            logger.info(f"Currency mismatch without FX detected for {symbol_clean} ({fin_curr} vs {curr}). Auto-invalidating.")
            should_refetch = True

        # Invalidate INFY.NS if not FX-converted or if legacy flat spot-FX was used without historical per-period FX
        if fx_conv and not quote_meta.get("historical_fx_by_period"):
            logger.info(f"Legacy flat-FX cache detected for {symbol_clean}. Auto-invalidating for historical FX parity.")
            should_refetch = True
        elif symbol_clean == "INFY.NS" and not fx_conv:
            logger.info(f"INFY.NS stale cache without FX detected. Auto-invalidating.")
            should_refetch = True

        # P/S safety guard on cached rows: if INR company has market_cap / latest_revenue > 100
        if curr == "INR" and not fx_conv:
            mcap = quote_meta.get("market_cap") or quote_meta.get("marketCap") or (company.metadata_json or {}).get("market_cap")
            if mcap and float(mcap) > 0:
                for p in (company.periods or []):
                    mj = p.metrics_json or {}
                    rev = mj.get("revenue")
                    if rev and float(rev) > 0:
                        if (float(mcap) / float(rev)) > 100:
                            logger.info(
                                f"Stale pre-FX cache detected for {symbol_clean} "
                                f"(market_cap={mcap}, rev={rev}, ratio={float(mcap)/float(rev):.1f} > 100). Auto-invalidating."
                            )
                            should_refetch = True
                            break

        # Check cache age (<24 hours)
        last_sync = company.last_synced_at
        if last_sync.tzinfo is None:
            last_sync = last_sync.replace(tzinfo=timezone.utc)
        age_seconds = (now_utc - last_sync).total_seconds()
        if age_seconds >= 24 * 3600 or "auto_insights" not in company.metadata_json:
            should_refetch = True

    if company and not should_refetch and company.last_synced_at and company.metadata_json:
        # Check cache age
        last_sync = company.last_synced_at
        if last_sync.tzinfo is None:
            last_sync = last_sync.replace(tzinfo=timezone.utc)
        age_seconds = (now_utc - last_sync).total_seconds()
        
        if age_seconds < 24 * 3600 and "auto_insights" in company.metadata_json:
            def _is_valid_p(pj: dict) -> bool:
                if pj.get("statement_type") != "quarterly":
                    return True
                return any(
                    pj.get(k) is not None
                    for k in ["revenue", "operating_income", "net_income", "operating_cash_flow"]
                )

            periods_list = [p.metrics_json for p in company.periods if p.metrics_json and _is_valid_p(p.metrics_json)]
            if periods_list:
                # Auto-backfill 10Y Screener data for Indian cached equities if < 10 populated annual periods (including missing FY2022)
                cached_meta = company.metadata_json or {}
                def _is_pop_annual(pj: dict) -> bool:
                    return pj.get("statement_type") != "quarterly" and any(
                        pj.get(k) is not None for k in ("revenue", "net_income", "operating_income", "total_assets", "operating_cash_flow")
                    )

                annual_in_cache = [p for p in periods_list if _is_pop_annual(p)]
                is_inr_stock = (company.currency or "").upper() == "INR" or symbol_clean.endswith((".NS", ".BO"))
                if is_inr_stock and len(annual_in_cache) < 10 and not cached_meta.get("historical_10y_v2_synced"):
                    try:
                        from app.services.historical_backfill import fetch_screener_10y_periods
                        existing_years = {p.get("fiscal_year") for p in annual_in_cache if p.get("fiscal_year")}
                        screener_periods = fetch_screener_10y_periods(symbol_clean)
                        to_add = [sp for sp in screener_periods if sp.fiscal_year and sp.fiscal_year not in existing_years]
                        if to_add:
                            # Remove any all-null stub rows in DB for backfilled years
                            add_years = {sp.fiscal_year for sp in to_add}
                            db.query(FinancialPeriod).filter(
                                FinancialPeriod.company_id == company.id,
                                FinancialPeriod.fiscal_year.in_(add_years),
                                FinancialPeriod.statement_type != "quarterly",
                            ).delete(synchronize_session=False)
                            periods_list = [p for p in periods_list if not (p.get("statement_type") != "quarterly" and p.get("fiscal_year") in add_years)]
                            for sp in to_add:
                                fp = FinancialPeriod(
                                    company_id=company.id,
                                    fiscal_year=sp.fiscal_year,
                                    fiscal_period=sp.fiscal_period,
                                    statement_type=sp.statement_type,
                                    metrics_json=sp.model_dump()
                                )
                                db.add(fp)
                                periods_list.append(sp.model_dump())
                        cached_meta["historical_10y_synced"] = True
                        cached_meta["historical_10y_v2_synced"] = True
                        company.metadata_json = dict(cached_meta)
                        db.commit()
                        logger.info(f"Auto-backfilled {len(to_add)} historical years into cached {symbol_clean}")
                    except Exception as b_err:
                        logger.debug(f"Cached 10Y backfill error for {symbol_clean}: {b_err}")

                # Auto-enrich quarterly periods if missing in cached record (never fabricate quarterly CFs)
                has_quarterly = any(p.get("statement_type") == "quarterly" for p in periods_list)
                if not has_quarterly:
                    try:
                        parsed_live = fetch_company_data(symbol_clean)
                        for p in parsed_live.periods:
                            if p.statement_type == "quarterly":
                                fp = FinancialPeriod(
                                    company_id=company.id,
                                    fiscal_year=p.fiscal_year,
                                    fiscal_period=p.fiscal_period,
                                    statement_type=p.statement_type,
                                    metrics_json=p.model_dump()
                                )
                                db.add(fp)
                                periods_list.append(p.model_dump())
                        db.commit()
                    except Exception as q_sync_err:
                        logger.debug(f"Failed to auto-enrich quarterly periods: {q_sync_err}")

                # Ensure EBITDA, Balance Sheet memo items, and Cash Flow metrics are populated for all cached periods
                for p in periods_list:
                    # Income Statement: reconcile EBIT, Depreciation, Other Income, and PBT
                    pbt = p.get("profit_before_tax")
                    ebit = p.get("operating_income") if p.get("operating_income") is not None else p.get("ebit")
                    interest = abs(p.get("interest_expense") or 0.0)
                    da = abs(p.get("depreciation_amortization") or 0.0)
                    other_inc = p.get("other_income")

                    # If ebit + other_inc - interest differs from pbt by approximately da,
                    # ebit in the stored record was EBITDA before D&A. Subtract D&A to get true EBIT.
                    if pbt is not None and ebit is not None and da > 0:
                        cur_oth = other_inc if other_inc is not None else 0.0
                        diff_raw = (ebit + cur_oth - interest) - pbt
                        if abs(diff_raw - da) < 5.0 and abs(diff_raw) > 5.0:
                            ebit = round(ebit - da, 2)
                            p["operating_income"] = ebit
                            p["ebit"] = ebit
                            if p.get("ebitda") is None:
                                p["ebitda"] = round(ebit + da, 2)

                    # Reconcile Other Income so EBIT + Other Income - Interest == PBT is 100% exact
                    if pbt is not None and ebit is not None:
                        p["other_income"] = round(pbt - (ebit - interest), 2)

                    # Cash Flow exact reconciliation: OCF - CapEx == FCF
                    cfo = p.get("operating_cash_flow")
                    capex = p.get("capital_expenditure")
                    if cfo is not None and capex is not None:
                        p["free_cash_flow"] = round(cfo - abs(capex), 2)

                    # EBITDA & EBITDA Margin %
                    rev = p.get("revenue")
                    if p.get("ebitda") is None:
                        op = p.get("operating_income") if p.get("operating_income") is not None else p.get("ebit")
                        if op is not None:
                            p["ebitda"] = round(op + da, 2)
                    if p.get("ebitda_margin_pct") is None and p.get("ebitda") is not None and rev and rev > 0:
                        p["ebitda_margin_pct"] = round((p["ebitda"] / rev) * 100, 2)

                    # Balance Sheet memo items
                    tot_assets = p.get("total_assets")
                    curr_assets = p.get("current_assets")
                    cash = p.get("cash_and_equivalents")
                    tot_debt = p.get("total_debt")
                    curr_liab = p.get("current_liabilities")
                    tot_equity = p.get("total_equity")

                    if p.get("non_current_assets") is None and tot_assets is not None and curr_assets is not None:
                        p["non_current_assets"] = round(tot_assets - curr_assets, 2)
                    # Unified Net Debt: dynamically calculate on-the-fly across all cached records
                    if tot_debt is not None or cash is not None or p.get("short_term_investments") is not None:
                        p["net_debt"] = calculate_net_debt(
                            tot_debt,
                            cash,
                            short_term_investments=p.get("short_term_investments"),
                            current_marketable_securities=p.get("current_marketable_securities"),
                        )
                    if p.get("net_working_capital") is None and curr_assets is not None and curr_liab is not None:
                        p["net_working_capital"] = round(curr_assets - curr_liab, 2)
                    if tot_equity is not None:
                        p["invested_capital"] = round((p.get("net_debt") or 0.0) + tot_equity, 2)

                    # Repair legacy Screener cached bug where total_liabilities == total_assets (included equity)
                    tot_liab_cur = p.get("total_liabilities")
                    if tot_liab_cur is not None and tot_assets and tot_equity and abs(float(tot_liab_cur) - float(tot_assets)) < max(1e5, 0.01 * abs(float(tot_assets))):
                        p["total_liabilities"] = round(max(0.0, float(tot_assets) - float(tot_equity) - float(p.get("minority_interest") or 0.0)), 2)

                    # Cash Flow line items (exact identities only — never fabricate CFF/CapEx)
                    cfo = p.get("operating_cash_flow")
                    capex = p.get("capital_expenditure")
                    cfi = p.get("investing_cash_flow")
                    cff = p.get("financing_cash_flow")
                    if p.get("free_cash_flow") is None and cfo is not None and capex is not None:
                        p["free_cash_flow"] = round(cfo - abs(capex), 2)
                    if p.get("net_change_in_cash") is None and cfo is not None and cfi is not None and cff is not None:
                        p["net_change_in_cash"] = round(cfo + cfi + cff, 2)

                # Dynamically synchronize EV/EBITDA on read for latest annual period
                raw_quote_dict = company.metadata_json.get("quote", {})
                quote_mcap = raw_quote_dict.get("market_cap") or raw_quote_dict.get("marketCap")
                if quote_mcap:
                    annual_candidates = sorted(
                        [
                            p for p in periods_list
                            if p.get("statement_type") != "quarterly"
                            and not (p.get("fiscal_period") or "").upper().startswith("Q")
                            and p.get("revenue") is not None
                        ],
                        key=lambda x: x.get("fiscal_year") or 0
                    )
                    if annual_candidates:
                        latest_annual = annual_candidates[-1]
                        if latest_annual.get("ebitda") and latest_annual["ebitda"] > 0:
                            nd = latest_annual.get("net_debt") if latest_annual.get("net_debt") is not None else calculate_net_debt(latest_annual.get("total_debt"), latest_annual.get("cash_and_equivalents"))
                            latest_annual["ev_to_ebitda"] = calculate_ev_to_ebitda(quote_mcap, nd, latest_annual["ebitda"])
                quote = company.metadata_json.get("quote", {})
                quote_updated = quote.get("quote_updated_at")
                need_quote_refresh = False
                if quote_updated:
                    try:
                        dt_q = datetime.fromisoformat(quote_updated)
                        if dt_q.tzinfo is None:
                            dt_q = dt_q.replace(tzinfo=timezone.utc)
                        if (now_utc - dt_q).total_seconds() > 15 * 60:
                            need_quote_refresh = True
                    except Exception:
                        need_quote_refresh = True
                else:
                    need_quote_refresh = True

                if need_quote_refresh:
                    # Stale-while-revalidate: refresh live quote in background so cached view responds instantly
                    threading.Thread(target=_bg_refresh_quote, args=(symbol_clean,), daemon=True).start()

                cached_insights = company.metadata_json.get("auto_insights", {})
                if (company.currency or "").upper() == "INR" and cached_insights:
                    kpis = cached_insights.get("kpis") or cached_insights.get("kpi_cards") or []
                    if any(isinstance(k.get("value"), str) and k.get("value", "").startswith("$") for k in kpis):
                        try:
                            from app.schemas.dataset import ParsedCompanyDataset, FinancialPeriodRecord
                            from app.services.insights_engine import generate_auto_insights
                            p_records = [FinancialPeriodRecord(**pj) for pj in periods_list]
                            ds_temp = ParsedCompanyDataset(
                                company_name=company.company_name,
                                filename=f"{symbol_clean} (Cached)",
                                detected_format="yfinance",
                                periods=p_records,
                                raw_metadata={"currency": company.currency, "symbol": symbol_clean}
                            )
                            fresh_insights = generate_auto_insights(ds_temp)
                            if fresh_insights:
                                cached_insights = fresh_insights
                                meta = dict(company.metadata_json)
                                meta["auto_insights"] = fresh_insights
                                company.metadata_json = meta
                                db.commit()
                        except Exception as rec_err:
                            logger.debug(f"Failed to refresh cached auto_insights formatting: {rec_err}")

                # Ensure canonical trailing_pe is synchronized between quote and scenario_insights
                canonical_pe = quote.get("trailing_pe") or quote.get("trailingPE")
                if not canonical_pe and "auto_insights" in company.metadata_json:
                    canonical_pe = company.metadata_json["auto_insights"].get("scenario_insights", {}).get("trailing_pe")
                if not canonical_pe and periods_list:
                    lp = periods_list[-1]
                    if quote.get("current_price") and lp.get("eps") and float(lp["eps"]) > 0:
                        canonical_pe = round(float(quote["current_price"]) / float(lp["eps"]), 2)
                    elif lp.get("pe_ratio"):
                        canonical_pe = lp.get("pe_ratio")

                cached_scenarios = (company.metadata_json or {}).get("scenarios", {}) or {}
                if canonical_pe is not None:
                    try:
                        canonical_pe = round(float(canonical_pe), 2)
                        quote["trailing_pe"] = canonical_pe
                        if isinstance(cached_insights, dict) and "scenario_insights" in cached_insights and isinstance(cached_insights["scenario_insights"], dict):
                            cached_insights["scenario_insights"]["trailing_pe"] = canonical_pe
                        if isinstance(cached_scenarios, dict):
                            cached_scenarios["trailing_pe"] = canonical_pe
                    except Exception:
                        pass
                cached_scenarios = _sync_scenarios_with_dcf(company, list(company.periods or []), cached_scenarios, symbol_clean)

                norm_exch = "NSE" if (symbol_clean.endswith(".NS") or (company.exchange or "").upper() == "NSI") else (company.exchange or "GLOBAL")

                trends_data = company.metadata_json.get("trends", {})
                if not trends_data or "ebitda_growth" not in (trends_data.get("metrics") or {}):
                    try:
                        from app.schemas.dataset import ParsedCompanyDataset, FinancialPeriodRecord
                        from app.services.insights_engine import generate_auto_insights
                        p_records = [FinancialPeriodRecord(**pj) for pj in periods_list]
                        ds_temp = ParsedCompanyDataset(
                            company_name=company.company_name,
                            filename=f"{symbol_clean} (Cached)",
                            detected_format="yfinance",
                            periods=p_records,
                            raw_metadata={"currency": company.currency, "symbol": symbol_clean}
                        )
                        fresh_insights = generate_auto_insights(ds_temp)
                        if fresh_insights and fresh_insights.get("trends"):
                            trends_data = fresh_insights["trends"]
                            if isinstance(cached_insights, dict):
                                cached_insights["trends"] = fresh_insights["trends"]
                    except Exception as err:
                        logger.debug(f"Failed to refresh cached trends: {err}")

                import re as _re
                def _p_rank(pj: dict) -> int:
                    return sum(
                        1 for k in ("revenue", "operating_income", "net_income", "total_assets", "total_liabilities", "total_equity", "operating_cash_flow")
                        if pj.get(k) is not None
                    )
                def _q_sort_key(pj: dict) -> tuple[int, int]:
                    fp_s = str(pj.get("fiscal_period") or "")
                    m_q = _re.search(r"Q(\d)\s*(\d{4})?", fp_s, _re.IGNORECASE)
                    q_n = int(m_q.group(1)) if m_q else 0
                    yr_v = int(m_q.group(2)) if (m_q and m_q.group(2)) else int(pj.get("fiscal_year") or 0)
                    return (yr_v, q_n)

                ann_dedup: Dict[int, dict] = {}
                q_dedup: Dict[tuple[int, int], dict] = {}
                other_dedup: List[dict] = []
                for pj in periods_list:
                    if pj.get("statement_type") == "quarterly" or str(pj.get("fiscal_period") or "").upper().startswith("Q"):
                        qk = _q_sort_key(pj)
                        if qk not in q_dedup or _p_rank(pj) > _p_rank(q_dedup[qk]):
                            q_dedup[qk] = pj
                    elif pj.get("fiscal_year"):
                        fy = int(pj["fiscal_year"])
                        if fy not in ann_dedup or _p_rank(pj) > _p_rank(ann_dedup[fy]):
                            ann_dedup[fy] = pj
                    else:
                        other_dedup.append(pj)

                periods_list = (
                    [ann_dedup[y] for y in sorted(ann_dedup.keys())]
                    + [q_dedup[k] for k in sorted(q_dedup.keys())]
                    + other_dedup
                )

                from app.services.sector_taxonomy import (
                    is_generic_label,
                    resolve_company_display_name,
                    resolve_sector_and_industry,
                )
                resolved_display_name = resolve_company_display_name(symbol_clean, company.company_name)
                raw_sec = None if is_generic_label(quote.get("sector")) else quote.get("sector")
                if not raw_sec and not is_generic_label(company.sector):
                    raw_sec = company.sector
                raw_ind = None if is_generic_label(quote.get("industry")) else quote.get("industry")
                if not raw_ind and not is_generic_label(company.industry):
                    raw_ind = company.industry
                resolved_sec, resolved_ind = resolve_sector_and_industry(
                    symbol_clean,
                    company_name=resolved_display_name,
                    sector=raw_sec,
                    industry=raw_ind,
                )
                if resolved_display_name != company.company_name or resolved_sec != company.sector or resolved_ind != company.industry:
                    company.company_name = resolved_display_name
                    company.sector = resolved_sec
                    company.industry = resolved_ind
                    try:
                        db.commit()
                    except Exception:
                        db.rollback()
                if isinstance(quote, dict) and not is_generic_label(resolved_sec):
                    quote["sector"] = resolved_sec
                    quote["industry"] = resolved_ind

                compact_verdict = _build_compact_verdict(company, list(company.periods or []), symbol_clean)
                payload_cached = sanitize_floats({
                    "company_id": company.id,
                    "symbol": company.symbol or company.ticker,
                    "company_name": resolved_display_name,
                    "exchange": norm_exch,
                    "sector": resolved_sec,
                    "industry": resolved_ind,
                    "currency": company.currency,
                    "data_source": company.data_source or "yfinance",
                    "last_synced_at": company.last_synced_at.isoformat() if company.last_synced_at else None,
                    "is_cached": True,
                    "quote": quote,
                    "periods": periods_list,
                    "trends": trends_data,
                    "scenarios": cached_scenarios,
                    "auto_insights": cached_insights,
                    "verdict": compact_verdict.get("verdict") if compact_verdict else None,
                    "score": compact_verdict.get("score") if compact_verdict else None,
                    "overview_verdict": compact_verdict,
                })
                _ANALYSIS_CACHE[symbol_clean] = (payload_cached, time.monotonic())
                return payload_cached

    # 3. Auto-fetch live financials
    try:
        parsed = fetch_company_data(symbol_clean)
    except TickerNotFoundError as not_found_ex:
        logger.warning(f"Invalid/nonexistent ticker rejected before DB write ({symbol_clean}): {not_found_ex}")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Ticker '{symbol_clean}' not found on NSE/BSE/Global exchanges."
        )
    except Exception as ex:
        logger.error(f"Failed to auto-fetch financials for {symbol_clean}: {ex}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to fetch live financials for '{symbol_clean}': {str(ex)}"
        )

    # 4. Upsert Company record in Neon DB
    if not company:
        company = db.execute(
            select(Company).where(
                or_(
                    func.upper(Company.symbol) == symbol_clean,
                    func.upper(Company.ticker) == symbol_clean
                )
            )
        ).scalar_one_or_none()

    meta_payload = {
        "trends": parsed.trends,
        "scenarios": parsed.scenarios,
        "auto_insights": parsed.auto_insights,
        "quote": parsed.raw_metadata,
        "fx_converted_from": parsed.raw_metadata.get("fx_converted_from"),
        "fx_rate_applied": parsed.raw_metadata.get("fx_rate_applied")
    }

    if not company:
        company = Company(
            symbol=symbol_clean,
            ticker=symbol_clean,
            company_name=parsed.company_name,
            exchange=parsed.raw_metadata.get("exchange"),
            currency=parsed.raw_metadata.get("currency", "USD"),
            sector=parsed.raw_metadata.get("sector"),
            industry=parsed.raw_metadata.get("industry"),
            data_source="yfinance",
            last_synced_at=now_utc,
            metadata_json=meta_payload
        )
        db.add(company)
        db.commit()
        db.refresh(company)
    else:
        company.company_name = parsed.company_name
        company.symbol = symbol_clean
        company.ticker = symbol_clean
        company.exchange = parsed.raw_metadata.get("exchange")
        company.currency = parsed.raw_metadata.get("currency", "USD")
        company.sector = parsed.raw_metadata.get("sector")
        company.industry = parsed.raw_metadata.get("industry")
        company.data_source = "yfinance"
        company.last_synced_at = now_utc
        company.metadata_json = meta_payload
        db.commit()

    # 5. Persist Financial Periods in one batch
    db.query(FinancialPeriod).filter(FinancialPeriod.company_id == company.id).delete()
    orm_periods = [
        FinancialPeriod(
            company_id=company.id,
            fiscal_year=p.fiscal_year,
            fiscal_period=p.fiscal_period,
            statement_type=p.statement_type,
            metrics_json=p.model_dump()
        )
        for p in parsed.periods
    ]
    db.add_all(orm_periods)
    db.commit()

    # 6. Index RAG chunks into pgvector asynchronously (never block initial API response)
    threading.Thread(target=_bg_index_rag_chunks, args=(company.id, parsed), daemon=True).start()

    # Synchronize canonical trailing_pe and live DCF/BFSI scenarios on live parsed scenarios
    live_pe = parsed.raw_metadata.get("trailing_pe")
    if live_pe and parsed.scenarios and isinstance(parsed.scenarios, dict):
        try:
            parsed.scenarios["trailing_pe"] = round(float(live_pe), 2)
        except Exception:
            pass
    parsed.scenarios = _sync_scenarios_with_dcf(company, orm_periods, parsed.scenarios, symbol_clean)

    compact_verdict = _build_compact_verdict(company, orm_periods, symbol_clean)
    payload_live = sanitize_floats({
        "company_id": company.id,
        "symbol": company.symbol,
        "company_name": company.company_name,
        "exchange": company.exchange,
        "sector": company.sector,
        "industry": company.industry,
        "currency": company.currency,
        "data_source": company.data_source,
        "last_synced_at": company.last_synced_at.isoformat() if company.last_synced_at else None,
        "is_cached": False,
        "quote": parsed.raw_metadata,
        "periods": [p.model_dump() for p in parsed.periods if p.statement_type != "quarterly" or (p.revenue is not None or p.operating_income is not None or p.net_income is not None or p.operating_cash_flow is not None)],
        "trends": parsed.trends,
        "scenarios": parsed.scenarios,
        "auto_insights": parsed.auto_insights,
        "verdict": compact_verdict.get("verdict") if compact_verdict else None,
        "score": compact_verdict.get("score") if compact_verdict else None,
        "overview_verdict": compact_verdict,
    })
    _ANALYSIS_CACHE[symbol_clean] = (payload_live, time.monotonic())
    return payload_live

@router.get("/{symbol}/peers")
def get_company_sector_peers(
    symbol: str,
    db: Session = Depends(get_db)
):
    """
    Automatic Sector Peer Comparison:
    Returns target company metrics, up to 5 sector peers from Neon Postgres,
    and the computed Sector Median benchmark row.
    """
    try:
        return get_sector_peers(symbol, db)
    except TickerNotFoundError as not_found_ex:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(not_found_ex)
        )
    except Exception as e:
        logger.error(f"Failed to get sector peers for {symbol}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to calculate sector peers: {str(e)}"
        )


@router.get("/{symbol}/news")
def get_company_market_news(
    symbol: str,
    limit: int = Query(6, ge=1, le=15, description="Number of news headlines to retrieve")
):
    """
    Live Company Market News Feed:
    Retrieves the latest verified financial headlines and articles for an equity
    from Yahoo Finance, cached for 30 minutes in memory.
    """
    try:
        return get_company_news(symbol, limit=limit)
    except Exception as e:
        logger.error(f"Failed to fetch market news for {symbol}: {e}", exc_info=True)
        return {
            "symbol": symbol.strip().upper(),
            "news": [],
            "count": 0,
            "is_cached": False,
            "error": str(e)
        }


@router.post("/{company_id}/ask", response_model=AskQuestionResponse)
@limiter.limit("20/minute")
async def ask_company_rag_question(
    request: Request,
    company_id: str,
    req: AskQuestionRequest,
    db: Session = Depends(get_db)
):
    """
    RAG Question-Answering scoped to the company:
    Retrieves top-5 cosine similarity pgvector chunks + verified SQL facts,
    and returns a grounded answer with citations.
    Supports either integer company ID or ticker symbol (e.g. ASIANPAINT.NS).
    """
    if req.dataset_id:
        target_id = req.dataset_id
    elif company_id.isdigit():
        target_id = int(company_id)
    else:
        comp, _ = _resolve_company_and_periods(company_id, db)
        target_id = comp.id
    return await ask_company_question(db, target_id, req.question, history=req.history)


def _resolve_company_and_periods(symbol: str, db: Session, auto_backfill: bool = False) -> tuple[Company, List[FinancialPeriod]]:
    """Helper to locate or auto-fetch company and its financial periods."""
    symbol_clean = symbol.strip().upper()
    company = None
    if symbol.strip().isdigit():
        company = db.get(Company, int(symbol.strip()))

    if not company:
        company = db.execute(
            select(Company).where(
                or_(
                    func.upper(Company.symbol) == symbol_clean,
                    func.upper(Company.ticker) == symbol_clean
                )
            )
        ).scalars().first()

    if not company:
        try:
            get_or_fetch_company_analysis(symbol_clean, db=db)
            company = db.execute(
                select(Company).where(
                    or_(
                        func.upper(Company.symbol) == symbol_clean,
                        func.upper(Company.ticker) == symbol_clean
                    )
                )
            ).scalars().first()
        except HTTPException as http_ex:
            if http_ex.status_code == status.HTTP_404_NOT_FOUND:
                raise http_ex
            logger.warning(f"Auto-fetch attempted for {symbol_clean} encountered HTTP {http_ex.status_code}: {http_ex.detail}")
        except TickerNotFoundError as not_found_ex:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(not_found_ex)
            )
        except Exception as e:
            logger.warning(f"Auto-fetch attempted for {symbol_clean} encountered: {e}")

    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Company with symbol '{symbol}' not found."
        )

    # Query periods ONCE instead of double-loading company.periods + FinancialPeriod query
    periods = (
        db.query(FinancialPeriod)
        .filter(FinancialPeriod.company_id == company.id)
        .order_by(FinancialPeriod.fiscal_year.asc())
        .all()
    )

    # Check for stale unconverted INR cache (e.g. INFY.NS or market_cap / revenue > 100)
    quote_meta = (company.metadata_json or {}).get("quote", {})
    mcap = quote_meta.get("market_cap") or quote_meta.get("marketCap") or (company.metadata_json or {}).get("market_cap")
    fx_conv = quote_meta.get("fx_converted_from") or (company.metadata_json or {}).get("fx_converted_from")
    curr = (company.currency or quote_meta.get("currency") or quote_meta.get("trading_currency") or "").upper()
    fin_curr = (quote_meta.get("financial_currency") or quote_meta.get("financialCurrency") or "").upper()

    needs_re_sync = False
    if curr == "INR" and not fx_conv:
        if symbol_clean == "INFY.NS":
            needs_re_sync = True
        elif mcap and float(mcap) > 0:
            for p in periods:
                mj = p.metrics_json or {}
                rev = mj.get("revenue")
                if rev and float(rev) > 0 and (float(mcap) / float(rev)) > 100:
                    needs_re_sync = True
                    break
    elif fin_curr and curr and fin_curr != curr and not fx_conv:
        needs_re_sync = True

    if needs_re_sync:
        try:
            logger.info(f"_resolve_company_and_periods: Auto-invalidating stale pre-FX cache for {symbol_clean}")
            get_or_fetch_company_analysis(symbol_clean, refresh=True, db=db)
            db.expire_all()
            company = db.execute(
                select(Company).where(
                    or_(
                        func.upper(Company.symbol) == symbol_clean,
                        func.upper(Company.ticker) == symbol_clean
                    )
                )
            ).scalars().first()
            periods = (
                db.query(FinancialPeriod)
                .filter(FinancialPeriod.company_id == company.id)
                .order_by(FinancialPeriod.fiscal_year.asc())
                .all()
            )
        except Exception as ref_err:
            logger.warning(f"Failed to auto-refresh pre-FX company in _resolve_company_and_periods: {ref_err}")

    if not periods:
        try:
            get_or_fetch_company_analysis(symbol_clean, refresh=True, db=db)
            periods = (
                db.query(FinancialPeriod)
                .filter(FinancialPeriod.company_id == company.id)
                .order_by(FinancialPeriod.fiscal_year.asc())
                .all()
            )
        except Exception as e:
            logger.warning(f"Auto-fetch for periods encountered: {e}")

    # Unified normalization: backfill missing 10-12Y Screener years (incl. FY2022),
    # reconcile EBIT/Other Income/Total Liabilities/FCF, deduplicate and sort chronologically.
    meta = dict(company.metadata_json or {})
    quote_meta = meta.get("quote", {})

    def _is_pop_annual_orm(p_obj: FinancialPeriod) -> bool:
        mj = p_obj.metrics_json or {}
        return p_obj.statement_type != "quarterly" and not str(p_obj.fiscal_period or "").upper().startswith("Q") and any(
            mj.get(k) is not None for k in ("revenue", "net_income", "operating_income", "total_assets", "operating_cash_flow")
        )

    is_inr_stock = (company.currency or "").upper() == "INR" or symbol_clean.endswith((".NS", ".BO"))
    annual_orm = [p for p in periods if _is_pop_annual_orm(p)]
    if auto_backfill and is_inr_stock and len(annual_orm) < 10 and not meta.get("historical_10y_v2_synced"):
        try:
            from app.services.historical_backfill import fetch_screener_10y_periods
            existing_years = {p.fiscal_year for p in annual_orm if p.fiscal_year}
            screener_periods = fetch_screener_10y_periods(symbol_clean)
            to_add = [sp for sp in screener_periods if sp.fiscal_year and sp.fiscal_year not in existing_years]
            if to_add:
                add_years = {sp.fiscal_year for sp in to_add}
                db.query(FinancialPeriod).filter(
                    FinancialPeriod.company_id == company.id,
                    FinancialPeriod.fiscal_year.in_(add_years),
                    FinancialPeriod.statement_type != "quarterly",
                ).delete(synchronize_session=False)
                for sp in to_add:
                    db.add(FinancialPeriod(
                        company_id=company.id,
                        fiscal_year=sp.fiscal_year,
                        fiscal_period=sp.fiscal_period,
                        statement_type=sp.statement_type,
                        metrics_json=sp.model_dump(),
                    ))
                meta["historical_10y_synced"] = True
                meta["historical_10y_v2_synced"] = True
                company.metadata_json = meta
                db.commit()
                periods = (
                    db.query(FinancialPeriod)
                    .filter(FinancialPeriod.company_id == company.id)
                    .order_by(FinancialPeriod.fiscal_year.asc())
                    .all()
                )
        except Exception as bf_err:
            db.rollback()
            logger.debug(f"Backfill skip in _resolve_company_and_periods ({symbol_clean}): {bf_err}")

    # Deduplicate and repair every period consistently with /analysis
    import re as _re

    def _norm_rank(p_obj: FinancialPeriod) -> int:
        mj = p_obj.metrics_json or {}
        return sum(
            1 for k in ("revenue", "operating_income", "net_income", "total_assets", "total_liabilities", "total_equity", "operating_cash_flow")
            if mj.get(k) is not None
        )

    def _q_key(p_obj: FinancialPeriod) -> tuple[int, int]:
        fp_s = str(p_obj.fiscal_period or "")
        m_q = _re.search(r"Q(\d)\s*(\d{4})?", fp_s, _re.IGNORECASE)
        q_n = int(m_q.group(1)) if m_q else 0
        yr_v = int(m_q.group(2)) if (m_q and m_q.group(2)) else int(p_obj.fiscal_year or 0)
        return (yr_v, q_n)

    def _repair_period_copy(src: FinancialPeriod) -> FinancialPeriod:
        p_dict = dict(src.metrics_json or {})
        pbt = p_dict.get("profit_before_tax")
        ebit = p_dict.get("operating_income") if p_dict.get("operating_income") is not None else p_dict.get("ebit")
        interest = abs(float(p_dict.get("interest_expense") or 0.0))
        da = abs(float(p_dict.get("depreciation_amortization") or 0.0))
        other_inc = p_dict.get("other_income")

        if pbt is not None and ebit is not None and da > 0:
            cur_oth = float(other_inc) if other_inc is not None else 0.0
            diff_raw = (float(ebit) + cur_oth - interest) - float(pbt)
            if abs(diff_raw - da) < 5.0 and abs(diff_raw) > 5.0:
                ebit = round(float(ebit) - da, 2)
                p_dict["operating_income"] = ebit
                p_dict["ebit"] = ebit
                if p_dict.get("ebitda") is None:
                    p_dict["ebitda"] = round(ebit + da, 2)

        if pbt is not None and ebit is not None:
            p_dict["other_income"] = round(float(pbt) - (float(ebit) - interest), 2)

        if p_dict.get("ebitda") is None and ebit is not None:
            p_dict["ebitda"] = round(float(ebit) + da, 2)

        cfo = p_dict.get("operating_cash_flow")
        capex = p_dict.get("capital_expenditure")
        if p_dict.get("free_cash_flow") is None and cfo is not None and capex is not None:
            p_dict["free_cash_flow"] = round(float(cfo) - abs(float(capex)), 2)

        tot_assets = p_dict.get("total_assets")
        tot_equity = p_dict.get("total_equity")
        tot_liab_cur = p_dict.get("total_liabilities")
        min_int = p_dict.get("minority_interest")
        if tot_assets is not None and tot_equity is not None:
            if tot_liab_cur is None or abs(float(tot_liab_cur) - float(tot_assets)) < max(1e5, 0.01 * abs(float(tot_assets))):
                p_dict["total_liabilities"] = round(max(0.0, float(tot_assets) - float(tot_equity) - float(min_int or 0.0)), 2)

        return FinancialPeriod(
            id=src.id,
            company_id=src.company_id,
            dataset_id=src.dataset_id,
            fiscal_year=src.fiscal_year,
            fiscal_period=src.fiscal_period,
            statement_type=src.statement_type,
            metrics_json=p_dict,
        )

    ann_map: Dict[int, FinancialPeriod] = {}
    q_map: Dict[tuple[int, int], FinancialPeriod] = {}
    other_list: List[FinancialPeriod] = []

    for p_item in periods:
        repaired = _repair_period_copy(p_item)
        mj = repaired.metrics_json or {}
        is_q = repaired.statement_type == "quarterly" or str(repaired.fiscal_period or "").upper().startswith("Q")
        if is_q:
            if not any(mj.get(k) is not None for k in ("revenue", "operating_income", "net_income", "operating_cash_flow")):
                continue
            qk = _q_key(repaired)
            if qk not in q_map or _norm_rank(repaired) > _norm_rank(q_map[qk]):
                q_map[qk] = repaired
        elif repaired.fiscal_year:
            fy = int(repaired.fiscal_year)
            if fy not in ann_map or _norm_rank(repaired) > _norm_rank(ann_map[fy]):
                ann_map[fy] = repaired
        else:
            other_list.append(repaired)

    normalized_periods = (
        [ann_map[y] for y in sorted(ann_map.keys())]
        + [q_map[k] for k in sorted(q_map.keys())]
        + other_list
    )

    return company, normalized_periods


def _is_default_dcf_request(req: Optional[DCFRequest]) -> bool:
    if req is None:
        return True
    return (
        req.growth_rate is None
        and req.wacc is None
        and req.terminal_growth_rate is None
        and req.projection_years is None
        and req.free_cash_flow is None
        and req.net_debt is None
        and req.shares_outstanding is None
        and req.current_price is None
        and req.terminal_roe is None
        and req.payout_ratio is None
    )


@router.post("/{symbol}/dcf", response_model=DCFResponse)
def calculate_company_dcf(
    symbol: str,
    req: Optional[DCFRequest] = None,
    db: Session = Depends(get_db)
):
    """
    Calculates institutional DCF valuation:
    - Auto-seeds defaults from company's financial_periods and metadata_json
    - Computes 5-10 year projected FCFs, Gordon Growth Terminal Value, Enterprise & Equity Value
    - Generates 5x5 Sensitivity Matrix (WACC vs Terminal Growth)
    - Enforces wacc > terminal_growth + 0.01 (HTTP 422 if violated)
    """
    sym_key = symbol.strip().upper()
    is_default = _is_default_dcf_request(req)
    now_mono = time.monotonic()
    if is_default:
        cached = _DCF_DEFAULT_CACHE.get(sym_key)
        if cached and (now_mono - cached[1]) < _FAST_CACHE_TTL:
            return cached[0]

    try:
        company, periods = _resolve_company_and_periods(symbol, db)
        res = sanitize_floats(calculate_dcf(company, periods, req))
        if is_default:
            _DCF_DEFAULT_CACHE[sym_key] = (res, time.monotonic())
        return res
    except HTTPException:
        raise
    except TickerNotFoundError as not_found_ex:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(not_found_ex)
        )
    except Exception as e:
        logger.error(f"Error computing DCF for {symbol}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"DCF valuation calculation error: {str(e)}"
        )


@router.get("/{symbol}/dcf", response_model=DCFResponse)
def get_company_default_dcf(symbol: str, db: Session = Depends(get_db)):
    """Convenience GET endpoint to compute DCF with auto-seeded defaults."""
    sym_key = symbol.strip().upper()
    now_mono = time.monotonic()
    cached = _DCF_DEFAULT_CACHE.get(sym_key)
    if cached and (now_mono - cached[1]) < _FAST_CACHE_TTL:
        return cached[0]

    try:
        company, periods = _resolve_company_and_periods(symbol, db)
        res = sanitize_floats(calculate_dcf(company, periods, None))
        _DCF_DEFAULT_CACHE[sym_key] = (res, time.monotonic())
        return res
    except HTTPException:
        raise
    except TickerNotFoundError as not_found_ex:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(not_found_ex)
        )
    except Exception as e:
        logger.error(f"Error computing default DCF for {symbol}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"DCF valuation calculation error: {str(e)}"
        )


@router.get("/{symbol}/risk", response_model=RiskIntelligenceResponse)
def get_company_risk_intelligence(symbol: str, db: Session = Depends(get_db)):
    """
    Computes 4-pillar deterministic institutional risk intelligence:
    - Leverage & Liquidity (D/E, Interest Coverage, Current Ratio)
    - Profitability & Margin Stability (OPM Std Dev, YoY Revenue & Margin Contraction)
    - Valuation Stretch (P/E Multiple vs Historical Average, DCF Downside)
    - Earnings Quality (FCF / Net Income conversion, <0.70 warning)
    - 3 Grounded Gemini watchpoints (with deterministic fallback)
    """
    sym_key = symbol.strip().upper()
    now_mono = time.monotonic()
    cached = _RISK_CACHE.get(sym_key)
    if cached and (now_mono - cached[1]) < _FAST_CACHE_TTL:
        return cached[0]

    try:
        company, periods = _resolve_company_and_periods(symbol, db)
        res = sanitize_floats(calculate_risk_intelligence(company, periods))
        _RISK_CACHE[sym_key] = (res, time.monotonic())
        return res
    except HTTPException:
        raise
    except TickerNotFoundError as not_found_ex:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(not_found_ex)
        )
    except Exception as e:
        logger.error(f"Error computing risk intelligence for {symbol}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Risk intelligence calculation error: {str(e)}"
        )


@router.get("/{symbol}/ownership")
def get_company_ownership_endpoint(
    symbol: str,
    refresh: bool = Query(False, description="Force refresh of live ownership filings"),
    db: Session = Depends(get_db)
):
    """
    Shareholding Pattern, Top Institutional & Mutual Fund Holders, Insider Activity,
    and Wall Street Analyst Consensus cached for 12 hours in memory.
    """
    try:
        return get_company_ownership(symbol, db=db, force_refresh=refresh)
    except HTTPException:
        raise
    except TickerNotFoundError as not_found_ex:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(not_found_ex)
        )
    except Exception as e:
        logger.error(f"Error fetching ownership for {symbol}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Ownership lookup error: {str(e)}"
        )


@router.get("/{symbol}/recommendation")
def get_company_recommendation_endpoint(
    symbol: str,
    refresh: bool = Query(False, description="Force refresh of quantitative recommendation"),
    db: Session = Depends(get_db)
):
    """
    Transparent 5-Pillar Quantitative Buy / Hold / Sell Engine (0-100) driven by
    live DB financials, DCF intrinsic value, sector peer medians, risk score,
    and shareholding/insider activity.
    """
    clean_sym = symbol.strip().upper()
    try:
        company = None
        periods: List[FinancialPeriod] = []
        active_db: Optional[Session] = db
        try:
            company, periods = _resolve_company_and_periods(clean_sym, db)
        except HTTPException:
            raise
        except Exception as db_exc:
            logger.warning(f"DB unavailable for recommendation ({clean_sym}), falling back to live fetch: {db_exc}")
            parsed = fetch_company_data(clean_sym)
            company = Company(
                symbol=clean_sym,
                ticker=clean_sym,
                company_name=parsed.company_name,
                exchange=parsed.raw_metadata.get("exchange"),
                currency=parsed.raw_metadata.get("currency", "INR" if clean_sym.endswith((".NS", ".BO")) else "USD"),
                sector=parsed.raw_metadata.get("sector"),
                industry=parsed.raw_metadata.get("industry"),
                metadata_json={"quote": parsed.raw_metadata, "trends": parsed.trends, "scenarios": parsed.scenarios, "auto_insights": parsed.auto_insights},
            )
            periods = [
                FinancialPeriod(
                    fiscal_year=p.fiscal_year,
                    fiscal_period=p.fiscal_period,
                    statement_type=p.statement_type,
                    metrics_json=p.model_dump(),
                )
                for p in parsed.periods
            ]
            active_db = None

        res = calculate_recommendation(
            company=company,
            periods=periods,
            db=active_db,
            include_live_ownership=True,
            force_refresh=refresh,
        )
        # Keep Overview compact verdict synchronized when /recommendation runs
        sym_key = (company.symbol or symbol).strip().upper()
        if sym_key in _ANALYSIS_CACHE:
            cached_an, ts_an = _ANALYSIS_CACHE[sym_key]
            cached_an["verdict"] = res.get("verdict")
            cached_an["score"] = res.get("score")
            cached_an["overview_verdict"] = {
                "verdict": res.get("verdict"),
                "rating": res.get("rating"),
                "rating_color": res.get("rating_color"),
                "quantitative_signal": res.get("quantitative_signal"),
                "signal_color": res.get("signal_color"),
                "score": res.get("score"),
                "dcf_intrinsic_value": res.get("dcf_intrinsic_value"),
                "dcf_upside_pct": res.get("dcf_upside_pct"),
                "street_target_mean": (res.get("analyst_consensus") or {}).get("target_mean"),
                "analyst_count": (res.get("analyst_consensus") or {}).get("analyst_count"),
            }
            _ANALYSIS_CACHE[sym_key] = (cached_an, ts_an)
        return res
    except HTTPException:
        raise
    except TickerNotFoundError as not_found_ex:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(not_found_ex)
        )
    except Exception as e:
        logger.error(f"Error computing quantitative recommendation for {symbol}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Quantitative recommendation error: {str(e)}"
        )


@router.get("/{symbol}/report/preview")
def preview_company_research_report(symbol: str, db: Session = Depends(get_db)):
    """
    Returns structured JSON preview of the publication-grade research report:
    Executive thesis, DCF valuation summary, pruned financials, and risk scorecard.
    """
    sym_key = symbol.strip().upper()
    now_mono = time.monotonic()
    cached = _REPORT_PREVIEW_CACHE.get(sym_key)
    if cached and (now_mono - cached[1]) < _FAST_CACHE_TTL:
        return cached[0]

    company, periods = _resolve_company_and_periods(symbol, db)
    res = get_report_preview_data(company, periods, db)
    _REPORT_PREVIEW_CACHE[sym_key] = (res, time.monotonic())
    return res


@router.get("/{symbol}/report/pdf")
@limiter.limit("10/minute")
def download_company_research_report_pdf(
    request: Request,
    symbol: str,
    db: Session = Depends(get_db)
):
    """
    Generates and downloads a clean 2-3 page institutional equity research PDF:
    - Formatted in ₹ Cr (for INR) or $M/$B (for USD)
    - Header block, Executive Thesis, Pruned Financials, DCF Valuation, Risk Scorecard, Disclaimers
    """
    company, periods = _resolve_company_and_periods(symbol, db)
    pdf_bytes = generate_pdf_report(company, periods, db)
    clean_sym = (company.symbol or symbol).replace(".", "_")
    filename = f"FinSight_{clean_sym}_Research_Report.pdf"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-cache"
        }
    )


@router.get("/{symbol}/export/xlsx")
@limiter.limit("10/minute")
def export_company_financial_model_xlsx(
    request: Request,
    symbol: str,
    fcf_growth: Optional[float] = Query(None, description="Projected annual FCF growth rate override (e.g. 0.10 or 10.0)"),
    wacc: Optional[float] = Query(None, description="WACC override (e.g. 0.115 or 11.5)"),
    terminal_growth: Optional[float] = Query(None, description="Terminal growth rate override (e.g. 0.04 or 4.0)"),
    projection_years: Optional[int] = Query(10, ge=5, le=10, description="Projection horizon in years (5 to 10)"),
    db: Session = Depends(get_db)
):
    """
    Exports a publication-grade institutional financial model (.xlsx)
    with live Excel formulas for 3-statement financials, 10Y DCF / Bank Excess Return
    valuation, Reverse DCF sensitivity, and WACC/Comps peer benchmarking.
    Rate-limited to 10/min. Streams application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.
    """
    company, periods = _resolve_company_and_periods(symbol, db, auto_backfill=True)
    excel_buf = generate_financial_model_xlsx(
        company=company,
        periods=periods,
        db=db,
        fcf_growth=fcf_growth,
        wacc=wacc,
        terminal_growth=terminal_growth,
        projection_years=projection_years or 10
    )
    clean_sym = company.symbol or symbol
    filename = f"FinSight_{clean_sym}_Financial_Model.xlsx"

    return StreamingResponse(
        excel_buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-cache"
        }
    )


@router.get("/{symbol}/export/excel")
@limiter.limit("10/minute")
def export_company_financial_model_excel_alias(
    request: Request,
    symbol: str,
    fcf_growth: Optional[float] = Query(None, description="Projected annual FCF growth rate override (e.g. 0.10 or 10.0)"),
    wacc: Optional[float] = Query(None, description="WACC override (e.g. 0.115 or 11.5)"),
    terminal_growth: Optional[float] = Query(None, description="Terminal growth rate override (e.g. 0.04 or 4.0)"),
    projection_years: Optional[int] = Query(10, ge=5, le=10, description="Projection horizon in years (5 to 10)"),
    db: Session = Depends(get_db)
):
    """Alias for /export/xlsx exporting institutional Wall Street Financial Model (.xlsx)."""
    return export_company_financial_model_xlsx(
        request=request,
        symbol=symbol,
        fcf_growth=fcf_growth,
        wacc=wacc,
        terminal_growth=terminal_growth,
        projection_years=projection_years,
        db=db
    )


@router.get("/{symbol}/export/csv")
@limiter.limit("20/minute")
def export_company_dataset_csv(
    request: Request,
    symbol: str,
    db: Session = Depends(get_db)
):
    """
    Exports a clean, RFC-4180 raw financial dataset (.csv) containing all
    historical annual (FY2017-FY2026) and quarterly periods across
    Income Statement, Balance Sheet, Cash Flow, and Key Ratios.
    """
    company, periods = _resolve_company_and_periods(symbol, db)
    csv_buf = generate_company_dataset_csv(company=company, periods=periods)
    clean_sym = company.symbol or symbol
    filename = f"FinSight_{clean_sym}_10Y_Dataset.csv"

    return StreamingResponse(
        csv_buf,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-cache"
        }
    )


@router.post("", response_model=CompanyResponse, status_code=status.HTTP_201_CREATED)
def create_company(company_in: CompanyCreate, db: Session = Depends(get_db)):
    """Create a new company record. Tickers must be unique."""
    ticker_clean = company_in.ticker.strip().upper()
    existing = db.execute(select(Company).where(Company.ticker == ticker_clean)).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Company with ticker '{ticker_clean}' already exists."
        )

    company_data = company_in.model_dump()
    company_data["ticker"] = ticker_clean
    company = Company(**company_data)
    db.add(company)
    db.commit()
    db.refresh(company)
    return company

@router.get("/{company_id}", response_model=CompanyResponse)
def get_company(company_id: int, db: Session = Depends(get_db)):
    """Retrieve a single company by ID."""
    company = db.get(Company, company_id)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Company with ID {company_id} not found."
        )
    return company

@router.put("/{company_id}", response_model=CompanyResponse)
def update_company(company_id: int, company_in: CompanyUpdate, db: Session = Depends(get_db)):
    """Update an existing company record."""
    company = db.get(Company, company_id)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Company with ID {company_id} not found."
        )

    update_data = company_in.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(company, field, value)

    db.commit()
    db.refresh(company)
    return company

@router.delete("/{company_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_company(company_id: int, db: Session = Depends(get_db)):
    """Delete a company and its associated statements, ratios, and records."""
    company = db.get(Company, company_id)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Company with ID {company_id} not found."
        )

    db.delete(company)
    db.commit()
    return None

# -------------------------------------------------------------
# Financial Statements Sub-Resource
# -------------------------------------------------------------

@router.get("/{company_id}/statements", response_model=List[FinancialStatementResponse])
def get_company_statements(
    company_id: int,
    period: Optional[str] = Query(None, description="Filter by fiscal period (e.g. FY, Q1)"),
    year: Optional[int] = Query(None, description="Filter by fiscal year"),
    statement_type: Optional[str] = Query(None, description="Filter by statement type"),
    db: Session = Depends(get_db)
):
    """Get financial statements for a company."""
    company = db.get(Company, company_id)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Company with ID {company_id} not found."
        )

    query = select(FinancialStatement).where(FinancialStatement.company_id == company_id)
    if period:
        query = query.where(FinancialStatement.fiscal_period == period.upper())
    if year:
        query = query.where(FinancialStatement.fiscal_year == year)
    if statement_type:
        query = query.where(FinancialStatement.statement_type == statement_type)
    query = query.order_by(FinancialStatement.fiscal_year.desc(), FinancialStatement.fiscal_period.desc())

    return db.execute(query).scalars().all()

@router.post("/{company_id}/statements", response_model=FinancialStatementResponse, status_code=status.HTTP_201_CREATED)
def create_company_statement(
    company_id: int,
    statement_in: FinancialStatementCreate,
    db: Session = Depends(get_db)
):
    """Add a financial statement to a company."""
    company = db.get(Company, company_id)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Company with ID {company_id} not found."
        )

    stmt_data = statement_in.model_dump()
    stmt_data["company_id"] = company_id
    statement = FinancialStatement(**stmt_data)
    db.add(statement)
    db.flush()

    # Automatically calculate financial ratios for this period
    ratios = calculate_all_ratios({
        "revenue": statement.revenue,
        "cost_of_revenue": statement.cost_of_revenue,
        "gross_profit": statement.gross_profit,
        "operating_income": statement.operating_income,
        "net_income": statement.net_income,
        "total_assets": statement.total_assets,
        "current_assets": statement.current_assets,
        "total_liabilities": statement.total_liabilities,
        "current_liabilities": statement.current_liabilities,
        "total_equity": statement.total_equity,
        "cash_and_equivalents": statement.cash_and_equivalents,
        "inventory": statement.inventory,
        "total_debt": statement.total_debt
    })

    ratio_rec = db.execute(
        select(FinancialRatio).where(
            FinancialRatio.company_id == company_id,
            FinancialRatio.fiscal_year == statement.fiscal_year,
            FinancialRatio.fiscal_period == statement.fiscal_period
        )
    ).scalar_one_or_none()

    if ratio_rec:
        for k, v in ratios.items():
            if hasattr(ratio_rec, k):
                setattr(ratio_rec, k, Decimal(str(v)) if v is not None else None)
    else:
        ratio_rec = FinancialRatio(
            company_id=company_id,
            fiscal_year=statement.fiscal_year,
            fiscal_period=statement.fiscal_period,
            gross_margin=Decimal(str(ratios["gross_margin"])) if ratios["gross_margin"] is not None else None,
            operating_margin=Decimal(str(ratios["operating_margin"])) if ratios["operating_margin"] is not None else None,
            net_profit_margin=Decimal(str(ratios["net_profit_margin"])) if ratios["net_profit_margin"] is not None else None,
            current_ratio=Decimal(str(ratios["current_ratio"])) if ratios["current_ratio"] is not None else None,
            quick_ratio=Decimal(str(ratios["quick_ratio"])) if ratios["quick_ratio"] is not None else None,
            debt_to_equity=Decimal(str(ratios["debt_to_equity"])) if ratios["debt_to_equity"] is not None else None,
            return_on_equity=Decimal(str(ratios["return_on_equity"])) if ratios["return_on_equity"] is not None else None,
            return_on_assets=Decimal(str(ratios["return_on_assets"])) if ratios["return_on_assets"] is not None else None,
            source="Auto-calculated from statement"
        )
        db.add(ratio_rec)

    db.commit()
    db.refresh(statement)
    return statement

# -------------------------------------------------------------
# Financial Ratios Sub-Resource
# -------------------------------------------------------------

@router.get("/{identifier}/ratios")
def get_company_ratios(
    identifier: str,
    period_type: str = Query("annual", description="Filter ratio series: 'annual', 'quarterly', or 'all'"),
    db: Session = Depends(get_db),
):
    """
    Get canonical deterministic financial ratios for a company by integer ID or symbol.
    Defaults to annualized FY series (never un-annualized Q3 ROE/ROA on top) and
    populates valuation multiples accurately using live market cap only on latest period.
    """
    company = None
    periods: List[FinancialPeriod] = []
    if identifier.isdigit():
        company = db.get(Company, int(identifier))
        if company:
            periods = (
                db.query(FinancialPeriod)
                .filter(FinancialPeriod.company_id == company.id)
                .order_by(FinancialPeriod.fiscal_year.asc())
                .all()
            )
    if not company:
        company, periods = _resolve_company_and_periods(identifier, db)

    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Company with identifier '{identifier}' not found."
        )

    from app.services.recommendation_engine import _is_financial_sector

    meta = company.metadata_json or {}
    quote = meta.get("quote") or {}
    sym = (company.symbol or company.ticker or identifier).strip().upper()
    is_bank = _is_financial_sector(company, quote, sym)
    live_mcap = quote.get("market_cap") or quote.get("marketCap") or meta.get("market_cap")
    live_pe = quote.get("trailing_pe") or quote.get("trailingPE")
    live_pb = quote.get("priceToBook")
    live_price = quote.get("current_price") or quote.get("regularMarketPrice")

    def _is_quarterly(fp: FinancialPeriod, mj: dict) -> bool:
        st = (getattr(fp, "statement_type", None) or mj.get("statement_type") or "").lower()
        per = str(getattr(fp, "fiscal_period", None) or mj.get("fiscal_period") or "").upper()
        return st == "quarterly" or per.startswith("Q")

    p_mode = (period_type or "annual").strip().lower()
    filtered_periods = []
    for p in periods:
        mj = p.metrics_json or {}
        if not mj or not any(mj.get(k) is not None for k in ("revenue", "net_income", "total_assets", "operating_income")):
            continue
        is_q = _is_quarterly(p, mj)
        if p_mode == "annual" and is_q:
            continue
        if p_mode == "quarterly" and not is_q:
            continue
        filtered_periods.append(p)

    # Identify latest annual period index for live valuation multiple anchoring
    annual_list = sorted([p for p in periods if not _is_quarterly(p, p.metrics_json or {}) and (p.metrics_json or {}).get("revenue") is not None], key=lambda x: x.fiscal_year or 0)
    latest_annual_yr = annual_list[-1].fiscal_year if annual_list else None

    computed_ratios = []
    for p in filtered_periods:
        mj = p.metrics_json or {}
        ratios = calculate_all_ratios(mj)
        is_q = _is_quarterly(p, mj)
        is_latest_ann = (not is_q) and (p.fiscal_year == latest_annual_yr)

        rev = mj.get("revenue")
        ni = mj.get("net_income")
        eq = mj.get("total_equity")
        ebitda = mj.get("ebitda")
        if ebitda is None and (mj.get("operating_income") is not None or mj.get("ebit") is not None):
            eb = mj.get("operating_income") if mj.get("operating_income") is not None else mj.get("ebit")
            ebitda = eb + abs(mj.get("depreciation_amortization") or 0.0)
        fcf = mj.get("free_cash_flow")
        nd = (
            calculate_net_debt(
                mj.get("total_debt"),
                mj.get("cash_and_equivalents"),
                short_term_investments=mj.get("short_term_investments"),
                current_marketable_securities=mj.get("current_marketable_securities"),
            )
            if (mj.get("total_debt") is not None or mj.get("cash_and_equivalents") is not None or mj.get("short_term_investments") is not None)
            else mj.get("net_debt")
        )

        # Period Market Cap ONLY from live_mcap on latest annual OR historical share_price * shares
        hist_mcap = None
        if is_latest_ann and live_mcap and float(live_mcap) > 0:
            hist_mcap = float(live_mcap)
        elif mj.get("share_price") and mj.get("shares_outstanding") and float(mj["shares_outstanding"]) > 0:
            hist_mcap = float(mj["share_price"]) * float(mj["shares_outstanding"])
        elif mj.get("share_price") and mj.get("eps") and float(mj["eps"]) > 0 and ni and float(ni) > 0:
            hist_mcap = float(mj["share_price"]) * (float(ni) / float(mj["eps"]))

        pe_val = mj.get("pe_ratio")
        if pe_val is None and is_latest_ann:
            if live_pe is not None:
                pe_val = float(live_pe)
            elif live_price and mj.get("eps") and float(mj["eps"]) > 0:
                pe_val = round(float(live_price) / float(mj["eps"]), 2)
            elif hist_mcap and ni and float(ni) > 0:
                pe_val = round(hist_mcap / float(ni), 2)

        pb_val = mj.get("price_to_book")
        if pb_val is None:
            if is_latest_ann and live_pb is not None:
                pb_val = float(live_pb)
            elif hist_mcap and eq and float(eq) > 0:
                pb_val = round(hist_mcap / float(eq), 2)

        ps_val = mj.get("price_to_sales")
        if ps_val is None and hist_mcap and rev and float(rev) > 0:
            ps_val = round(hist_mcap / float(rev), 2)

        ev_ebitda = None if is_bank else mj.get("ev_to_ebitda")
        if not is_bank and ev_ebitda is None and hist_mcap and ebitda and float(ebitda) > 0:
            ev_ebitda = calculate_ev_to_ebitda(hist_mcap, nd, float(ebitda))

        fcf_yield = mj.get("fcf_yield_pct")
        if fcf_yield is None and not is_bank and fcf is not None and hist_mcap and hist_mcap > 0:
            fcf_yield = round((float(fcf) / hist_mcap) * 100.0, 2)

        computed_ratios.append({
            "id": p.id,
            "company_id": company.id,
            "fiscal_year": p.fiscal_year,
            "fiscal_period": p.fiscal_period,
            "is_annual": not is_q,
            "is_financial_sector": is_bank,
            "gross_margin": None if is_bank else ratios.get("gross_margin"),
            "operating_margin": None if is_bank else ratios.get("operating_margin"),
            "net_profit_margin": ratios.get("net_profit_margin"),
            "return_on_equity": ratios.get("return_on_equity"),
            "return_on_assets": ratios.get("return_on_assets"),
            "roce": None if is_bank else ratios.get("roce"),
            "roic": None if is_bank else ratios.get("roic"),
            "current_ratio": None if is_bank else ratios.get("current_ratio"),
            "quick_ratio": None if is_bank else ratios.get("quick_ratio"),
            "debt_to_equity": ratios.get("debt_to_equity"),
            "debt_to_ebitda": None if is_bank else ratios.get("debt_to_ebitda"),
            "interest_coverage": None if is_bank else ratios.get("interest_coverage"),
            "asset_turnover": ratios.get("asset_turnover"),
            "inventory_turnover": None if is_bank else ratios.get("inventory_turnover"),
            "receivables_turnover": None if is_bank else ratios.get("receivables_turnover"),
            "dso_days": None if is_bank else ratios.get("dso_days"),
            "pe_ratio": pe_val,
            "ev_to_ebitda": ev_ebitda,
            "pb_ratio": pb_val,
            "price_to_book": pb_val,
            "ps_ratio": ps_val,
            "price_to_sales": ps_val,
            "fcf_yield_pct": fcf_yield,
            "source": "Deterministic Pure-Python Engine"
        })

    if computed_ratios:
        computed_ratios.sort(
            key=lambda r: (r.get("fiscal_year") or 0, r.get("fiscal_period") or ""),
            reverse=True
        )
        return sanitize_floats(computed_ratios)

    # Fallback to manual FinancialRatio DB rows if company.periods is empty
    db_ratios = db.execute(
        select(FinancialRatio)
        .where(FinancialRatio.company_id == company.id)
        .order_by(FinancialRatio.fiscal_year.desc(), FinancialRatio.fiscal_period.desc())
    ).scalars().all()
    return sanitize_floats([
        {
            "id": r.id,
            "company_id": r.company_id,
            "fiscal_year": r.fiscal_year,
            "fiscal_period": r.fiscal_period,
            "is_annual": not str(r.fiscal_period or "").upper().startswith("Q"),
            "is_financial_sector": is_bank,
            "gross_margin": float(r.gross_margin) if r.gross_margin is not None else None,
            "operating_margin": float(r.operating_margin) if r.operating_margin is not None else None,
            "net_profit_margin": float(r.net_profit_margin) if r.net_profit_margin is not None else None,
            "current_ratio": float(r.current_ratio) if r.current_ratio is not None else None,
            "quick_ratio": float(r.quick_ratio) if r.quick_ratio is not None else None,
            "debt_to_equity": float(r.debt_to_equity) if r.debt_to_equity is not None else None,
            "return_on_equity": float(r.return_on_equity) if r.return_on_equity is not None else None,
            "return_on_assets": float(r.return_on_assets) if r.return_on_assets is not None else None,
            "pe_ratio": float(r.pe_ratio) if r.pe_ratio is not None else None,
            "ev_to_ebitda": float(r.ev_to_ebitda) if r.ev_to_ebitda is not None else None,
            "source": r.source
        }
        for r in db_ratios
    ])

@router.post("/{identifier}/ratios", response_model=FinancialRatioResponse, status_code=status.HTTP_201_CREATED)
def create_company_ratio(
    identifier: str,
    ratio_in: FinancialRatioCreate,
    db: Session = Depends(get_db)
):
    """Add or update financial ratios for a company (upsert)."""
    company = None
    if identifier.isdigit():
        company = db.get(Company, int(identifier))
    if not company:
        company, _ = _resolve_company_and_periods(identifier, db)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Company with identifier '{identifier}' not found."
        )

    company_id = company.id
    ratio = FinancialRatio(**ratio_data)
    db.add(ratio)
    db.commit()
    db.refresh(ratio)
    return ratio
