import sys
import os
import io
from datetime import datetime, timezone
import openpyxl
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
from app.api.endpoints.companies import invalidate_company_caches


def _make_sqlite_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def test_csv_and_xlsx_preview_accepts_symbol_and_fy2025_period_formats():
    SessionLocal = _make_sqlite_db()
    db = SessionLocal()
    comp = Company(
        id=4001,
        symbol="ASIANPAINT.NS",
        ticker="ASIANPAINT.NS",
        company_name="Asian Paints Limited",
        exchange="NSE",
        currency="INR",
        sector="Basic Materials",
        industry="Specialty Chemicals",
        last_synced_at=datetime.now(timezone.utc),
    )
    db.add(comp)
    db.commit()
    db.close()

    def override_get_db():
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)

        # 1. Sample CSV Template attachment download check
        tpl_res = client.get("/api/statements/csv-template?type=combined")
        assert tpl_res.status_code == 200
        assert "attachment;" in tpl_res.headers.get("content-disposition", "").lower()
        assert "fiscal_year,fiscal_period" in tpl_res.text

        # 2. CSV preview by SYMBOL (no /companies/0/ 404) with "FY2025" & column aliases
        csv_payload = "year,period,sales,pat,total_assets,total_equity\n2025,FY2025,33800,3668,30371,19399\n2024,FY24,35494,5460,29000,18500\n"
        prev_res = client.post(
            "/api/companies/ASIANPAINT.NS/statements/csv-preview?default_statement_type=annual_combined",
            json={"csv_text": csv_payload, "default_statement_type": "annual_combined"},
        )
        assert prev_res.status_code == 200
        pj = prev_res.json()
        assert pj["success"] is True
        assert pj["company_id"] == 4001
        assert pj["valid_rows_count"] == 2
        assert pj["preview_rows"][0]["fiscal_year"] == 2025
        assert pj["preview_rows"][0]["fiscal_period"] == "FY"
        assert pj["preview_rows"][1]["fiscal_year"] == 2024

        # 3. Excel .xlsx workbook upload -> preview -> import -> calculated ratios
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["fiscal_year", "fiscal_period", "revenue", "cost_of_revenue", "gross_profit", "operating_income", "net_income", "total_assets", "current_assets", "total_liabilities", "current_liabilities", "total_equity"])
        ws.append([2026, "FY2026", 35540.90, 20119.49, 15421.41, 5607.19, 4325.35, 34534.49, 20184.64, 13162.90, 9137.03, 21371.59])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)

        xlsx_prev = client.post(
            "/api/companies/ASIANPAINT.NS/statements/csv-preview?default_statement_type=annual_combined",
            files={"file": ("asian_fy26.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert xlsx_prev.status_code == 200
        xp = xlsx_prev.json()
        assert xp["success"] is True
        assert xp["valid_rows_count"] == 1
        assert xp["preview_rows"][0]["fiscal_year"] == 2026
        assert xp["preview_rows"][0]["fiscal_period"] == "FY"

        imp_res = client.post(
            "/api/companies/ASIANPAINT.NS/statements/csv-import",
            json={"preview_rows": xp["preview_rows"], "overwrite_duplicates": True},
        )
        assert imp_res.status_code == 200
        ij = imp_res.json()
        assert ij["success"] is True
        assert ij["statements_inserted"] == 1
        assert ij["calculated_ratios"] == 1
    finally:
        app.dependency_overrides.clear()


def test_end_to_end_statements_ratios_exports_and_verdict_parity():
    SessionLocal = _make_sqlite_db()
    db = SessionLocal()
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()
    now_ts = now_utc.timestamp()

    ap = Company(
        id=4002,
        symbol="ASIANPAINT.NS",
        ticker="ASIANPAINT.NS",
        company_name="Asian Paints Limited",
        exchange="NSE",
        currency="INR",
        sector="Basic Materials",
        industry="Specialty Chemicals",
        data_source="yfinance",
        last_synced_at=now_utc,
        metadata_json={
            "quote": {
                "symbol": "ASIANPAINT.NS",
                "currency": "INR",
                "current_price": 2586.40,
                "market_cap": 247897.27 * 1e7,
                "shares_outstanding": 95.85 * 1e7,
                "trailing_pe": 57.34,
                "beta": 0.62,
                "sector": "Basic Materials",
                "industry": "Specialty Chemicals",
                "quote_updated_at": now_iso,
            },
            "auto_insights": {"kpis": [], "trends": {"headers": ["3 YEARS"], "metrics": {"ebitda_growth": []}}},
            "trends": {"headers": ["3 YEARS"], "metrics": {"ebitda_growth": []}},
        },
    )
    bp = Company(
        id=4003,
        symbol="BERGEPAINT.NS",
        ticker="BERGEPAINT.NS",
        company_name="Berger Paints India Limited",
        exchange="NSE",
        currency="INR",
        sector="Basic Materials",
        industry="Specialty Chemicals",
        last_synced_at=now_utc,
        metadata_json={
            "quote": {"current_price": 500.0, "market_cap": 58000e7, "trailing_pe": 48.0, "quote_updated_at": now_iso},
            "peer_metrics": {"_cached_at": now_ts, "price": 500.0, "market_cap": 58000e7, "pe_ratio": 48.0, "opm_pct": 14.5, "roe_pct": 21.0, "ev_to_ebitda": 31.0, "revenue": 11500e7, "ebitda": 1850e7, "net_debt": 500e7},
        },
    )
    db.add_all([ap, bp])
    for yr in range(2017, 2027):
        rev = (16000 + (yr - 2017) * 2170) * 1e7
        ebit = rev * 0.16
        da = rev * 0.035
        ebitda = ebit + da
        ni = rev * 0.1217
        eq = (9000 + (yr - 2017) * 1370) * 1e7
        debt = 3928.93 * 1e7
        cash = 672.83 * 1e7
        ca = 20184.64 * 1e7
        cl = 9137.03 * 1e7
        ta = eq + cl + (debt - cl * 0.2)
        db.add(FinancialPeriod(
            company_id=4002,
            fiscal_year=yr,
            fiscal_period=f"FY{yr}",
            statement_type="annual_combined",
            metrics_json={
                "fiscal_year": yr,
                "fiscal_period": f"FY{yr}",
                "statement_type": "annual_combined",
                "revenue": rev,
                "cost_of_revenue": rev * 0.566,
                "gross_profit": rev * 0.434,
                "operating_income": ebit,
                "ebit": ebit,
                "depreciation_amortization": da,
                "ebitda": ebitda,
                "interest_expense": 195.41 * 1e7,
                "profit_before_tax": ebit - 195.41 * 1e7,
                "tax_expense": rev * 0.03,
                "net_income": ni,
                "eps": round(ni / (95.85 * 1e7), 2),
                "total_assets": ta,
                "current_assets": ca,
                "cash_and_equivalents": cash,
                "receivables": 4462.33 * 1e7,
                "inventory": 5743.69 * 1e7,
                "total_liabilities": ta - eq,
                "current_liabilities": cl,
                "total_debt": debt,
                "total_equity": eq,
                "operating_cash_flow": 6200 * 1e7,
                "capital_expenditure": 600 * 1e7,
                "free_cash_flow": 5600 * 1e7,
                "share_price": 2586.40,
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
    invalidate_company_caches("ASIANPAINT.NS")
    try:
        client = TestClient(app)
        an = client.get("/api/companies/ASIANPAINT.NS/analysis")
        rat = client.get("/api/companies/ASIANPAINT.NS/ratios")
        dcf = client.get("/api/companies/ASIANPAINT.NS/dcf")
        rec = client.get("/api/companies/ASIANPAINT.NS/recommendation")
        xl = client.get("/api/companies/ASIANPAINT.NS/export/xlsx")
        csv_r = client.get("/api/companies/ASIANPAINT.NS/export/csv")
        pdf = client.get("/api/companies/ASIANPAINT.NS/report/pdf")

        assert an.status_code == 200
        assert rat.status_code == 200
        assert dcf.status_code == 200
        assert rec.status_code == 200
        assert xl.status_code == 200
        assert csv_r.status_code == 200
        assert pdf.status_code == 200

        # Fair value parity + continuous 10Y annual history + PDF binary check + XLSX binary check
        assert an.json()["overview_verdict"]["dcf_intrinsic_value"] == dcf.json()["intrinsic_value"] == rec.json()["dcf_intrinsic_value"]
        annual_p = [p for p in an.json()["periods"] if p.get("statement_type") != "quarterly"]
        assert len(annual_p) == 10
        assert [p["fiscal_year"] for p in annual_p] == list(range(2017, 2027))
        ratios_list = rat.json()
        assert isinstance(ratios_list, list) and len(ratios_list) == 10
        assert ratios_list[-1]["interest_coverage"] is not None
        assert xl.content[:2] == b"PK"
        assert pdf.content[:4] == b"%PDF"
        assert "Period,Statement_Type,Fiscal_Year,Currency,Revenue_Sales_Cr" in csv_r.text
    finally:
        app.dependency_overrides.clear()
        invalidate_company_caches("ASIANPAINT.NS")
