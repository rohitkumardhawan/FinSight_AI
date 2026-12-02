"""
Tests for FinSight AI Institutional 11-Tab Excel Financial Model Exporter:
1. Generates FinSight_ASIANPAINT.NS_Financial_Model.xlsx & FinSight_INFY.NS_Financial_Model.xlsx
   via GET /api/companies/{ticker}/export/excel (and /export/xlsx).
2. Audits every cell via pure-Python recursive formula evaluator (and soffice if installed):
   - ZERO cells contain Err:522, Err:509, Err:508, #NAME?, #REF!, #DIV/0!, #VALUE!, #N/A, or circular refs.
   - ZERO non-formula text labels start with "=".
3. Validates all 7 requirements:
   - Full 10Y history (FY2017-FY2026 incl. FY2022) + quarterly block & populated Shares/EPS/Share Capital/Reserves.
   - Exact FY2026 EBIT (5607.19 Cr) & Net Income (4325.35 Cr) tie-out (no double-subtracted D&A + Minority Interest).
   - Balance Check == "OK" all years & FY26 Current Ratio = CA / CL (~2.21x).
   - DCF incremental dNWC & Bear (DCF!C50) < Base (DCF!C37) < Bull (DCF!G46).
   - Zero "N/A" in WACC Peer Betas & Comps_Val 25th/75th Percentiles (QUARTILE).
   - Quant Verdict & Shareholding Pattern Summary on Executive Summary.
4. Formula injection defense and custom DCF query overrides (fcf_growth, wacc, terminal_growth, projection_years).
"""

import io
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from unittest.mock import patch

import openpyxl
import pandas as pd
from fastapi.testclient import TestClient
from openpyxl.utils import get_column_letter
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.services import ownership_engine, peer_engine, recommendation_engine
from app.services.excel_exporter import sanitize_text
from app.services.sector_taxonomy import resolve_company_display_name
from tests.test_phase1_financial_integrity import ExcelFormulaEvaluator


EXPECTED_TABS = [
    "Executive Summary",
    "Data Sheet",
    "HistoricalFS",
    "Common Size",
    "Ratio Analysis",
    "Assumptions",
    "Forecast",
    "WACC",
    "Intrinsic Growth",
    "DCF",
    "Comps_Val",
]

BAD_TOKENS = ("Err:522", "Err:509", "Err:508", "#NAME?", "#REF!", "#DIV/0!", "#VALUE!", "#NUM!", "#N/A")


