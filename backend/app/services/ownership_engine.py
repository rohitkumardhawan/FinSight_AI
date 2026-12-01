"""
FinSight AI — Shareholding Pattern & Insider/Institutional Activity Engine
==========================================================================
Fetches and normalizes ownership breakdown, top institutional & mutual fund holders,
insider buying/selling activity, and Wall Street analyst consensus via Yahoo Finance.
Includes 12-hour bounded in-memory caching, strict NaN/Inf sanitization, and
universal FX -> INR ₹ Cr conversion.
"""

from typing import Dict, Any, List, Optional, Callable, Tuple
from datetime import datetime, timezone
import concurrent.futures
import logging
import math
import time
import pandas as pd
import yfinance as yf
from sqlalchemy.orm import Session

from app.core.sanitizer import sanitize_floats
from app.models.company import Company
from app.services.auto_fetcher import get_fx_rate

logger = logging.getLogger(__name__)

# Bounded 12-hour in-memory cache to protect Render 512 MB RAM tier
_OWNERSHIP_CACHE: Dict[str, tuple[Dict[str, Any], float]] = {}
OWNERSHIP_CACHE_TTL = 12 * 3600.0  # 12 hours
PARTIAL_OWNERSHIP_CACHE_TTL = 60.0  # Short cache if Yahoo timed out
OWNERSHIP_YF_TIMEOUT = 10.0  # Hard 10s total budget across yfinance ownership/insider calls
MAX_CACHE_ENTRIES = 120


def _run_with_timeout(fn: Callable[[], Any], timeout_sec: float) -> Tuple[Any, bool]:
    """
    Runs a blocking callable with a strict wall-clock timeout without waiting
    for hung threads during executor teardown. Returns (result, timed_out).
    """
    budget = max(0.05, float(timeout_sec))
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = executor.submit(fn)
    try:
        done, _ = concurrent.futures.wait([future], timeout=budget)
        if future in done:
            try:
                return future.result(), False
            except Exception as exc:
                logger.debug(f"Timeout-bounded call raised exception: {exc}")
                return None, False
        future.cancel()
        return None, True
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _fetch_yf_tables_with_timeout(clean_sym: str, timeout_sec: float) -> Tuple[Dict[str, Any], bool]:
    """
    Fetches all yfinance holder, insider, and recommendation tables in parallel
    within a single shared wall-clock budget. Any timed-out table returns None.
    """
    attr_names = (
        "major_holders",
        "institutional_holders",
        "mutualfund_holders",
        "insider_transactions",
        "insider_purchases",
        "recommendations",
    )
    results: Dict[str, Any] = {name: None for name in attr_names}
    budget = max(0.1, float(timeout_sec))

    def _pull_attr(attr: str) -> Any:
        t = yf.Ticker(clean_sym)
        return getattr(t, attr, None)

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=len(attr_names))
    futures = {attr: executor.submit(_pull_attr, attr) for attr in attr_names}
    timed_out = False
    try:
        done, not_done = concurrent.futures.wait(list(futures.values()), timeout=budget)
        for attr, fut in futures.items():
            if fut in done:
                try:
                    results[attr] = fut.result()
                except Exception as exc:
                    logger.debug(f"yfinance {attr} warning for {clean_sym}: {exc}")
            else:
                fut.cancel()
        if not_done:
            timed_out = True
            logger.warning(f"yfinance ownership tables timed out after {budget:.1f}s for {clean_sym}; returning partial data")
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    return results, timed_out


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except Exception:
        pass
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (ValueError, TypeError):
        return None


def _safe_int(val: Any) -> Optional[int]:
    f = _safe_float(val)
    if f is None:
        return None
    return int(round(f))


def _safe_str(val: Any, default: str = "") -> str:
    if val is None:
        return default
    try:
        if pd.isna(val):
            return default
    except Exception:
        pass
    s = str(val).strip()
    return s if s and s.lower() not in ("nan", "none", "<na>", "nat") else default


