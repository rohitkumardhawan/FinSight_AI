"""
FinSight AI — Ticker Search Service
===================================
Resolves company names/symbols across Indian (NSE .NS, BSE .BO) and
US/Global markets via high-speed async Yahoo Finance search merged with
cached Neon Postgres records.
"""

from typing import List, Dict, Any, Optional
from pathlib import Path
import csv
import logging
import asyncio
import time
import httpx
from sqlalchemy.orm import Session, load_only
from sqlalchemy import select, or_, func

from app.models.company import Company
from app.services.sector_taxonomy import (
    resolve_company_display_name,
    resolve_sector_and_industry,
)

logger = logging.getLogger(__name__)

# Fast in-memory caches for autocomplete search (<5ms repeat latency)
_FEATURED_CACHE: Dict[str, Any] = {"data": None, "ts": 0.0}
_SEARCH_CACHE: Dict[str, Dict[str, Any]] = {}
_NSE_MASTER_CACHE: Optional[List[Dict[str, Any]]] = None
FEATURED_CACHE_TTL = 300.0  # 5 minutes
SEARCH_CACHE_TTL = 120.0    # 2 minutes

FEATURED_NSE_LIST = [
    "ASIANPAINT.NS",
    "RELIANCE.NS",
    "TCS.NS",
    "HDFCBANK.NS",
    "INFY.NS",
    "ICICIBANK.NS",
    "ITC.NS",
    "SBIN.NS",
    "BHARTIARTL.NS",
    "LT.NS"
]

MAJOR_NSE_BLUECHIPS = set(FEATURED_NSE_LIST) | {
    "AXISBANK.NS",
    "KOTAKBANK.NS",
    "MARUTI.NS",
    "SUNPHARMA.NS",
    "TATAMOTORS.NS",
    "TITAN.NS",
    "BAJFINANCE.NS",
    "WIPRO.NS",
    "HINDUNILVR.NS",
    "ULTRACEMCO.NS",
    "NTPC.NS",
    "POWERGRID.NS",
    "HCLTECH.NS",
    "ONGC.NS",
}


def _load_nse_master_catalog() -> List[Dict[str, Any]]:
    """
    Loads the full 2,000+ NSE equity universe from nse_all_equities.csv / EQUITY_L.csv
    into memory once so autocomplete queries search all listed NSE stocks cleanly.
    """
    global _NSE_MASTER_CACHE
    if _NSE_MASTER_CACHE is not None:
        return _NSE_MASTER_CACHE

    data_dir = Path(__file__).resolve().parents[2] / "data"
    candidates = [
        data_dir / "nse_all_equities.csv",
        data_dir / "EQUITY_L.csv",
    ]
    catalog: List[Dict[str, Any]] = []
    seen: set[str] = set()

    for csv_path in candidates:
        if not csv_path.exists():
            continue
        try:
            with open(csv_path, mode="r", encoding="utf-8-sig", errors="replace") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    clean_row = {str(k).strip().upper(): (v or "").strip() for k, v in row.items() if k}
                    raw_sym = clean_row.get("SYMBOL", "").upper()
                    raw_name = clean_row.get("NAME OF COMPANY") or clean_row.get("COMPANY NAME") or raw_sym
                    if not raw_sym or not raw_sym.replace("&", "").replace("-", "").isalnum():
                        continue
                    full_sym = raw_sym if raw_sym.endswith((".NS", ".BO")) else f"{raw_sym}.NS"
                    if full_sym in seen:
                        continue
                    seen.add(full_sym)
                    display_name = resolve_company_display_name(full_sym, raw_name)
                    catalog.append({
                        "symbol": full_sym,
                        "name": display_name,
                        "exchange": "NSE",
                        "sector": "NSE Equities",
                        "currency": "INR",
                        "quote_type": "EQUITY",
                        "is_cached": False,
                        "data_source": "nse_master",
                        "price": None,
                        "change_percent": None,
                        "market_cap": None,
                        "_sym_root": raw_sym,
                        "_name_upper": display_name.upper(),
                    })
            if catalog:
                break
        except Exception as exc:
            logger.warning(f"Failed loading NSE master catalog from {csv_path}: {exc}")

    _NSE_MASTER_CACHE = catalog
    return _NSE_MASTER_CACHE


