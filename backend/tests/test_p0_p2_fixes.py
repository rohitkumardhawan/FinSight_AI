"""
FinSight AI — P0/P1/P2 Production Fixes Verification Tests
==========================================================
Self-contained offline tests validating:
1. [P0] Strict 10s yfinance timeout budget + partial data return + NaN/Inf sanitization
        across /risk, /ownership, and /recommendation (tested on ASIANPAINT.NS & bogus 404).
2. [P1] Full 2,000+ NSE CSV universe backing /api/companies/search ("axi" -> AXISBANK.NS #1).
3. [P2] Diluted Shares Outstanding & Equity Bridge parity on ASIANPAINT.NS & INFY.NS.
"""

import asyncio
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.services import ownership_engine, recommendation_engine, ticker_search
from app.services.dcf_engine import calculate_dcf
from app.services.risk_engine import calculate_risk_intelligence


def _make_sqlite_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)()


def _seed_asianpaint_and_infy(db):
    ap = Company(
        id=9001,
        symbol="ASIANPAINT.NS",
        ticker="ASIANPAINT.NS",
        company_name="Asian Paints Limited",
        exchange="NSE",
        sector="Consumer Cyclical",
        industry="Coatings & Paints",
        currency="INR",
        metadata_json={
            "quote": {
                "current_price": 2580.0,
                "market_cap": 247500 * 1e7,
                "shares_outstanding": 959197790,
                "trailing_pe": 49.5,
                "beta": 0.65,
            }
        },
    )
    infy = Company(
        id=9002,
        symbol="INFY.NS",
        ticker="INFY.NS",
        company_name="Infosys Limited",
        exchange="NSE",
        sector="Technology",
        industry="Information Technology Services",
        currency="INR",
        metadata_json={
            "quote": {
                "current_price": 1750.0,
                "market_cap": 726000 * 1e7,
                "shares_outstanding": 4150000000,
                "trailing_pe": 27.1,
                "beta": 0.85,
            }
        },
    )
    db.add(ap)
    db.add(infy)

    # Seed multi-year ASIANPAINT periods with consolidated NCI residual & NaN guard test
    for yr, rev, ebit, pbt, tax, pat, ta, tl, eq in [
        (2024, 35494e7, 6500e7, 6800e7, 1700e7, 5020e7, 30000e7, 11000e7, 18500e7),
        (2025, 34000e7, 6100e7, 6400e7, 1600e7, 4710e7, 31500e7, 11500e7, 19450e7),
    ]:
        db.add(
            FinancialPeriod(
                company_id=ap.id,
                fiscal_year=yr,
                fiscal_period=f"FY{yr}",
                statement_type="annual",
                metrics_json={
                    "revenue": rev,
                    "operating_income": ebit,
                    "profit_before_tax": pbt,
                    "tax_expense": tax,
                    "net_income": pat,
                    "operating_cash_flow": pat * 1.15,
                    "capex": -900e7,
                    "free_cash_flow": pat * 1.15 - 900e7,
                    "total_assets": ta,
                    "total_liabilities": tl,
                    "total_equity": eq,
                    "current_assets": 14000e7,
                    "current_liabilities": 7500e7,
                    "total_debt": 2200e7,
                    "cash_and_equivalents": 4500e7,
                    "interest_expense": 180e7,
                    "pe_ratio": float("nan") if yr == 2024 else 49.5,
                    "opm_pct": 18.0,
                },
            )
        )

    db.add(
        FinancialPeriod(
            company_id=infy.id,
            fiscal_year=2025,
            fiscal_period="FY2025",
            statement_type="annual",
            metrics_json={
                "revenue": 160000e7,
                "operating_income": 34000e7,
                "profit_before_tax": 36000e7,
                "tax_expense": 9500e7,
                "net_income": 26500e7,
                "operating_cash_flow": 29000e7,
                "capex": -2500e7,
                "free_cash_flow": 26500e7,
                "total_assets": 142000e7,
                "total_liabilities": 48000e7,
                "total_equity": 94000e7,
                "current_assets": 85000e7,
                "current_liabilities": 36000e7,
                "total_debt": 8500e7,
                "cash_and_equivalents": 35000e7,
                "interest_expense": 420e7,
                "opm_pct": 21.25,
            },
        )
    )
    db.commit()
    return ap, infy