def _format_date(val: Any) -> Optional[str]:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except Exception:
        pass
    if hasattr(val, "strftime"):
        return val.strftime("%Y-%m-%d")
    s = str(val).strip()
    if not s or s.lower() in ("nan", "nat", "none"):
        return None
    return s[:10]


def _normalize_pct(raw_val: Any) -> Optional[float]:
    f = _safe_float(raw_val)
    if f is None:
        return None
    # yfinance reports 0.5291 for 52.91%; occasionally already > 1.0
    if abs(f) <= 1.0:
        return round(f * 100.0, 2)
    return round(f, 2)


def _to_display_cr(
    raw_value: Optional[float],
    shares: Optional[float],
    trading_currency: str,
    financial_currency: str,
    current_price: Optional[float],
    fx_fin_to_trade: float,
    fx_usd_to_inr: float,
    is_insider_tx: bool = False,
) -> Optional[float]:
    if raw_value is None:
        return None
    val = float(raw_value)
    if val == 0:
        return 0.0

    applied_fx = 1.0
    if is_insider_tx and trading_currency == "INR":
        if financial_currency != "INR":
            applied_fx = fx_fin_to_trade
        elif shares and shares > 0 and current_price and current_price > 50:
            per_share = abs(val) / float(shares)
            # Yahoo Finance frequently emits USD ADR values on NSE insider rows
            if per_share < (current_price * 0.15):
                applied_fx = fx_usd_to_inr
    elif financial_currency != trading_currency:
        if shares and shares > 0 and current_price and current_price > 0:
            per_share = abs(val) / float(shares)
            if per_share < (current_price * 0.25):
                applied_fx = fx_fin_to_trade
        else:
            applied_fx = fx_fin_to_trade

    converted = val * applied_fx
    if trading_currency == "INR":
        return round(converted / 1e7, 2)  # ₹ Crores
    return round(converted / 1e6, 2)      # $ Millions


def _classify_transaction(tx_type_raw: str, text_raw: str) -> str:
    combined = f"{tx_type_raw} {text_raw}".lower()
    if any(k in combined for k in ("purchase", "buy", "acquisition", "acquire", "award", "grant")):
        return "Purchase"
    if any(k in combined for k in ("sale", "sell", "disposal", "disposition")):
        return "Sale"
    return "Filing"


