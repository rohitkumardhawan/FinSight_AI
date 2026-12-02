"""
FinSight AI — Phase 1 Critical Financial Integrity Tests (Self-Contained / Offline-Safe)
========================================================================================
Validates all Phase 1 fixes without requiring Neon DNS or live market mutations:
1. Excel Financial Model Repair (`excel_exporter.py` + `peer_engine.py`)
   - Data Sheet cell offsets ($B$8 Price, $B$9 Shares in Cr, $B$10 Market Cap Cr, Row 38 label)
   - Dynamic latest-year links across DCF, Forecast, Comps_Val, Intrinsic Growth
   - Executive Summary cell links & real risk pillar score alignment
   - Real peer data & "N/A" handling (zero fabricated fallback numbers)
   - Full recursive formula evaluation across all 11 sheets (zero #VALUE!/#REF!/#NAME?/#DIV/0!)
2. Research Reports & PDF Correction (`report_generator.py`)
   - Removal of hardcoded 24.50% ROE, opm_std_dev/15% OPM, fake 25x/0.1x defaults
   - Never describing 0.00x or low interest coverage as "robust"
   - Bank-specific metrics for HDFCBANK.NS vs corporate metrics for industrial companies
   - Unified recommendation alignment with recommendation_engine.py
3. Invalid Ticker DB Protection (`auto_fetcher.py`, `companies.py`, `peer_engine.py`, `ownership_engine.py`)
   - HTTP 404 on nonexistent/invalid symbols across /analysis, /peers, /ownership, /recommendation, /dcf, /export/xlsx, /report/preview
   - Zero Company / FinancialPeriod rows persisted on invalid ticker lookups
   - Non-destructive audit_junk_companies.py script produces backup JSON & report cleanly
"""

import io
import math
import os
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import openpyxl
import pytest
from fastapi.testclient import TestClient
from openpyxl.utils import column_index_from_string, get_column_letter
from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.services.excel_exporter import generate_financial_model_xlsx
from app.services.ownership_engine import _OWNERSHIP_CACHE
from app.services.peer_engine import _PEER_PAYLOAD_CACHE
from app.services.recommendation_engine import _RECOMMENDATION_CACHE, calculate_recommendation
from app.services.report_generator import generate_pdf_report, get_report_preview_data