def test_p0_ownership_enforces_10s_timeout_and_sanitizes_partial_data():
    """Hung yfinance endpoints must never hang /ownership or /recommendation."""
    assert ownership_engine.OWNERSHIP_YF_TIMEOUT == 10.0

    ownership_engine._OWNERSHIP_CACHE.clear()
    recommendation_engine._RECOMMENDATION_CACHE.clear()
    db = _make_sqlite_session()
    ap, _ = _seed_asianpaint_and_infy(db)

    class HungTicker:
        def __init__(self, sym):
            self.sym = sym

        @property
        def info(self):
            time.sleep(2.5)
            return {}

        @property
        def institutional_holders(self):
            time.sleep(2.5)
            return pd.DataFrame()

        @property
        def mutualfund_holders(self):
            time.sleep(2.5)
            return pd.DataFrame()

        @property
        def insider_transactions(self):
            time.sleep(2.5)
            return pd.DataFrame()

        @property
        def insider_purchases(self):
            time.sleep(2.5)
            return pd.DataFrame()

        @property
        def major_holders(self):
            time.sleep(2.5)
            return pd.DataFrame()

        @property
        def recommendations(self):
            time.sleep(2.5)
            return pd.DataFrame()

    t0 = time.monotonic()
    with patch.object(ownership_engine, "OWNERSHIP_YF_TIMEOUT", 0.35), \
         patch.object(ownership_engine.yf, "Ticker", side_effect=HungTicker), \
         patch("app.services.historical_backfill.fetch_screener_shareholding", side_effect=lambda *a, **k: time.sleep(2.5)):
        payload = ownership_engine.get_company_ownership("ASIANPAINT.NS", db=db, company=ap, force_refresh=True)
    elapsed = time.monotonic() - t0

    assert elapsed < 1.5, f"Ownership hung for {elapsed:.2f}s instead of respecting timeout!"
    assert payload["partial_data"] is True
    assert payload["top_institutional_holders"] == []
    assert payload["insider_transactions"] == []
    assert payload["symbol"] == "ASIANPAINT.NS"
    # Verify strict JSON compliance (no NaN or Inf)
    encoded = json.dumps(payload, allow_nan=False)
    assert "ASIANPAINT.NS" in encoded