def get_company_ownership(
    symbol: str,
    db: Optional[Session] = None,
    company: Optional[Company] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Retrieves Shareholding Pattern, Top Institutional & Mutual Fund Holders,
    Insider Buying/Selling Activity, and Analyst Consensus for a ticker.
    """
    clean_sym = symbol.strip().upper()
    now_mono = time.monotonic()

    if not force_refresh and clean_sym in _OWNERSHIP_CACHE:
        cached_payload, cached_ts = _OWNERSHIP_CACHE[clean_sym]
        ttl = PARTIAL_OWNERSHIP_CACHE_TTL if cached_payload.get("partial_data") else OWNERSHIP_CACHE_TTL
        if (now_mono - cached_ts) < ttl:
            return cached_payload

    yf_deadline = time.monotonic() + OWNERSHIP_YF_TIMEOUT
    any_timed_out = False

    company_name = clean_sym
    db_currency = "INR" if clean_sym.endswith((".NS", ".BO")) else "USD"
    db_price = None

    if company is None and db is not None:
        try:
            from sqlalchemy import select, or_, func
            company = db.execute(
                select(Company).where(
                    or_(
                        func.upper(Company.symbol) == clean_sym,
                        func.upper(Company.ticker) == clean_sym,
                    )
                )
            ).scalars().first()
        except Exception as db_err:
            logger.debug(f"Optional DB lookup skipped in ownership engine ({clean_sym}): {db_err}")
            company = None

    if company is not None:
        company_name = company.company_name or clean_sym
        db_currency = (company.currency or db_currency).upper()
        quote_meta = (company.metadata_json or {}).get("quote", {})
        db_price = _safe_float(quote_meta.get("current_price") or quote_meta.get("regularMarketPrice"))

    info: Dict[str, Any] = {}
    info_budget = min(4.0, max(0.05, yf_deadline - time.monotonic()))
    raw_info, info_timed_out = _run_with_timeout(
        lambda: yf.Ticker(clean_sym).info or {},
        info_budget,
    )
    if info_timed_out:
        any_timed_out = True
        logger.warning(f"yfinance ticker.info timed out after {info_budget:.1f}s for {clean_sym}")
    elif isinstance(raw_info, dict):
        info = raw_info

    if info:
        company_name = info.get("longName") or info.get("shortName") or company_name

    trading_currency = (info.get("currency") or db_currency).upper()
    financial_currency = (info.get("financialCurrency") or trading_currency).upper()
    current_price = _safe_float(
        info.get("currentPrice")
        or info.get("regularMarketPrice")
        or info.get("previousClose")
        or db_price
    )

    if (
        company is None
        and not info_timed_out
        and not info.get("longName")
        and not info.get("shortName")
        and not info.get("quoteType")
        and current_price is None
    ):
        from app.services.auto_fetcher import TickerNotFoundError
        raise TickerNotFoundError(f"Ticker '{clean_sym}' not found on NSE/BSE/Global exchanges.")

    # Fetch all yfinance holder / insider / consensus tables concurrently within remaining 10s budget
    remaining_budget = yf_deadline - time.monotonic()
    if remaining_budget > 0.05:
        yf_tables, tables_timed_out = _fetch_yf_tables_with_timeout(clean_sym, remaining_budget)
        if tables_timed_out:
            any_timed_out = True
    else:
        yf_tables = {}
        any_timed_out = True

    fx_fin_to_trade = 1.0
    if financial_currency != trading_currency:
        fx_rem = yf_deadline - time.monotonic()
        if fx_rem > 0.05:
            fx_val, _ = _run_with_timeout(
                lambda: get_fx_rate(financial_currency, trading_currency),
                min(1.5, fx_rem),
            )
            fx_fin_to_trade = _safe_float(fx_val) or 1.0

    fx_usd_to_inr = 1.0
    if trading_currency == "INR":
        fx_rem = yf_deadline - time.monotonic()
        if fx_rem > 0.05:
            fx_usd_val, _ = _run_with_timeout(
                lambda: get_fx_rate("USD", "INR"),
                min(1.5, fx_rem),
            )
            fx_usd_to_inr = _safe_float(fx_usd_val) or 85.0
        else:
            fx_usd_to_inr = 85.0

    # 1. Major Holders & Shareholding Breakdown
    insiders_pct = _normalize_pct(info.get("heldPercentInsiders"))
    institutions_pct = _normalize_pct(info.get("heldPercentInstitutions"))
    inst_float_pct: Optional[float] = None
    institutions_count: Optional[int] = None

    try:
        mh_df = yf_tables.get("major_holders")
        if mh_df is not None and not mh_df.empty:
            if "Value" in mh_df.columns:
                if insiders_pct is None and "insidersPercentHeld" in mh_df.index:
                    insiders_pct = _normalize_pct(mh_df.loc["insidersPercentHeld", "Value"])
                if institutions_pct is None and "institutionsPercentHeld" in mh_df.index:
                    institutions_pct = _normalize_pct(mh_df.loc["institutionsPercentHeld", "Value"])
                if "institutionsFloatPercentHeld" in mh_df.index:
                    inst_float_pct = _normalize_pct(mh_df.loc["institutionsFloatPercentHeld", "Value"])
                if "institutionsCount" in mh_df.index:
                    institutions_count = _safe_int(mh_df.loc["institutionsCount", "Value"])
            elif mh_df.shape[1] >= 2:
                for _, row in mh_df.iterrows():
                    val_str = _safe_str(row.iloc[0]).replace("%", "")
                    label = _safe_str(row.iloc[1]).lower()
                    num = _safe_float(val_str)
                    if num is None:
                        continue
                    if "insider" in label and insiders_pct is None:
                        insiders_pct = round(num, 2)
                    elif "float" in label:
                        inst_float_pct = round(num, 2)
                    elif "institution" in label and "number" not in label and institutions_pct is None:
                        institutions_pct = round(num, 2)
                    elif "number of institutions" in label:
                        institutions_count = int(round(num))
    except Exception as exc:
        logger.debug(f"major_holders parse error for {clean_sym}: {exc}")

    insiders_val = max(0.0, min(100.0, round(insiders_pct or 0.0, 2)))
    institutions_val = max(0.0, min(100.0, round(institutions_pct or 0.0, 2)))
    # Clamp sum if Yahoo overlaps insider/institution shares slightly
    if insiders_val + institutions_val > 100.0:
        institutions_val = round(max(0.0, 100.0 - insiders_val), 2)
    public_retail_val = round(max(0.0, 100.0 - insiders_val - institutions_val), 2)

    fii_pct: Optional[float] = None
    dii_pct: Optional[float] = None
    sh_source: Optional[str] = "Yahoo Finance" if (insiders_pct is not None or institutions_pct is not None) else None
    sh_as_of: Optional[str] = None
    has_sh_data = bool(
        (insiders_pct is not None or institutions_pct is not None)
        and (insiders_val > 0 or institutions_val > 0)
    )

    # Cloud IP fallback for Indian equities when Yahoo Finance returns missing or all-zero shareholding
    if (clean_sym.endswith((".NS", ".BO")) or trading_currency == "INR") and not has_sh_data:
        shp_rem = yf_deadline - time.monotonic()
        if shp_rem > 0.05:
            try:
                from app.services.historical_backfill import fetch_screener_shareholding
                shp_budget = min(3.5, shp_rem)
                scr_sh, shp_timed_out = _run_with_timeout(
                    lambda: fetch_screener_shareholding(clean_sym),
                    shp_budget,
                )
                if shp_timed_out:
                    any_timed_out = True
                if scr_sh and scr_sh.get("has_data"):
                    insiders_val = scr_sh["promoters_insiders_pct"]
                    institutions_val = scr_sh["institutions_pct"]
                    public_retail_val = scr_sh["public_retail_pct"]
                    fii_pct = scr_sh.get("fii_pct")
                    dii_pct = scr_sh.get("dii_pct")
                    sh_as_of = scr_sh.get("as_of")
                    sh_source = scr_sh.get("source")
                    has_sh_data = True
            except Exception as scr_sh_err:
                logger.debug(f"Screener SHP fallback warning for {clean_sym}: {scr_sh_err}")

    shareholding_pattern = {
        "promoters_insiders_pct": insiders_val,
        "institutions_pct": institutions_val,
        "fii_pct": fii_pct,
        "dii_pct": dii_pct,
        "institutional_float_pct": inst_float_pct,
        "public_retail_pct": public_retail_val,
        "institutions_count": institutions_count,
        "as_of": sh_as_of,
        "source": sh_source,
        "has_data": has_sh_data,
    }

    # 2. Top Institutional & Mutual Fund Holders (combined Top 10 + separate lists)
    def _parse_holders_df(df: Any, holder_type: str) -> List[Dict[str, Any]]:
        rows_out: List[Dict[str, Any]] = []
        if df is None or (isinstance(df, pd.DataFrame) and df.empty):
            return rows_out
        for _, row in df.head(10).iterrows():
            name = _safe_str(row.get("Holder"))
            if not name:
                continue
            shares = _safe_int(row.get("Shares"))
            pct_out = _normalize_pct(row.get("pctHeld"))
            raw_val = _safe_float(row.get("Value"))
            val_cr = _to_display_cr(
                raw_val,
                shares,
                trading_currency,
                financial_currency,
                current_price,
                fx_fin_to_trade,
                fx_usd_to_inr,
                is_insider_tx=False,
            )
            pct_change = _normalize_pct(row.get("pctChange"))
            dt_rep = _format_date(row.get("Date Reported"))
            rows_out.append({
                "holder_name": name,
                "holder_type": holder_type,
                "shares": shares,
                "pct_out": pct_out,
                "value_cr": val_cr,
                "pct_change": pct_change,
                "date_reported": dt_rep,
            })
        return rows_out

    inst_holders: List[Dict[str, Any]] = []
    mf_holders: List[Dict[str, Any]] = []
    try:
        inst_holders = _parse_holders_df(yf_tables.get("institutional_holders"), "Institutional")
    except Exception as exc:
        logger.debug(f"institutional_holders parse error for {clean_sym}: {exc}")

    try:
        mf_holders = _parse_holders_df(yf_tables.get("mutualfund_holders"), "Mutual Fund")
    except Exception as exc:
        logger.debug(f"mutualfund_holders parse error for {clean_sym}: {exc}")

    combined_holders_map: Dict[str, Dict[str, Any]] = {}
    for h in inst_holders + mf_holders:
        key = h["holder_name"].lower()
        if key not in combined_holders_map:
            combined_holders_map[key] = h
    top_holders = sorted(
        combined_holders_map.values(),
        key=lambda x: (x.get("pct_out") or 0.0, x.get("shares") or 0),
        reverse=True,
    )[:10]

    # 3. Insider Transactions & Net Activity Summary
    insider_txs: List[Dict[str, Any]] = []
    total_bought_shares = 0
    total_sold_shares = 0
    purchases_count = 0
    sales_count = 0

    try:
        it_df = yf_tables.get("insider_transactions")
        if it_df is not None and not it_df.empty:
            for _, row in it_df.head(25).iterrows():
                insider_name = _safe_str(row.get("Insider"), "Promoter / Insider")
                role = _safe_str(row.get("Position"), "Insider")
                tx_raw = _safe_str(row.get("Transaction"))
                text_raw = _safe_str(row.get("Text"))
                tx_type = _classify_transaction(tx_raw, text_raw)
                shares = _safe_int(row.get("Shares"))
                raw_val = _safe_float(row.get("Value")) if "Value" in it_df.columns else None
                val_cr = _to_display_cr(
                    raw_val,
                    shares,
                    trading_currency,
                    financial_currency,
                    current_price,
                    fx_fin_to_trade,
                    fx_usd_to_inr,
                    is_insider_tx=True,
                )
                tx_date = _format_date(row.get("Start Date"))

                if tx_type == "Purchase":
                    purchases_count += 1
                    total_bought_shares += abs(shares or 0)
                elif tx_type == "Sale":
                    sales_count += 1
                    total_sold_shares += abs(shares or 0)

                insider_txs.append({
                    "insider_name": insider_name,
                    "role": role,
                    "transaction_type": tx_type,
                    "shares": shares,
                    "value_cr": val_cr,
                    "date": tx_date,
                    "details": text_raw or tx_raw or "Exchange disclosure",
                })
    except Exception as exc:
        logger.debug(f"insider_transactions parse error for {clean_sym}: {exc}")

    # Check 6-month insider_purchases summary table if transactions yielded 0 buys & 0 sales
    try:
        ip_df = yf_tables.get("insider_purchases")
        if ip_df is not None and not ip_df.empty and purchases_count == 0 and sales_count == 0:
            col_label = ip_df.columns[0]
            for _, row in ip_df.iterrows():
                lbl = _safe_str(row.get(col_label)).lower()
                sh = _safe_int(row.get("Shares")) or 0
                tr = _safe_int(row.get("Trans")) or 0
                if "purchase" in lbl and tr > 0:
                    total_bought_shares = max(total_bought_shares, abs(sh))
                    purchases_count = max(purchases_count, tr)
                elif "sale" in lbl and tr > 0:
                    total_sold_shares = max(total_sold_shares, abs(sh))
                    sales_count = max(sales_count, tr)
    except Exception as exc:
        logger.debug(f"insider_purchases parse error for {clean_sym}: {exc}")

    net_shares = total_bought_shares - total_sold_shares
    if total_bought_shares > total_sold_shares or (total_bought_shares == total_sold_shares and purchases_count > sales_count):
        net_signal = "Net Buying"
    elif total_sold_shares > total_bought_shares or (total_bought_shares == total_sold_shares and sales_count > purchases_count):
        net_signal = "Net Selling"
    else:
        net_signal = "Neutral"

    insider_summary = {
        "total_shares_bought": total_bought_shares,
        "total_shares_sold": total_sold_shares,
        "net_shares": net_shares,
        "purchases_count": purchases_count,
        "sales_count": sales_count,
        "net_signal": net_signal,
    }

    # 4. Wall Street / Analyst Consensus (shared with recommendation engine)
    rec_breakdown = {"strong_buy": 0, "buy": 0, "hold": 0, "sell": 0, "strong_sell": 0}
    try:
        rec_df = yf_tables.get("recommendations")
        if rec_df is not None and not rec_df.empty:
            row0 = rec_df.iloc[0]
            rec_breakdown = {
                "strong_buy": _safe_int(row0.get("strongBuy")) or 0,
                "buy": _safe_int(row0.get("buy")) or 0,
                "hold": _safe_int(row0.get("hold")) or 0,
                "sell": _safe_int(row0.get("sell")) or 0,
                "strong_sell": _safe_int(row0.get("strongSell")) or 0,
            }
    except Exception as exc:
        logger.debug(f"recommendations parse error for {clean_sym}: {exc}")

    rec_key_raw = _safe_str(info.get("recommendationKey"), "").lower()
    analyst_opinions = _safe_int(info.get("numberOfAnalystOpinions"))
    if not analyst_opinions:
        total_rec_votes = sum(rec_breakdown.values())
        analyst_opinions = total_rec_votes if total_rec_votes > 0 else None

    target_mean = _safe_float(info.get("targetMeanPrice"))
    target_high = _safe_float(info.get("targetHighPrice"))
    target_low = _safe_float(info.get("targetLowPrice"))

    analyst_consensus = {
        "recommendation_key": rec_key_raw if rec_key_raw and rec_key_raw != "none" else None,
        "analyst_count": analyst_opinions,
        "target_mean": round(target_mean, 2) if target_mean is not None else None,
        "target_high": round(target_high, 2) if target_high is not None else None,
        "target_low": round(target_low, 2) if target_low is not None else None,
        "current_price": round(current_price, 2) if current_price is not None else None,
        "breakdown": rec_breakdown,
    }

    data_note = None
    if any_timed_out:
        data_note = "Some Yahoo Finance ownership/insider endpoints timed out after 10s; showing available partial data"
    elif not insider_txs:
        data_note = "Recent exchange insider filings not available via Yahoo Finance for this ticker"

    unit_label = "₹ Cr" if trading_currency == "INR" else "$ M"
    payload = sanitize_floats({
        "symbol": clean_sym,
        "company_name": company_name,
        "currency": trading_currency,
        "unit": unit_label,
        "fx_rate_applied": round(fx_fin_to_trade, 4),
        "shareholding_pattern": shareholding_pattern,
        "top_institutional_holders": top_holders,
        "institutional_holders": inst_holders,
        "mutual_fund_holders": mf_holders,
        "insider_transactions": insider_txs,
        "insider_summary": insider_summary,
        "analyst_consensus": analyst_consensus,
        "partial_data": any_timed_out,
        "data_note": data_note,
        "cached_at": datetime.now(timezone.utc).isoformat(),
    })

    if len(_OWNERSHIP_CACHE) >= MAX_CACHE_ENTRIES:
        _OWNERSHIP_CACHE.clear()
    _OWNERSHIP_CACHE[clean_sym] = (payload, time.monotonic())
    return payload