def _make_sqlite_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _seed_full_12y_models(db):
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()
    now_ts = now_utc.timestamp()

    ap = Company(
        id=7001,
        symbol="ASIANPAINT.NS",
        ticker="ASIANPAINT.NS",
        company_name="Asian Paints Limited",
        exchange="NSE",
        sector="Basic Materials",
        industry="Specialty Chemicals",
        currency="INR",
        last_synced_at=now_utc,
        metadata_json={
            "historical_10y_synced": True,
            "historical_10y_v2_synced": True,
            "quote": {
                "current_price": 2586.40,
                "shares_outstanding": 95.85 * 1e7,
                "market_cap": 247897.27 * 1e7,
                "trailing_pe": 57.34,
                "beta": 0.62,
                "sector": "Basic Materials",
                "industry": "Specialty Chemicals",
                "quote_updated_at": now_iso,
            },
            "trends": {"headers": ["3 YEARS"], "metrics": {"ebitda_growth": []}},
            "auto_insights": {"kpis": [], "trends": {"headers": ["3 YEARS"], "metrics": {"ebitda_growth": []}}},
        },
    )

    infy = Company(
        id=7002,
        symbol="INFY.NS",
        ticker="INFY.NS",
        company_name="Infosys Limited",
        exchange="NSE",
        sector="Technology",
        industry="Information Technology Services",
        currency="INR",
        last_synced_at=now_utc,
        metadata_json={
            "historical_10y_synced": True,
            "historical_10y_v2_synced": True,
            "quote": {
                "current_price": 1750.0,
                "shares_outstanding": 415.0 * 1e7,
                "market_cap": 726250.0 * 1e7,
                "trailing_pe": 27.1,
                "beta": 0.85,
                "sector": "Technology",
                "industry": "Information Technology Services",
                "quote_updated_at": now_iso,
            },
            "trends": {"headers": ["3 YEARS"], "metrics": {"ebitda_growth": []}},
            "auto_insights": {"kpis": [], "trends": {"headers": ["3 YEARS"], "metrics": {"ebitda_growth": []}}},
        },
    )

    # Seed Paint & IT peers (testing full canonical name for GRASIM.NS & rich multiples)
    peers = [
        Company(
            id=7003,
            symbol="BERGEPAINT.NS",
            ticker="BERGEPAINT.NS",
            company_name="Berger Paints India Limited",
            exchange="NSE",
            sector="Basic Materials",
            industry="Specialty Chemicals",
            currency="INR",
            last_synced_at=now_utc,
            metadata_json={
                "quote": {"current_price": 495.0, "market_cap": 57700e7, "trailing_pe": 49.0, "beta": 0.72},
                "peer_metrics": {
                    "_cached_at": now_ts,
                    "price": 495.0,
                    "market_cap": 57700e7,
                    "net_debt": 520e7,
                    "revenue": 11500e7,
                    "ebitda": 1910e7,
                    "ebitda_margin_pct": 16.61,
                    "pe_ratio": 49.0,
                    "ev_to_ebitda": 30.48,
                    "price_to_book": 10.2,
                    "roe_pct": 21.4,
                    "beta": 0.72,
                },
            },
        ),
        Company(
            id=7004,
            symbol="PIDILITIND.NS",
            ticker="PIDILITIND.NS",
            company_name="Pidilite Industries Limited",
            exchange="NSE",
            sector="Basic Materials",
            industry="Specialty Chemicals",
            currency="INR",
            last_synced_at=now_utc,
            metadata_json={
                "quote": {"current_price": 3020.0, "market_cap": 153600e7, "trailing_pe": 74.0, "beta": 0.68},
                "peer_metrics": {
                    "_cached_at": now_ts,
                    "price": 3020.0,
                    "market_cap": 153600e7,
                    "net_debt": -650e7,
                    "revenue": 13100e7,
                    "ebitda": 2980e7,
                    "ebitda_margin_pct": 22.75,
                    "pe_ratio": 74.0,
                    "ev_to_ebitda": 51.33,
                    "price_to_book": 17.8,
                    "roe_pct": 24.5,
                    "beta": 0.68,
                },
            },
        ),
        Company(
            id=7005,
            symbol="GRASIM.NS",
            ticker="GRASIM.NS",
            company_name="GRASIM.NS",  # Simulates raw ticker-echo DB name that MUST resolve to Grasim Industries Limited
            exchange="NSE",
            sector="Basic Materials",
            industry="Specialty Chemicals",
            currency="INR",
            last_synced_at=now_utc,
            metadata_json={
                "quote": {"current_price": 2590.0, "market_cap": 176500e7, "trailing_pe": 29.5, "beta": 0.91},
                "peer_metrics": {
                    "_cached_at": now_ts,
                    "price": 2590.0,
                    "market_cap": 176500e7,
                    "net_debt": 72000e7,
                    "revenue": 138000e7,
                    "ebitda": 20500e7,
                    "ebitda_margin_pct": 14.86,
                    "pe_ratio": 29.5,
                    "ev_to_ebitda": 12.12,
                    "price_to_book": 1.95,
                    "roe_pct": 9.8,
                    "beta": 0.91,
                },
            },
        ),
        Company(
            id=7006,
            symbol="TCS.NS",
            ticker="TCS.NS",
            company_name="Tata Consultancy Services Limited",
            exchange="NSE",
            sector="Technology",
            industry="Information Technology Services",
            currency="INR",
            last_synced_at=now_utc,
            metadata_json={
                "quote": {"current_price": 3850.0, "market_cap": 1393000e7, "trailing_pe": 28.5, "beta": 0.78},
                "peer_metrics": {
                    "_cached_at": now_ts,
                    "price": 3850.0,
                    "market_cap": 1393000e7,
                    "net_debt": -38000e7,
                    "revenue": 252000e7,
                    "ebitda": 67000e7,
                    "ebitda_margin_pct": 26.59,
                    "pe_ratio": 28.5,
                    "ev_to_ebitda": 20.22,
                    "price_to_book": 14.2,
                    "roe_pct": 51.0,
                    "beta": 0.78,
                },
            },
        ),
    ]

    db.add_all([ap, infy] + peers)

    # Seed full 12Y ASIANPAINT (FY2015..FY2026) INCLUDING FY2022 + intentional legacy Screener edge cases:
    # - FY2015..FY2021 have COGS=None, CA=None, CL=None, and legacy total_liabilities==total_assets (must be repaired!)
    # - FY2026 matches exact reference numbers: EBIT = 5607.19 Cr, Net Income = 4325.35 Cr with Minority Interest!
    for yr in range(2015, 2027):
        idx = yr - 2015
        if yr < 2026:
            rev = (14000.0 + idx * 1900.0) * 1e7
            da = (350.0 + idx * 45.0) * 1e7
            ebitda = rev * 0.19
            ebit = ebitda - da
            int_exp = 140.0 * 1e7
            oth_inc = 380.0 * 1e7
            pbt = ebit + oth_inc - int_exp
            tax = pbt * 0.252
            pat = (pbt - tax) - (42.0 * 1e7 if yr >= 2023 else 0.0)
            eq = (6500.0 + idx * 1350.0) * 1e7
            debt = (900.0 + idx * 120.0) * 1e7
            ta = eq + debt + (4200.0 + idx * 350.0) * 1e7
            # Simulate legacy Screener bug for FY17-FY21 where total_liabilities copied total_assets
            tl = ta if yr <= 2021 else (ta - eq - (450e7 if yr >= 2023 else 0.0))
            metrics = {
                "fiscal_year": yr,
                "fiscal_period": f"FY{yr}",
                "statement_type": "annual_combined",
                "revenue": rev,
                "cost_of_revenue": (rev * 0.57) if yr >= 2023 else None,
                # Legacy dirty operating_expenses (total expenses incl D&A) to prove exporter strips D&A!
                "operating_expenses": rev - ebitda + da,
                "ebitda": ebitda,
                "depreciation_amortization": da,
                "operating_income": ebit,
                "other_income": oth_inc,
                "interest_expense": int_exp,
                "profit_before_tax": pbt,
                "tax_expense": tax,
                "net_income": pat,
                "eps": round(pat / (95.85 * 1e7), 2),
                "shares_outstanding": 95.85 * 1e7,
                "total_assets": ta,
                "share_capital": 95.92 * 1e7,
                "total_equity": eq,
                "total_liabilities": tl,
                "total_debt": debt,
                "minority_interest": 450e7 if yr >= 2023 else None,
                "net_ppe": ta * 0.34,
                "investments": ta * 0.12,
                "receivables": ta * 0.14,
                "inventory": ta * 0.18,
                "cash_and_equivalents": ta * 0.06,
                "current_assets": (ta * 0.45) if yr >= 2023 else None,
                "current_liabilities": (ta * 0.22) if yr >= 2023 else None,
                "operating_cash_flow": pat * 1.15,
                "capital_expenditure": rev * 0.035,
            }
        else:
            # Exact FY2026 ASIANPAINT benchmark figures
            rev = 35540.90 * 1e7
            cogs = 20119.49 * 1e7
            da = 950.00 * 1e7
            ebit = 5607.19 * 1e7
            ebitda = ebit + da
            oth_inc = 591.66 * 1e7
            int_exp = 195.41 * 1e7
            pbt = 6003.44 * 1e7
            tax = 1608.75 * 1e7
            pat = 4325.35 * 1e7  # Difference (69.34 Cr) = Minority Interest!
            eq = 21371.59 * 1e7
            nci = 643.39 * 1e7
            debt = 2400.00 * 1e7
            ta = 34534.49 * 1e7
            tl = ta - eq - nci
            metrics = {
                "fiscal_year": 2026,
                "fiscal_period": "FY2026",
                "statement_type": "annual_combined",
                "revenue": rev,
                "cost_of_revenue": cogs,
                "gross_profit": rev - cogs,
                "operating_expenses": (rev - cogs) - ebitda,
                "ebitda": ebitda,
                "depreciation_amortization": da,
                "operating_income": ebit,
                "other_income": oth_inc,
                "interest_expense": int_exp,
                "profit_before_tax": pbt,
                "tax_expense": tax,
                "net_income": pat,
                "eps": round(pat / (95.85 * 1e7), 2),
                "shares_outstanding": 95.85 * 1e7,
                "total_assets": ta,
                "share_capital": 95.92 * 1e7,
                "total_equity": eq,
                "minority_interest": nci,
                "total_liabilities": tl,
                "total_debt": debt,
                "net_ppe": 8200e7,
                "investments": 3500e7,
                "receivables": 4462.33 * 1e7,
                "inventory": 5743.69 * 1e7,
                "cash_and_equivalents": 1800.0 * 1e7,
                "current_assets": 20184.64 * 1e7,
                "current_liabilities": 9137.03 * 1e7,
                "operating_cash_flow": 6200.0 * 1e7,
                "capital_expenditure": 599.14 * 1e7,
            }

        db.add(FinancialPeriod(
            company_id=ap.id,
            fiscal_year=yr,
            fiscal_period=f"FY{yr}",
            statement_type="annual_combined",
            metrics_json=metrics,
        ))

    # Add Quarterly results for ASIANPAINT
    for q_idx, q_lbl in enumerate(["Q1 2025", "Q2 2025", "Q3 2025", "Q4 2025", "Q1 2026", "Q2 2026"]):
        db.add(FinancialPeriod(
            company_id=ap.id,
            fiscal_year=2025 if "2025" in q_lbl else 2026,
            fiscal_period=q_lbl,
            statement_type="quarterly",
            metrics_json={
                "fiscal_year": 2025 if "2025" in q_lbl else 2026,
                "fiscal_period": q_lbl,
                "statement_type": "quarterly",
                "revenue": (8500.0 + q_idx * 180.0) * 1e7,
                "operating_income": (1320.0 + q_idx * 45.0) * 1e7,
                "net_income": (1020.0 + q_idx * 35.0) * 1e7,
                "eps": round(10.6 + q_idx * 0.4, 2),
            },
        ))

    # Seed 12Y INFY.NS (FY2015..FY2026) including FY2022
    for yr in range(2015, 2027):
        idx = yr - 2015
        rev = (55000.0 + idx * 11000.0) * 1e7
        ebitda = rev * 0.24
        da = rev * 0.032
        ebit = ebitda - da
        pbt = ebit + 2800e7 - 400e7
        tax = pbt * 0.265
        pat = pbt - tax
        eq = (52000.0 + idx * 3800.0) * 1e7
        debt = 8500e7
        ta = eq + debt + (28000e7 + idx * 1400e7)
        db.add(FinancialPeriod(
            company_id=infy.id,
            fiscal_year=yr,
            fiscal_period=f"FY{yr}",
            statement_type="annual_combined",
            metrics_json={
                "fiscal_year": yr,
                "fiscal_period": f"FY{yr}",
                "statement_type": "annual_combined",
                "revenue": rev,
                "cost_of_revenue": (rev * 0.69) if yr >= 2022 else None,
                "operating_expenses": (rev * 0.31 - ebitda) if yr >= 2022 else (rev - ebitda),
                "ebitda": ebitda,
                "depreciation_amortization": da,
                "operating_income": ebit,
                "other_income": 2800e7,
                "interest_expense": 400e7,
                "profit_before_tax": pbt,
                "tax_expense": tax,
                "net_income": pat,
                "eps": round(pat / (415.0 * 1e7), 2),
                "shares_outstanding": 415.0 * 1e7,
                "total_assets": ta,
                "share_capital": 95.92 * 1e7,
                "total_equity": eq,
                "total_liabilities": ta - eq,
                "total_debt": debt,
                "net_ppe": 18000e7,
                "investments": 22000e7,
                "receivables": 30000e7,
                "cash_and_equivalents": 35000e7,
                "current_assets": 85000e7 if yr >= 2022 else None,
                "current_liabilities": 36000e7 if yr >= 2022 else None,
                "operating_cash_flow": pat * 1.12,
                "capital_expenditure": rev * 0.018,
            },
        ))

    db.commit()