# -----------------------------------------------------------------------------
# Pure-Python Recursive Excel Formula Evaluator for Workbook Verification
# -----------------------------------------------------------------------------
class ExcelFormulaEvaluator:
    def __init__(self, wb: openpyxl.Workbook):
        self.wb = wb
        self.cache: Dict[tuple[str, str], Any] = {}
        self.visiting: set[tuple[str, str]] = set()

    def eval_cell(self, sheet: str, coord: str) -> Any:
        coord_clean = coord.replace("$", "").upper()
        key = (sheet, coord_clean)
        if key in self.cache:
            return self.cache[key]
        if key in self.visiting:
            raise ValueError(f"Circular reference detected at {sheet}!{coord_clean}")
        self.visiting.add(key)
        try:
            ws = self.wb[sheet]
            val = ws[coord_clean].value
            if isinstance(val, str) and val.startswith("="):
                res = self._eval_expr(val[1:].strip(), sheet)
            else:
                res = val
            self.cache[key] = res
            return res
        finally:
            self.visiting.discard(key)

    def _expand_range(self, rng_expr: str, default_sheet: str) -> List[Any]:
        if "!" in rng_expr:
            sh, ref = rng_expr.split("!", 1)
            sh = sh.strip("'")
        else:
            sh, ref = default_sheet, rng_expr
        start_c, end_c = ref.replace("$", "").split(":")
        m1 = re.match(r"([A-Z]+)(\d+)", start_c)
        m2 = re.match(r"([A-Z]+)(\d+)", end_c)
        c1, r1 = column_index_from_string(m1.group(1)), int(m1.group(2))
        c2, r2 = column_index_from_string(m2.group(1)), int(m2.group(2))
        vals = []
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                vals.append(self.eval_cell(sh, f"{get_column_letter(c)}{r}"))
        return vals

    def _split_args(self, args_str: str) -> List[str]:
        parts, cur, depth, in_q = [], [], 0, False
        for ch in args_str:
            if ch == '"':
                in_q = not in_q
                cur.append(ch)
            elif not in_q:
                if ch == "(":
                    depth += 1
                    cur.append(ch)
                elif ch == ")":
                    depth -= 1
                    cur.append(ch)
                elif ch == "," and depth == 0:
                    parts.append("".join(cur).strip())
                    cur = []
                else:
                    cur.append(ch)
            else:
                cur.append(ch)
        if cur:
            parts.append("".join(cur).strip())
        return parts

    def _to_num(self, v: Any) -> float:
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        if isinstance(v, (int, float)):
            return float(v)
        raise ValueError(f"#VALUE! cannot coerce {v!r} to number")

    def _eval_expr(self, expr: str, sheet: str) -> Any:
        # Handle string literal
        if expr.startswith('"') and expr.endswith('"') and expr.count('"') == 2:
            return expr[1:-1]

        # Iteratively resolve innermost or top-level function calls
        def _eval_func(name: str, raw_args: str) -> Any:
            args = self._split_args(raw_args)
            name_u = name.upper()
            if name_u == "IF":
                cond = self._eval_expr(args[0], sheet)
                return self._eval_expr(args[1], sheet) if cond else (self._eval_expr(args[2], sheet) if len(args) > 2 else False)
            if name_u == "AND":
                return all(bool(self._eval_expr(a, sheet)) for a in args)
            if name_u == "ISNUMBER":
                arg_clean = args[0].strip()
                m_xr = re.fullmatch(r"('[^']+'|[A-Za-z0-9_]+)!(\$?[A-Z]{1,3}\$?\d+)", arg_clean)
                m_lc = re.fullmatch(r"\$?[A-Z]{1,3}\$?\d+", arg_clean)
                if m_xr:
                    v = self.eval_cell(m_xr.group(1).strip("'"), m_xr.group(2))
                elif m_lc:
                    v = self.eval_cell(sheet, arg_clean)
                else:
                    v = self._eval_expr(arg_clean, sheet)
                return isinstance(v, (int, float)) and not isinstance(v, bool)
            if name_u == "IFERROR":
                try:
                    return self._eval_expr(args[0], sheet)
                except Exception:
                    return self._eval_expr(args[1], sheet)
            if name_u == "ABS":
                return abs(self._to_num(self._eval_expr(args[0], sheet)))
            if name_u == "SUM":
                total = 0.0
                for a in args:
                    vals = self._expand_range(a, sheet) if ":" in a else [self._eval_expr(a, sheet)]
                    for v in vals:
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            total += float(v)
                return total
            if name_u in ("MEDIAN", "MIN", "MAX", "AVERAGE", "PERCENTILE.INC", "QUARTILE"):
                nums = []
                target = self._expand_range(args[0], sheet) if ":" in args[0] else [self._eval_expr(a, sheet) for a in args]
                for v in target:
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        nums.append(float(v))
                if not nums:
                    raise ValueError("#NUM! empty numeric sequence")
                nums.sort()
                if name_u == "MEDIAN":
                    return statistics.median(nums)
                if name_u == "MIN":
                    return min(nums)
                if name_u == "MAX":
                    return max(nums)
                if name_u == "AVERAGE":
                    return sum(nums) / len(nums)
                k = float(self._eval_expr(args[1], sheet))
                if name_u == "QUARTILE":
                    k = k / 4.0
                pos = k * (len(nums) - 1)
                lo = int(math.floor(pos))
                hi = int(math.ceil(pos))
                return nums[lo] + (nums[hi] - nums[lo]) * (pos - lo)
            if name_u == "AVERAGEIF":
                vals = self._expand_range(args[0], sheet)
                crit = str(self._eval_expr(args[1], sheet))
                nums = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool) and (crit != "<>0" or v != 0)]
                if not nums:
                    raise ValueError("#DIV/0!")
                return sum(nums) / len(nums)
            raise ValueError(f"#NAME? unsupported function {name}")

        # Walk string and resolve top-level or nested functions cleanly
        s = expr.replace("^", "**")
        # Evaluate top-level function expressions if the whole expression is FUNC(...)
        m_top = re.match(r"^([A-Z][A-Z0-9_.]*)\((.*)\)$", s, flags=re.IGNORECASE | re.DOTALL)
        if m_top:
            # verify paren matching spans to end
            depth, matched_end = 0, -1
            in_q = False
            start_p = m_top.start(2) - 1
            for idx in range(start_p, len(s)):
                if s[idx] == '"':
                    in_q = not in_q
                elif not in_q:
                    if s[idx] == "(":
                        depth += 1
                    elif s[idx] == ")":
                        depth -= 1
                        if depth == 0:
                            matched_end = idx
                            break
            if matched_end == len(s) - 1:
                return _eval_func(m_top.group(1), m_top.group(2))

        # Replace inline function calls bottom-up
        func_pat = re.compile(r"([A-Z][A-Z0-9_.]*)\(([^()]*)\)", flags=re.IGNORECASE)
        while True:
            m = func_pat.search(s)
            if not m:
                break
            val = _eval_func(m.group(1), m.group(2))
            rep = f'"{val}"' if isinstance(val, str) else repr(val)
            s = s[: m.start()] + rep + s[m.end() :]

        # Replace cross-sheet refs ('Sheet Name'!$B$8 or Sheet!$C$11)
        def _repl_xref(m):
            sh = m.group(1).strip("'")
            ref = m.group(2)
            v = self.eval_cell(sh, ref)
            return f'"{v}"' if isinstance(v, str) else (repr(float(v)) if v is not None else "0.0")

        s = re.sub(r"('[^']+'|[A-Za-z0-9_]+)!(\$?[A-Z]{1,3}\$?\d+)", _repl_xref, s)

        # Replace same-sheet cell refs ($C$36, B8, etc.), ignoring text inside double quotes
        def _repl_local(m):
            full = m.group(0)
            if full.startswith('"'):
                return full
            v = self.eval_cell(sheet, full)
            return f'"{v}"' if isinstance(v, str) else (repr(float(v)) if v is not None else "0.0")

        s = re.sub(r'"[^"]*"|\$?[A-Z]{1,3}\$?\d+\b', _repl_local, s)

        # Replace Excel comparison operators outside quotes cleanly
        def _conv_ops(code: str) -> str:
            out, in_q = [], False
            i = 0
            while i < len(code):
                ch = code[i]
                if ch == '"':
                    in_q = not in_q
                    out.append(ch)
                    i += 1
                elif not in_q and code[i : i + 2] == "<>":
                    out.append("!=")
                    i += 2
                elif not in_q and ch == "=" and (i == 0 or code[i - 1] not in "<>!"):
                    out.append("==")
                    i += 1
                else:
                    out.append(ch)
                    i += 1
            return "".join(out)

        s_py = _conv_ops(s)
        try:
            res = eval(s_py, {"__builtins__": {}}, {})
            if isinstance(res, float) and (math.isnan(res) or math.isinf(res)):
                raise ValueError("#NUM! NaN/Inf")
            return res
        except ZeroDivisionError:
            raise ValueError("#DIV/0!")
        except TypeError as te:
            raise ValueError(f"#VALUE! {te} in {expr!r} -> {s_py!r}")


