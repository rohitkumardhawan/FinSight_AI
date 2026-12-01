import sys
import os
import inspect
from datetime import datetime, timezone
from unittest.mock import patch, MagicMock
import asyncio
import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.db.base import Base
from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.services import ownership_engine, recommendation_engine, rag_service
from app.services.historical_backfill import fetch_screener_shareholding


def _make_sqlite_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)()


def test_screener_shareholding_fallback_eliminates_zero_ownership_for_indian_stocks():
    ownership_engine._OWNERSHIP_CACHE.clear()
    db = _make_sqlite_session()
    comp = Company(
        id=3001,
        symbol="ASIANPAINT.NS",
        ticker="ASIANPAINT.NS",
        company_name="Asian Paints Limited",
        exchange="NSE",
        currency="INR",
        sector="Basic Materials",
        industry="Specialty Chemicals",
        metadata_json={"quote": {"current_price": 2586.40}},
    )
    db.add(comp)
    db.commit()

    sample_html = """
    <html><body>
    <section id="shareholding">
      <table>
        <thead><tr><th></th><th>Dec 2025</th><th>Mar 2026</th></tr></thead>
        <tbody>
          <tr><td>Promoters +</td><td>52.63%</td><td>52.63%</td></tr>
          <tr><td>FIIs +</td><td>15.10%</td><td>15.40%</td></tr>
          <tr><td>DIIs +</td><td>12.00%</td><td>12.30%</td></tr>
          <tr><td>Government +</td><td>0.00%</td><td>0.00%</td></tr>
          <tr><td>Public +</td><td>20.27%</td><td>19.67%</td></tr>
        </tbody>
      </table>
    </section>
    </body></html>
    """

    class FakeResp:
        status_code = 200
        text = sample_html

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def get(self, url):
            return FakeResp()

    class EmptyYahooTicker:
        info = {"longName": "Asian Paints Limited", "currency": "INR", "currentPrice": 2586.40}
        major_holders = pd.DataFrame()
        institutional_holders = pd.DataFrame()
        mutualfund_holders = pd.DataFrame()
        insider_transactions = pd.DataFrame()
        insider_purchases = pd.DataFrame()
        recommendations = pd.DataFrame()

    with patch("app.services.historical_backfill.httpx.Client", FakeClient), \
         patch("app.services.ownership_engine.yf.Ticker", return_value=EmptyYahooTicker()):
        shp = fetch_screener_shareholding("ASIANPAINT.NS")
        assert shp is not None
        assert shp["promoters_insiders_pct"] == 52.63
        assert shp["institutions_pct"] == 27.70
        assert shp["fii_pct"] == 15.40
        assert shp["dii_pct"] == 12.30
        assert shp["public_retail_pct"] == 19.67

        res = ownership_engine.get_company_ownership("ASIANPAINT.NS", db=db, company=comp, force_refresh=True)
        pat = res["shareholding_pattern"]
        assert pat["has_data"] is True
        assert pat["promoters_insiders_pct"] == 52.63
        assert pat["institutions_pct"] == 27.70
        assert pat["public_retail_pct"] == 19.67
        assert pat["source"] == "Screener.in (NSE SHP)"

    db.close()


