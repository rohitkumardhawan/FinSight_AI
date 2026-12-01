import sys
import os
from datetime import datetime, timezone
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.main import app
from app.db.base import Base
from app.db.session import get_db
from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.services.dcf_engine import calculate_dcf, DCFRequest
from app.api.endpoints.companies import invalidate_company_caches


def _make_sqlite_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return SessionLocal


def test_bank_uses_excess_return_model_and_avoids_deposit_cfo_distortion():
    SessionLocal = _make_sqlite_db()
    db = SessionLocal()

    bank = Company(
        id=2001,
        symbol="HDFCBANK.NS",
        ticker="HDFCBANK.NS",
        company_name="HDFC Bank Limited",
        exchange="NSE",
        currency="INR",
        sector="Financial Services",
        industry="Banks - Regional",
        last_synced_at=datetime.now(timezone.utc),
        metadata_json={
            "quote": {
                "current_price": 868.05,
                "market_cap": 1339826.50 * 1e7,
                "shares_outstanding": 1543.49 * 1e7,
                "beta": 0.95,
            },
        },
    )
    db.add(bank)
    for yr, rev_cr, pat_cr, eq_cr, ocf_cr, debt_cr, cash_cr in [
        (2023, 192800, 45997, 289438, 95000, 220000, 190000),
        (2024, 225000, 60812, 456000, 102000, 620000, 280000),
        (2025, 238000, 67347, 504000, 104000, 640000, 310000),
        (2026, 249562, 70479, 816740, 106578, 664364, 365067),
    ]:
        db.add(FinancialPeriod(
            company_id=2001,
            fiscal_year=yr,
            fiscal_period=f"FY{yr}",
            statement_type="annual_combined",
            metrics_json={
                "fiscal_year": yr,
                "fiscal_period": f"FY{yr}",
                "statement_type": "annual_combined",
                "revenue": rev_cr * 1e7,
                "net_income": pat_cr * 1e7,
                "total_equity": eq_cr * 1e7,
                "operating_cash_flow": ocf_cr * 1e7,
                "free_cash_flow": ocf_cr * 1e7,
                "total_debt": debt_cr * 1e7,
                "cash_and_equivalents": cash_cr * 1e7,
                "share_price": 868.05,
            },
        ))
    db.commit()

    periods = db.query(FinancialPeriod).filter(FinancialPeriod.company_id == 2001).all()
    dcf = calculate_dcf(bank, periods, None)

    assert dcf.valuation_model == "EXCESS_RETURN_BANK"
    assert dcf.net_debt == 0.0  # Must NOT deduct bank wholesale borrowings
    assert dcf.beta_used == 0.95
    assert dcf.cost_of_equity is not None
    # Ke = 0.070 + 0.95 * 0.055 = 0.12225 (~0.122)
    assert abs(dcf.wacc - 0.122) < 0.002
    assert dcf.book_equity_base == 816740 * 1e7
    # When wacc (Ke) equals assumed ROE, Equity Value must equal Book Equity (zero excess return)
    eq_ke = calculate_dcf(bank, periods, DCFRequest(wacc=dcf.roe_assumed * 100.0, terminal_growth_rate=4.0))
    assert abs(eq_ke.equity_value - eq_ke.book_equity_base) < 1e-2

    db.close()


def test_dynamic_capm_wacc_varies_with_beta_and_capital_structure():
    low_beta_co = Company(
        id=2002,
        symbol="ASIANPAINT.NS",
        ticker="ASIANPAINT.NS",
        company_name="Asian Paints Limited",
        currency="INR",
        sector="Basic Materials",
        industry="Specialty Chemicals",
        metadata_json={"quote": {"current_price": 2586.4, "market_cap": 247897.27 * 1e7, "beta": 0.62}},
    )
    high_beta_co = Company(
        id=2003,
        symbol="METALCYC.NS",
        ticker="METALCYC.NS",
        company_name="Cyclical Metals Ltd",
        currency="INR",
        sector="Basic Materials",
        industry="Steel",
        metadata_json={"quote": {"current_price": 200.0, "market_cap": 20000.0 * 1e7, "beta": 1.45}},
    )
    low_periods = [
        FinancialPeriod(
            company_id=2002,
            fiscal_year=2025,
            fiscal_period="FY2025",
            statement_type="annual_combined",
            metrics_json={"revenue": 33800e7, "net_income": 3660e7, "free_cash_flow": 4500e7, "total_debt": 3500e7, "cash_and_equivalents": 600e7, "total_equity": 19000e7, "interest_expense": 200e7, "profit_before_tax": 5000e7, "tax_expense": 1250e7},
        ),
        FinancialPeriod(
            company_id=2002,
            fiscal_year=2026,
            fiscal_period="FY2026",
            statement_type="annual_combined",
            metrics_json={"revenue": 35541e7, "net_income": 4325e7, "free_cash_flow": 5600e7, "total_debt": 3929e7, "cash_and_equivalents": 673e7, "total_equity": 21372e7, "interest_expense": 195e7, "profit_before_tax": 6003e7, "tax_expense": 1609e7},
        ),
    ]
    high_periods = [
        FinancialPeriod(
            company_id=2003,
            fiscal_year=2025,
            fiscal_period="FY2025",
            statement_type="annual_combined",
            metrics_json={"revenue": 18000e7, "net_income": 1500e7, "free_cash_flow": 1800e7, "total_debt": 4000e7, "cash_and_equivalents": 500e7, "total_equity": 12000e7, "interest_expense": 400e7, "profit_before_tax": 2000e7, "tax_expense": 500e7},
        ),
        FinancialPeriod(
            company_id=2003,
            fiscal_year=2026,
            fiscal_period="FY2026",
            statement_type="annual_combined",
            metrics_json={"revenue": 20000e7, "net_income": 1800e7, "free_cash_flow": 2100e7, "total_debt": 4000e7, "cash_and_equivalents": 500e7, "total_equity": 13500e7, "interest_expense": 400e7, "profit_before_tax": 2400e7, "tax_expense": 600e7},
        ),
    ]

    low_dcf = calculate_dcf(low_beta_co, low_periods, None)
    high_dcf = calculate_dcf(high_beta_co, high_periods, None)

    assert low_dcf.valuation_model == "FCFF_DCF"
    assert low_dcf.wacc < 0.115  # Low-beta staple is no longer penalized with flat 11.5%
    assert high_dcf.wacc > low_dcf.wacc + 0.025