# -----------------------------------------------------------------------------
# SQLite Fixture Helpers
# -----------------------------------------------------------------------------
def _make_test_db():
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    SessionLocal = sessionmaker(bind=eng)
    return eng, SessionLocal


def _seed_sample_companies(db) -> Dict[str, Company]:
    # 1. ASIANPAINT.NS with 9 annual years (simulates missing FY2022) + real peers
    ap_shares = 959_197_790
    ap_price = 2350.0
    ap = Company(
        symbol="ASIANPAINT.NS",
        ticker="ASIANPAINT.NS",
        company_name="Asian Paints Limited",
        exchange="NSE",
        sector="Basic Materials",
        industry="Specialty Chemicals",
        currency="INR",
        last_synced_at=datetime.now(timezone.utc),
        metadata_json={
            "quote": {
                "current_price": ap_price,
                "shares_outstanding": ap_shares,
                "market_cap": ap_price * ap_shares,
                "trailing_pe": 48.2,
                "beta": 0.72,
            }
        },
    )
    peer1 = Company(
        symbol="BERGEPAINT.NS",
        ticker="BERGEPAINT.NS",
        company_name="Berger Paints India Limited",
        exchange="NSE",
        sector="Basic Materials",
        industry="Specialty Chemicals",
        currency="INR",
        last_synced_at=datetime.now(timezone.utc),
        metadata_json={"quote": {"current_price": 495.0, "market_cap": 57700e7, "trailing_pe": 49.0, "beta": 0.75}},
    )
    peer2 = Company(
        symbol="PIDILITIND.NS",
        ticker="PIDILITIND.NS",
        company_name="Pidilite Industries Limited",
        exchange="NSE",
        sector="Basic Materials",
        industry="Specialty Chemicals",
        currency="INR",
        last_synced_at=datetime.now(timezone.utc),
        metadata_json={"quote": {"current_price": 3020.0, "market_cap": 153600e7, "trailing_pe": 74.0, "beta": 0.68}},
    )
    # 2. HDFCBANK.NS (banking company: no corporate OPM, no corporate D/E / interest coverage)
    hdfc = Company(
        symbol="HDFCBANK.NS",
        ticker="HDFCBANK.NS",
        company_name="HDFC Bank Limited",
        exchange="NSE",
        sector="Financial Services",
        industry="Banks - Regional",
        currency="INR",
        last_synced_at=datetime.now(timezone.utc),
        metadata_json={
            "quote": {
                "current_price": 1720.0,
                "shares_outstanding": 762_000_0000,
                "market_cap": 1310640e7,
                "trailing_pe": 19.2,
                "priceToBook": 2.65,
            }
        },
    )
    # 3. 20MICRONS.NS (small-cap with only 4 years + 0.0x interest coverage stress case)
    microns = Company(
        symbol="20MICRONS.NS",
        ticker="20MICRONS.NS",
        company_name="20 Microns Limited",
        exchange="NSE",
        sector="Basic Materials",
        industry="Other Industrial Metals & Mining",
        currency="INR",
        last_synced_at=datetime.now(timezone.utc),
        metadata_json={
            "quote": {
                "current_price": 215.0,
                "shares_outstanding": 35_286_502,
                "market_cap": 215.0 * 35_286_502,
                "trailing_pe": 13.8,
            }
        },
    )

    db.add_all([ap, peer1, peer2, hdfc, microns])
    db.commit()
    for c in (ap, peer1, peer2, hdfc, microns):
        db.refresh(c)

    # 9 years for ASIANPAINT (2017..2025 excluding 2022)
    ap_years = [2017, 2018, 2019, 2020, 2021, 2023, 2024, 2025, 2026]
    for i, yr in enumerate(ap_years):
        rev = 15000e7 * (1.10 ** i)
        ebitda = rev * 0.19
        depr = rev * 0.03
        ebit = ebitda - depr
        ni = rev * 0.13
        db.add(
            FinancialPeriod(
                company_id=ap.id,
                fiscal_year=yr,
                fiscal_period=f"FY{yr}",
                statement_type="annual_combined",
                metrics_json={
                    "fiscal_year": yr,
                    "fiscal_period": f"FY{yr}",
                    "revenue": rev,
                    "cost_of_revenue": rev * 0.58,
                    "operating_expenses": rev * 0.23,
                    "ebitda": ebitda,
                    "depreciation_amortization": depr,
                    "operating_income": ebit,
                    "interest_expense": rev * 0.004,
                    "profit_before_tax": ebit - rev * 0.004,
                    "tax_expense": (ebit - rev * 0.004) * 0.25,
                    "net_income": ni,
                    "eps": ni / ap_shares,
                    "shares_outstanding": ap_shares,
                    "total_equity": 16000e7 * (1.08 ** i),
                    "total_debt": 900e7 + i * 50e7,
                    "other_liabilities": 9000e7 * (1.08 ** i) - (900e7 + i * 50e7),
                    "total_liabilities": 9000e7 * (1.08 ** i),
                    "net_ppe": 8500e7 * (1.08 ** i),
                    "receivables": 3200e7 * (1.08 ** i),
                    "inventory": 4500e7 * (1.08 ** i),
                    "cash_and_equivalents": 1800e7 + i * 250e7,
                    "other_assets": 25000e7 * (1.08 ** i) - (8500e7 + 3200e7 + 4500e7) * (1.08 ** i) - (1800e7 + i * 250e7),
                    "total_assets": 25000e7 * (1.08 ** i),
                    "operating_cash_flow": ni * 1.15,
                    "capital_expenditure": rev * 0.04,
                    "free_cash_flow": ni * 1.15 - rev * 0.04,
                },
            )
        )

    # Peer financials (no dummy values!)
    for pcomp, rev0, debt0, cash0 in [(peer1, 11200e7, 1100e7, 450e7), (peer2, 12800e7, 250e7, 900e7)]:
        db.add(
            FinancialPeriod(
                company_id=pcomp.id,
                fiscal_year=2025,
                fiscal_period="FY2025",
                statement_type="annual_combined",
                metrics_json={
                    "revenue": rev0,
                    "ebitda": rev0 * 0.20,
                    "operating_income": rev0 * 0.17,
                    "net_income": rev0 * 0.13,
                    "total_equity": 9000e7,
                    "total_debt": debt0,
                    "cash_and_equivalents": cash0,
                },
            )
        )

    # HDFCBANK 6 years
    for i, yr in enumerate([2021, 2022, 2023, 2024, 2025, 2026]):
        rev = 140000e7 * (1.14 ** i)
        ni = 31000e7 * (1.16 ** i)
        eq = 220000e7 * (1.15 ** i)
        db.add(
            FinancialPeriod(
                company_id=hdfc.id,
                fiscal_year=yr,
                fiscal_period=f"FY{yr}",
                statement_type="annual_combined",
                metrics_json={
                    "fiscal_year": yr,
                    "fiscal_period": f"FY{yr}",
                    "revenue": rev,
                    "profit_before_tax": ni / 0.75,
                    "tax_expense": (ni / 0.75) * 0.25,
                    "net_income": ni,
                    "eps": ni / 762_000_0000,
                    "total_equity": eq,
                    "total_assets": eq * 8.2,
                    "operating_cash_flow": ni * 1.1,
                    "free_cash_flow": ni * 1.0,
                },
            )
        )

    # 20MICRONS 4 years with missing OPM and high interest expense/low coverage
    for i, yr in enumerate([2023, 2024, 2025, 2026]):
        rev = 680e7 * (1.07 ** i)
        ni = 48e7 * (1.06 ** i)
        db.add(
            FinancialPeriod(
                company_id=microns.id,
                fiscal_year=yr,
                fiscal_period=f"FY{yr}",
                statement_type="annual_combined",
                metrics_json={
                    "fiscal_year": yr,
                    "fiscal_period": f"FY{yr}",
                    "revenue": rev,
                    "operating_income": 15e7,
                    "interest_expense": 25e7,  # Interest coverage = 0.60x (< 1.5x!)
                    "net_income": ni,
                    "total_equity": 340e7,
                    "total_debt": 120e7,
                    "cash_and_equivalents": 45e7,
                    "total_assets": 620e7,
                    "operating_cash_flow": 55e7,
                    "capital_expenditure": 18e7,
                    "free_cash_flow": 37e7,
                    "shares_outstanding": 35_286_502,
                },
            )
        )

    db.commit()
    return {"ASIANPAINT": ap, "HDFCBANK": hdfc, "20MICRONS": microns}


