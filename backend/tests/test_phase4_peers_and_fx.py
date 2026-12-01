import sys
import os
from datetime import datetime, timezone
from unittest.mock import patch
import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.db.base import Base
from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.services.peer_engine import get_sector_peers, _PEER_PAYLOAD_CACHE
from app.services.ticker_search import _calculate_search_rank, _query_db_companies
from app.services import auto_fetcher


def _make_sqlite_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return SessionLocal()


def test_bank_and_mining_peers_never_collapse_to_general_or_pollute_with_paints():
    _PEER_PAYLOAD_CACHE.clear()
    db = _make_sqlite_session()
    now_iso = datetime.now(timezone.utc).isoformat()
    now_ts = datetime.now(timezone.utc).timestamp()

    def _seed(sym, name, sec, ind, mcap, pe=18.0, opm=22.0, roe=16.0):
        c = Company(
            symbol=sym,
            ticker=sym,
            company_name=name,
            exchange="NSE",
            currency="INR",
            sector=sec,
            industry=ind,
            metadata_json={
                "quote": {"current_price": 1000.0, "market_cap": mcap, "trailing_pe": pe, "sector": sec, "industry": ind, "quote_updated_at": now_iso},
                "peer_metrics": {
                    "_cached_at": now_ts,
                    "price": 1000.0,
                    "market_cap": mcap,
                    "pe_ratio": pe,
                    "opm_pct": opm,
                    "roe_pct": roe,
                    "ev_to_ebitda": 12.0,
                    "revenue": mcap * 0.2,
                },
            },
        )
        db.add(c)

    # Deliberately poison HDFC Bank & 20 Microns as unhydrated "General" rows like legacy prod DB
    _seed("HDFCBANK.NS", "HDFCBANK.NS", "General", "General", 1.34e13, pe=18.97, roe=15.0)
    _seed("ICICIBANK.NS", "ICICI Bank Limited", "General", "General", 9.0e12, pe=18.5, roe=17.5)
    _seed("SBIN.NS", "State Bank of India", "Financial Services", "Banks - Regional", 7.2e12, pe=10.5, roe=18.0)
    _seed("20MICRONS.NS", "20 Microns Limited", "General", "General", 6.35e9, pe=10.2, roe=16.0)
    _seed("MOIL.NS", "MOIL Limited", "Basic Materials", "Other Industrial Metals & Mining", 7.0e10, pe=20.0, roe=15.0)
    _seed("BERGEPAINT.NS", "Berger Paints India Limited", "Basic Materials", "Specialty Chemicals", 6.0e11, pe=55.0, roe=24.0)
    _seed("ABBOTINDIA.NS", "Abbott India Limited", "Healthcare", "Drug Manufacturers - Specialty & Generic", 5.8e11, pe=48.0, roe=32.0)
    db.commit()

    # Patch flagship lookup directly in peer_engine so no external calls happen during test
    with patch("app.services.peer_engine.get_flagship_peers_for", side_effect=[["ICICIBANK.NS", "SBIN.NS"], ["MOIL.NS"]]):
        bank_res = get_sector_peers("HDFCBANK.NS", db)
        assert bank_res["sector"] == "Financial Services"
        assert bank_res["target"]["name"] == "HDFC Bank Limited"
        peer_syms = [p["symbol"] for p in bank_res["peers"]]
        assert "ICICIBANK.NS" in peer_syms
        assert "SBIN.NS" in peer_syms
        assert "BERGEPAINT.NS" not in peer_syms
        assert "ABBOTINDIA.NS" not in peer_syms
        assert "General" not in bank_res["sector_median"]["name"]

        _PEER_PAYLOAD_CACHE.clear()
        mining_res = get_sector_peers("20MICRONS.NS", db)
        assert mining_res["sector"] == "Basic Materials"
        m_syms = [p["symbol"] for p in mining_res["peers"]]
        assert m_syms[0] == "MOIL.NS"
        assert "ABBOTINDIA.NS" not in m_syms

    db.close()


def test_search_ranking_puts_hdfcbank_before_hdfcamc_and_resolves_names():
    db = _make_sqlite_session()
    db.add(Company(
        symbol="HDFCAMC.NS",
        ticker="HDFCAMC.NS",
        company_name="HDFC Asset Management Company Limited",
        exchange="NSE",
        sector="Financial Services",
        currency="INR",
        metadata_json={"quote": {"market_cap": 9.0e11, "current_price": 4200.0}},
    ))
    db.add(Company(
        symbol="HDFCBANK.NS",
        ticker="HDFCBANK.NS",
        company_name="HDFCBANK.NS",  # Simulate ticker-echo unhydrated name
        exchange="NSE",
        sector="General",
        currency="INR",
        metadata_json={"quote": {"market_cap": 1.34e13, "current_price": 868.0}},
    ))
    db.commit()

    rows = _query_db_companies(db, "hdfc", limit=10)
    rows.sort(key=lambda it: _calculate_search_rank(it, "hdfc"))
    assert rows[0]["symbol"] == "HDFCBANK.NS"
    assert rows[0]["name"] == "HDFC Bank Limited"
    assert rows[0]["sector"] == "Financial Services"

    # Exact ticker lookup must still keep HDFCAMC.NS first
    rows_amc = sorted(rows, key=lambda it: _calculate_search_rank(it, "hdfcamc"))
    assert rows_amc[0]["symbol"] == "HDFCAMC.NS"
    db.close()


