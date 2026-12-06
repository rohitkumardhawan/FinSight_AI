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
from app.services.risk_engine import calculate_risk_intelligence
from app.services.report_generator import get_report_preview_data
from app.services.recommendation_engine import to_quantitative_signal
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


def test_bfsi_pb_sanity_check_adjusts_inflated_common_equity():
    """Fix 1: P/B & BVPS sanity check (>25% divergence) adjusts inflated consolidated BV to Common Equity."""
    bank = Company(
        id=3001,
        symbol="HDFCBANK.NS",
        ticker="HDFCBANK.NS",
        company_name="HDFC Bank Limited",
        currency="INR",
        sector="Financial Services",
        industry="Banks - Regional",
        metadata_json={
            "quote": {
                "current_price": 862.10,
                "market_cap": 1330642.7 * 1e7,
                "shares_outstanding": 1543.49 * 1e7,
                "priceToBook": 2.1834,
                "bookValue": 394.84,
                "payoutRatio": 0.2404,
                "netIncomeToCommon": 80102.1 * 1e7,
                "beta": 0.343,  # Broken Yahoo beta < 0.35 triggers sector fallback 0.90
            }
        },
    )
    periods = [
        FinancialPeriod(
            company_id=3001,
            fiscal_year=yr,
            fiscal_period=f"FY{yr}",
            statement_type="annual_combined",
            metrics_json={
                "revenue": rev * 1e7,
                "net_income": ni * 1e7,
                "total_equity": eq * 1e7,
                "common_stock_equity": eq * 1e7,
                "share_price": 862.10,
            },
        )
        for yr, rev, ni, eq in [
            (2023, 120537, 49545, 291220),
            (2024, 198693, 62266, 694733),
            (2025, 237151, 67351, 767689),
            (2026, 249562, 70479, 816740),
        ]
    ]
    dcf = calculate_dcf(bank, periods, None)
    assert dcf.valuation_model == "EXCESS_RETURN_BANK"
    assert dcf.beta_used == 0.90
    assert dcf.beta_source == "sector_fallback"
    assert dcf.rf_rate == 0.068
    assert dcf.erp == 0.055
    assert 590_000 * 1e7 <= dcf.book_equity_base <= 625_000 * 1e7
    assert 0.13 <= dcf.roe_assumed <= 0.17
    assert dcf.payout_ratio == 0.2404
    assert dcf.turnaround_mode is False


def test_bfsi_turnaround_guardrail_yesbank():
    """Fix 2: Low-ROE bank (< Ke) fades linearly upward with TV = 0 when terminal ROE <= Ke."""
    bank = Company(
        id=3002,
        symbol="YESBANK.NS",
        ticker="YESBANK.NS",
        company_name="Yes Bank Limited",
        currency="INR",
        sector="Financial Services",
        industry="Banks - Regional",
        metadata_json={
            "quote": {
                "current_price": 17.73,
                "market_cap": 55657.2 * 1e7,
                "payoutRatio": 0.0,
            }
        },
    )
    periods = [
        FinancialPeriod(
            company_id=3002,
            fiscal_year=2025,
            fiscal_period="FY2025",
            statement_type="annual_combined",
            metrics_json={"revenue": 16830 * 1e7, "net_income": 2447 * 1e7, "total_equity": 47832 * 1e7},
        ),
        FinancialPeriod(
            company_id=3002,
            fiscal_year=2026,
            fiscal_period="FY2026",
            statement_type="annual_combined",
            metrics_json={"revenue": 18437 * 1e7, "net_income": 3512 * 1e7, "total_equity": 51158 * 1e7},
        ),
    ]
    dcf = calculate_dcf(bank, periods, None)
    assert dcf.valuation_model == "EXCESS_RETURN_BANK"
    assert dcf.beta_used == 1.10
    assert dcf.turnaround_mode is True
    assert dcf.terminal_value == 0.0
    assert dcf.terminal_roe > dcf.roe_assumed
    assert dcf.terminal_roe <= dcf.cost_of_equity
    assert 10.0 <= dcf.intrinsic_value <= 18.0
    assert dcf.sensitivity_matrix.col_axis_type == "terminal_roe"
    mid_row = dcf.sensitivity_matrix.matrix[2]
    assert len(set(mid_row)) == 5 and all(mid_row[i] < mid_row[i + 1] for i in range(4))