# -----------------------------------------------------------------------------
# 1. EXCEL MODEL INTEGRITY & FORMULA EVALUATION TESTS
# -----------------------------------------------------------------------------
def test_excel_model_formulas_and_references_evaluate_cleanly():
    _PEER_PAYLOAD_CACHE.clear()
    _, SessionLocal = _make_test_db()
    db = SessionLocal()
    try:
        companies = _seed_sample_companies(db)
        ap = companies["ASIANPAINT"]
        periods = db.query(FinancialPeriod).filter(FinancialPeriod.company_id == ap.id).order_by(FinancialPeriod.fiscal_year.asc()).all()

        buf = generate_financial_model_xlsx(ap, periods, db)
        wb = openpyxl.load_workbook(buf, data_only=False)

        assert wb.sheetnames == [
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
        for nm in ("SharePrice", "DilutedSharesCr", "MarketCapCr", "LatestCash", "LatestDebt", "FinalWACC", "DCFIntrinsicValue"):
            assert nm in wb.defined_names

        # Check Row 38 label on Data Sheet & Shares in Cr (95.92 Cr, NOT 959197790!)
        assert wb["Data Sheet"]["A38"].value == "Total Liabilities"
        assert abs(wb["Data Sheet"]["B9"].value - 95.92) < 0.05
        assert abs(wb["Data Sheet"]["B8"].value - 2350.0) < 0.01

        # 9 historical periods -> C..K on Data Sheet / HistoricalFS / Forecast, Forecast projects in L..P!
        ws_dcf = wb["DCF"]
        def _dcf_row(prefix: str) -> int:
            return next(r for r in range(1, ws_dcf.max_row + 1) if str(ws_dcf.cell(row=r, column=1).value or "").startswith(prefix))

        r_ebit = _dcf_row("Operating Profit (EBIT)")
        r_ev = _dcf_row("ENTERPRISE VALUE")
        r_cash = _dcf_row("(+) Cash & Cash Equivalents")
        r_debt = _dcf_row("(-) Total Debt")
        r_nd = _dcf_row("(-) Net Debt")
        r_eq = _dcf_row("IMPLIED EQUITY VALUE")
        r_sh = _dcf_row("Diluted Shares Outstanding")
        r_iv = _dcf_row("INTRINSIC VALUE PER SHARE")
        r_px = _dcf_row("Current Market Share Price")

        assert ws_dcf[f"C{r_ebit}"].value == "=Forecast!L10"
        assert ws_dcf[f"C{r_cash}"].value == "='Data Sheet'!K44"  # Latest FY2026 cash
        assert ws_dcf[f"C{r_debt}"].value == "='Data Sheet'!K36"  # Latest FY2026 debt
        assert ws_dcf[f"C{r_sh}"].value == "='Data Sheet'!$B$9"
        assert ws_dcf[f"C{r_px}"].value == "='Data Sheet'!$B$8"
        assert wb["Executive Summary"]["B18"].value == "='Data Sheet'!$B$8"
        assert wb["Executive Summary"]["B6"].value == "='Data Sheet'!$B$9"

        # Evaluate EVERY formula cell across all 11 tabs with zero errors + verify cached <v> tags
        wb_cached = openpyxl.load_workbook(io.BytesIO(buf.getvalue()), data_only=True)
        ev = ExcelFormulaEvaluator(wb)
        eval_count = 0
        for sh_name in wb.sheetnames:
            ws = wb[sh_name]
            ws_c = wb_cached[sh_name]
            for row in ws.iter_rows():
                for cell in row:
                    if isinstance(cell.value, str) and not cell.value.startswith("="):
                        assert not cell.value.strip().startswith("="), f"Plain text starts with '=' at {sh_name}!{cell.coordinate}"
                    if isinstance(cell.value, str) and cell.value.startswith("="):
                        res = ev.eval_cell(sh_name, cell.coordinate)
                        eval_count += 1
                        if res is not None and res != "":
                            assert ws_c[cell.coordinate].value is not None, f"Missing cached <v> at {sh_name}!{cell.coordinate}"
                        if isinstance(res, str):
                            for bad in ("Err:522", "Err:509", "Err:508", "#VALUE!", "#REF!", "#NAME?", "#DIV/0!", "#NUM!", "#N/A"):
                                assert bad not in res, f"Formula error {bad} at {sh_name}!{cell.coordinate}: {cell.value}"
        assert eval_count > 400

        # Independently verify DCF Equity Bridge math inside Excel
        ev_val = ev.eval_cell("DCF", f"C{r_ev}")
        cash_val = ev.eval_cell("DCF", f"C{r_cash}")
        debt_val = ev.eval_cell("DCF", f"C{r_debt}")
        net_debt = ev.eval_cell("DCF", f"C{r_nd}")
        eq_val = ev.eval_cell("DCF", f"C{r_eq}")
        shares_val = ev.eval_cell("DCF", f"C{r_sh}")
        iv_share = ev.eval_cell("DCF", f"C{r_iv}")
        assert abs(net_debt - (debt_val - cash_val)) < 1e-6
        assert abs(eq_val - (ev_val - net_debt)) < 1e-6
        assert abs(iv_share - (eq_val / shares_val)) < 1e-6
        assert iv_share > 0

        # Bear < Base < Bull on DCF Sensitivity corners
        dcf_bear = ev.eval_cell("DCF", "C50")
        dcf_base = ev.eval_cell("DCF", "E48")
        dcf_bull = ev.eval_cell("DCF", "G46")
        assert dcf_bear < iv_share < dcf_bull
        assert abs(dcf_base - iv_share) < 1e-3

        # Verify Balance Check, Intrinsic Growth & Comps calculate cleanly (Row 4 header -> Row 47 Balance Check)
        assert ev.eval_cell("HistoricalFS", "K47") == "OK"
        assert wb_cached["HistoricalFS"]["K47"].value == "OK"
        assert ev.eval_cell("Intrinsic Growth", "F12") > 0
        comps_median_px = ev.eval_cell("Executive Summary", "B17")
        assert isinstance(comps_median_px, (int, float)) and comps_median_px > 0

        # Verify small-cap (4 years -> C..F, forecasts G..K) projects cleanly and DCF bridge evaluates numerically
        mic = companies["20MICRONS"]
        mic_periods = db.query(FinancialPeriod).filter(FinancialPeriod.company_id == mic.id).order_by(FinancialPeriod.fiscal_year.asc()).all()
        wb_mic = openpyxl.load_workbook(generate_financial_model_xlsx(mic, mic_periods, db), data_only=False)
        ev_mic = ExcelFormulaEvaluator(wb_mic)
        assert ev_mic.eval_cell("Forecast", "G5") > 0
        ws_mic_dcf = wb_mic["DCF"]
        r_mic_iv = next(r for r in range(1, ws_mic_dcf.max_row + 1) if str(ws_mic_dcf.cell(row=r, column=1).value or "").startswith("INTRINSIC VALUE PER SHARE"))
        mic_iv = ev_mic.eval_cell("DCF", f"C{r_mic_iv}")
        assert isinstance(mic_iv, (int, float)) and mic_iv != 0
    finally:
        db.close()


def test_excel_unavailable_peers_show_na_instead_of_fake_numbers(monkeypatch):
    _PEER_PAYLOAD_CACHE.clear()
    monkeypatch.setattr("app.services.excel_exporter.get_sector_peers", lambda sym, db: {"peers": []})
    _, SessionLocal = _make_test_db()
    db = SessionLocal()
    try:
        # Isolated USD company with 0 peers
        solo = Company(
            symbol="SOLO",
            ticker="SOLO",
            company_name="Solo Hardware Corp",
            exchange="NASDAQ",
            sector="Technology",
            industry="Semiconductors",
            currency="USD",
            last_synced_at=datetime.now(timezone.utc),
            metadata_json={"quote": {"current_price": 100.0, "shares_outstanding": 10_000_000, "market_cap": 1_000_000_000}},
        )
        db.add(solo)
        db.commit()
        db.refresh(solo)
        db.add(
            FinancialPeriod(
                company_id=solo.id,
                fiscal_year=2025,
                fiscal_period="FY2025",
                statement_type="annual_combined",
                metrics_json={"revenue": 500_000_000, "ebitda": 120_000_000, "operating_income": 100_000_000, "net_income": 80_000_000},
            )
        )
        db.commit()
        periods = db.query(FinancialPeriod).filter(FinancialPeriod.company_id == solo.id).all()
        wb = openpyxl.load_workbook(generate_financial_model_xlsx(solo, periods, db), data_only=False)

        ws_comps = wb["Comps_Val"]
        assert "No sector peers available" in str(ws_comps["A6"].value)
        assert ws_comps["C6"].value is None
        # Evaluate entire workbook ensuring blanks propagate cleanly without #VALUE!/#DIV/0!
        ev = ExcelFormulaEvaluator(wb)
        assert ev.eval_cell("Comps_Val", "J10") == ""
        assert ev.eval_cell("Executive Summary", "B17") == ""
    finally:
        db.close()


# -----------------------------------------------------------------------------
# 2. REPORT GENERATOR & PDF INTEGRITY TESTS
# -----------------------------------------------------------------------------
def test_report_generator_removes_fake_roe_opm_robust_ic_and_unifies_rating(monkeypatch):
    _OWNERSHIP_CACHE.clear()
    _RECOMMENDATION_CACHE.clear()
    _PEER_PAYLOAD_CACHE.clear()
    monkeypatch.setattr("app.services.report_generator.settings.GEMINI_API_KEY", None, raising=False)

    _, SessionLocal = _make_test_db()
    db = SessionLocal()
    try:
        companies = _seed_sample_companies(db)

        # Case A: ASIANPAINT.NS -> Unified rating & real computed ROE (~13% * 15000 / 16000 etc., NEVER 24.50%!)
        ap = companies["ASIANPAINT"]
        ap_periods = db.query(FinancialPeriod).filter(FinancialPeriod.company_id == ap.id).order_by(FinancialPeriod.fiscal_year.asc()).all()
        _OWNERSHIP_CACHE["ASIANPAINT.NS"] = ({"shareholding_pattern": {"promoters_insiders_pct": 52.6, "institutions_pct": 28.0, "public_retail_pct": 19.4}, "insider_summary": {"net_signal": "Neutral"}, "analyst_consensus": {}}, 9999999999.0)
        rec_ap = calculate_recommendation(ap, ap_periods, db=db)
        prev_ap = get_report_preview_data(ap, ap_periods, db)
        assert prev_ap["rating_stance"] == rec_ap["verdict"]
        assert "24.50%" not in prev_ap["thesis"]

        # Case B: Low interest coverage (0.60x) -> NEVER called "robust"
        mic = companies["20MICRONS"]
        mic_periods = db.query(FinancialPeriod).filter(FinancialPeriod.company_id == mic.id).order_by(FinancialPeriod.fiscal_year.asc()).all()
        _OWNERSHIP_CACHE["20MICRONS.NS"] = ({"shareholding_pattern": {"promoters_insiders_pct": 45.0, "institutions_pct": 5.0, "public_retail_pct": 50.0}, "insider_summary": {"net_signal": "Neutral"}, "analyst_consensus": {}}, 9999999999.0)
        prev_mic = get_report_preview_data(mic, mic_periods, db)
        assert "robust" not in prev_mic["thesis"].lower()
        assert "24.50%" not in prev_mic["thesis"]
        assert "15.0%" not in prev_mic["thesis"]

        # Case C: Bank (HDFCBANK.NS) -> Uses bank metrics in thesis & PDF, no "robust interest coverage"
        hdfc = companies["HDFCBANK"]
        hdfc_periods = db.query(FinancialPeriod).filter(FinancialPeriod.company_id == hdfc.id).order_by(FinancialPeriod.fiscal_year.asc()).all()
        _OWNERSHIP_CACHE["HDFCBANK.NS"] = ({"shareholding_pattern": {"promoters_insiders_pct": 0.3, "institutions_pct": 59.0, "public_retail_pct": 40.7}, "insider_summary": {"net_signal": "Neutral"}, "analyst_consensus": {}}, 9999999999.0)
        rec_hdfc = calculate_recommendation(hdfc, hdfc_periods, db=db)
        prev_hdfc = get_report_preview_data(hdfc, hdfc_periods, db)
        assert prev_hdfc["rating_stance"] == rec_hdfc["verdict"]
        assert "bank" in prev_hdfc["thesis"].lower()
        assert "0.00x" not in prev_hdfc["thesis"]
        pdf_bytes = generate_pdf_report(hdfc, hdfc_periods, db)
        assert pdf_bytes.startswith(b"%PDF-") and len(pdf_bytes) > 1500
    finally:
        db.close()


# -----------------------------------------------------------------------------
# 3. INVALID TICKER DB PROTECTION & NON-DESTRUCTIVE JUNK AUDIT SCRIPT
# -----------------------------------------------------------------------------
def test_invalid_ticker_returns_404_and_writes_zero_db_rows(monkeypatch):
    _PEER_PAYLOAD_CACHE.clear()
    _OWNERSHIP_CACHE.clear()
    _RECOMMENDATION_CACHE.clear()
    _, SessionLocal = _make_test_db()

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    # Mock empty Yahoo Finance response so FAKECORP999.NS runs offline & deterministically
    class _EmptyTicker:
        def __init__(self, sym):
            self.ticker = sym
            self.info = {"trailingPegRatio": None}
            self.fast_info = type("FI", (), {"last_price": None, "previous_close": None, "market_cap": None, "shares": None, "currency": None, "exchange": None})()
            self.income_stmt = None
            self.balance_sheet = None
            self.cashflow = None
            self.quarterly_income_stmt = None
            self.quarterly_balance_sheet = None
            self.quarterly_cashflow = None
            self.major_holders = None
            self.institutional_holders = None
            self.mutualfund_holders = None
            self.insider_transactions = None
            self.insider_purchases = None

        def history(self, **kwargs):
            return None

    monkeypatch.setattr("app.services.auto_fetcher.yf.Ticker", lambda sym: _EmptyTicker(sym))
    monkeypatch.setattr("app.services.ownership_engine.yf.Ticker", lambda sym: _EmptyTicker(sym))

    app.dependency_overrides[get_db] = _override_get_db
    client = TestClient(app)
    try:
        db_check = SessionLocal()
        initial_count = db_check.query(func.count(Company.id)).scalar()
        db_check.close()

        for bogus in ("NONEXISTENT_XYZ_999", "FAKECORP999.NS"):
            for path in (
                f"/api/companies/{bogus}/analysis",
                f"/api/companies/{bogus}/peers",
                f"/api/companies/{bogus}/ownership",
                f"/api/companies/{bogus}/recommendation",
                f"/api/companies/{bogus}/dcf",
                f"/api/companies/{bogus}/export/xlsx",
                f"/api/companies/{bogus}/report/preview",
            ):
                resp = client.get(path)
                assert resp.status_code == 404, f"Expected 404 on {path}, got {resp.status_code}: {resp.text}"

        db_after = SessionLocal()
        final_count = db_after.query(func.count(Company.id)).scalar()
        assert final_count == initial_count, f"Bogus ticker inserted {final_count - initial_count} rows into DB!"
        db_after.close()
    finally:
        app.dependency_overrides.clear()


def test_junk_audit_script_is_non_destructive(tmp_path):
    from scripts.audit_junk_companies import inspect_junk_companies

    db_file = tmp_path / "test_audit.db"
    db_url = f"sqlite:///{db_file}"
    eng = create_engine(db_url)
    Base.metadata.create_all(eng)
    Session = sessionmaker(bind=eng)
    db = Session()
    try:
        db.add(Company(id=8483, symbol="NONEXISTENT_XYZ_999", ticker="NONEXISTENT_XYZ_999", company_name="NONEXISTENT_XYZ_999", currency="INR"))
        db.add(Company(id=1, symbol="ASIANPAINT.NS", ticker="ASIANPAINT.NS", company_name="Asian Paints Limited", currency="INR", metadata_json={"quote": {"current_price": 2350.0, "market_cap": 225000e7}}))
        db.commit()
    finally:
        db.close()

    res = inspect_junk_companies(db_url, tmp_path / "backups")
    assert res["suspect_count"] == 1
    assert Path(res["backup_path"]).exists()
    assert Path(res["report_path"]).exists()

    # Verify non-destructive: row 8483 is still present in SQLite untouched
    db_verify = Session()
    try:
        assert db_verify.get(Company, 8483) is not None
        assert db_verify.query(func.count(Company.id)).scalar() == 2
    finally:
        db_verify.close()
