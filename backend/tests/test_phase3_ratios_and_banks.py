"""
FinSight AI — Phase 3 Tests: Deterministic Financial Ratios, Bank Metrics & NaN Safety
======================================================================================
Validates:
1. Pure-Python `metrics.py` covers all institutional ratios cleanly (`ROCE`, `ROIC`,
   `Interest Coverage`, `Debt/EBITDA`, `Receivables Turnover`, `DSO`, etc.) with zero NaN/Inf.
2. `GET /api/companies/{symbol}/ratios`:
   - Defaults to annualized FY series (prevents un-annualized quarterly ROE/ROA on top)
   - Populates Valuation Multiples (`pe_ratio`, `ev_to_ebitda`, `pb_ratio`, `ps_ratio`, `fcf_yield_pct`)
     only from live mcap on latest period or recorded historical price (never 2026 mcap / 2017 equity)
   - Separates pre-tax `roce` vs post-tax `roic` and uses canonical EBITDA for `debt_to_ebitda`
3. Banking sector handling (`HDFCBANK.NS`):
   - Flags `is_financial_sector=True`, returns ROE/ROA/Net Margin/PE/PB, masks inapplicable
     industrial ratios (`current_ratio`, `interest_coverage`, `ev_to_ebitda`, `inventory_turnover`) as None.
"""

import json
import os
import sys
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.db.base import Base
from app.db.session import get_db
from app.financial.metrics import (
    calculate_all_ratios,
    calculate_asset_turnover,
    calculate_debt_to_ebitda,
    calculate_dso,
    calculate_interest_coverage,
    calculate_inventory_turnover,
    calculate_receivables_turnover,
    calculate_roce,
    calculate_roic,
)
from app.main import app
from app.models.company import Company
from app.models.dataset import FinancialPeriod


def test_metrics_engine_all_ratios_and_nan_inf_safety():
    ratios = calculate_all_ratios({
        "revenue": 1000.0,
        "cost_of_revenue": 550.0,
        "operating_income": 180.0,
        "ebit": 180.0,
        "depreciation_amortization": 30.0,
        "ebitda": 210.0,
        "interest_expense": 15.0,
        "profit_before_tax": 170.0,
        "tax_expense": 42.5,
        "net_income": 127.5,
        "total_assets": 1200.0,
        "current_assets": 600.0,
        "current_liabilities": 300.0,
        "total_equity": 700.0,
        "cash_and_equivalents": 120.0,
        "inventory": 110.0,
        "receivables": 125.0,
        "total_debt": 140.0,
    })

    assert round(ratios["gross_margin"] * 100, 2) == 45.0
    assert round(ratios["operating_margin"] * 100, 2) == 18.0
    assert round(ratios["net_profit_margin"] * 100, 2) == 12.75
    assert round(ratios["roce"] * 100, 2) == 20.0  # 180 / (1200 - 300) = 20%
    # ROIC = 180*(1-0.25) / (140 + 700 - 120) = 135 / 720 = 18.75%
    assert round(ratios["roic"] * 100, 2) == 18.75
    assert ratios["interest_coverage"] == 12.0  # 180 / 15
    assert round(ratios["debt_to_ebitda"], 2) == 0.67  # 140 / 210
    assert round(ratios["asset_turnover"], 2) == 0.83
    assert ratios["inventory_turnover"] == 5.0  # 550 / 110
    assert ratios["receivables_turnover"] == 8.0  # 1000 / 125
    assert round(ratios["dso_days"], 1) == 45.6

    # NaN / Inf / zero-denominator inputs never raise or leak NaN/Inf
    bad = calculate_all_ratios({
        "revenue": float("nan"),
        "cost_of_revenue": float("inf"),
        "operating_income": 50.0,
        "interest_expense": 0.0,
        "total_assets": 0.0,
        "current_liabilities": 0.0,
        "total_equity": 0.0,
    })
    for k, v in bad.items():
        assert v is None, f"Expected None for {k} on NaN/zero denominators, got {v}"