def test_recommendation_does_not_penalize_missing_ownership_as_zero():
    db = _make_sqlite_session()
    recommendation_engine._RECOMMENDATION_CACHE.clear()
    ownership_engine._OWNERSHIP_CACHE.clear()

    ownership_engine._OWNERSHIP_CACHE["NOOWN.NS"] = (
        {
            "symbol": "NOOWN.NS",
            "shareholding_pattern": {
                "promoters_insiders_pct": 0.0,
                "institutions_pct": 0.0,
                "public_retail_pct": 100.0,
                "has_data": False,
            },
            "insider_summary": {"net_signal": "Neutral"},
            "analyst_consensus": {},
        },
        9999999999.0,
    )

    comp = Company(
        id=3002,
        symbol="NOOWN.NS",
        ticker="NOOWN.NS",
        company_name="No Ownership Co Ltd",
        currency="INR",
        sector="Technology",
        industry="Information Technology Services",
        last_synced_at=datetime.now(timezone.utc),
        metadata_json={"quote": {"current_price": 500.0, "market_cap": 5000e7}},
    )
    periods = [
        FinancialPeriod(
            company_id=3002,
            fiscal_year=2025,
            fiscal_period="FY2025",
            statement_type="annual_combined",
            metrics_json={"revenue": 1000e7, "operating_income": 200e7, "net_income": 150e7, "total_equity": 800e7, "total_assets": 1200e7, "free_cash_flow": 140e7},
        ),
        FinancialPeriod(
            company_id=3002,
            fiscal_year=2026,
            fiscal_period="FY2026",
            statement_type="annual_combined",
            metrics_json={"revenue": 1200e7, "operating_income": 250e7, "net_income": 180e7, "total_equity": 950e7, "total_assets": 1400e7, "free_cash_flow": 170e7},
        ),
    ]
    rec = recommendation_engine.calculate_recommendation(comp, periods, db=None, include_live_ownership=False)
    # Neutral ownership pillar should be scored cleanly around 56.8, NOT penalized to 22 for missing data,
    # and bear case must NOT claim "0.0% combined" sponsorship.
    all_bullets = " ".join(rec.get("bear_case", []))
    assert "0.0% combined" not in all_bullets
    db.close()


def test_rag_respects_requested_fiscal_year_filter_and_uses_valid_gemini_model():
    src = inspect.getsource(rag_service.ask_company_question)
    assert "gemini-3.8-flash" not in src
    assert "gemini-2.5-flash" in src

    assert rag_service._extract_requested_fiscal_years("What was the revenue and OPM in FY2025?") == [2025]
    assert rag_service._extract_requested_fiscal_years("Compare FY24 vs FY25 margins") == [2024, 2025]

    db = _make_sqlite_session()
    comp = Company(
        id=3003,
        symbol="ASIANPAINT.NS",
        ticker="ASIANPAINT.NS",
        company_name="Asian Paints Limited",
        exchange="NSE",
        currency="INR",
        metadata_json={"quote": {"current_price": 2586.40}},
    )
    db.add(comp)
    db.add_all([
        FinancialPeriod(
            company_id=3003,
            fiscal_year=2024,
            fiscal_period="FY2024",
            statement_type="annual_combined",
            metrics_json={"fiscal_year": 2024, "fiscal_period": "FY2024", "revenue": 35494e7, "operating_income": 7134e7, "opm_pct": 20.10, "net_income": 5460e7, "eps": 56.90},
        ),
        FinancialPeriod(
            company_id=3003,
            fiscal_year=2025,
            fiscal_period="FY2025",
            statement_type="annual_combined",
            metrics_json={"fiscal_year": 2025, "fiscal_period": "FY2025", "revenue": 33800e7, "operating_income": 5965e7, "opm_pct": 17.65, "net_income": 3668e7, "eps": 38.25},
        ),
        FinancialPeriod(
            company_id=3003,
            fiscal_year=2026,
            fiscal_period="FY2026",
            statement_type="annual_combined",
            metrics_json={"fiscal_year": 2026, "fiscal_period": "FY2026", "revenue": 35541e7, "operating_income": 5607e7, "opm_pct": 15.78, "net_income": 4325e7, "eps": 45.11},
        ),
    ])
    db.commit()

    with patch("app.services.rag_service._get_genai_client", return_value=None):
        resp_25 = asyncio.run(rag_service.ask_company_question(db, 3003, "What was the revenue and OPM in FY2025?"))
        assert "FY2025" in resp_25.answer
        assert "17.65%" in resp_25.answer
        assert "33,800" in resp_25.answer
        assert "15.78%" not in resp_25.answer  # Must NOT return FY2026 metrics for FY2025 query

        resp_missing = asyncio.run(rag_service.ask_company_question(db, 3003, "What was the revenue in FY2012?"))
        assert "Not Available" in resp_missing.answer
        assert "35,541" not in resp_missing.answer

    db.close()
