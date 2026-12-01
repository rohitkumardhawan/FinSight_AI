"""
FinSight AI — Phase 2 Tests: 10Y Historical Integrity, Statement Sync, & Accounting Reconciliation
==================================================================================================
Validates:
1. Screener 10Y parser (`historical_backfill.py`):
   - Recovers FY2017-FY2026 including FY2022
   - Fixes Total Liabilities == Total Assets bug (L + E == A)
   - Normalizes Bank P&L revenue (Interest Earned - Interest Expended + Other Income)
   - Never fabricates CapEx as 0.85 * D&A
2. `auto_fetcher.py` live merge & ordering:
   - Ignores all-null FY2022 Yahoo stub columns so Screener backfills FY2022 cleanly
   - Captures Minority Interest so Total Liabilities + Equity + Minority Interest == Total Assets
   - Sorts quarterly statements chronologically (Q1 -> Q2 -> Q3 -> Q4) without fabricating CapEx/CFF
3. `/api/companies/{symbol}/analysis` cached endpoint:
   - Deduplicates repeated periods and sorts quarters chronologically
   - Repairs legacy cached Screener records where total_liabilities == total_assets
   - Triggers missing FY2022 backfill when < 10 populated annual years exist
"""

import os
import sys
from datetime import datetime, timezone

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
from app.schemas.dataset import FinancialPeriodRecord
from app.services.auto_fetcher import fetch_company_data
from app.services.historical_backfill import fetch_screener_10y_periods


CORPORATE_SCREENER_HTML = """
<html><body>
<section id="profit-loss"><table>
<thead><tr><th></th><th>Mar 2017</th><th>Mar 2018</th><th>Mar 2022</th><th>Mar 2023</th></tr></thead>
<tbody>
<tr><td>Sales +</td><td>15000</td><td>16500</td><td>29101</td><td>34488</td></tr>
<tr><td>Expenses +</td><td>12000</td><td>13200</td><td>24300</td><td>28200</td></tr>
<tr><td>Operating Profit</td><td>3000</td><td>3300</td><td>4801</td><td>6288</td></tr>
<tr><td>OPM %</td><td>20%</td><td>20%</td><td>16%</td><td>18%</td></tr>
<tr><td>Other Income +</td><td>200</td><td>220</td><td>380</td><td>410</td></tr>
<tr><td>Interest</td><td>30</td><td>35</td><td>95</td><td>144</td></tr>
<tr><td>Depreciation</td><td>335</td><td>360</td><td>816</td><td>858</td></tr>
<tr><td>Profit before tax</td><td>2835</td><td>3125</td><td>4270</td><td>5696</td></tr>
<tr><td>Net Profit</td><td>1995</td><td>2098</td><td>3085</td><td>4195</td></tr>
<tr><td>EPS in Rs</td><td>20.80</td><td>21.87</td><td>32.16</td><td>43.73</td></tr>
</tbody></table></section>
<section id="balance-sheet"><table>
<thead><tr><th></th><th>Mar 2017</th><th>Mar 2018</th><th>Mar 2022</th><th>Mar 2023</th></tr></thead>
<tbody>
<tr><td>Equity Capital</td><td>96</td><td>96</td><td>96</td><td>96</td></tr>
<tr><td>Reserves</td><td>7508</td><td>8314</td><td>13716</td><td>15896</td></tr>
<tr><td>Borrowings +</td><td>560</td><td>533</td><td>1587</td><td>1933</td></tr>
<tr><td>Other Liabilities +</td><td>4241</td><td>4820</td><td>7560</td><td>7854</td></tr>
<tr><td>Total Liabilities</td><td>12405</td><td>13763</td><td>22959</td><td>25779</td></tr>
<tr><td>Fixed Assets +</td><td>3800</td><td>4100</td><td>5519</td><td>5770</td></tr>
<tr><td>Investments</td><td>2650</td><td>2140</td><td>3248</td><td>4262</td></tr>
<tr><td>Other Assets +</td><td>5955</td><td>7523</td><td>14192</td><td>15747</td></tr>
<tr><td>Total Assets</td><td>12405</td><td>13763</td><td>22959</td><td>25779</td></tr>
</tbody></table></section>
<section id="cash-flow"><table>
<thead><tr><th></th><th>Mar 2017</th><th>Mar 2018</th><th>Mar 2022</th><th>Mar 2023</th></tr></thead>
<tbody>
<tr><td>Cash from Operating Activity +</td><td>1527</td><td>2113</td><td>986</td><td>4193</td></tr>
<tr><td>Cash from Investing Activity +</td><td>-681</td><td>-1551</td><td>-317</td><td>-1270</td></tr>
<tr><td>Cash from Financing Activity +</td><td>-756</td><td>-1378</td><td>-1808</td><td>-2140</td></tr>
<tr><td>Net Cash Flow</td><td>90</td><td>-816</td><td>-1139</td><td>783</td></tr>
</tbody></table></section>
</body></html>
"""