def _query_nse_master(query: str, limit: int = 25) -> List[Dict[str, Any]]:
    """Fast in-memory prefix/substring search across all 2,000+ NSE CSV stocks."""
    q_up = query.strip().upper()
    if not q_up:
        return []
    q_root = q_up[:-3] if (q_up.endswith(".NS") or q_up.endswith(".BO")) else q_up
    catalog = _load_nse_master_catalog()
    matches: List[Dict[str, Any]] = []

    for row in catalog:
        root = row["_sym_root"]
        name_up = row["_name_upper"]
        if q_root in root or q_up in row["symbol"] or q_root in name_up:
            clean_item = {k: v for k, v in row.items() if not k.startswith("_")}
            matches.append(clean_item)

    matches.sort(key=lambda it: _calculate_search_rank(it, query))
    return matches[: max(limit, 25)]


def _normalize_exchange(symbol: str, raw_exchange: str) -> str:
    """Normalizes exchange identifiers to standard badges (NSE, BSE, NASDAQ, NYSE, etc.)."""
    s_upper = symbol.upper()
    ex_upper = (raw_exchange or "").upper()

    if s_upper.endswith(".NS") or "NSI" in ex_upper or "NSE" in ex_upper:
        return "NSE"
    if s_upper.endswith(".BO") or "BOM" in ex_upper or "BSE" in ex_upper:
        return "BSE"
    if any(k in ex_upper for k in ("NMS", "NGS", "NAS", "NASDAQ")):
        return "NASDAQ"
    if any(k in ex_upper for k in ("NYQ", "NYS", "NYSE")):
        return "NYSE"
    if "LSE" in ex_upper or s_upper.endswith(".L"):
        return "LSE"
    return ex_upper or ("NSE" if s_upper.endswith(".NS") else "GLOBAL")


def _get_featured_companies(db: Session, limit: int = 10) -> List[Dict[str, Any]]:
    """Returns top 8-10 featured Indian companies with live cached prices from Neon Postgres."""
    now_ts = time.monotonic()
    if _FEATURED_CACHE["data"] is not None and (now_ts - _FEATURED_CACHE["ts"]) < FEATURED_CACHE_TTL:
        return _FEATURED_CACHE["data"][:limit]

    try:
        companies = db.execute(
            select(Company)
            .options(
                load_only(
                    Company.id,
                    Company.symbol,
                    Company.ticker,
                    Company.company_name,
                    Company.sector,
                    Company.currency,
                    Company.metadata_json,
                )
            )
            .where(Company.symbol.in_(FEATURED_NSE_LIST))
        ).scalars().all()

        comp_dict = {c.symbol: c for c in companies if c.symbol}
        ordered: List[Dict[str, Any]] = []

        for sym in FEATURED_NSE_LIST:
            comp = comp_dict.get(sym)
            if not comp:
                continue

            meta = comp.metadata_json or {}
            quote = meta.get("quote", {})
            current_price = quote.get("current_price")
            change_percent = quote.get("change_percent")
            market_cap = quote.get("market_cap") or meta.get("market_cap")

            ordered.append({
                "symbol": comp.symbol,
                "name": comp.company_name,
                "exchange": "NSE",
                "sector": comp.sector or "Nifty 50",
                "currency": "INR",
                "quote_type": "EQUITY",
                "is_cached": True,
                "data_source": "neon_db",
                "price": current_price,
                "change_percent": change_percent,
                "market_cap": market_cap
            })

        if ordered:
            _FEATURED_CACHE["data"] = ordered
            _FEATURED_CACHE["ts"] = now_ts
        return ordered[:limit]
    except Exception as e:
        logger.warning(f"Featured companies lookup warning: {e}")
        return []