def _audit_workbook(content_bytes: bytes):
    """Audits every formula, cached <v> value (data_only=True), text label, and Row 4 layout across all sheets."""
    wb = openpyxl.load_workbook(io.BytesIO(content_bytes), data_only=False)
    wb_cached = openpyxl.load_workbook(io.BytesIO(content_bytes), data_only=True)

    # Assert auto recalc flags enabled for desktop Excel edits
    assert wb.calculation.calcMode == "auto"
    assert wb.calculation.fullCalcOnLoad is True

    # Check exact 11 tabs exist
    for s in EXPECTED_TABS:
        assert s in wb.sheetnames, f"Missing institutional sheet: {s}"

    # Verify first data header row on HistoricalFS, Common Size, Ratio Analysis, and Forecast is Row 4 (not Row 14)
    for top_sh in ("HistoricalFS", "Common Size", "Ratio Analysis", "Forecast"):
        ws_top = wb[top_sh]
        assert ws_top["A4"].value is not None, f"{top_sh}!A4 header missing"
        assert ws_top["A3"].value is None and ws_top["C3"].value is None, f"{top_sh} Row 3 must remain empty spacer"
        assert ws_top.freeze_panes == "C5", f"{top_sh} freeze_panes should be C5, got {ws_top.freeze_panes}"

    # Assert NO plain-text label/note starts with '=' and no cell contains error strings
    for sh_name in wb.sheetnames:
        ws = wb[sh_name]
        for row in ws.iter_rows():
            for cell in row:
                v = cell.value
                if isinstance(v, str) and not v.startswith("="):
                    stripped = v.strip()
                    assert not stripped.startswith("="), f"Text cell starts with '=' at {sh_name}!{cell.coordinate}: {v!r}"
                    for bad in BAD_TOKENS:
                        assert bad not in v, f"Error token {bad} found in {sh_name}!{cell.coordinate}: {v!r}"

    # Evaluate every formula recursively via pure-Python evaluator AND verify 100% cached <v> values in data_only=True
    ev = ExcelFormulaEvaluator(wb)
    eval_count = 0
    cached_by_sheet = {s: 0 for s in EXPECTED_TABS}
    expected_non_empty_by_sheet = {s: 0 for s in EXPECTED_TABS}
    for sh_name in wb.sheetnames:
        ws = wb[sh_name]
        ws_c = wb_cached[sh_name]
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    res = ev.eval_cell(sh_name, cell.coordinate)
                    eval_count += 1
                    if isinstance(res, str):
                        for bad in BAD_TOKENS:
                            assert bad not in res, f"Formula evaluation error {bad} at {sh_name}!{cell.coordinate}: {cell.value} -> {res!r}"
                    c_val = ws_c[cell.coordinate].value
                    if res is not None and res != "":
                        expected_non_empty_by_sheet[sh_name] += 1
                        assert c_val is not None, f"Missing cached <v> in data_only=True at {sh_name}!{cell.coordinate} (formula {cell.value})"
                        cached_by_sheet[sh_name] += 1
                        if isinstance(res, (int, float)) and isinstance(c_val, (int, float)):
                            assert abs(float(res) - float(c_val)) < 1e-6
                        else:
                            assert c_val == res
    assert eval_count > 400
    for f_sh in ("Executive Summary", "HistoricalFS", "Common Size", "Ratio Analysis", "Forecast", "WACC", "Intrinsic Growth", "DCF", "Comps_Val"):
        assert cached_by_sheet[f_sh] > 0, f"Sheet {f_sh} has 0 cached <v> values!"
        assert cached_by_sheet[f_sh] == expected_non_empty_by_sheet[f_sh]

    # Optional LibreOffice soffice headless recalculation if installed on host
    soffice_bin = shutil.which("soffice")
    if soffice_bin:
        with tempfile.TemporaryDirectory() as td:
            in_p = os.path.join(td, "model.xlsx")
            with open(in_p, "wb") as f:
                f.write(content_bytes)
            subprocess.run([soffice_bin, "--headless", "--convert-to", "xlsx", "--outdir", td, in_p], check=True, timeout=60)
            wb_calc = openpyxl.load_workbook(in_p, data_only=True)
            for sh_name in wb_calc.sheetnames:
                for row in wb_calc[sh_name].iter_rows(values_only=True):
                    for val in row:
                        if isinstance(val, str):
                            for bad in BAD_TOKENS:
                                assert bad not in val, f"LibreOffice recalc error {bad} in {sh_name}: {val!r}"

    return wb, ev