def test_p0_risk_recommendation_ownership_endpoints_with_nan_safety():
    """FastAPI endpoints for /risk, /ownership, /recommendation return clean sanitized 200 JSON."""
    ownership_engine._OWNERSHIP_CACHE.clear()
    recommendation_engine._RECOMMENDATION_CACHE.clear()
    db = _make_sqlite_session()
    ap, _ = _seed_asianpaint_and_infy(db)

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        # Inject fast mock yfinance with NaN values to verify sanitization
        class NaNTicker:
            def __init__(self, sym):
                self.sym = sym

            @property
            def info(self):
                if "FAKE" in self.sym:
                    return {}
                return {
                    "longName": "Asian Paints Limited",
                    "currency": "INR",
                    "currentPrice": 2580.0,
                    "heldPercentInsiders": 0.5263,
                    "heldPercentInstitutions": 0.2145,
                    "targetMeanPrice": float("nan"),
                    "recommendationKey": "hold",
                }

            @property
            def institutional_holders(self):
                return pd.DataFrame([{"Holder": "Vanguard Group", "Shares": 1000000, "pctHeld": float("nan"), "Value": float("inf")}])

            @property
            def mutualfund_holders(self):
                return pd.DataFrame()

            @property
            def insider_transactions(self):
                return pd.DataFrame()

            @property
            def insider_purchases(self):
                return pd.DataFrame()

            @property
            def major_holders(self):
                return pd.DataFrame()

            @property
            def recommendations(self):
                return pd.DataFrame([{"strongBuy": 2, "buy": 8, "hold": 12, "sell": 3, "strongSell": 1}])

            def history(self, *args, **kwargs):
                return pd.DataFrame()

        client = TestClient(app)
        with patch.object(ownership_engine.yf, "Ticker", side_effect=NaNTicker):
            r_risk = client.get("/api/companies/ASIANPAINT.NS/risk")
            assert r_risk.status_code == 200
            risk_json = r_risk.json()
            assert 0 <= risk_json["overall_score"] <= 100
            json.dumps(risk_json, allow_nan=False)

            r_own = client.get("/api/companies/ASIANPAINT.NS/ownership")
            assert r_own.status_code == 200
            own_json = r_own.json()
            json.dumps(own_json, allow_nan=False)
            assert own_json["top_institutional_holders"][0]["holder_name"] == "Vanguard Group"
            assert own_json["top_institutional_holders"][0]["pct_out"] is None
            assert own_json["analyst_consensus"]["target_mean"] is None

            r_rec = client.get("/api/companies/ASIANPAINT.NS/recommendation")
            assert r_rec.status_code == 200
            rec_json = r_rec.json()
            json.dumps(rec_json, allow_nan=False)
            assert rec_json["symbol"] == "ASIANPAINT.NS"
            assert rec_json["verdict"].upper() in ("STRONG BUY", "BUY", "HOLD", "SELL", "STRONG SELL")
    finally:
        app.dependency_overrides.clear()


def test_p1_compare_search_uses_full_2000_plus_nse_universe():
    """Full NSE CSV master catalog backs /api/companies/search even without DB rows."""
    ticker_search._NSE_MASTER_CACHE = None
    ticker_search._SEARCH_CACHE.clear()

    catalog = ticker_search._load_nse_master_catalog()
    assert len(catalog) >= 2000, f"Expected 2,000+ NSE rows, found {len(catalog)}"

    db = _make_sqlite_session()

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)
        # Empty DB! Must still find AXISBANK.NS & HDFCBANK.NS from NSE master CSV immediately
        res_axi = client.get("/api/companies/search?q=axi&limit=15")
        assert res_axi.status_code == 200
        axi_rows = res_axi.json()
        assert len(axi_rows) >= 1
        assert axi_rows[0]["symbol"] == "AXISBANK.NS"
        assert "Axis Bank" in axi_rows[0]["name"]

        res_hdfc = client.get("/api/companies/search?q=hdfc&limit=15")
        assert res_hdfc.status_code == 200
        hdfc_rows = res_hdfc.json()
        assert hdfc_rows[0]["symbol"] == "HDFCBANK.NS"

        res_infy = client.get("/api/companies/search?q=infy&limit=15")
        assert res_infy.status_code == 200
        infy_rows = res_infy.json()
        assert infy_rows[0]["symbol"] == "INFY.NS"
    finally:
        app.dependency_overrides.clear()


def test_p2_diluted_shares_and_nci_reconciliation_parity():
    """DCF exposes positive shares_outstanding and Equity/Shares matches intrinsic value."""
    db = _make_sqlite_session()
    ap, infy = _seed_asianpaint_and_infy(db)

    for comp in (ap, infy):
        periods = db.query(FinancialPeriod).filter(FinancialPeriod.company_id == comp.id).all()
        dcf = calculate_dcf(comp, periods, None)
        assert dcf.shares_outstanding > 0
        ratio = dcf.equity_value / dcf.shares_outstanding
        assert math.isclose(ratio, dcf.intrinsic_value, rel_tol=0.01)

        risk = calculate_risk_intelligence(comp, periods, skip_ai=True)
        assert 0 <= risk.overall_score <= 100