def _query_db_companies(db: Session, query: str, limit: int = 12) -> List[Dict[str, Any]]:
    """Synchronous database query for cached/NSE companies in Neon Postgres."""
    try:
        q_lower = query.strip().lower()
        search_pattern = f"%{q_lower}%"
        stmt = (
            select(Company)
            .options(
                load_only(
                    Company.id,
                    Company.symbol,
                    Company.ticker,
                    Company.company_name,
                    Company.exchange,
                    Company.sector,
                    Company.currency,
                    Company.data_source,
                    Company.metadata_json,
                )
            )
            .where(
                or_(
                    func.lower(Company.symbol).like(search_pattern),
                    func.lower(Company.ticker).like(search_pattern),
                    func.lower(Company.company_name).like(search_pattern),
                    func.lower(Company.isin).like(search_pattern),
                )
            )
            .order_by(
                (func.lower(Company.symbol) == q_lower).desc(),
                (func.lower(Company.ticker) == q_lower).desc(),
                func.lower(Company.symbol).startswith(q_lower).desc(),
                func.lower(Company.company_name).startswith(q_lower).desc(),
                Company.company_name.asc()
            )
            .limit(limit)
        )
        local_companies = db.execute(stmt).scalars().all()
        mapped = []
        for comp in local_companies:
            sym = (comp.symbol or comp.ticker or f"ID-{comp.id}").strip()
            exch = _normalize_exchange(sym, comp.exchange or "NSE")
            currency = comp.currency or ("INR" if (sym.endswith(".NS") or sym.endswith(".BO") or exch in ("NSE", "BSE")) else "INR")
            meta = comp.metadata_json or {}
            quote = meta.get("quote", {})
            market_cap = quote.get("market_cap") or meta.get("market_cap")
            display_name = resolve_company_display_name(sym, comp.company_name)
            resolved_sector, _ = resolve_sector_and_industry(sym, company_name=display_name, sector=comp.sector)

            mapped.append({
                "symbol": sym,
                "name": display_name,
                "exchange": exch,
                "sector": resolved_sector if resolved_sector != "General" else "Indian Equities",
                "currency": currency,
                "quote_type": "EQUITY",
                "is_cached": True,
                "data_source": comp.data_source or "neon_db",
                "price": quote.get("current_price"),
                "change_percent": quote.get("change_percent"),
                "market_cap": market_cap
            })
        return mapped
    except Exception as e:
        logger.warning(f"Database ticker lookup warning: {e}")
        return []