def test_ratios_endpoint_annual_default_historical_mcap_guard_and_bank_mode():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    SessionLocal = sessionmaker(bind=eng)
    db = SessionLocal()
    try:
        ap = Company(
            symbol="ASIANPAINT.NS",
            ticker="ASIANPAINT.NS",
            company_name="Asian Paints Limited",
            exchange="NSE",
            sector="Basic Materials",
            industry="Specialty Chemicals",
            currency="INR",
            last_synced_at=datetime.now(timezone.utc),
            metadata_json={"quote": {"current_price": 2350.0, "market_cap": 225000e7, "trailing_pe": 48.0, "priceToBook": 11.25}},
        )
        hdfc = Company(
            symbol="HDFCBANK.NS",
            ticker="HDFCBANK.NS",
            company_name="HDFC Bank Limited",
            exchange="NSE",
            sector="Financial Services",
            industry="Banks - Regional",
            currency="INR",
            last_synced_at=datetime.now(timezone.utc),
            metadata_json={"quote": {"current_price": 1720.0, "market_cap": 1310000e7, "trailing_pe": 19.0, "priceToBook": 2.6}},
        )
        db.add_all([ap, hdfc])
        db.commit()
        db.refresh(ap)
        db.refresh(hdfc)

        db.add_all([
            FinancialPeriod(
                company_id=ap.id, fiscal_year=2017, fiscal_period="FY2017", statement_type="annual_combined",
                metrics_json={
                    "fiscal_year": 2017, "fiscal_period": "FY2017", "statement_type": "annual_combined",
                    "revenue": 15000e7, "cost_of_revenue": 8500e7, "operating_income": 2600e7, "ebitda": 3000e7,
                    "interest_expense": 30e7, "profit_before_tax": 2800e7, "tax_expense": 800e7, "net_income": 2000e7,
                    "total_assets": 12400e7, "current_assets": 6000e7, "current_liabilities": 3000e7,
                    "total_equity": 7600e7, "total_debt": 560e7, "cash_and_equivalents": 400e7,
                    "inventory": 2600e7, "receivables": 1400e7, "free_cash_flow": 900e7,
                },
            ),
            FinancialPeriod(
                company_id=ap.id, fiscal_year=2026, fiscal_period="FY2026", statement_type="annual_combined",
                metrics_json={
                    "fiscal_year": 2026, "fiscal_period": "FY2026", "statement_type": "annual_combined",
                    "revenue": 35000e7, "cost_of_revenue": 20000e7, "operating_income": 6000e7, "ebitda": 7000e7,
                    "interest_expense": 150e7, "profit_before_tax": 6200e7, "tax_expense": 1550e7, "net_income": 4650e7,
                    "total_assets": 30000e7, "current_assets": 14000e7, "current_liabilities": 7500e7,
                    "total_equity": 20000e7, "total_debt": 2500e7, "cash_and_equivalents": 1800e7,
                    "inventory": 6000e7, "receivables": 4000e7, "free_cash_flow": 3600e7,
                },
            ),
            # Un-annualized Q3 2026 row (should NOT replace FY2026 as top default row!)
            FinancialPeriod(
                company_id=ap.id, fiscal_year=2026, fiscal_period="Q3 2026", statement_type="quarterly",
                metrics_json={"fiscal_year": 2026, "fiscal_period": "Q3 2026", "statement_type": "quarterly", "revenue": 9000e7, "net_income": 1000e7, "total_equity": 20000e7},
            ),
            FinancialPeriod(
                company_id=hdfc.id, fiscal_year=2026, fiscal_period="FY2026", statement_type="annual_combined",
                metrics_json={
                    "fiscal_year": 2026, "fiscal_period": "FY2026", "statement_type": "annual_combined",
                    "revenue": 250000e7, "net_income": 69000e7, "total_assets": 3600000e7,
                    "total_equity": 500000e7, "total_debt": 300000e7, "cash_and_equivalents": 200000e7,
                },
            ),
        ])
        db.commit()
    finally:
        db.close()

    def _override_db():
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)
    try:
        res_ap = client.get("/api/companies/ASIANPAINT.NS/ratios")
        assert res_ap.status_code == 200
        rows_ap = res_ap.json()
        assert len(rows_ap) == 2
        assert rows_ap[0]["fiscal_period"] == "FY2026"
        assert rows_ap[0]["is_annual"] is True
        assert abs(rows_ap[0]["return_on_equity"] * 100 - 23.25) < 0.05  # Annualized ROE, NOT Q3 5%!
        assert rows_ap[0]["pe_ratio"] == 48.0
        assert rows_ap[0]["pb_ratio"] == 11.25
        assert rows_ap[0]["ev_to_ebitda"] is not None
        assert rows_ap[0]["interest_coverage"] == 40.0
        assert rows_ap[0]["receivables_turnover"] == 8.75

        # FY2017 MUST NOT apply 2026 spot market cap -> pb_ratio/ps_ratio/ev_to_ebitda stay None
        fy17 = rows_ap[1]
        assert fy17["fiscal_year"] == 2017
        assert fy17["pb_ratio"] is None
        assert fy17["ps_ratio"] is None
        assert fy17["ev_to_ebitda"] is None

        # Bank mode (HDFCBANK.NS)
        res_b = client.get("/api/companies/HDFCBANK.NS/ratios")
        assert res_b.status_code == 200
        rows_b = res_b.json()
        assert len(rows_b) == 1
        assert rows_b[0]["is_financial_sector"] is True
        assert rows_b[0]["return_on_equity"] is not None
        assert rows_b[0]["pe_ratio"] == 19.0
        assert rows_b[0]["pb_ratio"] == 2.6
        assert rows_b[0]["ev_to_ebitda"] is None
        assert rows_b[0]["interest_coverage"] is None
        assert rows_b[0]["current_ratio"] is None

        # Ensure strict JSON serialization (zero NaN/Inf)
        json.dumps(rows_ap + rows_b, allow_nan=False)
    finally:
        app.dependency_overrides.clear()