def test_formula_injection_defense():
    assert sanitize_text("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert sanitize_text("+12345") == "'+12345"
    assert sanitize_text("-500") == "'-500"
    assert sanitize_text("@SUM(1,2)") == "'@SUM(1,2)"
    assert sanitize_text("Normal Text") == "Normal Text"
    assert sanitize_text(12345) == 12345
    assert sanitize_text(None) is None


def test_canonical_peer_name_includes_grasim():
    assert resolve_company_display_name("GRASIM.NS", "GRASIM.NS") == "Grasim Industries Limited"
    assert resolve_company_display_name("PIDILITIND.NS", "PIDILITIND.NS") == "Pidilite Industries Limited"


def test_excel_export_asianpaint_and_infy_full_reconciliation():
    """
    Validates GET /api/companies/{ticker}/export/excel for BOTH ASIANPAINT.NS and INFY.NS:
    - All 8 tabs present
    - Zero formula errors or circular references
    - Zero leading '=' plain-text labels
    - FY2022 populated (not blank)
    - FY2026 EBIT (5607.19 Cr) and Net Income (4325.35 Cr) reconcile identically
    - Total Liabilities != Total Assets in FY2017-FY2021 and Balance Check == 'OK'
    - Missing COGS stays blank (not 0 -> no 100% Gross Margin)
    - Peer table has full names ('Grasim Industries Limited') & >80% populated metrics
    """
    ownership_engine._OWNERSHIP_CACHE.clear()
    recommendation_engine._RECOMMENDATION_CACHE.clear()
    peer_engine._PEER_PAYLOAD_CACHE.clear()

    SessionLocal = _make_sqlite_db()
    db = SessionLocal()
    _seed_full_12y_models(db)

    def override_db():
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    class MockTicker:
        def __init__(self, sym):
            self.sym = sym

        @property
        def info(self):
            return {
                "longName": resolve_company_display_name(self.sym, self.sym),
                "currency": "INR",
                "currentPrice": 2586.40 if "ASIAN" in self.sym else 1750.0,
                "heldPercentInsiders": 0.5263 if "ASIAN" in self.sym else 0.147,
                "heldPercentInstitutions": 0.2738 if "ASIAN" in self.sym else 0.542,
                "recommendationKey": "hold",
            }

        @property
        def major_holders(self):
            return pd.DataFrame()

        @property
        def institutional_holders(self):
            return pd.DataFrame([{"Holder": "Life Insurance Corp", "Shares": 5000000, "pctHeld": 0.052, "Value": 1200e7}])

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
        def recommendations(self):
            return pd.DataFrame([{"strongBuy": 4, "buy": 12, "hold": 10, "sell": 3, "strongSell": 1}])

        def history(self, *a, **k):
            return pd.DataFrame()

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        with patch.object(ownership_engine.yf, "Ticker", side_effect=MockTicker), \
             patch.object(peer_engine, "_fetch_yfinance_peer_info", return_value={}):
            # 1. ASIANPAINT.NS via /export/excel
            r_ap = client.get("/api/companies/ASIANPAINT.NS/export/excel")
            assert r_ap.status_code == 200
            assert "FinSight_ASIANPAINT.NS_Financial_Model.xlsx" in r_ap.headers.get("content-disposition", "")
            wb_ap, ev_ap = _audit_workbook(r_ap.content)

            ws_data = wb_ap["Data Sheet"]
            ws_fs = wb_ap["HistoricalFS"]
            years_headers = [
                ev_ap.eval_cell("HistoricalFS", f"{get_column_letter(c)}4")
                for c in range(3, 15)
                if ws_data.cell(row=14, column=c).value and str(ws_data.cell(row=14, column=c).value).startswith("FY")
            ]
            assert len(years_headers) >= 10
            assert years_headers[0] == "FY2017" and years_headers[-1] == "FY2026"
            assert "FY2022" in years_headers
            fy22_col = get_column_letter(3 + years_headers.index("FY2022"))
            fy20_col = get_column_letter(3 + years_headers.index("FY2020"))
            fy26_col = get_column_letter(3 + years_headers.index("FY2026"))

            # FY2022 non-empty & Diluted Shares / EPS / Share Capital / Reserves populated in Data Sheet
            assert ev_ap.eval_cell("HistoricalFS", f"{fy22_col}6") > 0
            assert ws_data[f"{fy26_col}29"].value > 0  # Diluted Shares
            assert ws_data[f"{fy26_col}30"].value > 0  # Diluted EPS
            assert ws_data[f"{fy26_col}33"].value > 0  # Share Capital
            assert ws_data[f"{fy26_col}34"].value > 0  # Reserves & Surplus (= Equity - Share Capital)

            # FY2026 EBIT == 5607.19 Cr and Net Income == 4325.35 Cr (exact reconciliation, no double-subtracted D&A)
            assert abs(ev_ap.eval_cell("HistoricalFS", f"{fy26_col}15") - 5607.19) < 0.05
            assert abs(ev_ap.eval_cell("HistoricalFS", f"{fy26_col}22") - 4325.35) < 0.05

            # Missing COGS in FY2020 stays None on Data Sheet and blank "" on HistoricalFS (so Gross Margin stays "")
            assert ws_data[f"{fy20_col}17"].value is None
            assert ev_ap.eval_cell("HistoricalFS", f"{fy20_col}8") == ""
            assert ev_ap.eval_cell("HistoricalFS", f"{fy20_col}10") == ""

            # ALL years: Total Liabilities != Total Assets & Balance Check == OK (Row 47)
            for c_i in range(3, 3 + len(years_headers)):
                cl = get_column_letter(c_i)
                tot_liab = ev_ap.eval_cell("HistoricalFS", f"{cl}34")
                tot_assets = ev_ap.eval_cell("HistoricalFS", f"{cl}44")
                assert tot_liab != tot_assets, f"Total Liabilities copied Total Assets at {cl}"
                assert ev_ap.eval_cell("HistoricalFS", f"{cl}47") == "OK"

            # Current Ratio FY26 = CA / CL ~ 2.21x (within [1.5, 3.0])
            ws_rat = wb_ap["Ratio Analysis"]
            cr_row = next(r for r in range(1, ws_rat.max_row + 1) if ws_rat.cell(row=r, column=1).value == "Current Ratio (x)")
            fy26_cr = ev_ap.eval_cell("Ratio Analysis", f"{fy26_col}{cr_row}")
            assert 1.5 <= fy26_cr <= 3.0, f"Unexpected FY26 Current Ratio: {fy26_cr}"

            # DCF Row 11 uses incremental dNWC & Bear < Base < Bull
            ws_dcf = wb_ap["DCF"]
            assert "(Forecast!" in str(ws_dcf["C11"].value) and "*Assumptions!" in str(ws_dcf["C11"].value)
            dcf_bear = ev_ap.eval_cell("DCF", "C50")
            dcf_base = ev_ap.eval_cell("DCF", "C37")
            dcf_bull = ev_ap.eval_cell("DCF", "G46")
            assert dcf_bear < dcf_base < dcf_bull
            assert ev_ap.eval_cell("Executive Summary", "F7") == dcf_bear
            assert ev_ap.eval_cell("Executive Summary", "F8") == dcf_base
            assert ev_ap.eval_cell("Executive Summary", "F9") == dcf_bull

            # WACC Peer Betas zero "N/A"
            ws_wacc = wb_ap["WACC"]
            for r in range(6, 20):
                lbl_w = str(ws_wacc.cell(row=r, column=1).value or "")
                if lbl_w.startswith("Peer Median"):
                    med_beta = ev_ap.eval_cell("WACC", f"H{r}")
                    assert isinstance(med_beta, (int, float)) and med_beta > 0
                    break
                if ws_wacc.cell(row=r, column=7).value is not None:
                    assert ws_wacc.cell(row=r, column=7).value != "N/A"
                    assert ws_wacc.cell(row=r, column=8).value != "N/A"

            # Peer table populates full company names, >80% metrics, & numeric QUARTILEs (no "N/A")
            ws_comps = wb_ap["Comps_Val"]
            peer_names = [ws_comps.cell(row=r, column=1).value for r in range(6, 9)]
            assert "Grasim Industries Limited" in peer_names
            assert "GRASIM.NS" not in peer_names
            non_empty_metrics = 0
            total_metric_cells = 0
            for r in range(6, 9):
                for c_i in (3, 4, 11, 12, 13, 14, 15):  # Price, MCap, EV/EBITDA, P/E, P/B, ROE %, EBITDA Margin %
                    total_metric_cells += 1
                    res = ev_ap.eval_cell("Comps_Val", f"{get_column_letter(c_i)}{r}")
                    assert res != "N/A"
                    if isinstance(res, (int, float)):
                        non_empty_metrics += 1
            assert (non_empty_metrics / total_metric_cells) > 0.80

            r_75 = next(r for r in range(6, ws_comps.max_row + 1) if ws_comps.cell(row=r, column=1).value == "75th Percentile")
            r_25 = next(r for r in range(6, ws_comps.max_row + 1) if ws_comps.cell(row=r, column=1).value == "25th Percentile")
            assert isinstance(ev_ap.eval_cell("Comps_Val", f"L{r_75}"), float)
            assert isinstance(ev_ap.eval_cell("Comps_Val", f"L{r_25}"), float)

            # Quant Verdict, Row 35 Promoter % summary & Shareholding Summary on Executive Summary
            ws_exec = wb_ap["Executive Summary"]
            assert ws_exec["A29"].value == "4. QUANTITATIVE VERDICT & MODEL RATING"
            assert isinstance(ws_exec["B30"].value, (int, float))
            assert "Promoters " in str(ws_exec["C35"].value) and "N/A%" not in str(ws_exec["C35"].value)
            assert ws_exec["A37"].value == "5. SHAREHOLDING PATTERN SUMMARY"
            assert isinstance(ws_exec["B38"].value, (int, float))

            # 2. INFY.NS via /export/excel
            r_infy = client.get("/api/companies/INFY.NS/export/excel")
            assert r_infy.status_code == 200
            assert "FinSight_INFY.NS_Financial_Model.xlsx" in r_infy.headers.get("content-disposition", "")
            wb_infy, ev_infy = _audit_workbook(r_infy.content)
            assert wb_infy["Data Sheet"]["B5"].value == "Infosys Limited"
            assert wb_infy["Data Sheet"]["B6"].value == "INFY.NS"
            assert ev_infy.eval_cell("DCF", "C37") > 0

            # 3. Custom overrides via /export/xlsx alias
            r_ov = client.get("/api/companies/ASIANPAINT.NS/export/xlsx", params={
                "fcf_growth": 14.5,
                "wacc": 12.0,
                "terminal_growth": 4.5,
                "projection_years": 8,
            })
            assert r_ov.status_code == 200
            wb_ov, _ = _audit_workbook(r_ov.content)
            assert abs(wb_ov["Assumptions"]["C6"].value - 0.145) < 1e-4
    finally:
        app.dependency_overrides.clear()
        db.close()