def test_non_bfsi_10y_2stage_fade_and_net_debt_bridge():
    """Fixes 3, 4, 5: Sector beta fallback (0.65), 10Y 2-stage FCF fade, and Cash+ST Inv net debt bridge."""
    co = Company(
        id=3003,
        symbol="ASIANPAINT.NS",
        ticker="ASIANPAINT.NS",
        company_name="Asian Paints Limited",
        currency="INR",
        sector="Basic Materials",
        industry="Specialty Chemicals",
        metadata_json={
            "quote": {
                "current_price": 2576.3,
                "market_cap": 246929.2 * 1e7,
                "beta": 0.29,  # Broken Yahoo beta < 0.35 -> sector fallback 0.65
            }
        },
    )
    periods = [
        FinancialPeriod(
            company_id=3003,
            fiscal_year=2016,
            fiscal_period="FY2016",
            statement_type="annual_combined",
            metrics_json={"revenue": 14271 * 1e7, "free_cash_flow": 1441 * 1e7},
        ),
        FinancialPeriod(
            company_id=3003,
            fiscal_year=2026,
            fiscal_period="FY2026",
            statement_type="annual_combined",
            metrics_json={
                "revenue": 35541 * 1e7,
                "net_income": 4325 * 1e7,
                "free_cash_flow": 5601 * 1e7,
                "total_debt": 3929 * 1e7,
                "lease_liabilities": 1636 * 1e7,  # Already inside total_debt, must NOT double-count
                "cash_and_equivalents": 673 * 1e7,
                "short_term_investments": 7929 * 1e7,
                "interest_expense": 227 * 1e7,
                "profit_before_tax": 6003 * 1e7,
                "tax_expense": 1609 * 1e7,
            },
        ),
    ]
    dcf = calculate_dcf(co, periods, None)
    assert dcf.valuation_model == "FCFF_DCF"
    assert dcf.projection_years == 10
    assert dcf.stage1_years == 5
    assert dcf.terminal_growth_rate == 0.055
    assert dcf.beta_used == 0.65
    assert dcf.beta_source == "sector_fallback"
    assert dcf.rf_rate == 0.068
    assert dcf.erp == 0.055
    assert len(dcf.projected_periods) == 10
    assert dcf.projected_periods[0].growth_rate == dcf.growth_rate
    assert dcf.projected_periods[4].growth_rate == dcf.growth_rate
    assert dcf.projected_periods[9].growth_rate == dcf.terminal_growth_rate
    # Net Debt = 3929 - (673 + 7929) = -4673 Cr (no lease double-count)
    assert abs(dcf.net_debt - (-4673 * 1e7)) < 1e6
    assert 1450.0 <= dcf.intrinsic_value <= 1900.0


def test_b2b_bfsi_risk_report_sync_and_sebi_signal():
    """B2B P0: BFSI Risk excludes industrial metrics, Report syncs to live DCF (ignoring stale scenarios_meta), and SEBI signal maps cleanly."""
    assert to_quantitative_signal(75.0)[0] == "Constructive"
    assert to_quantitative_signal(55.0)[0] == "Neutral"
    assert to_quantitative_signal(32.0)[0] == "Cautious"

    co = Company(
        id=3004,
        symbol="YESBANK.NS",
        ticker="YESBANK.NS",
        company_name="Yes Bank Limited",
        currency="INR",
        sector="Financial Services",
        industry="Banks - Regional",
        metadata_json={
            "quote": {
                "current_price": 20.5,
                "market_cap": 64300 * 1e7,
                "beta": 1.12,
                "priceToBook": 1.38,
                "sharesOutstanding": 31350000000.0,
            },
            "scenarios": {
                "base_case_price": 23.19,  # Stale cached scenario that Report Preview MUST ignore
                "worst_case_price": 18.0,
                "best_case_price": 28.0,
            },
        },
    )
    periods = [
        FinancialPeriod(
            company_id=3004,
            fiscal_year=2024,
            fiscal_period="FY2024",
            statement_type="annual_combined",
            metrics_json={"revenue": 32700 * 1e7, "net_income": 1285 * 1e7, "total_equity": 42145 * 1e7, "common_stock_equity": 42145 * 1e7},
        ),
        FinancialPeriod(
            company_id=3004,
            fiscal_year=2025,
            fiscal_period="FY2025",
            statement_type="annual_combined",
            metrics_json={"revenue": 35600 * 1e7, "net_income": 2440 * 1e7, "total_equity": 46500 * 1e7, "common_stock_equity": 46500 * 1e7},
        ),
    ]

    risk = calculate_risk_intelligence(co, periods, skip_ai=True)
    assert risk.is_bfsi is True
    assert 0.0 <= risk.overall_score <= 100.0
    p1 = risk.pillars["leverage_liquidity"]
    p2 = risk.pillars["profitability_stability"]
    p4 = risk.pillars["earnings_quality"]
    assert p1["interest_coverage"] is None
    assert p1["current_ratio"] is None
    assert p2["latest_opm_change_pp"] is None
    assert p4["fcf_to_net_income"] is None
    assert risk.bfsi_metrics is not None
    assert risk.bfsi_metrics["roe_ke_spread_pp"] is not None
    assert risk.bfsi_metrics["price_to_book"] is not None
    for wp in risk.watchpoints:
        assert "OPM" not in wp.description and "Interest Coverage" not in wp.description

    dcf = calculate_dcf(co, periods, None)
    preview = get_report_preview_data(co, periods, db=None)
    assert preview["dcf_intrinsic_value"] == dcf.intrinsic_value
    assert preview["scenarios"]["base_case_price"] == round(float(dcf.intrinsic_value), 2)
    assert preview["scenarios"]["base_case_price"] != 23.19
    assert preview["dcf_summary"]["is_bfsi"] is True
    assert preview["dcf_summary"]["turnaround_mode"] is True
    assert preview["quantitative_signal"] in ("Constructive", "Neutral", "Cautious")
    assert "SEBI" in preview["disclaimer"]
    assert preview["fundamentals_through"] == "FY2025"
    assert "IST" in preview["price_as_of"]

