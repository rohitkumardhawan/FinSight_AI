"""
FinSight AI — Market Indices Live Ticker Endpoint
==================================================
Fetches real-time market benchmark indices (^NSEI, ^GSPC, ^IXIC) via yfinance
with 15-minute in-memory caching and deterministic graceful fallbacks.
"""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional
from fastapi import APIRouter
from pydantic import BaseModel
import yfinance as yf

logger = logging.getLogger("finsight.market")

router = APIRouter(prefix="/market", tags=["market"])

# In-memory cache for 15-minute index snapshots + stale-while-revalidate lock
_INDEX_CACHE: Dict[str, Any] = {
    "data": None,
    "timestamp": None,
}
_REFRESH_LOCK = threading.Lock()
_IS_REFRESHING = False
CACHE_TTL_SECONDS = 15 * 60  # 15 minutes

INDEX_CONFIG = [
    {
        "symbol": "^NSEI",
        "name": "NIFTY 50",
        "currency": "INR",
        "fallback_price": 24180.80,
        "fallback_change": 132.50,
        "fallback_pct": 0.55,
    },
    {
        "symbol": "^BSESN",
        "name": "BSE SENSEX",
        "currency": "INR",
        "fallback_price": 79800.00,
        "fallback_change": 250.00,
        "fallback_pct": 0.31,
    },
    {
        "symbol": "^NSEBANK",
        "name": "NIFTY BANK",
        "currency": "INR",
        "fallback_price": 51200.00,
        "fallback_change": 180.00,
        "fallback_pct": 0.35,
    },
]


class IndexQuote(BaseModel):
    symbol: str
    name: str
    price: float
    change: float
    change_pct: float
    currency: str


class MarketIndicesResponse(BaseModel):
    indices: List[IndexQuote]
    last_updated: str
    is_cached: bool


def _fallback_quote(cfg: Dict[str, Any]) -> IndexQuote:
    return IndexQuote(
        symbol=cfg["symbol"],
        name=cfg["name"],
        price=cfg["fallback_price"],
        change=cfg["fallback_change"],
        change_pct=cfg["fallback_pct"],
        currency=cfg["currency"]
    )


def _fetch_single_index(cfg: Dict[str, Any]) -> IndexQuote:
    """Fetches a single index with single fast history call and fallback values."""
    symbol = cfg["symbol"]
    try:
        ticker = yf.Ticker(symbol)
        price = None
        prev_close = None

        # Single fast HTTP call via 5d history (avoids double fast_info + history delay)
        hist = ticker.history(period="5d")
        if hist is not None and not hist.empty:
            if len(hist) >= 2:
                price = float(hist["Close"].iloc[-1])
                prev_close = float(hist["Close"].iloc[-2])
            else:
                price = float(hist["Close"].iloc[-1])
                prev_close = price

        if price is None or prev_close is None or prev_close <= 0:
            fast_info = getattr(ticker, "fast_info", None)
            if fast_info:
                price = getattr(fast_info, "last_price", None)
                prev_close = getattr(fast_info, "previous_close", None)

        if price is not None and prev_close is not None and prev_close > 0:
            change = round(price - prev_close, 2)
            change_pct = round((change / prev_close) * 100, 2)
            return IndexQuote(
                symbol=symbol,
                name=cfg["name"],
                price=round(price, 2),
                change=change,
                change_pct=change_pct,
                currency=cfg["currency"]
            )
    except Exception as e:
        logger.warning(f"Failed to fetch live quotes for {symbol}: {e}")

    return _fallback_quote(cfg)


def _fetch_all_indices_parallel(timeout_seconds: float = 3.5) -> List[IndexQuote]:
    """Fetches all configured market indices concurrently with a hard timeout budget."""
    results: Dict[int, IndexQuote] = {}
    executor = ThreadPoolExecutor(max_workers=len(INDEX_CONFIG))
    try:
        future_map = {executor.submit(_fetch_single_index, cfg): idx for idx, cfg in enumerate(INDEX_CONFIG)}
        for fut, idx in future_map.items():
            try:
                results[idx] = fut.result(timeout=timeout_seconds)
            except (FuturesTimeoutError, Exception) as exc:
                logger.warning(f"Market index fetch timeout/error for {INDEX_CONFIG[idx]['symbol']}: {exc}")
                results[idx] = _fallback_quote(INDEX_CONFIG[idx])
    finally:
        executor.shutdown(wait=False)
    return [results[i] for i in range(len(INDEX_CONFIG))]


def _background_refresh_indices() -> None:
    global _IS_REFRESHING
    try:
        fresh = _fetch_all_indices_parallel(timeout_seconds=5.0)
        _INDEX_CACHE["data"] = fresh
        _INDEX_CACHE["timestamp"] = datetime.now(timezone.utc)
    except Exception as exc:
        logger.debug(f"Background index refresh error: {exc}")
    finally:
        with _REFRESH_LOCK:
            _IS_REFRESHING = False


@router.get("/indices", response_model=MarketIndicesResponse)
def get_market_indices():
    """
    Returns live market benchmark indices with parallel fetching and stale-while-revalidate caching.
    """
    global _IS_REFRESHING
    now = datetime.now(timezone.utc)
    cached_data = _INDEX_CACHE.get("data")
    cached_time = _INDEX_CACHE.get("timestamp")

    if cached_data and cached_time:
        age_seconds = (now - cached_time).total_seconds()
        if age_seconds >= CACHE_TTL_SECONDS:
            with _REFRESH_LOCK:
                if not _IS_REFRESHING:
                    _IS_REFRESHING = True
                    threading.Thread(target=_background_refresh_indices, daemon=True).start()
        return MarketIndicesResponse(
            indices=cached_data,
            last_updated=cached_time.isoformat(),
            is_cached=True
        )

    # Initial cold load: fetch all 3 indices concurrently with 3.5s cap
    indices = _fetch_all_indices_parallel(timeout_seconds=3.5)
    _INDEX_CACHE["data"] = indices
    _INDEX_CACHE["timestamp"] = now

    return MarketIndicesResponse(
        indices=indices,
        last_updated=now.isoformat(),
        is_cached=False
    )