BANK_SCREENER_HTML = """
<html><body>
<section id="profit-loss"><table>
<thead><tr><th></th><th>Mar 2022</th><th>Mar 2023</th></tr></thead>
<tbody>
<tr><td>Revenue</td><td>135936</td><td>170754</td></tr>
<tr><td>Interest</td><td>58584</td><td>77780</td></tr>
<tr><td>Expenses +</td><td>37442</td><td>47652</td></tr>
<tr><td>Financing Profit</td><td>39910</td><td>45322</td></tr>
<tr><td>Other Income +</td><td>31759</td><td>33912</td></tr>
<tr><td>Depreciation</td><td>1681</td><td>2242</td></tr>
<tr><td>Profit before tax</td><td>50873</td><td>61498</td></tr>
<tr><td>Net Profit</td><td>38053</td><td>45997</td></tr>
</tbody></table></section>
<section id="balance-sheet"><table>
<thead><tr><th></th><th>Mar 2022</th><th>Mar 2023</th></tr></thead>
<tbody>
<tr><td>Equity Capital</td><td>555</td><td>558</td></tr>
<tr><td>Reserves</td><td>246771</td><td>288880</td></tr>
<tr><td>Borrowings +</td><td>226966</td><td>256549</td></tr>
<tr><td>Other Liabilities +</td><td>1649178</td><td>1984445</td></tr>
<tr><td>Total Liabilities</td><td>2123470</td><td>2530432</td></tr>
<tr><td>Total Assets</td><td>2123470</td><td>2530432</td></tr>
</tbody></table></section>
</body></html>
"""


def test_screener_10y_fixes_fy2022_liabilities_capex_and_bank_revenue(monkeypatch):
    class _FakeResp:
        def __init__(self, text):
            self.status_code = 200
            self.text = text

    class _FakeClient:
        def __init__(self, html):
            self.html = html

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            return _FakeResp(self.html)

    monkeypatch.setattr("app.services.historical_backfill.httpx.Client", lambda **kw: _FakeClient(CORPORATE_SCREENER_HTML))
    corp_recs = fetch_screener_10y_periods("ASIANPAINT.NS")
    years = [r.fiscal_year for r in corp_recs]
    assert years == [2017, 2018, 2022, 2023]
    for r in corp_recs:
        # L + E == A exact reconciliation (never total_liabilities == total_assets!)
        assert abs((r.total_liabilities + r.total_equity) - r.total_assets) < 1e-2
        assert r.total_liabilities != r.total_assets
        # Never fabricate CapEx from depr * 0.85 when not reported cleanly
        assert r.capital_expenditure is None

    monkeypatch.setattr("app.services.historical_backfill.httpx.Client", lambda **kw: _FakeClient(BANK_SCREENER_HTML))
    bank_recs = fetch_screener_10y_periods("HDFCBANK.NS")
    assert len(bank_recs) == 2
    fy22 = bank_recs[0]
    # Net Banking Income = 135936 - 58584 + 31759 = 109111 Cr (not 135936 gross interest)
    assert abs((fy22.revenue / 1e7) - 109111.0) < 0.1
    assert abs((fy22.total_liabilities + fy22.total_equity) - fy22.total_assets) < 1e2