async def _fetch_yahoo_quotes(query: str, limit: int) -> List[Dict[str, Any]]:
    """Asynchronous HTTP query to Yahoo Finance search endpoint."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    url = f"https://query2.finance.yahoo.com/v1/finance/search?q={query}&quotesCount={limit}&newsCount=0"
    quotes_out = []
    try:
        async with httpx.AsyncClient(timeout=1.8, headers=headers) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                data = resp.json()
                raw_quotes = data.get("quotes", [])
                for q in raw_quotes:
                    symbol = q.get("symbol", "").strip()
                    if not symbol:
                        continue

                    quote_type = q.get("quoteType", "").upper()
                    if quote_type not in ("EQUITY", ""):
                        continue

                    name = q.get("longname") or q.get("shortname") or symbol
                    raw_exch = q.get("exchDisp") or q.get("exchange") or "GLOBAL"
                    exch = _normalize_exchange(symbol, raw_exch)
                    
                    # Strictly restrict to Indian equities (NSE / BSE / INR)
                    is_indian = (
                        symbol.endswith(".NS")
                        or symbol.endswith(".BO")
                        or exch in ("NSE", "BSE")
                        or "NSI" in (raw_exch or "").upper()
                        or "BOM" in (raw_exch or "").upper()
                    )
                    if not is_indian:
                        continue

                    sector = q.get("sector") or q.get("sectorDisp") or "Indian Equities"
                    currency = "INR"

                    quotes_out.append({
                        "symbol": symbol,
                        "name": name,
                        "exchange": exch,
                        "sector": sector,
                        "currency": currency,
                        "quote_type": quote_type or "EQUITY",
                        "is_cached": False,
                        "data_source": "yfinance",
                        "market_cap": q.get("marketCap")
                    })
    except Exception as ex:
        logger.warning(f"Yahoo Search HTTP warning: {ex}")
    return quotes_out


def _calculate_search_rank(item: Dict[str, Any], query: str) -> tuple:
    """
    Ranks search results deterministically:
    0: Exact symbol match (e.g. AAPL == AAPL, TCS == TCS.NS)
    1: Prefix symbol match (e.g. ASIANPAINT -> ASIANPAINT.NS)
    2: Exact company name match
    3: Prefix company name match
    4: Substring symbol match
    5: Substring company name match
    6: Other matches
    Within each tier, cached items and shorter symbols are preferred.
    """
    q = query.strip().upper()
    q_root = q[:-3] if (q.endswith(".NS") or q.endswith(".BO")) else q

    sym = (item.get("symbol") or "").strip().upper()
    sym_root = sym[:-3] if (sym.endswith(".NS") or sym.endswith(".BO")) else sym
    name = (item.get("name") or "").strip().upper()

    # Tier 0: Exact symbol match
    if sym == q or sym_root == q or sym == f"{q}.NS" or sym == f"{q}.BO" or sym_root == q_root:
        tier = 0
    # Tier 1: Prefix symbol match
    elif sym.startswith(q) or sym_root.startswith(q) or sym.startswith(q_root) or sym_root.startswith(q_root):
        tier = 1
    # Tier 2: Exact company name match
    elif name == q or name == q_root:
        tier = 2
    # Tier 3: Prefix company name match
    elif name.startswith(q) or name.startswith(q_root):
        tier = 3
    # Tier 4: Substring symbol match
    elif q in sym or q_root in sym:
        tier = 4
    # Tier 5: Substring company name match
    elif q in name or q_root in name:
        tier = 5
    else:
        tier = 6

    # Prefer cached items (0 before 1), prefer NSE (.NS) over BSE (.BO), prefer major NSE bluechips
    # and larger Market Cap within same tier so 'hdfc' ranks HDFCBANK.NS & 'axi' ranks AXISBANK.NS at #1.
    is_cached_score = 0 if item.get("is_cached") else 1
    exch_pref = 0 if sym.endswith(".NS") else 1 if not (sym.endswith(".BO") or sym.endswith(".L")) else 2
    featured_score = 0 if sym in MAJOR_NSE_BLUECHIPS else 1
    mcap_raw = item.get("market_cap")
    try:
        mcap_neg = -float(mcap_raw) if (mcap_raw is not None and float(mcap_raw) > 0) else 0.0
    except Exception:
        mcap_neg = 0.0
    return (tier, exch_pref, featured_score, mcap_neg, is_cached_score, len(sym), sym)


async def search_tickers(
    query: Optional[str] = None,
    limit: int = 15,
    db: Optional[Session] = None
) -> List[Dict[str, Any]]:
    """
    Search for equities across Indian (NSE/BSE), US, and Global exchanges.
    - If query is empty: Returns top 8-10 featured NSE companies with cached prices.
    - If query is provided: Merges Neon Postgres cached companies with the full 2,000+ NSE CSV
      master list (plus Yahoo Finance fallback if needed), and ranks exact/prefix matches at top.
    """
    cleaned_query = (query or "").strip()

    # Empty query behavior: Top 8-10 featured NSE companies
    if not cleaned_query:
        if db:
            return _get_featured_companies(db, limit=min(limit, 10))
        return []

    cache_key = f"{cleaned_query.lower()}:{limit}"
    now_ts = time.monotonic()
    cached_entry = _SEARCH_CACHE.get(cache_key)
    if cached_entry and (now_ts - cached_entry["ts"]) < SEARCH_CACHE_TTL:
        return cached_entry["data"]

    # Query Neon DB (~20ms) and full 2,000+ NSE master CSV (<3ms) cleanly
    results_db: List[Dict[str, Any]] = []
    if db:
        results_db = await asyncio.to_thread(_query_db_companies, db, cleaned_query, max(20, limit))
    results_nse_master = _query_nse_master(cleaned_query, limit=max(20, limit))

    # Merge and deduplicate, prioritizing rich DB records over CSV metadata
    all_candidates: List[Dict[str, Any]] = []
    seen_symbols = set()

    for item in results_db:
        sym = item["symbol"].upper()
        if sym not in seen_symbols:
            seen_symbols.add(sym)
            all_candidates.append(item)

    for item in results_nse_master:
        sym = item["symbol"].upper()
        if sym not in seen_symbols:
            seen_symbols.add(sym)
            all_candidates.append(item)

    # Hit Yahoo Search only when DB + full NSE master didn't already provide enough matches (e.g. US/global)
    results_yahoo: List[Dict[str, Any]] = []
    if len(all_candidates) < min(3, limit):
        results_yahoo = await _fetch_yahoo_quotes(cleaned_query, limit)

    for item in results_yahoo:
        sym = item["symbol"].upper()
        if sym not in seen_symbols:
            seen_symbols.add(sym)
            all_candidates.append(item)

    # Strictly rank exact matches, prefix matches, and bluechips at the very top
    all_candidates.sort(key=lambda it: _calculate_search_rank(it, cleaned_query))

    final_res = all_candidates[:limit]
    if final_res:
        if len(_SEARCH_CACHE) > 250:
            _SEARCH_CACHE.clear()
        _SEARCH_CACHE[cache_key] = {"data": final_res, "ts": now_ts}
    return final_res