def test_cross_tab_dcf_fair_value_parity_between_analysis_recommendation_and_dcf_endpoint():
    SessionLocal = _make_sqlite_db()
    db = SessionLocal()
    now_iso = datetime.now(timezone.utc).isoformat()

    infy = Company(
        id=2004,
        symbol="INFY.NS",
        ticker="INFY.NS",
        company_name="Infosys Limited",
        exchange="NSE",
        currency="INR",
        sector="Technology",
        industry="Information Technology Services",
        data_source="yfinance",
        last_synced_at=datetime.now(timezone.utc),
        metadata_json={
            "quote": {
                "symbol": "INFY.NS",
                "currency": "INR",
                "financial_currency": "USD",
                "fx_converted_from": "USD",
                "historical_fx_by_period": True,
                "current_price": 1176.70,
                "market_cap": 476607.81 * 1e7,
                "shares_outstanding": 405.04 * 1e7,
                "beta": 0.90,
                "sector": "Technology",
                "industry": "Information Technology Services",
                "quote_updated_at": now_iso,
            },
            "auto_insights": {"kpis": [], "trends": {"headers": ["3 YEARS"], "metrics": {"ebitda_growth": []}}},
            "trends": {"headers": ["3 YEARS"], "metrics": {"ebitda_growth": []}},
            "scenarios": {"base_case_price": 999.0},
        },
    )
    db.add(infy)
    # Add 10 populated annual records (including a duplicate FY2025 quarterly/annual check) so backfill isn't triggered
    for yr in range(2017, 2027):
        rev = (90000 + (yr - 2017) * 9850) * 1e7
        fcf = rev * 0.19
        db.add(FinancialPeriod(
            company_id=2004,
            fiscal_year=yr,
            fiscal_period=f"FY{yr}",
            statement_type="annual_combined",
            metrics_json={
                "fiscal_year": yr,
                "fiscal_period": f"FY{yr}",
                "statement_type": "annual_combined",
                "revenue": rev,
                "operating_income": rev * 0.21,
                "ebit": rev * 0.21,
                "ebitda": rev * 0.24,
                "net_income": rev * 0.17,
                "eps": round((rev * 0.17) / (405.04 * 1e7), 2),
                "total_assets": rev * 0.9,
                "total_liabilities": rev * 0.3,
                "total_equity": rev * 0.6,
                "total_debt": rev * 0.05,
                "cash_and_equivalents": rev * 0.15,
                "operating_cash_flow": fcf * 1.1,
                "capital_expenditure": fcf * 0.1,
                "free_cash_flow": fcf,
                "share_price": 1176.70,
            },
        ))
    db.commit()
    db.close()

    def override_get_db():
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    invalidate_company_caches("INFY.NS")
    try:
        client = TestClient(app)
        res_analysis = client.get("/api/companies/INFY.NS/analysis")
        res_dcf = client.get("/api/companies/INFY.NS/dcf")
        res_rec = client.get("/api/companies/INFY.NS/recommendation")

        assert res_analysis.status_code == 200
        assert res_dcf.status_code == 200
        assert res_rec.status_code == 200

        j_analysis = res_analysis.json()
        j_dcf = res_dcf.json()
        j_rec = res_rec.json()

        overview_iv = j_analysis["overview_verdict"]["dcf_intrinsic_value"]
        assert overview_iv == j_dcf["intrinsic_value"] == j_rec["dcf_intrinsic_value"]
        assert j_analysis["overview_verdict"]["dcf_upside_pct"] == j_dcf["upside_downside_pct"] == j_rec["dcf_upside_pct"]
    finally:
        app.dependency_overrides.clear()
        invalidate_company_caches("INFY.NS")