def test_auto_fetcher_backfills_null_fy2022_sorts_quarters_and_captures_minority_interest(monkeypatch):
    dt_2025 = pd.Timestamp("2025-03-31")
    dt_2024 = pd.Timestamp("2024-03-31")
    dt_2023 = pd.Timestamp("2023-03-31")
    dt_2022_null = pd.Timestamp("2022-03-31")  # Empty stub column Yahoo emits

    ann_inc = pd.DataFrame(
        {
            dt_2025: [900000e7, 150000e7, 80000e7],
            dt_2024: [850000e7, 140000e7, 74000e7],
            dt_2023: [800000e7, 130000e7, 68000e7],
            dt_2022_null: [float("nan"), float("nan"), float("nan")],
        },
        index=["Total Revenue", "Operating Income", "Net Income"],
    )
    ann_bs = pd.DataFrame(
        {
            dt_2025: [2178140e7, 1150000e7, 846304e7, 181836e7, 300000e7, 120000e7],
            dt_2024: [2000000e7, 1050000e7, 790000e7, 160000e7, 280000e7, 100000e7],
            dt_2023: [1850000e7, 980000e7, 730000e7, 140000e7, 260000e7, 90000e7],
            dt_2022_null: [float("nan")] * 6,
        },
        index=["Total Assets", "Total Liabilities Net Minority Interest", "Stockholders Equity", "Minority Interest", "Total Debt", "Cash And Cash Equivalents"],
    )
    ann_cf = pd.DataFrame(
        {
            dt_2025: [160000e7, -95000e7],
            dt_2024: [150000e7, -90000e7],
            dt_2023: [140000e7, -85000e7],
            dt_2022_null: [float("nan"), float("nan")],
        },
        index=["Operating Cash Flow", "Capital Expenditure"],
    )

    # Deliberately out-of-order quarterly columns (Q4 2025 before Q2 2025 etc.) and NO quarterly cash flow
    q_inc = pd.DataFrame(
        {
            pd.Timestamp("2025-12-31"): [235000e7, 21000e7, 2500e7],
            pd.Timestamp("2025-06-30"): [220000e7, 19000e7, 2300e7],
            pd.Timestamp("2025-09-30"): [228000e7, 20000e7, 2400e7],
            pd.Timestamp("2025-03-31"): [215000e7, 18500e7, 2200e7],
        },
        index=["Total Revenue", "Net Income", "Reconciled Depreciation"],
    )

    class _MockTicker:
        def __init__(self, sym):
            self.ticker = sym
            self.info = {
                "longName": "Reliance Industries Limited",
                "exchange": "NSI",
                "currency": "INR",
                "financialCurrency": "INR",
                "sector": "Energy",
                "industry": "Oil & Gas Refining & Marketing",
                "currentPrice": 1280.0,
                "marketCap": 1730000e7,
                "sharesOutstanding": 1353_200_0000,
            }
            self.fast_info = type("FI", (), {"last_price": 1280.0, "market_cap": 1730000e7, "currency": "INR", "exchange": "NSI"})()
            self.income_stmt = ann_inc
            self.balance_sheet = ann_bs
            self.cashflow = ann_cf
            self.quarterly_income_stmt = q_inc
            self.quarterly_balance_sheet = None
            self.quarterly_cashflow = None

        def history(self, **kw):
            return pd.DataFrame({"Close": [1200.0, 1280.0]}, index=pd.to_datetime(["2025-01-01", "2025-02-01"]))

    screener_10y = [
        FinancialPeriodRecord(fiscal_year=yr, fiscal_period=f"FY{yr}", statement_type="annual_combined", revenue=float(500000e7 + i * 35000e7), net_income=float(40000e7 + i * 3000e7), source="Screener.in 10Y (RELIANCE)")
        for i, yr in enumerate(range(2017, 2023))  # includes 2017..2022
    ]

    monkeypatch.setattr("app.services.auto_fetcher.yf.Ticker", lambda sym: _MockTicker(sym))
    monkeypatch.setattr("app.services.historical_backfill.fetch_screener_10y_periods", lambda sym: screener_10y)

    ds = fetch_company_data("RELIANCE.NS")
    annual = [p for p in ds.periods if p.statement_type != "quarterly"]
    quarterly = [p for p in ds.periods if p.statement_type == "quarterly"]

    # Must contain all years 2017..2025 with non-null FY2022 (null stub replaced by Screener!)
    assert [p.fiscal_year for p in annual] == list(range(2017, 2026))
    fy22 = next(p for p in annual if p.fiscal_year == 2022)
    assert fy22.revenue is not None and fy22.net_income is not None

    # FY2025 reconciles Total Liabilities + Stockholders Equity + Minority Interest == Total Assets
    fy25 = next(p for p in annual if p.fiscal_year == 2025)
    assert fy25.minority_interest == 181836e7
    assert abs((fy25.total_liabilities + fy25.total_equity + fy25.minority_interest) - fy25.total_assets) < 1.0

    # Quarters must be sorted strictly Q1 -> Q2 -> Q3 -> Q4 and NEVER fabricate OCF/CapEx/CFF
    assert [q.fiscal_period for q in quarterly] == ["Q1 2025", "Q2 2025", "Q3 2025", "Q4 2025"]
    for q in quarterly:
        assert q.operating_cash_flow is None
        assert q.capital_expenditure is None
        assert q.financing_cash_flow is None