def test_historical_fx_applies_per_year_rates_and_eliminates_spot_drift():
    auto_fetcher._FX_PERIOD_CACHE.clear()
    auto_fetcher._FX_HIST_SERIES_CACHE.clear()

    # Deterministic offline historical series mock returning None so RBI/FBIL annual table is exercised
    with patch("app.services.auto_fetcher._get_fx_history_series", return_value=None), \
         patch("app.services.auto_fetcher.get_fx_rate", return_value=92.39):
        r23 = auto_fetcher.get_historical_fx_rate("USD", "INR", fiscal_year=2023, is_indian_fy=True)
        r24 = auto_fetcher.get_historical_fx_rate("USD", "INR", fiscal_year=2024, is_indian_fy=True)
        r25 = auto_fetcher.get_historical_fx_rate("USD", "INR", fiscal_year=2025, is_indian_fy=True)
        r26 = auto_fetcher.get_historical_fx_rate("USD", "INR", fiscal_year=2026, is_indian_fy=True)
        assert r23 < r24 < r25 < r26 < 92.39
        assert abs(r23 - 80.39) < 0.01
        assert abs(r26 - 88.62) < 0.01

        # Build mock INFY.NS USD Yahoo income/balance/cashflow DataFrames
        dates = [pd.Timestamp("2024-03-31"), pd.Timestamp("2025-03-31"), pd.Timestamp("2026-03-31")]
        inc = pd.DataFrame(
            {
                dates[0]: [1.85e10, 3.2e9],
                dates[1]: [1.92e10, 3.3e9],
                dates[2]: [2.0158e10, 3.455e9],
            },
            index=["Total Revenue", "Net Income"],
        )
        bs = pd.DataFrame(
            {
                dates[0]: [1.6e10, 1.0e10],
                dates[1]: [1.7e10, 1.05e10],
                dates[2]: [1.8e10, 1.1e10],
            },
            index=["Total Assets", "Stockholders Equity"],
        )
        cf = pd.DataFrame(
            {
                dates[0]: [3.4e9, -4.0e8],
                dates[1]: [3.8e9, -4.5e8],
                dates[2]: [4.0e9, -5.0e8],
            },
            index=["Operating Cash Flow", "Capital Expenditure"],
        )

        class FakeTicker:
            ticker = "INFY.NS"
            info = {
                "longName": "Infosys Limited",
                "exchange": "NSI",
                "currency": "INR",
                "financialCurrency": "USD",
                "currentPrice": 1176.70,
                "marketCap": 4.766e12,
                "sharesOutstanding": 4.05e9,
                "sector": "Technology",
                "industry": "Information Technology Services",
            }
            fast_info = None
            income_stmt = inc
            balance_sheet = bs
            cashflow = cf
            quarterly_income_stmt = pd.DataFrame()
            quarterly_balance_sheet = pd.DataFrame()
            quarterly_cashflow = pd.DataFrame()

            def history(self, *args, **kwargs):
                return pd.DataFrame({"Close": [1150.0, 1176.70]}, index=pd.to_datetime(["2026-02-01", "2026-03-01"]))

        with patch("app.services.auto_fetcher.yf.Ticker", return_value=FakeTicker()), \
             patch("app.services.historical_backfill.fetch_screener_10y_periods", return_value=[]):
            ds = auto_fetcher.fetch_company_data("INFY.NS")

        by_fy = {p.fiscal_year: p for p in ds.periods if p.statement_type != "quarterly"}
        # FY2026 revenue should reflect ~88.62 (approx 1,78,640 Cr = 1.786e12), NOT 92.39 spot (1.862e12)
        rev26_cr = by_fy[2026].revenue / 1e7
        assert 178000 <= rev26_cr <= 179500
        # FY2024 revenue should reflect FY24 FX ~82.79 (approx 1,53,161 Cr), not spot 92.39 (1,70,921 Cr)
        rev24_cr = by_fy[2024].revenue / 1e7
        assert 152000 <= rev24_cr <= 154500
        assert ds.raw_metadata["historical_fx_by_period"] is True