def test_cached_analysis_dedupes_repairs_liabilities_and_sorts_chronologically(monkeypatch):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    SessionLocal = sessionmaker(bind=eng)
    db = SessionLocal()
    try:
        comp = Company(
            symbol="RELIANCE.NS",
            ticker="RELIANCE.NS",
            company_name="Reliance Industries Limited",
            exchange="NSE",
            sector="Energy",
            industry="Oil & Gas Refining & Marketing",
            currency="INR",
            last_synced_at=datetime.now(timezone.utc),
            metadata_json={"quote": {"current_price": 1280.0, "market_cap": 1730000e7}, "auto_insights": {}, "trends": {}, "scenarios": {}},
        )
        db.add(comp)
        db.commit()
        db.refresh(comp)

        # Broken legacy Screener row where total_liabilities == total_assets, null FY22 stub, duplicate FY25, unsorted quarters
        db.add_all([
            FinancialPeriod(company_id=comp.id, fiscal_year=2018, fiscal_period="FY2018", statement_type="annual_combined",
                            metrics_json={"fiscal_year": 2018, "fiscal_period": "FY2018", "statement_type": "annual_combined",
                                          "revenue": 400000e7, "net_income": 36000e7, "total_assets": 800000e7, "total_liabilities": 800000e7, "total_equity": 300000e7}),
            FinancialPeriod(company_id=comp.id, fiscal_year=2022, fiscal_period="FY2022", statement_type="annual_combined",
                            metrics_json={"fiscal_year": 2022, "fiscal_period": "FY2022", "statement_type": "annual_combined", "revenue": None}),
            FinancialPeriod(company_id=comp.id, fiscal_year=2025, fiscal_period="FY2025", statement_type="annual_combined",
                            metrics_json={"fiscal_year": 2025, "fiscal_period": "FY2025", "statement_type": "annual_combined", "revenue": 900000e7}),
            FinancialPeriod(company_id=comp.id, fiscal_year=2025, fiscal_period="FY2025", statement_type="annual_combined",
                            metrics_json={"fiscal_year": 2025, "fiscal_period": "FY2025", "statement_type": "annual_combined", "revenue": 900000e7, "net_income": 80000e7, "total_equity": 846304e7, "total_assets": 2178140e7}),
            FinancialPeriod(company_id=comp.id, fiscal_year=2025, fiscal_period="Q4 2025", statement_type="quarterly",
                            metrics_json={"fiscal_year": 2025, "fiscal_period": "Q4 2025", "statement_type": "quarterly", "revenue": 235000e7, "net_income": 21000e7}),
            FinancialPeriod(company_id=comp.id, fiscal_year=2025, fiscal_period="Q2 2025", statement_type="quarterly",
                            metrics_json={"fiscal_year": 2025, "fiscal_period": "Q2 2025", "statement_type": "quarterly", "revenue": 220000e7, "net_income": 19000e7}),
        ])
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr(
        "app.services.historical_backfill.fetch_screener_10y_periods",
        lambda sym: [
            FinancialPeriodRecord(fiscal_year=2022, fiscal_period="FY2022", statement_type="annual_combined", revenue=700000e7, net_income=60000e7, total_assets=1500000e7, total_equity=780000e7, total_liabilities=720000e7)
        ],
    )

    def _override_db():
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    from app.api.endpoints.companies import invalidate_company_caches
    invalidate_company_caches("RELIANCE.NS")
    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)
    try:
        resp = client.get("/api/companies/RELIANCE.NS/analysis")
        assert resp.status_code == 200
        periods = resp.json()["periods"]

        annual = [p for p in periods if p["statement_type"] != "quarterly"]
        quarterly = [p for p in periods if p["statement_type"] == "quarterly"]

        # Deduplicated FY2025 (richer copy kept) & FY2022 backfilled
        assert [p["fiscal_year"] for p in annual] == [2018, 2022, 2025]
        assert annual[1]["revenue"] == 700000e7
        assert annual[2]["net_income"] == 80000e7

        # Repaired legacy FY2018 Screener total_liabilities: 800000 - 300000 = 500000 (not 800000!)
        assert abs(annual[0]["total_liabilities"] - 500000e7) < 1e-2

        # Quarters ordered chronologically & never fabricated CapEx / CFF
        assert [q["fiscal_period"] for q in quarterly] == ["Q2 2025", "Q4 2025"]
        assert quarterly[0].get("capital_expenditure") is None
        assert quarterly[0].get("financing_cash_flow") is None
    finally:
        app.dependency_overrides.clear()
        invalidate_company_caches("RELIANCE.NS")
