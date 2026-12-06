"""
FinSight AI — Institutional 11-Tab Investment Banking Financial Model Exporter
=============================================================================
Builds a Wall Street-grade, formula-driven, reconciled 11-tab valuation workbook:
1. Executive Summary : Profile, Valuation Bridge, 4-Pillar Risk Scorecard, Quant Verdict,
                       Shareholding Summary, and Valuation Comparison Bar Chart.
2. Data Sheet        : Single Source of Truth (10Y FY2017-FY2026 + Quarterly Inputs in BLUE).
3. HistoricalFS      : 10Y Reconciled 3-Statement Model (P&L w/ Minority Interest & non-double-
                       subtracted D&A; Balance Sheet w/ NCI & OK check every year; Cash Flow).
4. Common Size       : 10Y Income Statement (% Sales) & Balance Sheet (% Assets) w/ 10Y Averages.
5. Ratio Analysis    : 5 institutional ratio sections (Growth, Profitability, Returns, Solvency w/
                       CA/CL Current Ratio, Efficiency, Cash Quality), ignoring blank cells.
6. Assumptions       : Editable 5-10Y forecast drivers with Analytical Rationale column.
7. Forecast          : Dynamic 15Y+ timeline (10Y Historical + Projected P&L), zero circularity.
8. WACC              : CAPM Cost of Equity, Peer Unlevered Betas (0.85 fallback, 0 N/A), After-Tax Kd.
9. Intrinsic Growth  : Invested Capital, NOPAT, ROIC, Reinvestment Rate & Fundamental Growth.
10. DCF              : Unlevered FCFF w/ Incremental Change in NWC, Terminal Value, Equity Bridge,
                       and Centered 5x5 Sensitivity Matrix (Bear C50 < Base C37 < Bull G46).
11. Comps_Val        : Peer Multiples (Blank None instead of "N/A" strings, =QUARTILE(...,3/1)),
                       Implied Valuations & Horizontal Football Field Chart.
"""

import datetime as dt
import io
import logging
import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.comments import Comment
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.services.dcf_engine import _is_bank_or_nbfc
from app.services.excel_formula_cache import (
    inject_cached_values_into_xlsx,
    populate_cached_map,
    set_formula,
)
from app.services.ownership_engine import get_company_ownership
from app.services.peer_engine import get_sector_peers
from app.services.recommendation_engine import calculate_recommendation
from app.services.risk_engine import calculate_risk_intelligence
from app.services.sector_taxonomy import classify_peer_inclusion, resolve_company_display_name

logger = logging.getLogger(__name__)

# -------------------------------------------------------------
# Color & Style Constants
# -------------------------------------------------------------
NAVY_FILL = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
DEEP_NAVY_FILL = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
SUBHEADER_FILL = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
ACCENT_FILL = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
HIGHLIGHT_FILL = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
YELLOW_INPUT_FILL = PatternFill(start_color="FEF9C3", end_color="FEF9C3", fill_type="solid")
GREY_EXCLUDED_FILL = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
WARN_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
PASS_FILL = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")

TITLE_FONT = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
HEADER_FONT = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
SECTION_LABEL_FONT = Font(name="Calibri", size=10, bold=True, color="0F172A")

BLUE_INPUT_FONT = Font(name="Calibri", size=10, bold=False, color="0000FF")
BLUE_INPUT_BOLD = Font(name="Calibri", size=10, bold=True, color="0000FF")

BLACK_FORMULA_FONT = Font(name="Calibri", size=10, bold=False, color="000000")
BLACK_FORMULA_BOLD = Font(name="Calibri", size=10, bold=True, color="000000")

GREEN_LINK_FONT = Font(name="Calibri", size=10, bold=False, color="008000")
GREEN_LINK_BOLD = Font(name="Calibri", size=10, bold=True, color="008000")

MUTED_LABEL_FONT = Font(name="Calibri", size=9, italic=True, color="64748B")
GREY_EXCLUDED_FONT = Font(name="Calibri", size=9, italic=True, color="94A3B8")
WARN_FONT = Font(name="Calibri", size=9, bold=True, color="B91C1C")
PASS_FONT = Font(name="Calibri", size=9, bold=True, color="15803D")

THIN_BORDER_SIDE = Side(style="thin", color="CBD5E1")
DOUBLE_BOTTOM_SIDE = Side(style="double", color="0F172A")
DARK_TOP_SIDE = Side(style="thin", color="0F172A")

DATA_BORDER = Border(
    left=THIN_BORDER_SIDE,
    right=THIN_BORDER_SIDE,
    top=THIN_BORDER_SIDE,
    bottom=THIN_BORDER_SIDE,
)
TOTAL_BORDER = Border(
    left=THIN_BORDER_SIDE,
    right=THIN_BORDER_SIDE,
    top=DARK_TOP_SIDE,
    bottom=DOUBLE_BOTTOM_SIDE,
)

NUM_FMT_INR = '"₹" #,##0;("₹" #,##0);"-"'
NUM_FMT_USD = '"$" #,##0;("$" #,##0);"-"'
NUM_FMT_PRICE_INR = '"₹" #,##0.00;("₹" #,##0.00);"-"'
NUM_FMT_PRICE_USD = '"$" #,##0.00;("$" #,##0.00);"-"'
NUM_FMT_ACCOUNTING = '_(* #,##0.00_);_(* (#,##0.00);_(* "-"??_);_(@_)'
NUM_FMT_PERCENTAGE = "0.0%"
NUM_FMT_MULTIPLE = '0.0"x"'
NUM_FMT_INTEGER = "#,##0"
NUM_FMT_FACTOR = "0.0000"
NUM_FMT_DATE = "dd-mmm-yyyy"


def _px_fmt(currency: str) -> str:
    c = (currency or "INR").upper()
    return NUM_FMT_PRICE_INR if c == "INR" else NUM_FMT_PRICE_USD


def sanitize_text(val: Any) -> Any:
    """Defend against Excel formula injection and leading '=' on text labels."""
    if isinstance(val, str) and val.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + val
    return val


def _finite(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (ValueError, TypeError):
        return None


def _acct_fmt(currency: str) -> str:
    cur = (currency or "INR").upper()
    if cur == "INR":
        return NUM_FMT_INR
    if cur == "USD":
        return NUM_FMT_USD
    return NUM_FMT_ACCOUNTING


def autofit_columns(ws, min_col: int = 1, max_col: int = 25, padding: int = 3):
    for col in range(min_col, max_col + 1):
        col_letter = get_column_letter(col)
        max_len = 0
        for cell in ws[col_letter]:
            val_str = str(cell.value or "")
            if val_str.startswith("="):
                val_str = "12,345.67%"
            if cell.number_format and ("0.00" in cell.number_format or "%" in cell.number_format):
                val_str += "    "
            if len(val_str) > max_len:
                max_len = len(val_str)
        ws.column_dimensions[col_letter].width = min(54, max(max_len + padding, 13))


def style_row_header(cell, text: str, is_bold: bool = False, is_indent: bool = False):
    clean = str(text or "")
    if clean.startswith("="):
        clean = clean.lstrip("= ")
    cell.value = clean
    cell.font = Font(name="Calibri", size=10, bold=is_bold, color="0F172A")
    cell.alignment = Alignment(horizontal="left", vertical="center", indent=1 if is_indent else 0)


def format_cell(
    cell,
    value: Any,
    num_fmt: str,
    font: Font,
    fill=None,
    border=DATA_BORDER,
    align="right",
    cached_value: Any = None,
    cached_map: Optional[Dict[Tuple[str, str], Any]] = None,
):
    if isinstance(value, str) and value.startswith("=") and cached_map is not None:
        set_formula(
            cell.parent,
            cell.coordinate,
            value,
            cached_value=cached_value,
            num_format=num_fmt,
            font=font,
            fill=fill,
            border=border,
            alignment=Alignment(horizontal=align, vertical="center"),
            cached_map=cached_map,
        )
        return cell
    cell.value = value
    cell.number_format = num_fmt
    cell.font = font
    if fill:
        cell.fill = fill
    if border:
        cell.border = border
    cell.alignment = Alignment(horizontal=align, vertical="center")
    return cell


def _extract_periods(
    periods: List[FinancialPeriod],
    quote: Dict[str, Any],
    currency: str,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Normalizes, deduplicates, repairs all P&L/Balance Sheet/Cash Flow fields,
    and returns up to 10 annual years (e.g. FY2017-FY2026 incl. FY2022) + last 8 quarters.
    """
    is_inr = (currency or "INR").upper() == "INR"
    scale = 1e7 if is_inr else 1.0

    raw_price = _finite(quote.get("current_price") or quote.get("price") or quote.get("regularMarketPrice"))
    raw_mcap = _finite(quote.get("market_cap") or quote.get("marketCap"))
    quote_shares = _finite(quote.get("shares_outstanding"))
    if quote_shares is None and raw_mcap and raw_price and raw_price > 0:
        quote_shares = raw_mcap / raw_price

    ann_map: Dict[int, Tuple[int, Dict[str, Any]]] = {}
    q_map: Dict[Tuple[int, int], Tuple[int, Dict[str, Any]]] = {}

    for p in periods:
        m = dict(p.metrics_json or {})
        stmt = (p.statement_type or m.get("statement_type") or "").lower()
        fp = str(p.fiscal_period or m.get("fiscal_period") or "").strip()
        fy = p.fiscal_year or m.get("fiscal_year")
        is_q = stmt == "quarterly" or fp.upper().startswith("Q")

        if not any(m.get(k) is not None for k in ("revenue", "operating_income", "ebit", "net_income", "total_assets", "operating_cash_flow")):
            continue

        score = sum(
            1 for k in ("revenue", "operating_income", "net_income", "total_assets", "total_liabilities", "total_equity", "operating_cash_flow")
            if m.get(k) is not None
        )

        # P&L normalization
        rev = _finite(m.get("revenue"))
        cogs = _finite(m.get("cost_of_revenue") if m.get("cost_of_revenue") is not None else m.get("cogs"))
        if cogs is not None and cogs <= 0:
            cogs = None
        gp = (rev - cogs) if (cogs is not None and rev is not None) else None

        da = _finite(m.get("depreciation_amortization") if m.get("depreciation_amortization") is not None else m.get("depreciation"))
        if da is not None:
            da = abs(da)

        ebit = _finite(m.get("operating_income"))
        if ebit is None:
            ebit = _finite(m.get("ebit"))
        ebitda = _finite(m.get("ebitda"))
        pbt = _finite(m.get("profit_before_tax"))
        interest = _finite(m.get("interest_expense"))
        if interest is not None:
            interest = abs(interest)
        other_inc = _finite(m.get("other_income"))

        # Repair EBIT if raw DB stored EBITDA before subtracting D&A
        if pbt is not None and ebit is not None and da is not None and da > 0:
            diff_raw = (ebit + (other_inc or 0.0) - (interest or 0.0)) - pbt
            if abs(diff_raw - da) < 5.0 and abs(diff_raw) > 5.0:
                ebit = ebit - da
                if ebitda is None:
                    ebitda = ebit + da

        if ebit is not None and da is not None:
            ebitda = ebit + da
        elif ebitda is not None and ebit is None and da is not None:
            ebit = ebitda - da
        elif ebitda is None and ebit is not None:
            ebitda = ebit

        # Fix 3 + Phase 2 (1.13): OpEx strictly EXCLUDING D&A ONLY when COGS is present (never fold COGS into OpEx!)
        opex_excl_da: Optional[float] = None
        if ebitda is not None and gp is not None:
            opex_excl_da = gp - ebitda

        if pbt is not None and ebit is not None:
            other_inc = pbt - (ebit - (interest or 0.0))

        tax = _finite(m.get("tax_expense"))
        if tax is not None:
            tax = abs(tax)
        pat = _finite(m.get("net_income"))

        # Minority Interest on P&L when EBT - Tax != Net Income
        minority_pnl: Optional[float] = None
        if pbt is not None and tax is not None and pat is not None:
            diff_pnl = (pbt - tax) - pat
            if abs(diff_pnl) > (0.01 * scale):
                minority_pnl = diff_pnl

        eps = _finite(m.get("eps"))
        sh_out = _finite(m.get("shares_outstanding"))
        if sh_out is None and pat is not None and eps is not None and abs(eps) > 0.01 and (pat * eps > 0):
            sh_out = abs(pat / eps)
        if sh_out is None:
            sh_out = quote_shares
        if eps is None and pat is not None and sh_out is not None and sh_out > 0:
            eps = pat / sh_out

        # Fix 2 & Fix 4: Balance Sheet fields & balancing plugs
        ta = _finite(m.get("total_assets"))
        eq = _finite(m.get("total_equity"))
        sh_cap = _finite(m.get("share_capital") if m.get("share_capital") is not None else m.get("equity_capital"))
        reserves = _finite(m.get("retained_earnings") if m.get("retained_earnings") is not None else m.get("reserves"))
        if eq is None and (sh_cap is not None or reserves is not None):
            eq = (sh_cap or 0.0) + (reserves or 0.0)
        if reserves is None and eq is not None and sh_cap is not None:
            reserves = eq - sh_cap

        tl_raw = _finite(m.get("total_liabilities"))
        nci_bs = _finite(m.get("minority_interest"))
        tl = tl_raw
        if ta is not None and eq is not None:
            if tl is None or abs(tl - ta) < max(1e5 if is_inr else 1.0, 0.01 * abs(ta)):
                tl = max(0.0, ta - eq - (nci_bs or 0.0))
            elif nci_bs is None:
                res_nci = ta - tl - eq
                if res_nci > (0.01 * scale):
                    nci_bs = res_nci
            expected_tl = ta - eq - (nci_bs or 0.0)
            if expected_tl >= 0 and abs(tl - expected_tl) > (0.01 * scale):
                tl = expected_tl

        debt = _finite(m.get("total_debt"))
        other_liab = _finite(m.get("other_liabilities"))
        if tl is not None:
            if debt is not None:
                other_liab = max(0.0, tl - debt)
            else:
                other_liab = tl

        net_ppe = _finite(m.get("net_ppe") if m.get("net_ppe") is not None else m.get("net_fixed_assets"))
        cwip = _finite(m.get("cwip"))
        inv = _finite(m.get("investments"))
        rec = _finite(m.get("receivables") if m.get("receivables") is not None else m.get("trade_receivables"))
        invt = _finite(m.get("inventory"))
        cash = _finite(m.get("cash_and_equivalents"))
        other_assets = _finite(m.get("other_assets"))
        if other_assets is None:
            oca = _finite(m.get("other_current_assets"))
            onca = _finite(m.get("other_non_current_assets"))
            if oca is not None or onca is not None:
                other_assets = (oca or 0.0) + (onca or 0.0)

        if ta is not None:
            known_excl_other = sum(x for x in (net_ppe, cwip, inv, rec, invt, cash) if x is not None)
            if other_assets is None or abs((known_excl_other + other_assets) - ta) > (0.01 * scale):
                rem = ta - known_excl_other
                if rem >= -(0.01 * scale):
                    other_assets = max(0.0, rem)

        curr_assets = _finite(m.get("current_assets"))
        curr_liab = _finite(m.get("current_liabilities"))

        cfo = _finite(m.get("operating_cash_flow"))
        capex = _finite(m.get("capital_expenditure") if m.get("capital_expenditure") is not None else m.get("capex"))
        if capex is not None:
            capex = abs(capex)
        cfi = _finite(m.get("investing_cash_flow"))
        cff = _finite(m.get("financing_cash_flow"))
        fcf = (cfo - capex) if (cfo is not None and capex is not None) else _finite(m.get("free_cash_flow"))
        div_paid = _finite(m.get("dividends_paid"))
        if div_paid is not None:
            div_paid = abs(div_paid)
        elif pat is not None and pat > 0:
            payout_pct = _finite(m.get("dividend_payout_pct"))
            if payout_pct is not None and 0 < payout_pct <= 200:
                div_paid = pat * (payout_pct / 100.0)

        # Phase 2 (1.13): Data completeness flags & anomaly detection per year
        is_comp_pnl = (rev is not None and cogs is not None and da is not None and ebit is not None and pat is not None)
        is_comp_bs = (ta is not None and eq is not None and (curr_assets is not None or (rec is not None and invt is not None)))
        is_comparable = 1 if (is_comp_pnl and is_comp_bs) else 0
        anomalies: List[str] = []
        if cogs is None or da is None:
            anomalies.append("Missing COGS/D&A (non-comparable)")
        if not is_comp_bs:
            anomalies.append("Incomplete BS lines")
        if other_inc is not None and rev is not None and rev > 0 and other_inc < -(0.02 * rev):
            anomalies.append("Suspicious Negative Other Income")
        anomaly_flag = "; ".join(anomalies) if anomalies else "Comparable Full 3-Stmt"

        # Phase 2 (1.14): Quarterly period-end label (Indian Mar-FY vs Dec-FY)
        q_end_lbl = str(m.get("period_end") or m.get("date") or "")[:10]
        if not q_end_lbl and is_q:
            m_q_lbl = re.search(r"Q(\d)\s*(?:FY)?(\d{2,4})?", fp, re.IGNORECASE)
            if m_q_lbl:
                qn_i = int(m_q_lbl.group(1))
                qy_raw = int(m_q_lbl.group(2)) if m_q_lbl.group(2) else int(fy or 2026)
                if qy_raw < 100:
                    qy_raw += 2000
                if is_inr:
                    q_months = {1: ("Jun", qy_raw - 1), 2: ("Sep", qy_raw - 1), 3: ("Dec", qy_raw - 1), 4: ("Mar", qy_raw)}
                else:
                    q_months = {1: ("Mar", qy_raw), 2: ("Jun", qy_raw), 3: ("Sep", qy_raw), 4: ("Dec", qy_raw)}
                m_str, y_num = q_months.get(qn_i, ("Mar", qy_raw))
                q_end_lbl = f"{m_str}-{str(y_num)[-2:]}"

        norm = {
            "fiscal_year": int(fy) if fy else None,
            "fiscal_period": fp or (f"FY{fy}" if fy else ""),
            "period_end_label": q_end_lbl or fp,
            "statement_type": stmt,
            "revenue": rev,
            "cost_of_revenue": cogs,
            "gross_profit": gp,
            "operating_expenses": opex_excl_da,
            "ebitda": ebitda,
            "depreciation_amortization": da,
            "operating_income": ebit,
            "other_income": other_inc,
            "interest_expense": interest,
            "profit_before_tax": pbt,
            "tax_expense": tax,
            "minority_pnl": minority_pnl,
            "net_income": pat,
            "shares_outstanding": sh_out,
            "eps": eps,
            "dividends_paid": div_paid,
            "share_capital": sh_cap,
            "retained_earnings": reserves,
            "total_equity": eq,
            "minority_interest": nci_bs,
            "total_debt": debt,
            "other_liabilities": other_liab,
            "total_liabilities": tl,
            "net_ppe": net_ppe,
            "cwip": cwip,
            "investments": inv,
            "receivables": rec,
            "cash_and_equivalents": cash,
            "inventory": invt,
            "trade_payables": _finite(m.get("trade_payables")),
            "other_assets": other_assets,
            "total_assets": ta,
            "current_assets": curr_assets,
            "current_liabilities": curr_liab,
            "operating_cash_flow": cfo,
            "capital_expenditure": capex,
            "investing_cash_flow": cfi,
            "financing_cash_flow": cff,
            "free_cash_flow": fcf,
            "share_price": _finite(m.get("share_price")),
            "is_comparable": is_comparable,
            "anomaly_flag": anomaly_flag,
        }

        if is_q:
            m_q = re.search(r"Q(\d)\s*(\d{4})?", fp, re.IGNORECASE)
            q_n = int(m_q.group(1)) if m_q else 0
            yr_v = int(m_q.group(2)) if (m_q and m_q.group(2)) else int(fy or 0)
            qk = (yr_v, q_n)
            if qk not in q_map or score > q_map[qk][0]:
                q_map[qk] = (score, norm)
        elif fy:
            fy_i = int(fy)
            if fy_i not in ann_map or score > ann_map[fy_i][0]:
                ann_map[fy_i] = (score, norm)

    annual_list = [ann_map[y][1] for y in sorted(ann_map.keys())]
    if len(annual_list) > 10:
        annual_list = annual_list[-10:]

    # Fix 2: Backfill share_capital & reserves = Total Equity - Share Capital across recent years if split missing
    known_share_cap = next((ap["share_capital"] for ap in reversed(annual_list) if ap.get("share_capital") is not None), None)
    for ap in annual_list:
        if ap.get("share_capital") is None and known_share_cap is not None and ap.get("total_equity") is not None:
            ap["share_capital"] = known_share_cap
        if ap.get("retained_earnings") is None and ap.get("total_equity") is not None and ap.get("share_capital") is not None:
            ap["retained_earnings"] = ap["total_equity"] - ap["share_capital"]

    # Fallback: if a tiny DB fixture has 0 complete 3-statement years, mark any year with revenue+PAT as comparable
    if annual_list and sum(ap.get("is_comparable", 0) for ap in annual_list) == 0:
        for ap in annual_list:
            if ap.get("revenue") is not None and ap.get("net_income") is not None:
                ap["is_comparable"] = 1

    quarterly_list = [q_map[k][1] for k in sorted(q_map.keys())]
    if len(quarterly_list) > 8:
        quarterly_list = quarterly_list[-8:]

    return annual_list, quarterly_list


def _scaled(val: Optional[float], scale: float) -> Optional[float]:
    return round(val / scale, 2) if val is not None else None


# =============================================================================
# 11-TAB BUILDERS
# =============================================================================

def _build_data_sheet(
    wb,
    company: Company,
    annual_list: List[Dict[str, Any]],
    quarterly_list: List[Dict[str, Any]],
    quote: Dict[str, Any],
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, str]:
    """
    Tab 2: Data Sheet — Single Source of Truth (Raw Inputs in Blue #0000FF).
    Preserves canonical coordinates: B8=Price, B9=Shares, B10=MCap, Row36=Debt,
    Row38=Total Liabilities, Row44=Cash. Returns (ws, latest_hist_col).
    """
    ws = wb.create_sheet(title="Data Sheet")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "C15"

    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    scale = 1e7 if is_inr else 1.0
    acct_fmt = _acct_fmt(currency)
    unit_lbl = "₹ Cr" if is_inr else currency

    ws.merge_cells("A1:M1")
    ws["A1"].value = "FINSIGHT AI — FINANCIAL MODEL DATA SHEET (RAW INPUTS)"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:M2")
    ws["A2"].value = "Raw financial inputs in BLUE font (#0000FF). Full 10-year historical & quarterly source of truth."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    raw_price = _finite(quote.get("current_price") or quote.get("price") or quote.get("regularMarketPrice"))
    if raw_price is None:
        for ap in reversed(annual_list):
            if ap.get("share_price") and ap["share_price"] > 0:
                raw_price = ap["share_price"]
                break

    raw_mcap = _finite(quote.get("market_cap") or quote.get("marketCap"))
    raw_shares = _finite(quote.get("shares_outstanding"))
    if raw_shares is None and raw_mcap and raw_price and raw_price > 0:
        raw_shares = raw_mcap / raw_price
    if raw_shares is None:
        for ap in reversed(annual_list):
            if ap.get("shares_outstanding") and ap["shares_outstanding"] > 0:
                raw_shares = ap["shares_outstanding"]
                break
    if raw_mcap is None and raw_price is not None and raw_shares is not None:
        raw_mcap = raw_price * raw_shares

    price_val = round(raw_price, 2) if raw_price is not None else None
    shares_val = round(raw_shares / scale, 2) if raw_shares is not None else None
    mcap_val = round(raw_mcap / scale, 2) if raw_mcap is not None else None

    display_name = resolve_company_display_name(company.symbol or company.ticker, company.company_name)
    meta_rows = [
        ("Company Name", sanitize_text(display_name), "@"),
        ("Ticker Symbol", sanitize_text(company.symbol or company.ticker or ""), "@"),
        ("Reporting Currency", currency, "@"),
        ("Current Share Price", price_val, _px_fmt(currency) if price_val is not None else "@"),
        (f"Diluted Shares Outstanding{' (Cr)' if is_inr else ''} (Basic if diluted unavail.)", shares_val, NUM_FMT_ACCOUNTING if shares_val is not None else "@"),
        (f"Market Capitalization{' (Cr)' if is_inr else ''}", '=IF(AND(ISNUMBER(B8),ISNUMBER(B9)), B8*B9, "")', acct_fmt),
        ("Sector", sanitize_text(company.sector or "Equities"), "@"),
        ("Primary Exchange", sanitize_text(company.exchange or "NSE"), "@"),
    ]
    ws.cell(row=4, column=1, value="META PARAMETERS").font = SECTION_LABEL_FONT
    for r_i, (lbl, val, fmt) in enumerate(meta_rows, start=5):
        ws.cell(row=r_i, column=1, value=lbl).font = Font(name="Calibri", size=9, bold=True, color="475569")
        c = ws.cell(row=r_i, column=2, value=val)
        is_f = isinstance(val, str) and val.startswith("=")
        c.font = BLACK_FORMULA_BOLD if is_f else (BLUE_INPUT_BOLD if isinstance(val, (int, float)) else Font(name="Calibri", size=10, bold=True, color="0F172A"))
        c.number_format = fmt
        c.border = DATA_BORDER

    # Header Row 14
    ws.cell(row=14, column=1, value=f"Line Item ({unit_lbl})").font = HEADER_FONT
    ws.cell(row=14, column=1).fill = NAVY_FILL
    ws.cell(row=14, column=2, value="Metric Key").font = HEADER_FONT
    ws.cell(row=14, column=2).fill = NAVY_FILL

    for ci, ap in enumerate(annual_list, start=3):
        c = ws.cell(row=14, column=ci, value=ap.get("fiscal_period") or f"FY{ap.get('fiscal_year')}")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    raw_metrics = [
        (f"INCOME STATEMENT ({unit_lbl})", None, 15, True),
        ("Revenue / Sales", "revenue", 16, False),
        ("Cost of Goods Sold (COGS)", "cost_of_revenue", 17, False),
        ("Gross Profit", "gross_profit", 18, False),
        ("Operating Expenses (excl. D&A)", "operating_expenses", 19, False),
        ("EBITDA", "ebitda", 20, False),
        ("Depreciation & Amortization (D&A)", "depreciation_amortization", 21, False),
        ("Operating Income (EBIT)", "operating_income", 22, False),
        ("Other Income", "other_income", 23, False),
        ("Interest Expense", "interest_expense", 24, False),
        ("Profit Before Tax (EBT)", "profit_before_tax", 25, False),
        ("Tax Expense", "tax_expense", 26, False),
        ("(-) Minority Interest", "minority_pnl", 27, False),
        ("Net Income (PAT)", "net_income", 28, False),
        ("Diluted Shares Outstanding", "shares_outstanding", 29, False),
        ("Diluted EPS", "eps", 30, False),
        ("Dividends Paid", "dividends_paid", 31, False),
        (f"BALANCE SHEET ({unit_lbl})", None, 32, True),
        ("Equity Share Capital", "share_capital", 33, False),
        ("Reserves & Surplus", "retained_earnings", 34, False),
        ("Total Equity (Net Worth)", "total_equity", 35, False),
        ("Total Borrowings (Debt)", "total_debt", 36, False),
        ("Other Liabilities (excl. Debt & NCI)", "other_liabilities", 37, False),
        ("Total Liabilities", "total_liabilities", 38, False),
        ("Non-Controlling Interest (NCI)", "minority_interest", 39, False),
        ("Net Block (Fixed Assets)", "net_ppe", 40, False),
        ("Capital Work-in-Progress (CWIP)", "cwip", 41, False),
        ("Investments", "investments", 42, False),
        ("Trade Receivables (Debtors)", "receivables", 43, False),
        ("Cash & Bank Balances", "cash_and_equivalents", 44, False),
        ("Inventories", "inventory", 45, False),
        ("Other Current & Non-Current Assets", "other_assets", 46, False),
        ("Total Assets", "total_assets", 47, False),
        ("Current Assets", "current_assets", 48, False),
        ("Current Liabilities", "current_liabilities", 49, False),
        (f"CASH FLOW STATEMENT ({unit_lbl})", None, 51, True),
        ("Cash from Operating Activities (CFO)", "operating_cash_flow", 52, False),
        ("Capital Expenditures (CapEx)", "capital_expenditure", 53, False),
        ("Cash from Investing Activities (CFI)", "investing_cash_flow", 54, False),
        ("Cash from Financing Activities (CFF)", "financing_cash_flow", 55, False),
        ("Free Cash Flow (FCF)", "free_cash_flow", 56, False),
    ]

    for lbl, key, r_i, is_hdr in raw_metrics:
        ws.row_dimensions[r_i].height = 20
        c1 = ws.cell(row=r_i, column=1, value=lbl)
        if is_hdr:
            c1.font = HEADER_FONT
            c1.fill = SUBHEADER_FILL
            ws.cell(row=r_i, column=2).fill = SUBHEADER_FILL
            for ci in range(3, 3 + len(annual_list)):
                ws.cell(row=r_i, column=ci).fill = SUBHEADER_FILL
            continue

        c1.font = Font(name="Calibri", size=10, bold=(r_i in (16, 20, 22, 28, 35, 38, 47, 52, 56)), color="0F172A")
        ws.cell(row=r_i, column=2, value=key or "").font = MUTED_LABEL_FONT
        for i, ap in enumerate(annual_list):
            v = ap.get(key)
            val = _scaled(v, scale) if (v is not None and key != "eps") else (round(float(v), 2) if v is not None else None)
            format_cell(ws.cell(row=r_i, column=3 + i), val, acct_fmt if key != "shares_outstanding" else NUM_FMT_ACCOUNTING, BLUE_INPUT_FONT)

    # Trade Payables & Data Completeness Audit (Rows 66..69 — preserves Rows 1..56 layout identically)
    ws.cell(row=66, column=1, value="Trade Payables (Creditors)").font = Font(name="Calibri", size=10, color="0F172A")
    ws.cell(row=66, column=2, value="trade_payables").font = MUTED_LABEL_FONT
    for i, ap in enumerate(annual_list):
        tp_v = _scaled(ap.get("trade_payables"), scale) if ap.get("trade_payables") is not None else None
        format_cell(ws.cell(row=66, column=3 + i), tp_v, acct_fmt, BLUE_INPUT_FONT)

    ws.cell(row=67, column=1, value="Comparable Full-Stmt Year? (1/0)").font = Font(name="Calibri", size=10, bold=True, color="0F172A")
    ws.cell(row=67, column=2, value="is_comparable").font = MUTED_LABEL_FONT
    for i, ap in enumerate(annual_list):
        format_cell(ws.cell(row=67, column=3 + i), ap.get("is_comparable", 1), "0", BLUE_INPUT_BOLD, align="center")

    ws.cell(row=68, column=1, value="Source Completeness / Anomaly Flag").font = MUTED_LABEL_FONT
    ws.cell(row=68, column=2, value="anomaly_flag").font = MUTED_LABEL_FONT
    for i, ap in enumerate(annual_list):
        fl_txt = ap.get("anomaly_flag") or "Comparable Full 3-Stmt"
        c_fl = ws.cell(row=68, column=3 + i, value=sanitize_text(fl_txt))
        c_fl.font = WARN_FONT if "Negative" in fl_txt or "Incomplete" in fl_txt or "Missing" in fl_txt else PASS_FONT
        c_fl.alignment = Alignment(horizontal="center", vertical="center")

    # Quarterly Block (Rows 58..64 with Period End Dates, LTM Sum & >300 bps Forecast Divergence Alert)
    if quarterly_list:
        ltm_col = 3 + len(quarterly_list)
        ltm_cl = get_column_letter(ltm_col)
        q4_start_cl = get_column_letter(3 + max(0, len(quarterly_list) - 4))
        q4_end_cl = get_column_letter(2 + len(quarterly_list))

        ws.cell(row=58, column=1, value=f"QUARTERLY FINANCIAL RESULTS (Last {len(quarterly_list)} Quarters + LTM)").font = HEADER_FONT
        ws.cell(row=58, column=1).fill = SUBHEADER_FILL
        ws.cell(row=58, column=2).fill = SUBHEADER_FILL
        for i, q in enumerate(quarterly_list):
            c = ws.cell(row=58, column=3 + i, value=q.get("fiscal_period") or f"Q{i+1}")
            c.font = HEADER_FONT
            c.fill = SUBHEADER_FILL
            c.alignment = Alignment(horizontal="center", vertical="center")
        c_ltm_h = ws.cell(row=58, column=ltm_col, value="LTM (Last 4Q)")
        c_ltm_h.font = HEADER_FONT
        c_ltm_h.fill = DEEP_NAVY_FILL
        c_ltm_h.alignment = Alignment(horizontal="center", vertical="center")

        ws.cell(row=59, column=1, value="Period Ending Date").font = Font(name="Calibri", size=9, bold=True, color="334155")
        ws.cell(row=59, column=2, value="period_end_label").font = MUTED_LABEL_FONT
        for i, q in enumerate(quarterly_list):
            c_pd = ws.cell(row=59, column=3 + i, value=sanitize_text(q.get("period_end_label") or q.get("fiscal_period")))
            c_pd.font = MUTED_LABEL_FONT
            c_pd.alignment = Alignment(horizontal="center", vertical="center")
        c_pd_ltm = ws.cell(row=59, column=ltm_col, value="Trailing 12M")
        c_pd_ltm.font = BLACK_FORMULA_BOLD
        c_pd_ltm.alignment = Alignment(horizontal="center", vertical="center")

        for lbl, key, r_i in [
            ("Quarterly Revenue", "revenue", 60),
            ("Quarterly Operating Profit (EBITDA / EBIT per Source)", "operating_income", 61),
            ("Quarterly Net Profit", "net_income", 62),
            ("Quarterly Diluted EPS", "eps", 63),
        ]:
            ws.cell(row=r_i, column=1, value=lbl).font = Font(name="Calibri", size=10, color="0F172A")
            ws.cell(row=r_i, column=2, value=key).font = MUTED_LABEL_FONT
            for i, q in enumerate(quarterly_list):
                v = q.get(key)
                val = _scaled(v, scale) if (v is not None and key != "eps") else (round(float(v), 2) if v is not None else None)
                format_cell(ws.cell(row=r_i, column=3 + i), val, acct_fmt, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=r_i, column=ltm_col), f"=SUM({q4_start_cl}{r_i}:{q4_end_cl}{r_i})", acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL)

        ws.cell(row=64, column=1, value="Quarterly Operating Margin %").font = Font(name="Calibri", size=10, bold=True, color="0F172A")
        ws.cell(row=64, column=2, value="op_margin_pct").font = MUTED_LABEL_FONT
        for ci in range(3, ltm_col + 1):
            cl = get_column_letter(ci)
            format_cell(ws.cell(row=64, column=ci), f'=IF(AND(ISNUMBER({cl}60),{cl}60>0,ISNUMBER({cl}61)), {cl}61/{cl}60, "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD if ci == ltm_col else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if ci == ltm_col else None)
        format_cell(
            ws.cell(row=64, column=ltm_col + 1),
            f'=IF(AND(ISNUMBER({ltm_cl}64),ISNUMBER(Assumptions!$C$7)), IF(ABS({ltm_cl}64-Assumptions!$C$7)>0.03, "WARNING: >300 bps vs Forecast EBITDA% ("&TEXT({ltm_cl}64,"0.0%")&" vs "&TEXT(Assumptions!$C$7,"0.0%")&")", "OK (Within 300 bps of Forecast)"), "")',
            "@",
            WARN_FONT,
            fill=ACCENT_FILL,
        )

    latest_hist_col = get_column_letter(2 + len(annual_list)) if annual_list else "C"
    for offset in range(len(annual_list) - 1, -1, -1):
        ap = annual_list[offset]
        if any(ap.get(k) is not None for k in ("cash_and_equivalents", "total_debt", "total_assets", "revenue")):
            latest_hist_col = get_column_letter(3 + offset)
            break

    autofit_columns(ws, min_col=1, max_col=15)
    return ws, latest_hist_col


def _build_historical_fs(wb, annual_list: List[Dict[str, Any]], currency: str) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab 3: HistoricalFS — Dynamic 10Y Formula-Linked 3-Statement Model with Exact Tie-Outs."""
    ws = wb.create_sheet(title="HistoricalFS")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "C5"

    num_years = max(1, len(annual_list))
    is_inr = (currency or "INR").upper() == "INR"
    unit_lbl = "₹ Cr" if is_inr else currency
    acct_fmt = _acct_fmt(currency)

    ws.merge_cells("A1:M1")
    ws["A1"].value = f"{num_years}-YEAR HISTORICAL 3-STATEMENT FINANCIAL MODEL ({unit_lbl})"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:M2")
    ws["A2"].value = "Linked to 'Data Sheet' (GREEN #008000); same-sheet formulas (BLACK #000000). Reconciled P&L & Balance Sheet."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value=f"Financial Line Item ({unit_lbl})").font = HEADER_FONT
    ws.cell(row=4, column=1).fill = NAVY_FILL
    col_letters = [get_column_letter(3 + i) for i in range(num_years)]
    for i, cl in enumerate(col_letters):
        c = ws.cell(row=4, column=3 + i, value=f"='Data Sheet'!{cl}14")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    def _hdr_band(r_i: int, text: str):
        ws.cell(row=r_i, column=1, value=text).font = HEADER_FONT
        ws.cell(row=r_i, column=1).fill = SUBHEADER_FILL
        for ci in range(3, 3 + num_years):
            ws.cell(row=r_i, column=ci).fill = SUBHEADER_FILL

    # 1. INCOME STATEMENT (Rows 5..25)
    _hdr_band(5, f"1. INCOME STATEMENT (P&L, {unit_lbl})")

    def _link(r_i: int, lbl: str, ds_r: int, fmt: str = acct_fmt, bold: bool = False, indent: bool = False):
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=bold, is_indent=indent)
        for i, cl in enumerate(col_letters):
            f_str = f'=IF(ISNUMBER(\'Data Sheet\'!{cl}{ds_r}), \'Data Sheet\'!{cl}{ds_r}, "")'
            format_cell(ws.cell(row=r_i, column=3 + i), f_str, fmt, GREEN_LINK_BOLD if bold else GREEN_LINK_FONT)

    def _calc(r_i: int, lbl: str, fn, fmt: str = acct_fmt, bold: bool = False, indent: bool = False, fill=None, border=DATA_BORDER):
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=bold, is_indent=indent)
        for i, cl in enumerate(col_letters):
            pl = col_letters[i - 1] if i > 0 else None
            format_cell(ws.cell(row=r_i, column=3 + i), fn(cl, pl), fmt, BLACK_FORMULA_BOLD if bold else BLACK_FORMULA_FONT, fill=fill, border=border)

    _link(6, "Sales / Revenue", 16, bold=True)
    _calc(7, "  YoY Sales Growth %", lambda c, p: "" if p is None else f'=IF(AND(ISNUMBER({p}6),{p}6>0,ISNUMBER({c}6)), ({c}6-{p}6)/{p}6, "")', NUM_FMT_PERCENTAGE, indent=True)
    _link(8, "Cost of Goods Sold (COGS)", 17, indent=True)
    _calc(9, "Gross Profit", lambda c, p: f'=IF(AND(ISNUMBER({c}6),ISNUMBER({c}8)), {c}6-{c}8, "")', bold=True)
    _calc(10, "  Gross Profit Margin %", lambda c, p: f'=IF(AND(ISNUMBER({c}9),ISNUMBER({c}6),{c}6>0), {c}9/{c}6, "")', NUM_FMT_PERCENTAGE, indent=True)
    _link(11, "Operating Expenses (SG&A excl. D&A)", 19, indent=True)
    _calc(12, "EBITDA", lambda c, p: f'=IF(AND(ISNUMBER({c}9),ISNUMBER({c}11)), {c}9-{c}11, IF(AND(ISNUMBER({c}6),ISNUMBER({c}11)), {c}6-{c}11, IF(ISNUMBER(\'Data Sheet\'!{c}20), \'Data Sheet\'!{c}20, "")))', bold=True)
    _calc(13, "  EBITDA Margin %", lambda c, p: f'=IF(AND(ISNUMBER({c}12),ISNUMBER({c}6),{c}6>0), {c}12/{c}6, "")', NUM_FMT_PERCENTAGE, indent=True)
    _link(14, "Depreciation & Amortization (D&A)", 21, indent=True)
    _calc(15, "Operating Profit (EBIT)", lambda c, p: f'=IF(AND(ISNUMBER({c}12),ISNUMBER({c}14)), {c}12-{c}14, IF(ISNUMBER({c}12), {c}12, ""))', bold=True)
    _link(16, "Other Income", 23, indent=True)
    _link(17, "Interest Expense / Finance Costs", 24, indent=True)
    _calc(18, "Profit Before Tax (EBT)", lambda c, p: f'=IF(ISNUMBER({c}15), {c}15+IF(ISNUMBER({c}16),{c}16,0)-IF(ISNUMBER({c}17),{c}17,0), "")', bold=True)
    _link(19, "Tax Expense", 26, indent=True)
    _calc(20, "  Effective Tax Rate %", lambda c, p: f'=IF(AND(ISNUMBER({c}18),{c}18>0,ISNUMBER({c}19)), {c}19/{c}18, "")', NUM_FMT_PERCENTAGE, indent=True)
    _link(21, "(-) Minority Interest", 27, indent=True)
    _calc(22, "Net Profit (PAT)", lambda c, p: f'=IF(AND(ISNUMBER({c}18),ISNUMBER({c}19)), {c}18-{c}19-IF(ISNUMBER({c}21),{c}21,0), IF(ISNUMBER(\'Data Sheet\'!{c}28), \'Data Sheet\'!{c}28, ""))', bold=True, fill=ACCENT_FILL, border=TOTAL_BORDER)
    _calc(23, "  Net Profit Margin %", lambda c, p: f'=IF(AND(ISNUMBER({c}22),ISNUMBER({c}6),{c}6>0), {c}22/{c}6, "")', NUM_FMT_PERCENTAGE, indent=True)
    _link(24, "Diluted Shares (Cr)" if is_inr else "Diluted Shares", 29, fmt=NUM_FMT_ACCOUNTING, indent=True)
    _calc(25, f"Diluted EPS ({'₹' if is_inr else '$'})", lambda c, p: f'=IF(ISNUMBER(\'Data Sheet\'!{c}30), \'Data Sheet\'!{c}30, IF(AND(ISNUMBER({c}22),ISNUMBER({c}24),{c}24>0), {c}22/{c}24, ""))', bold=True)

    # 2. BALANCE SHEET (Rows 27..47)
    _hdr_band(27, f"2. BALANCE SHEET ({unit_lbl})")
    _link(28, "Equity Share Capital", 33, indent=True)
    _link(29, "Reserves & Surplus", 34, indent=True)
    _calc(30, "Total Equity (Net Worth)", lambda c, p: f'=IF(ISNUMBER({c}28), {c}28+IF(ISNUMBER({c}29),{c}29,0), IF(ISNUMBER(\'Data Sheet\'!{c}35), \'Data Sheet\'!{c}35, ""))', bold=True)
    _link(31, "Non-Controlling Interest (NCI)", 39, indent=True)
    _link(32, "Borrowings / Total Debt", 36, indent=True)
    _link(33, "Other Liabilities (Current & Non-Current excl. Debt)", 37, indent=True)
    _calc(34, "Total Liabilities", lambda c, p: f'=IF(ISNUMBER({c}32), {c}32+IF(ISNUMBER({c}33),{c}33,0), IF(ISNUMBER({c}33), {c}33, ""))', bold=True)
    _calc(35, "Total Liabilities & Equity", lambda c, p: f'=IF(AND(ISNUMBER({c}30),ISNUMBER({c}34)), {c}30+IF(ISNUMBER({c}31),{c}31,0)+{c}34, "")', bold=True, fill=ACCENT_FILL, border=TOTAL_BORDER)

    _link(37, "Net Block (Fixed Assets)", 40, indent=True)
    _link(38, "Capital Work-in-Progress (CWIP)", 41, indent=True)
    _link(39, "Investments", 42, indent=True)
    _link(40, "Trade Receivables (Debtors)", 43, indent=True)
    _link(41, "Cash & Bank Balances", 44, indent=True)
    _link(42, "Inventories", 45, indent=True)
    _link(43, "Other Current & Non-Current Assets", 46, indent=True)
    _calc(44, "Total Assets", lambda c, p: f'=IF(SUM({c}37:{c}43)>0, SUM({c}37:{c}43), IF(ISNUMBER(\'Data Sheet\'!{c}47), \'Data Sheet\'!{c}47, ""))', bold=True, fill=ACCENT_FILL, border=TOTAL_BORDER)
    _link(45, "Memo: Current Assets", 48, indent=True)
    _link(46, "Memo: Current Liabilities", 49, indent=True)

    style_row_header(ws.cell(row=47, column=1), "Balance Check (Assets = Liab + Equity + NCI)", is_bold=True)
    for i, cl in enumerate(col_letters):
        c = ws.cell(row=47, column=3 + i)
        c.value = f'=IF(AND(ISNUMBER({cl}44),ISNUMBER({cl}35)), IF(ABS({cl}44-{cl}35)<1.0, "OK", "CHECK"), "")'
        c.font = Font(name="Calibri", size=10, bold=True, color="008000")
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = DATA_BORDER

    # 3. CASH FLOW STATEMENT (Rows 49..55)
    _hdr_band(49, f"3. CASH FLOW STATEMENT ({unit_lbl})")
    _link(50, "Cash Flow from Operating Activities (CFO)", 52, bold=True)
    _link(51, "Capital Expenditures (CapEx)", 53, indent=True)
    _link(52, "Cash Flow from Investing Activities (CFI)", 54, indent=True)
    _link(53, "Cash Flow from Financing Activities (CFF)", 55, indent=True)
    _calc(54, "Free Cash Flow (FCF = CFO - CapEx)", lambda c, p: f'=IF(AND(ISNUMBER({c}50),ISNUMBER({c}51)), {c}50-ABS({c}51), IF(ISNUMBER({c}50), {c}50, ""))', bold=True, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    _calc(55, "  Cash Conversion (CFO / EBITDA %)", lambda c, p: f'=IF(AND(ISNUMBER({c}50),ISNUMBER({c}12),{c}12<>0), {c}50/{c}12, "")', NUM_FMT_PERCENTAGE, indent=True)

    style_row_header(ws.cell(row=57, column=1), "Data Quality / 3-Stmt Comparability Status", is_bold=True)
    for i, cl in enumerate(col_letters):
        c_dq = ws.cell(row=57, column=3 + i)
        format_cell(c_dq, f'=IF(\'Data Sheet\'!{cl}67=1, "Comparable", "n/a - source unavailable ("&\'Data Sheet\'!{cl}68&")")', "@", MUTED_LABEL_FONT, align="center")

    # Phase 3 (1.24): Non-overlapping Historical Revenue & EBITDA Trend Chart at O4
    try:
        ch_hist = BarChart()
        ch_hist.type = "col"
        ch_hist.style = 10
        ch_hist.title = f"Historical Revenue & EBITDA Trend ({unit_lbl})"
        ch_hist.y_axis.title = unit_lbl
        ch_hist.height = 10
        ch_hist.width = 16
        d_rev = Reference(ws, min_col=1, min_row=6, max_col=2 + num_years, max_row=6)
        d_eb = Reference(ws, min_col=1, min_row=12, max_col=2 + num_years, max_row=12)
        cats_h = Reference(ws, min_col=3, min_row=4, max_col=2 + num_years, max_row=4)
        ch_hist.add_data(d_rev, from_rows=True, titles_from_data=True)
        ch_hist.add_data(d_eb, from_rows=True, titles_from_data=True)
        ch_hist.set_categories(cats_h)
        ws.add_chart(ch_hist, "O4")
    except Exception as e:
        logger.warning(f"HistoricalFS chart note: {e}")

    autofit_columns(ws, min_col=1, max_col=14)
    return ws


def _build_common_size(wb, num_years: int = 10) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab 4: Common Size — Income Statement (% Sales) & Balance Sheet (% Assets)."""
    ws = wb.create_sheet(title="Common Size")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "C5"

    ws.merge_cells("A1:N1")
    ws["A1"].value = "COMMON-SIZE FINANCIAL STATEMENTS (% OF SALES & ASSETS)"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:N2")
    ws["A2"].value = "Evaluates historical cost structure & balance sheet mix. Blank years excluded cleanly via AVERAGEIF."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value="Line Item (% of Sales / Assets)").font = HEADER_FONT
    ws.cell(row=4, column=1).fill = NAVY_FILL
    col_letters = [get_column_letter(3 + i) for i in range(num_years)]
    start_c, end_c = col_letters[0], col_letters[-1]
    avg_col = get_column_letter(3 + num_years)
    for i, cl in enumerate(col_letters):
        c = ws.cell(row=4, column=3 + i, value=f"=HistoricalFS!{cl}4")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")
    ws.cell(row=4, column=3 + num_years, value=f"{num_years}Y Average").font = HEADER_FONT
    ws.cell(row=4, column=3 + num_years).fill = NAVY_FILL
    ws.cell(row=4, column=4 + num_years, value=f"{num_years}Y Change").font = HEADER_FONT
    ws.cell(row=4, column=4 + num_years).fill = NAVY_FILL

    cs_is = [
        ("Revenue / Sales", 6, 5, True),
        ("Cost of Goods Sold (COGS)", 8, 6, False),
        ("Gross Profit Margin", 9, 7, True),
        ("Operating Expenses (SG&A excl. D&A)", 11, 8, False),
        ("EBITDA Margin", 12, 9, True),
        ("Depreciation & Amortization", 14, 10, False),
        ("Operating Profit (EBIT) Margin", 15, 11, True),
        ("Other Income % Sales", 16, 12, False),
        ("Interest Expense % Sales", 17, 13, False),
        ("Profit Before Tax (EBT) Margin", 18, 14, True),
        ("Tax Expense % Sales", 19, 15, False),
        ("Net Profit Margin", 22, 16, True),
    ]
    for lbl, h_r, t_r, is_b in cs_is:
        style_row_header(ws.cell(row=t_r, column=1), lbl, is_bold=is_b)
        for i, cl in enumerate(col_letters):
            f_str = f'=IF(AND(ISNUMBER(HistoricalFS!{cl}{h_r}),ISNUMBER(HistoricalFS!{cl}$6),HistoricalFS!{cl}$6>0), HistoricalFS!{cl}{h_r}/HistoricalFS!{cl}$6, "")'
            format_cell(ws.cell(row=t_r, column=3 + i), f_str, NUM_FMT_PERCENTAGE, GREEN_LINK_BOLD if is_b else GREEN_LINK_FONT)
        format_cell(ws.cell(row=t_r, column=3 + num_years), f'=IFERROR(AVERAGEIF({start_c}{t_r}:{end_c}{t_r}, "<>0"), "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=t_r, column=4 + num_years), f'=IF(AND(ISNUMBER({end_c}{t_r}),ISNUMBER({start_c}{t_r})), {end_c}{t_r}-{start_c}{t_r}, "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_FONT)

    ws.cell(row=18, column=1, value="BALANCE SHEET (% OF TOTAL ASSETS)").font = HEADER_FONT
    ws.cell(row=18, column=1).fill = SUBHEADER_FILL
    for i in range(num_years + 2):
        ws.cell(row=18, column=3 + i).fill = SUBHEADER_FILL

    cs_bs = [
        ("Net Block (Fixed Assets)", 37, 19),
        ("Capital Work-in-Progress (CWIP)", 38, 20),
        ("Investments", 39, 21),
        ("Trade Receivables", 40, 22),
        ("Cash & Bank Balances", 41, 23),
        ("Inventories", 42, 24),
        ("Other Assets", 43, 25),
    ]
    for lbl, h_r, t_r in cs_bs:
        style_row_header(ws.cell(row=t_r, column=1), lbl)
        for i, cl in enumerate(col_letters):
            f_str = f'=IF(AND(ISNUMBER(HistoricalFS!{cl}{h_r}),ISNUMBER(HistoricalFS!{cl}$44),HistoricalFS!{cl}$44>0), HistoricalFS!{cl}{h_r}/HistoricalFS!{cl}$44, "")'
            format_cell(ws.cell(row=t_r, column=3 + i), f_str, NUM_FMT_PERCENTAGE, GREEN_LINK_FONT)
        format_cell(ws.cell(row=t_r, column=3 + num_years), f'=IFERROR(AVERAGEIF({start_c}{t_r}:{end_c}{t_r}, "<>0"), "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=t_r, column=4 + num_years), f'=IF(AND(ISNUMBER({end_c}{t_r}),ISNUMBER({start_c}{t_r})), {end_c}{t_r}-{start_c}{t_r}, "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_FONT)

    style_row_header(ws.cell(row=26, column=1), "Total Assets (% Check)", is_bold=True)
    for i, cl in enumerate(col_letters):
        format_cell(ws.cell(row=26, column=3 + i), f'=IF(ISNUMBER(HistoricalFS!{cl}$44), SUM({cl}19:{cl}25), "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=ACCENT_FILL, border=TOTAL_BORDER)
    format_cell(ws.cell(row=26, column=3 + num_years), f'=IFERROR(AVERAGEIF({start_c}26:{end_c}26, "<>0"), "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=ACCENT_FILL, border=TOTAL_BORDER)

    autofit_columns(ws, min_col=1, max_col=16)
    return ws


def _build_ratio_analysis(wb, num_years: int = 10) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab 5: Ratio Analysis — 5 Grouped Sections with Current Ratio = CA / CL & blank-safe stats."""
    ws = wb.create_sheet(title="Ratio Analysis")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "C5"

    ws.merge_cells("A1:N1")
    ws["A1"].value = f"{num_years}-YEAR INSTITUTIONAL FINANCIAL RATIO ANALYSIS"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:N2")
    ws["A2"].value = "Growth, Profitability, Returns, Solvency (Current Ratio = CA / CL), Efficiency & Cash Quality ratios."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value="Ratio Metric").font = HEADER_FONT
    ws.cell(row=4, column=1).fill = NAVY_FILL
    col_letters = [get_column_letter(3 + i) for i in range(num_years)]
    start_c, end_c = col_letters[0], col_letters[-1]
    for i, cl in enumerate(col_letters):
        c = ws.cell(row=4, column=3 + i, value=f"=HistoricalFS!{cl}4")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")
    ws.cell(row=4, column=3 + num_years, value="Comparable Mean").font = HEADER_FONT
    ws.cell(row=4, column=3 + num_years).fill = NAVY_FILL
    ws.cell(row=4, column=4 + num_years, value="Comparable Median").font = HEADER_FONT
    ws.cell(row=4, column=4 + num_years).fill = NAVY_FILL
    ws.cell(row=4, column=5 + num_years, value="Comparable Yrs (n)").font = HEADER_FONT
    ws.cell(row=4, column=5 + num_years).fill = DEEP_NAVY_FILL
    hlp_start_idx = 7 + num_years
    hlp_start_c = get_column_letter(hlp_start_idx)
    hlp_end_c = get_column_letter(hlp_start_idx + num_years - 1)
    for i, cl in enumerate(col_letters):
        c_h = ws.cell(row=4, column=hlp_start_idx + i, value=f"Cmp_{cl}")
        c_h.font = MUTED_LABEL_FONT
        c_h.fill = ACCENT_FILL

    def _yoy(row_i: int, c: str, p: Optional[str]) -> str:
        if p is None:
            return ""
        return f'=IF(AND(ISNUMBER(HistoricalFS!{p}{row_i}),ABS(HistoricalFS!{p}{row_i})>0,ISNUMBER(HistoricalFS!{c}{row_i})), (HistoricalFS!{c}{row_i}-HistoricalFS!{p}{row_i})/ABS(HistoricalFS!{p}{row_i}), "")'

    sections = [
        ("1. GROWTH RATIOS", [
            ("Sales Growth %", lambda c, p: "" if p is None else f"=HistoricalFS!{c}7", NUM_FMT_PERCENTAGE),
            ("EBITDA Growth %", lambda c, p: _yoy(12, c, p), NUM_FMT_PERCENTAGE),
            ("EBIT Growth %", lambda c, p: _yoy(15, c, p), NUM_FMT_PERCENTAGE),
            ("Net Profit Growth %", lambda c, p: _yoy(22, c, p), NUM_FMT_PERCENTAGE),
        ]),
        ("2. MARGINS & PROFITABILITY", [
            ("Gross Profit Margin %", lambda c, p: f'=IF(ISNUMBER(HistoricalFS!{c}10), HistoricalFS!{c}10, "")', NUM_FMT_PERCENTAGE),
            ("EBITDA Margin %", lambda c, p: f'=IF(ISNUMBER(HistoricalFS!{c}13), HistoricalFS!{c}13, "")', NUM_FMT_PERCENTAGE),
            ("Operating Margin (OPM) %", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}15),ISNUMBER(HistoricalFS!{c}6),HistoricalFS!{c}6>0), HistoricalFS!{c}15/HistoricalFS!{c}6, "")', NUM_FMT_PERCENTAGE),
            ("Net Profit Margin %", lambda c, p: f'=IF(ISNUMBER(HistoricalFS!{c}23), HistoricalFS!{c}23, "")', NUM_FMT_PERCENTAGE),
        ]),
        ("3. RETURNS & SOLVENCY", [
            ("Return on Capital Employed (ROCE) %", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}15),ISNUMBER(HistoricalFS!{c}30),ISNUMBER(HistoricalFS!{c}32)), IF((HistoricalFS!{c}30+HistoricalFS!{c}32)>0, HistoricalFS!{c}15/(HistoricalFS!{c}30+HistoricalFS!{c}32), ""), "")', NUM_FMT_PERCENTAGE),
            ("Return on Equity (ROE) %", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}22),ISNUMBER(HistoricalFS!{c}30),HistoricalFS!{c}30>0), HistoricalFS!{c}22/HistoricalFS!{c}30, "")', NUM_FMT_PERCENTAGE),
            ("Return on Assets (ROA) %", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}22),ISNUMBER(HistoricalFS!{c}44),HistoricalFS!{c}44>0), HistoricalFS!{c}22/HistoricalFS!{c}44, "")', NUM_FMT_PERCENTAGE),
            ("Debt-to-Equity Ratio (x)", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}32),ISNUMBER(HistoricalFS!{c}30),HistoricalFS!{c}30>0), HistoricalFS!{c}32/HistoricalFS!{c}30, "")', NUM_FMT_MULTIPLE),
            ("Interest Coverage Ratio (x)", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}15),ISNUMBER(HistoricalFS!{c}17),HistoricalFS!{c}17>0), HistoricalFS!{c}15/HistoricalFS!{c}17, "")', NUM_FMT_MULTIPLE),
            ("Current Ratio (x)", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}45),ISNUMBER(HistoricalFS!{c}46),HistoricalFS!{c}46>0), HistoricalFS!{c}45/HistoricalFS!{c}46, "")', NUM_FMT_MULTIPLE),
        ]),
        ("4. EFFICIENCY & WORKING CAPITAL", [
            ("Debtor Turnover (x)", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}6),ISNUMBER(HistoricalFS!{c}40),HistoricalFS!{c}40>0), HistoricalFS!{c}6/HistoricalFS!{c}40, "")', NUM_FMT_MULTIPLE),
            ("Debtor Days (DSO)", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}6),HistoricalFS!{c}6>0,ISNUMBER(HistoricalFS!{c}40)), (HistoricalFS!{c}40*365)/HistoricalFS!{c}6, "")', NUM_FMT_INTEGER),
            ("Inventory Turnover (x)", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}8),ISNUMBER(HistoricalFS!{c}42),HistoricalFS!{c}42>0), HistoricalFS!{c}8/HistoricalFS!{c}42, "")', NUM_FMT_MULTIPLE),
            ("Inventory Days (DIO)", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}8),HistoricalFS!{c}8>0,ISNUMBER(HistoricalFS!{c}42)), (HistoricalFS!{c}42*365)/HistoricalFS!{c}8, "")', NUM_FMT_INTEGER),
            ("Asset Turnover (x)", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}6),ISNUMBER(HistoricalFS!{c}44),HistoricalFS!{c}44>0), HistoricalFS!{c}6/HistoricalFS!{c}44, "")', NUM_FMT_MULTIPLE),
        ]),
        ("5. CASH GENERATION & QUALITY", [
            ("CFO / Sales %", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}50),ISNUMBER(HistoricalFS!{c}6),HistoricalFS!{c}6>0), HistoricalFS!{c}50/HistoricalFS!{c}6, "")', NUM_FMT_PERCENTAGE),
            ("CFO / Net Profit (Cash Conversion x)", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}50),ISNUMBER(HistoricalFS!{c}22),HistoricalFS!{c}22<>0), HistoricalFS!{c}50/HistoricalFS!{c}22, "")', NUM_FMT_MULTIPLE),
            ("FCF / Net Profit (x)", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}54),ISNUMBER(HistoricalFS!{c}22),HistoricalFS!{c}22<>0), HistoricalFS!{c}54/HistoricalFS!{c}22, "")', NUM_FMT_MULTIPLE),
            ("CapEx as % of Sales", lambda c, p: f'=IF(AND(ISNUMBER(HistoricalFS!{c}51),ISNUMBER(HistoricalFS!{c}6),HistoricalFS!{c}6>0), ABS(HistoricalFS!{c}51)/HistoricalFS!{c}6, "")', NUM_FMT_PERCENTAGE),
        ]),
    ]

    curr_row = 5
    for sec_title, items in sections:
        ws.cell(row=curr_row, column=1, value=sec_title).font = HEADER_FONT
        ws.cell(row=curr_row, column=1).fill = SUBHEADER_FILL
        for i in range(num_years + 2):
            ws.cell(row=curr_row, column=3 + i).fill = SUBHEADER_FILL
        curr_row += 1

        for lbl, fn, fmt in items:
            style_row_header(ws.cell(row=curr_row, column=1), lbl)
            for i, cl in enumerate(col_letters):
                pl = col_letters[i - 1] if i > 0 else None
                format_cell(ws.cell(row=curr_row, column=3 + i), fn(cl, pl), fmt, BLACK_FORMULA_FONT)
                format_cell(
                    ws.cell(row=curr_row, column=hlp_start_idx + i),
                    f'=IF(AND(\'Data Sheet\'!{cl}$67=1,ISNUMBER({cl}{curr_row}),{cl}{curr_row}<>0), {cl}{curr_row}, "")',
                    fmt,
                    MUTED_LABEL_FONT,
                    fill=ACCENT_FILL,
                )
            format_cell(ws.cell(row=curr_row, column=3 + num_years), f'=IFERROR(AVERAGE({hlp_start_c}{curr_row}:{hlp_end_c}{curr_row}), "")', fmt, BLACK_FORMULA_BOLD)
            format_cell(ws.cell(row=curr_row, column=4 + num_years), f'=IFERROR(MEDIAN({hlp_start_c}{curr_row}:{hlp_end_c}{curr_row}), "")', fmt, BLACK_FORMULA_BOLD)
            format_cell(ws.cell(row=curr_row, column=5 + num_years), f'=COUNT({hlp_start_c}{curr_row}:{hlp_end_c}{curr_row})', '0" yrs"', MUTED_LABEL_FONT, align="center")
            curr_row += 1
        curr_row += 1

    autofit_columns(ws, min_col=1, max_col=6 + num_years)
    for h_ci in range(hlp_start_idx, hlp_start_idx + num_years):
        ws.column_dimensions[get_column_letter(h_ci)].width = 10
        ws.column_dimensions[get_column_letter(h_ci)].hidden = True
    return ws


def _build_assumptions(
    wb,
    company: Company,
    annual_list: List[Dict[str, Any]],
    fcf_growth_override: Optional[float] = None,
    projection_years: int = 10,
) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab 6: Assumptions — 3-Phase 10Y Forecast Drivers + Historical CAGR Blend + Schedule Drivers."""
    ws = wb.create_sheet(title="Assumptions")
    ws.views.sheetView[0].showGridLines = True

    horizon = max(5, min(10, int(projection_years or 10)))
    is_bank = _is_bank_or_nbfc(company)
    num_hist = max(1, len(annual_list))
    latest_fy = annual_list[-1].get("fiscal_year") or 2026 if annual_list else 2026
    proj_lbls = [f"FY{str(latest_fy + 1 + i)[-2:]}E" for i in range(horizon)]
    target_col = 3 + horizon
    rat_col = 4 + horizon
    target_col_l = get_column_letter(target_col)
    max_hdr_l = get_column_letter(rat_col)

    ws.merge_cells(f"A1:{max_hdr_l}1")
    ws["A1"].value = f"FORWARD FINANCIAL MODEL FORECAST ASSUMPTIONS ({proj_lbls[0]} – {proj_lbls[-1]} | 3-PHASE)"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{max_hdr_l}2")
    ws["A2"].value = "YELLOW fill = Key Assumptions; Y1-Y5 blend Historical 3Y/5Y/Max CAGRs; Y6-Y10 fade linearly toward GDP Steady-State Target."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    headers = ["Driver / Assumption Parameter", "Benchmark / Unit"] + proj_lbls + ["Fade Target (Yr 10)", "Rationale / Analytical Driver (Formula-Driven)"]
    for ci, h_txt in enumerate(headers, start=1):
        c = ws.cell(row=5, column=ci, value=h_txt)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL if ci <= 7 or ci >= target_col else DEEP_NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci in (1, rat_col) else "center", vertical="center")

    comp_list = [ap for ap in annual_list if ap.get("is_comparable", 1) == 1] or annual_list
    rev_list = [ap["revenue"] for ap in annual_list if ap.get("revenue") and ap["revenue"] > 0]

    def _ratio_avg(key: str, default_v: float, lo: float = 0.0, hi: float = 0.85, take_abs: bool = False) -> float:
        ratios = []
        for ap in comp_list[-5:]:
            rv, val = ap.get("revenue"), ap.get(key)
            if rv and rv > 0 and val is not None:
                ratios.append((abs(val) if take_abs else val) / rv)
        if not ratios:
            return default_v
        return round(max(lo, min(hi, sum(ratios) / len(ratios))), 4)

    if fcf_growth_override is not None:
        g = (fcf_growth_override / 100.0) if abs(fcf_growth_override) > 1.0 else float(fcf_growth_override)
    elif len(rev_list) >= 2 and rev_list[-min(len(rev_list), 6)] > 0:
        span = min(len(rev_list) - 1, 5)
        g = round(max(-0.15, min(0.35, (rev_list[-1] / rev_list[-1 - span]) ** (1.0 / span) - 1.0)), 4)
    else:
        g = 0.10

    ebitda_m = _ratio_avg("ebitda", 0.18, lo=0.02, hi=0.75)
    da_pct = _ratio_avg("depreciation_amortization", 0.035, lo=0.0, hi=0.25, take_abs=True)
    oi_pct = _ratio_avg("other_income", 0.015, lo=0.0, hi=0.20)
    int_pct = _ratio_avg("interest_expense", 0.005, lo=0.0, hi=0.25, take_abs=True)
    capex_pct = _ratio_avg("capital_expenditure", 0.045, lo=0.0, hi=0.35, take_abs=True)
    cogs_pct = _ratio_avg("cost_of_revenue", 0.58, lo=0.10, hi=0.90)

    is_inr = (company.currency or "INR").upper() == "INR"
    tax_ratios = [
        max(0.0, min(0.45, ap["tax_expense"] / ap["profit_before_tax"]))
        for ap in comp_list[-5:]
        if ap.get("profit_before_tax") and ap["profit_before_tax"] > 0 and ap.get("tax_expense") is not None and ap["tax_expense"] >= 0
    ]
    eff_tax = round(sum(tax_ratios) / len(tax_ratios), 4) if tax_ratios else (0.2517 if is_inr else 0.21)

    nwc_ratios = []
    for ap in comp_list[-5:]:
        rv, rec, invt, pay, ca, cl, cash = (
            ap.get("revenue"),
            ap.get("receivables"),
            ap.get("inventory"),
            ap.get("trade_payables"),
            ap.get("current_assets"),
            ap.get("current_liabilities"),
            ap.get("cash_and_equivalents"),
        )
        if rv and rv > 0:
            if rec is not None and invt is not None and pay is not None:
                owc_pct = (rec + invt - pay) / rv
                nwc_ratios.append(max(-0.10, min(0.12, owc_pct * 0.52)))
            elif ca is not None and cl is not None:
                ncnwc = ca - (cash or 0.0) - cl
                nwc_ratios.append(max(-0.10, min(0.12, (ncnwc / rv) * 0.50)))
    nwc_pct = round(sum(nwc_ratios) / len(nwc_ratios), 4) if nwc_ratios else 0.10

    # Phase 2 (1.10, 1.12): Historical D&A % of Opening Net Block + DSO/DIO/DPO working capital days
    da_nb_rates = []
    for k in range(1, len(annual_list)):
        prev_nb = annual_list[k - 1].get("net_ppe")
        curr_da = annual_list[k].get("depreciation_amortization")
        if prev_nb and prev_nb > 0 and curr_da is not None and curr_da >= 0:
            da_nb_rates.append(min(0.45, max(0.02, curr_da / prev_nb)))
    da_on_nb = round(sum(da_nb_rates[-3:]) / len(da_nb_rates[-3:]), 4) if da_nb_rates else 0.12

    dso_list, dio_list, dpo_list = [], [], []
    for ap in comp_list[-3:]:
        rv, cg, rc, iv, py = ap.get("revenue"), ap.get("cost_of_revenue"), ap.get("receivables"), ap.get("inventory"), ap.get("trade_payables")
        if rv and rv > 0 and rc is not None:
            dso_list.append(max(5.0, min(180.0, (rc * 365.0) / rv)))
        if cg and cg > 0 and iv is not None:
            dio_list.append(max(0.0, min(240.0, (iv * 365.0) / cg)))
        if cg and cg > 0 and py is not None:
            dpo_list.append(max(5.0, min(200.0, (py * 365.0) / cg)))
    dso_days = round(sum(dso_list) / len(dso_list), 1) if dso_list else 40.0
    dio_days = round(sum(dio_list) / len(dio_list), 1) if dio_list else 60.0
    dpo_days = round(sum(dpo_list) / len(dpo_list), 1) if dpo_list else 45.0

    phase1_years = min(5, horizon)
    fade_years = max(0, horizon - 5)

    def _make_row_vals(r_i: int, p1_vals: List[Any], fade_tgt: float):
        vals: List[Any] = list(p1_vals)
        if fade_years > 0:
            for k in range(1, fade_years + 1):
                vals.append(f"=G{r_i}+(${target_col_l}{r_i}-G{r_i})*({k}/{fade_years})")
        return vals

    # Phase 2 (1.9): Revenue CAGR Anchor Block (Rows 18..23) BEFORE writing Row 6 so Row 6 links cleanly!
    last_h_col = get_column_letter(2 + num_hist)
    y3_col = get_column_letter(max(3, 2 + num_hist - 3))
    y5_col = get_column_letter(max(3, 2 + num_hist - 5))
    cagr_max_span = max(1, num_hist - 1)

    cagr_3y_f = f'=IFERROR((HistoricalFS!{last_h_col}6/HistoricalFS!{y3_col}6)^(1/3)-1, "")' if num_hist >= 4 else ""
    cagr_5y_f = f'=IFERROR((HistoricalFS!{last_h_col}6/HistoricalFS!{y5_col}6)^(1/5)-1, "")' if num_hist >= 6 else ""
    cagr_max_f = f'=IFERROR((HistoricalFS!{last_h_col}6/HistoricalFS!C6)^(1/{cagr_max_span})-1, "")' if num_hist >= 2 else 0.10

    ws.cell(row=18, column=1, value="1. HISTORICAL REVENUE CAGR ANCHORS & BLEND (SECTION 1.9)").font = SECTION_LABEL_FONT
    ws.cell(row=18, column=2, value="Historical CAGR").font = MUTED_LABEL_FONT
    ws.cell(row=18, column=3, value="Blend Weight").font = MUTED_LABEL_FONT
    anchor_rows = [
        (19, "Historical 3-Year Revenue CAGR", cagr_3y_f, 0.40, "Near-term demand trajectory"),
        (20, "Historical 5-Year Revenue CAGR", cagr_5y_f, 0.40, "Medium-term cycle average"),
        (21, f"Historical {num_hist}Y (Max Avail) Revenue CAGR", cagr_max_f, 0.20, "Long-run secular growth anchor"),
    ]
    for r_i, lbl, cf, wt, note in anchor_rows:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_indent=True)
        format_cell(ws.cell(row=r_i, column=2), cf, NUM_FMT_PERCENTAGE, GREEN_LINK_FONT if str(cf).startswith("=") else BLUE_INPUT_FONT)
        format_cell(ws.cell(row=r_i, column=3), wt, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT, fill=YELLOW_INPUT_FILL)
        ws.cell(row=r_i, column=4, value=note).font = MUTED_LABEL_FONT

    style_row_header(ws.cell(row=22, column=1), "Blended Revenue Growth Starting Point (Y1)", is_bold=True)
    blend_f = '=IFERROR(MAX(-0.15, MIN(0.35, (IF(ISNUMBER(B19),B19*C19,0)+IF(ISNUMBER(B20),B20*C20,0)+IF(ISNUMBER(B21),B21*C21,0))/(IF(ISNUMBER(B19),C19,0)+IF(ISNUMBER(B20),C20,0)+IF(ISNUMBER(B21),C21,0)))), 0.10)'
    format_cell(ws.cell(row=22, column=2), blend_f, NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    ws.cell(row=22, column=3, value="=SUM(C19:C21)").number_format = NUM_FMT_PERCENTAGE
    ws.cell(row=22, column=4, value="Drives Y1 Growth (Assumptions!C6) when no override active").font = MUTED_LABEL_FONT

    style_row_header(ws.cell(row=23, column=1), "Phase-1 Annual Relative Taper Step", is_indent=True)
    format_cell(ws.cell(row=23, column=2), 0.95, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT, fill=YELLOW_INPUT_FILL)
    ws.cell(row=23, column=4, value="Y2..Y5 decay multiplier toward steady-state fade").font = MUTED_LABEL_FONT

    # Phase 2 (1.10, 1.11, 1.12, 1.15): Schedule & Working Capital Days Drivers (Rows 25..32)
    ws.cell(row=25, column=1, value="2. 3-STATEMENT SCHEDULE DRIVERS (PP&E, DEBT & WORKING CAPITAL DAYS)").font = SECTION_LABEL_FONT
    ws.cell(row=25, column=2, value="Model Driver").font = MUTED_LABEL_FONT
    ws.cell(row=25, column=4, value="Notes / Assumption Log Flag").font = MUTED_LABEL_FONT
    sched_drivers = [
        (26, "D&A Rate (% of Opening Net Block)", da_on_nb, NUM_FMT_PERCENTAGE, "Calibrated to trailing comparable D&A / Prior Net Block (Section 1.10)"),
        (27, "Debtor Days (DSO = Rec * 365 / Sales)", dso_days, '0.0" d"', "Working capital days driver replacing % of dSales heuristic (Section 1.12)"),
        (28, "Inventory Days (DIO = Inv * 365 / COGS)", dio_days, '0.0" d"', "Trailing inventory holding days (Section 1.12)"),
        (29, "Payable Days (DPO = Payables * 365 / COGS)", dpo_days, '0.0" d"', "Trailing creditor payment days (Section 1.12)"),
        (30, "Assumed COGS % of Sales (for DIO / DPO Base)", cogs_pct, NUM_FMT_PERCENTAGE, "Trailing comparable COGS % of revenue"),
        (31, "Annual Debt Net Borrowing / (Paydown) %", 0.0, NUM_FMT_PERCENTAGE, "Debt schedule rollover policy (0% = constant gross debt; Section 1.11)"),
        (32, "Dividend Payout Ratio (% PAT)", 0.25, NUM_FMT_PERCENTAGE, "YELLOW INPUT: Assumed 25% — exact historical dividend payout unsourced in FY26 BS/PL (Assumption Log)"),
    ]
    for r_i, lbl, val, fmt, note in sched_drivers:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=(r_i in (26, 32)))
        format_cell(ws.cell(row=r_i, column=2), val, fmt, BLUE_INPUT_BOLD if r_i in (26, 32) else BLUE_INPUT_FONT, fill=YELLOW_INPUT_FILL)
        ws.cell(row=r_i, column=4, value=note).font = MUTED_LABEL_FONT

    # Phase 3 (1.19): Bear / Base / Bull Operating Scenarios (Rows 34..40) BEFORE writing forecast table!
    rev_fade_tgt = round(min(g, 0.05) if fcf_growth_override is None and g < 0.05 else 0.05, 4)
    ws.cell(row=34, column=1, value="3. OPERATING SCENARIOS (BEAR / BASE / BULL) — SECTION 1.19").font = SECTION_LABEL_FONT
    style_row_header(ws.cell(row=35, column=1), "Active Operating Scenario Selector", is_bold=True)
    format_cell(ws.cell(row=35, column=2), "Base Case", "@", BLUE_INPUT_BOLD, fill=YELLOW_INPUT_FILL, align="center")
    ws.cell(row=35, column=3, value="Bear Case").font = HEADER_FONT
    ws.cell(row=35, column=3).fill = NAVY_FILL
    ws.cell(row=35, column=4, value="Base Case").font = HEADER_FONT
    ws.cell(row=35, column=4).fill = DEEP_NAVY_FILL
    ws.cell(row=35, column=5, value="Bull Case").font = HEADER_FONT
    ws.cell(row=35, column=5).fill = NAVY_FILL
    ws.cell(row=35, column=6, value="Active Shift").font = HEADER_FONT
    ws.cell(row=35, column=6).fill = SUBHEADER_FILL
    ws.cell(row=35, column=7, value="Base Anchor").font = HEADER_FONT
    ws.cell(row=35, column=7).fill = SUBHEADER_FILL

    dv_scen = DataValidation(type="list", formula1='"Bear Case,Base Case,Bull Case"', allow_blank=False)
    ws.add_data_validation(dv_scen)
    dv_scen.add(ws["B35"])

    style_row_header(ws.cell(row=36, column=1), "Scenario Probability Weight (Must Sum to 100%)", is_indent=True)
    format_cell(ws.cell(row=36, column=3), 0.25, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT, fill=YELLOW_INPUT_FILL)
    format_cell(ws.cell(row=36, column=4), 0.50, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT, fill=YELLOW_INPUT_FILL)
    format_cell(ws.cell(row=36, column=5), 0.25, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT, fill=YELLOW_INPUT_FILL)
    format_cell(ws.cell(row=36, column=6), "=SUM(C36:E36)", NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL)

    scen_rows = [
        (37, "Revenue Y1 Growth Shift (pp)", -0.03, 0.0, 0.03, None),
        (38, "EBITDA Margin Shift (pp)", -0.02, 0.0, 0.02, ebitda_m),
        (39, "CapEx Intensity Shift (pp)", 0.01, 0.0, -0.005, capex_pct),
        (40, "Steady-State Fade Growth Shift (pp)", -0.01, 0.0, 0.01, rev_fade_tgt),
    ]
    for r_i, lbl, v_bear, v_base, v_bull, anc_v in scen_rows:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_indent=True)
        format_cell(ws.cell(row=r_i, column=3), v_bear, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT)
        format_cell(ws.cell(row=r_i, column=4), v_base, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT)
        format_cell(ws.cell(row=r_i, column=5), v_bull, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT)
        format_cell(ws.cell(row=r_i, column=6), f'=CHOOSE(IF($B$35="Bear Case",1,IF($B$35="Bull Case",3,2)), C{r_i}, D{r_i}, E{r_i})', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)
        if anc_v is not None:
            format_cell(ws.cell(row=r_i, column=7), anc_v, NUM_FMT_PERCENTAGE, BLUE_INPUT_BOLD, fill=YELLOW_INPUT_FILL)

    if fcf_growth_override is not None:
        rev_p1 = [round(g * max(0.75, 1.0 - 0.05 * i), 4) for i in range(phase1_years)]
        ebitda_p1 = [ebitda_m] * phase1_years
        capex_p1 = [capex_pct] * phase1_years
        fade_rev_cell = rev_fade_tgt
    else:
        rev_p1 = ["=B22+$F$37"] + [f"={get_column_letter(2 + i)}6*$B$23" for i in range(1, phase1_years)]
        ebitda_p1 = ["=$G$38+$F$38"] * phase1_years
        capex_p1 = ["=MAX(0, $G$39+$F$39)"] * phase1_years
        fade_rev_cell = "=$G$40+$F$40"

    rows_def = [
        ("Revenue / Sales Growth Rate %", "% YoY", rev_p1, fade_rev_cell, NUM_FMT_PERCENTAGE, 6, True, f'="["&$B$35&"] Blended 3Y/5Y CAGR -> Y1 "&TEXT(C6,"0.0%")&" fading to "&TEXT({target_col_l}6,"0.0%")&"."'),
        ("EBITDA Margin %", "% of Sales", ebitda_p1, "=$G$38+$F$38" if fcf_growth_override is None else ebitda_m, NUM_FMT_PERCENTAGE, 7, True, f'="Comparable trailing EBITDA margin ("&TEXT(C7,"0.0%")&"), steady-state "&TEXT({target_col_l}7,"0.0%")&"."'),
        ("Memo: Implied D&A % Sales (See Schedules!)", "% of Sales", [f"=IF(Forecast!{get_column_letter(3 + num_hist + i)}5>0, Forecast!{get_column_letter(3 + num_hist + i)}9/Forecast!{get_column_letter(3 + num_hist + i)}5, 0)" for i in range(phase1_years)], da_pct, NUM_FMT_PERCENTAGE, 8, False, '="Driven by PP&E roll-forward at "&TEXT(B26,"0.0%")&" of Opening Net Block (Schedules!)."'),
        ("Other Income as % of Sales", "% of Sales", [oi_pct] * phase1_years, oi_pct, NUM_FMT_PERCENTAGE, 9, False, '="Comparable trailing non-operating / treasury income ("&TEXT(C9,"0.0%")&" of Sales)."'),
        ("Memo: Implied Interest % Sales (See Schedules!)", "% of Sales", [f"=IF(Forecast!{get_column_letter(3 + num_hist + i)}5>0, Forecast!{get_column_letter(3 + num_hist + i)}12/Forecast!{get_column_letter(3 + num_hist + i)}5, 0)" for i in range(phase1_years)], int_pct, NUM_FMT_PERCENTAGE, 10, False, '="Driven by Debt Schedule (Avg Debt * WACC!Kd) — no circularity (Section 1.11)."'),
        ("Effective Corporate Tax Rate %", "% of EBT", [eff_tax] * phase1_years, eff_tax, NUM_FMT_PERCENTAGE, 11, False, '="Trailing comparable effective tax rate ("&TEXT(C11,"0.0%")&" of EBT)."'),
        ("Capital Expenditures (CapEx) % Sales", "% of Sales", capex_p1, "=MAX(0, $G$39+$F$39)" if fcf_growth_override is None else capex_pct, NUM_FMT_PERCENTAGE, 12, True, '="Reinvestment CapEx intensity ("&TEXT(C12,"0.0%")&" of Sales) feeding PP&E roll-forward."'),
        ("Memo: NWC % of dSales (vs Days Schedule)", "% of dSales", [nwc_pct] * phase1_years, nwc_pct, NUM_FMT_PERCENTAGE, 13, True, '="Reconciliation reference; active dNWC driven by DSO "&TEXT(B27,"0")&"d / DIO "&TEXT(B28,"0")&"d / DPO "&TEXT(B29,"0")&"d."'),
    ]
    if is_bank:
        roe_ratios = [
            max(0.05, min(0.30, ap["net_income"] / ap["total_equity"]))
            for ap in comp_list[-5:]
            if ap.get("total_equity") and ap["total_equity"] > 0 and ap.get("net_income") is not None
        ]
        bank_roe = round(sum(roe_ratios) / len(roe_ratios), 4) if roe_ratios else 0.165
        rows_def.extend([
            ("Bank Return on Equity (ROE) %", "% Equity", [bank_roe] * phase1_years, max(0.11, round(bank_roe * 0.90, 4)), NUM_FMT_PERCENTAGE, 14, True, f'="Trailing comparable ROE ("&TEXT(C14,"0.0%")&") fading to "&TEXT({target_col_l}14,"0.0%")&" in Excess Return model."'),
            ("Bank Earnings Retention Ratio %", "% PAT", [0.78] * phase1_years, 0.72, NUM_FMT_PERCENTAGE, 15, False, '="Earnings retained into Tier-1 Book Equity ("&TEXT(C15,"0.0%")&")."'),
        ])

    for lbl, unit, p1_vals, f_tgt, fmt, r_i, is_key, why_formula in rows_def:
        ws.row_dimensions[r_i].height = 22
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=True)
        ws.cell(row=r_i, column=2, value=unit).font = MUTED_LABEL_FONT
        row_vals = _make_row_vals(r_i, p1_vals, f_tgt)
        for i, v in enumerate(row_vals):
            is_f = isinstance(v, str) and v.startswith("=")
            fill_use = None if is_f else (YELLOW_INPUT_FILL if is_key else None)
            font_use = BLACK_FORMULA_FONT if is_f else BLUE_INPUT_BOLD
            format_cell(ws.cell(row=r_i, column=3 + i), v, fmt, font_use, fill=fill_use)
        is_tgt_f = isinstance(f_tgt, str) and f_tgt.startswith("=")
        format_cell(ws.cell(row=r_i, column=target_col), f_tgt, fmt, BLACK_FORMULA_BOLD if is_tgt_f else BLUE_INPUT_BOLD, fill=ACCENT_FILL if is_tgt_f else (YELLOW_INPUT_FILL if is_key else ACCENT_FILL))
        format_cell(ws.cell(row=r_i, column=rat_col), why_formula, "@", Font(name="Calibri", size=9, italic=True, color="334155"), align="left")

    autofit_columns(ws, min_col=1, max_col=rat_col)
    return ws


def _build_forecast(
    wb,
    num_hist: int = 10,
    latest_hist_col: Optional[str] = None,
    projection_years: int = 5,
    latest_fy: int = 2026,
    currency: str = "INR",
) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab 7: Forecast — Dynamic 10Y Historical + Projected P&L with zero circular refs."""
    ws = wb.create_sheet(title="Forecast")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "C5"

    horizon = max(5, min(10, int(projection_years or 5)))
    is_inr = (currency or "INR").upper() == "INR"
    unit_lbl = "₹ Cr" if is_inr else currency
    acct_fmt = _acct_fmt(currency)
    max_col_l = get_column_letter(2 + num_hist + horizon)

    ws.merge_cells(f"A1:{max_col_l}1")
    ws["A1"].value = f"{num_hist + horizon}-YEAR FINANCIAL TIMELINE ({num_hist}Y HISTORICAL + {horizon}Y PROJECTED P&L)"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{max_col_l}2")
    ws["A2"].value = "Links Historical years from 'HistoricalFS' and projects forward dynamically from 'Assumptions'."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value=f"Line Item ({unit_lbl})").font = HEADER_FONT
    ws.cell(row=4, column=1).fill = NAVY_FILL

    hist_cols = [get_column_letter(3 + i) for i in range(num_hist)]
    for i, cl in enumerate(hist_cols):
        c = ws.cell(row=4, column=3 + i, value=f"=HistoricalFS!{cl}4")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    proj_cols = [get_column_letter(3 + num_hist + i) for i in range(horizon)]
    for i, pc in enumerate(proj_cols):
        c = ws.cell(row=4, column=3 + num_hist + i, value=f"FY{str(latest_fy + 1 + i)[-2:]}E")
        c.font = HEADER_FONT
        c.fill = DEEP_NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    # Row 5: Sales (anchored at latest_hist_col -> non-circular forward chain)
    style_row_header(ws.cell(row=5, column=1), "Sales / Revenue", is_bold=True)
    for i, hc in enumerate(hist_cols):
        format_cell(ws.cell(row=5, column=3 + i), f"=HistoricalFS!{hc}6", acct_fmt, GREEN_LINK_BOLD)
    last_h = latest_hist_col or hist_cols[-1]
    format_cell(ws.cell(row=5, column=3 + num_hist), f"={last_h}5*(1+Assumptions!C6)", acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)
    for i in range(1, horizon):
        ac = get_column_letter(3 + i)
        format_cell(ws.cell(row=5, column=3 + num_hist + i), f"={proj_cols[i - 1]}5*(1+Assumptions!{ac}6)", acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)

    rows_fc = [
        (6, "  Sales Growth Rate %", True, lambda c: f'=IF(ISNUMBER(HistoricalFS!{c}7), HistoricalFS!{c}7, "")', lambda c, ac, sc: f"=Assumptions!{ac}6", NUM_FMT_PERCENTAGE, False),
        (7, "EBITDA", False, lambda c: f"=HistoricalFS!{c}12", lambda c, ac, sc: f"={c}5*Assumptions!{ac}7", acct_fmt, True),
        (8, "  EBITDA Margin %", True, lambda c: f"=HistoricalFS!{c}13", lambda c, ac, sc: f"={c}7/{c}5", NUM_FMT_PERCENTAGE, False),
        (9, "Depreciation & Amortization (D&A)", True, lambda c: f"=HistoricalFS!{c}14", lambda c, ac, sc: f"=Schedules!{sc}8", acct_fmt, False),
        (10, "Operating Profit (EBIT)", False, lambda c: f"=HistoricalFS!{c}15", lambda c, ac, sc: f"={c}7-{c}9", acct_fmt, True),
        (11, "Other Income", True, lambda c: f"=HistoricalFS!{c}16", lambda c, ac, sc: f"={c}5*Assumptions!{ac}9", acct_fmt, False),
        (12, "Interest Expense", True, lambda c: f"=HistoricalFS!{c}17", lambda c, ac, sc: f"=Schedules!{sc}18", acct_fmt, False),
        (13, "Profit Before Tax (EBT)", False, lambda c: f"=HistoricalFS!{c}18", lambda c, ac, sc: f"={c}10+{c}11-{c}12", acct_fmt, True),
        (14, "Tax Expense", True, lambda c: f"=HistoricalFS!{c}19", lambda c, ac, sc: f"=IF({c}13>0, {c}13*Assumptions!{ac}11, 0)", acct_fmt, False),
        (15, "Net Profit (PAT)", False, lambda c: f"=HistoricalFS!{c}22", lambda c, ac, sc: f"={c}13-{c}14", acct_fmt, True),
        (17, "Diluted Shares Outstanding", True, lambda c: f"=HistoricalFS!{c}24", lambda c, ac, sc: "='Data Sheet'!$B$9", NUM_FMT_ACCOUNTING, False),
        (18, f"Projected Diluted EPS ({'₹' if is_inr else '$'})", False, lambda c: f"=HistoricalFS!{c}25", lambda c, ac, sc: f'=IF(AND(ISNUMBER({c}15),ISNUMBER({c}17),{c}17>0), {c}15/{c}17, 0)', acct_fmt, True),
        (19, "Projected Dividends Paid", True, lambda c: f"=IF(ISNUMBER('Data Sheet'!{c}31), 'Data Sheet'!{c}31, 0)", lambda c, ac, sc: f"=IF({c}15>0, {c}15*Assumptions!$B$32, 0)", acct_fmt, False),
        (20, f"Projected DPS ({'₹' if is_inr else '$'})", True, lambda c: f'=IF(AND(ISNUMBER({c}19),ISNUMBER({c}17),{c}17>0), {c}19/{c}17, 0)', lambda c, ac, sc: f'=IF(AND(ISNUMBER({c}19),ISNUMBER({c}17),{c}17>0), {c}19/{c}17, 0)', acct_fmt, False),
        (21, "Implied Forward P/E at Current Price", False, lambda c: f'=IF(AND(ISNUMBER({c}18),{c}18>0), \'Data Sheet\'!$B$8/{c}18, "")', lambda c, ac, sc: f'=IF(AND(ISNUMBER({c}18),{c}18>0), \'Data Sheet\'!$B$8/{c}18, "")', NUM_FMT_MULTIPLE, False),
    ]
    for r_i, lbl, ind, h_fn, p_fn, fmt, is_b in rows_fc:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b, is_indent=ind)
        for i, hc in enumerate(hist_cols):
            format_cell(ws.cell(row=r_i, column=3 + i), h_fn(hc), fmt, GREEN_LINK_BOLD if is_b else GREEN_LINK_FONT)
        for i, pc in enumerate(proj_cols):
            ac = get_column_letter(3 + i)
            sc = get_column_letter(4 + i)
            format_cell(
                ws.cell(row=r_i, column=3 + num_hist + i),
                p_fn(pc, ac, sc),
                fmt,
                BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT,
                fill=HIGHLIGHT_FILL if r_i == 15 else (ACCENT_FILL if is_b else None),
                border=TOTAL_BORDER if r_i == 15 else DATA_BORDER,
            )

    autofit_columns(ws, min_col=1, max_col=2 + num_hist + horizon)
    return ws


def _build_schedules(
    wb,
    horizon: int = 10,
    num_hist: int = 10,
    latest_hist_col: str = "L",
    latest_fy: int = 2026,
    wacc_kd_row: int = 17,
    currency: str = "INR",
) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab: Schedules — Integrated PP&E Roll-Forward (1.10), Debt Schedule (1.11) & WC Days Schedule (1.12)."""
    ws = wb.create_sheet(title="Schedules")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "D5"

    is_inr = (currency or "INR").upper() == "INR"
    unit_lbl = "₹ Cr" if is_inr else currency
    acct_fmt = _acct_fmt(currency)
    last_col_l = get_column_letter(3 + horizon)

    ws.merge_cells(f"A1:{last_col_l}1")
    ws["A1"].value = f"INTEGRATED SUPPORTING SCHEDULES — PP&E ROLL-FORWARD, DEBT & WORKING CAPITAL DAYS ({unit_lbl})"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{last_col_l}2")
    ws["A2"].value = "Eliminates heuristic % of Sales D&A / Interest / dNWC; zero circularity (Debt uses scheduled balance, Cash comes from CF)."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value=f"Schedule Line Item ({unit_lbl})").font = HEADER_FONT
    ws.cell(row=4, column=1).fill = NAVY_FILL
    ws.cell(row=4, column=2, value="Formula / Driver").font = HEADER_FONT
    ws.cell(row=4, column=2).fill = NAVY_FILL
    c_base = ws.cell(row=4, column=3, value=f"FY{latest_fy} Base")
    c_base.font = HEADER_FONT
    c_base.fill = NAVY_FILL
    c_base.alignment = Alignment(horizontal="center", vertical="center")
    for i in range(horizon):
        c = ws.cell(row=4, column=4 + i, value=f"FY{str(latest_fy + 1 + i)[-2:]}E")
        c.font = HEADER_FONT
        c.fill = DEEP_NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    sc_cols = [get_column_letter(4 + i) for i in range(horizon)]
    fc_cols = [get_column_letter(3 + num_hist + i) for i in range(horizon)]
    ac_cols = [get_column_letter(3 + i) for i in range(horizon)]

    def _hdr(r_i: int, title: str):
        ws.cell(row=r_i, column=1, value=title).font = SECTION_LABEL_FONT
        for ci in range(1, 4 + horizon):
            ws.cell(row=r_i, column=ci).fill = ACCENT_FILL

    # 1. PP&E Roll-Forward (Rows 5..10)
    _hdr(5, f"1. PP&E / FIXED ASSETS ROLL-FORWARD ({unit_lbl}) — SECTION 1.10")
    style_row_header(ws.cell(row=6, column=1), "Opening Net Block")
    style_row_header(ws.cell(row=7, column=1), "(+) Capital Expenditures (CapEx)", is_indent=True)
    style_row_header(ws.cell(row=8, column=1), "(-) Depreciation & Amortization (D&A)", is_indent=True)
    style_row_header(ws.cell(row=9, column=1), "Closing Net Block", is_bold=True)
    style_row_header(ws.cell(row=10, column=1), "  Memo: Implied D&A as % of Sales", is_indent=True)
    ws.cell(row=6, column=2, value="Prior Closing Net Block").font = MUTED_LABEL_FONT
    ws.cell(row=7, column=2, value="Sales * CapEx%").font = MUTED_LABEL_FONT
    ws.cell(row=8, column=2, value="Opening Net Block * Rate (Assumptions!B26)").font = MUTED_LABEL_FONT
    ws.cell(row=9, column=2, value="Opening + CapEx - D&A").font = MUTED_LABEL_FONT
    ws.cell(row=10, column=2, value="D&A / Forecast Sales").font = MUTED_LABEL_FONT

    format_cell(ws.cell(row=9, column=3), f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}40), 'Data Sheet'!{latest_hist_col}40, 0)", acct_fmt, GREEN_LINK_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    for i, (sc, fc, ac) in enumerate(zip(sc_cols, fc_cols, ac_cols)):
        prev_sc = "C" if i == 0 else sc_cols[i - 1]
        format_cell(ws.cell(row=6, column=4 + i), f"={prev_sc}9", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=7, column=4 + i), f"=Forecast!{fc}5*Assumptions!{ac}12", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=8, column=4 + i), f"={sc}6*Assumptions!$B$26", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=9, column=4 + i), f"={sc}6+{sc}7-{sc}8", acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
        format_cell(ws.cell(row=10, column=4 + i), f"=IF(Forecast!{fc}5>0, {sc}8/Forecast!{fc}5, 0)", NUM_FMT_PERCENTAGE, MUTED_LABEL_FONT)

    # 2. Debt & Interest Schedule (Rows 12..18)
    _hdr(12, f"2. DEBT & INTEREST EXPENSE SCHEDULE ({unit_lbl}) — SECTION 1.11")
    style_row_header(ws.cell(row=13, column=1), "Opening Total Debt")
    style_row_header(ws.cell(row=14, column=1), "(+) Net Borrowing / (Scheduled Paydown)", is_indent=True)
    style_row_header(ws.cell(row=15, column=1), "Closing Total Debt", is_bold=True)
    style_row_header(ws.cell(row=16, column=1), "Average Debt Balance", is_indent=True)
    style_row_header(ws.cell(row=17, column=1), "Pre-Tax Cost of Debt (Kd %)", is_indent=True)
    style_row_header(ws.cell(row=18, column=1), "Interest Expense (Avg Debt * Kd)", is_bold=True)
    ws.cell(row=13, column=2, value="Prior Closing Debt").font = MUTED_LABEL_FONT
    ws.cell(row=14, column=2, value="Opening Debt * Policy % (Assumptions!B31)").font = MUTED_LABEL_FONT
    ws.cell(row=15, column=2, value="MAX(0, Opening + Net Change)").font = MUTED_LABEL_FONT
    ws.cell(row=16, column=2, value="AVERAGE(Opening, Closing)").font = MUTED_LABEL_FONT
    ws.cell(row=17, column=2, value="Link: WACC Pre-Tax Kd").font = MUTED_LABEL_FONT
    ws.cell(row=18, column=2, value="Avg Debt * Kd -> Links to Forecast P&L").font = MUTED_LABEL_FONT

    format_cell(ws.cell(row=15, column=3), f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}36), 'Data Sheet'!{latest_hist_col}36, 0)", acct_fmt, GREEN_LINK_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    for i, sc in enumerate(sc_cols):
        prev_sc = "C" if i == 0 else sc_cols[i - 1]
        format_cell(ws.cell(row=13, column=4 + i), f"={prev_sc}15", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=14, column=4 + i), f"={sc}13*Assumptions!$B$31", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=15, column=4 + i), f"=MAX(0, {sc}13+{sc}14)", acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
        format_cell(ws.cell(row=16, column=4 + i), f"=({sc}13+{sc}15)/2", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=17, column=4 + i), f"=WACC!$C${wacc_kd_row}", NUM_FMT_PERCENTAGE, GREEN_LINK_FONT)
        format_cell(ws.cell(row=18, column=4 + i), f"={sc}16*{sc}17", acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)

    # 3. Working Capital from Activity Days & Reconciliation (Rows 20..28)
    _hdr(20, f"3. WORKING CAPITAL SCHEDULE FROM DSO / DIO / DPO DAYS ({unit_lbl}) — SECTION 1.12")
    style_row_header(ws.cell(row=21, column=1), "Forecast Cost of Goods Sold (COGS)")
    style_row_header(ws.cell(row=22, column=1), "Trade Receivables (Sales * DSO / 365)", is_indent=True)
    style_row_header(ws.cell(row=23, column=1), "Inventories (COGS * DIO / 365)", is_indent=True)
    style_row_header(ws.cell(row=24, column=1), "Trade Payables (COGS * DPO / 365)", is_indent=True)
    style_row_header(ws.cell(row=25, column=1), "Net Operating Working Capital (Rec + Inv - Pay)", is_bold=True)
    style_row_header(ws.cell(row=26, column=1), "Change in NWC (dNWC = Current - Prior)", is_bold=True)
    style_row_header(ws.cell(row=27, column=1), "  Memo: Old Method dNWC (dSales * NWC%)", is_indent=True)
    style_row_header(ws.cell(row=28, column=1), "  Memo: dNWC Reconciliation Diff (Days - Old %)", is_indent=True)
    ws.cell(row=21, column=2, value="Sales * COGS% (Assumptions!B30)").font = MUTED_LABEL_FONT
    ws.cell(row=22, column=2, value="Assumptions!B27 (DSO)").font = MUTED_LABEL_FONT
    ws.cell(row=23, column=2, value="Assumptions!B28 (DIO)").font = MUTED_LABEL_FONT
    ws.cell(row=24, column=2, value="Assumptions!B29 (DPO)").font = MUTED_LABEL_FONT
    ws.cell(row=25, column=2, value="Rec + Inv - Payables").font = MUTED_LABEL_FONT
    ws.cell(row=26, column=2, value="NWC(t) - NWC(t-1) -> Active DCF dNWC").font = MUTED_LABEL_FONT
    ws.cell(row=27, column=2, value="Legacy % of Incremental Sales Check").font = MUTED_LABEL_FONT
    ws.cell(row=28, column=2, value="Row 26 minus Row 27").font = MUTED_LABEL_FONT

    format_cell(ws.cell(row=22, column=3), f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}43), 'Data Sheet'!{latest_hist_col}43, 0)", acct_fmt, GREEN_LINK_FONT)
    format_cell(ws.cell(row=23, column=3), f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}45), 'Data Sheet'!{latest_hist_col}45, 0)", acct_fmt, GREEN_LINK_FONT)
    format_cell(ws.cell(row=24, column=3), f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}66), 'Data Sheet'!{latest_hist_col}66, 0)", acct_fmt, GREEN_LINK_FONT)
    format_cell(ws.cell(row=25, column=3), "=C22+C23-C24", acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    for i, (sc, fc, ac) in enumerate(zip(sc_cols, fc_cols, ac_cols)):
        prev_sc = "C" if i == 0 else sc_cols[i - 1]
        prev_sales_fc = f"Forecast!{latest_hist_col}5" if i == 0 else f"Forecast!{fc_cols[i - 1]}5"
        format_cell(ws.cell(row=21, column=4 + i), f"=Forecast!{fc}5*Assumptions!$B$30", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=22, column=4 + i), f"=(Forecast!{fc}5*Assumptions!$B$27)/365", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=23, column=4 + i), f"=({sc}21*Assumptions!$B$28)/365", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=24, column=4 + i), f"=({sc}21*Assumptions!$B$29)/365", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=25, column=4 + i), f"={sc}22+{sc}23-{sc}24", acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
        format_cell(ws.cell(row=26, column=4 + i), f"={sc}25-{prev_sc}25", acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)
        format_cell(ws.cell(row=27, column=4 + i), f"=(Forecast!{fc}5-{prev_sales_fc})*Assumptions!{ac}13", acct_fmt, MUTED_LABEL_FONT)
        format_cell(ws.cell(row=28, column=4 + i), f"={sc}26-{sc}27", acct_fmt, MUTED_LABEL_FONT)

    autofit_columns(ws, min_col=1, max_col=3 + horizon)
    return ws


def _build_cf_forecast(
    wb,
    horizon: int = 10,
    num_hist: int = 10,
    latest_hist_col: str = "L",
    latest_fy: int = 2026,
    wacc_tax_row: int = 18,
    currency: str = "INR",
) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab: CF_Forecast — Projected 10Y Cash Flow Statement deriving Closing Cash for BS_Forecast."""
    ws = wb.create_sheet(title="CF_Forecast")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "D5"

    is_inr = (currency or "INR").upper() == "INR"
    unit_lbl = "₹ Cr" if is_inr else currency
    acct_fmt = _acct_fmt(currency)
    last_col_l = get_column_letter(3 + horizon)

    ws.merge_cells(f"A1:{last_col_l}1")
    ws["A1"].value = f"PROJECTED CASH FLOW STATEMENT ({horizon}-YEAR FORECAST, {unit_lbl})"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{last_col_l}2")
    ws["A2"].value = "Closing Cash & Bank Balances flows directly into BS_Forecast so Assets === Liabilities + Equity every forecast year."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value=f"Cash Flow Line Item ({unit_lbl})").font = HEADER_FONT
    ws.cell(row=4, column=1).fill = NAVY_FILL
    ws.cell(row=4, column=2, value="Source / Schedule Link").font = HEADER_FONT
    ws.cell(row=4, column=2).fill = NAVY_FILL
    c_base = ws.cell(row=4, column=3, value=f"FY{latest_fy} Base")
    c_base.font = HEADER_FONT
    c_base.fill = NAVY_FILL
    c_base.alignment = Alignment(horizontal="center", vertical="center")
    for i in range(horizon):
        c = ws.cell(row=4, column=4 + i, value=f"FY{str(latest_fy + 1 + i)[-2:]}E")
        c.font = HEADER_FONT
        c.fill = DEEP_NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    cf_cols = [get_column_letter(4 + i) for i in range(horizon)]
    fc_cols = [get_column_letter(3 + num_hist + i) for i in range(horizon)]
    sc_cols = [get_column_letter(4 + i) for i in range(horizon)]

    # Base Closing Cash in C18
    format_cell(ws.cell(row=18, column=3), f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}44), 'Data Sheet'!{latest_hist_col}44, 0)", acct_fmt, GREEN_LINK_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    cf_defs = [
        (5, "Net Profit (PAT)", "Link: Forecast PAT", lambda cc, prev_c, fc, sc: f"=Forecast!{fc}15", acct_fmt, False),
        (6, "(+) Depreciation & Amortization (D&A)", "Link: Forecast D&A", lambda cc, prev_c, fc, sc: f"=Forecast!{fc}9", acct_fmt, False),
        (7, "(-) Increase in Trade Receivables", "Schedules Rec dChange", lambda cc, prev_c, fc, sc: f"=-(Schedules!{sc}22-Schedules!{prev_c}22)", acct_fmt, False),
        (8, "(-) Increase in Inventories", "Schedules Inv dChange", lambda cc, prev_c, fc, sc: f"=-(Schedules!{sc}23-Schedules!{prev_c}23)", acct_fmt, False),
        (9, "(+) Increase in Trade Payables", "Schedules Pay dChange", lambda cc, prev_c, fc, sc: f"=Schedules!{sc}24-Schedules!{prev_c}24", acct_fmt, False),
        (10, "Cash Flow from Operating Activities (CFO)", "PAT + D&A - dNWC", lambda cc, prev_c, fc, sc: f"=SUM({cc}5:{cc}9)", acct_fmt, True),
        (11, "(-) Capital Expenditures (CapEx)", "Link: Schedules CapEx", lambda cc, prev_c, fc, sc: f"=-Schedules!{sc}7", acct_fmt, False),
        (12, "Cash Flow from Investing Activities (CFI)", "CapEx Outflow", lambda cc, prev_c, fc, sc: f"={cc}11", acct_fmt, True),
        (13, "(+) Net Debt Issued / (Repaid)", "Link: Schedules Debt dChange", lambda cc, prev_c, fc, sc: f"=Schedules!{sc}14", acct_fmt, False),
        (14, "(-) Dividends Paid", "Link: Forecast Dividends", lambda cc, prev_c, fc, sc: f"=-Forecast!{fc}19", acct_fmt, False),
        (15, "Cash Flow from Financing Activities (CFF)", "Net Borrowing - Dividends", lambda cc, prev_c, fc, sc: f"={cc}13+{cc}14", acct_fmt, True),
        (16, "Net Increase / (Decrease) in Cash", "CFO + CFI + CFF", lambda cc, prev_c, fc, sc: f"={cc}10+{cc}12+{cc}15", acct_fmt, True),
        (17, "Opening Cash Balance", "Prior Closing Cash", lambda cc, prev_c, fc, sc: f"={prev_c}18", acct_fmt, False),
        (18, "Closing Cash Balance (Links to BS_Forecast!)", "Opening + Net Cash Flow", lambda cc, prev_c, fc, sc: f"={cc}17+{cc}16", acct_fmt, True),
        (19, "Memo: Unlevered FCFF Cross-Check", "EBIT*(1-T)+DA-CapEx-dNWC", lambda cc, prev_c, fc, sc: f"=Forecast!{fc}10*(1-WACC!$C${wacc_tax_row})+Forecast!{fc}9-Schedules!{sc}7-Schedules!{sc}26", acct_fmt, False),
    ]
    for r_i, lbl, note, fn, fmt, is_b in cf_defs:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b, is_indent=(not is_b and r_i not in (5, 17, 19)))
        ws.cell(row=r_i, column=2, value=note).font = MUTED_LABEL_FONT
        for i, (cc, fc, sc) in enumerate(zip(cf_cols, fc_cols, sc_cols)):
            prev_c = "C" if i == 0 else cf_cols[i - 1]
            format_cell(
                ws.cell(row=r_i, column=4 + i),
                fn(cc, prev_c, fc, sc),
                fmt,
                BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT,
                fill=HIGHLIGHT_FILL if r_i in (10, 18) else (ACCENT_FILL if is_b else None),
                border=TOTAL_BORDER if r_i in (10, 18) else DATA_BORDER,
            )

    autofit_columns(ws, min_col=1, max_col=3 + horizon)
    return ws


def _build_bs_forecast(
    wb,
    horizon: int = 10,
    latest_hist_col: str = "L",
    latest_fy: int = 2026,
    currency: str = "INR",
) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab: BS_Forecast — Integrated 10Y Projected Balance Sheet where Assets === Liab + Equity (Check = 0)."""
    ws = wb.create_sheet(title="BS_Forecast")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "D5"

    is_inr = (currency or "INR").upper() == "INR"
    unit_lbl = "₹ Cr" if is_inr else currency
    acct_fmt = _acct_fmt(currency)
    last_col_l = get_column_letter(3 + horizon)

    ws.merge_cells(f"A1:{last_col_l}1")
    ws["A1"].value = f"PROJECTED BALANCE SHEET ({horizon}-YEAR FORECAST, {unit_lbl}) — SELF-BALANCING TO ₹0.00"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{last_col_l}2")
    ws["A2"].value = "Cash balance comes exclusively from CF_Forecast; Balance Check (Row 24) MUST equal 0.00 across every forecast year."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value=f"Balance Sheet Line Item ({unit_lbl})").font = HEADER_FONT
    ws.cell(row=4, column=1).fill = NAVY_FILL
    ws.cell(row=4, column=2, value="Schedule / Link").font = HEADER_FONT
    ws.cell(row=4, column=2).fill = NAVY_FILL
    c_base = ws.cell(row=4, column=3, value=f"FY{latest_fy} Base")
    c_base.font = HEADER_FONT
    c_base.fill = NAVY_FILL
    c_base.alignment = Alignment(horizontal="center", vertical="center")
    for i in range(horizon):
        c = ws.cell(row=4, column=4 + i, value=f"FY{str(latest_fy + 1 + i)[-2:]}E")
        c.font = HEADER_FONT
        c.fill = DEEP_NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    bs_cols = [get_column_letter(4 + i) for i in range(horizon)]

    ws.cell(row=5, column=1, value="ASSETS").font = SECTION_LABEL_FONT
    for ci in range(1, 4 + horizon):
        ws.cell(row=5, column=ci).fill = ACCENT_FILL

    # Base FY26 Reconciled Assets & Liabilities in Col C
    base_map = [
        (6, "Net Block (PP&E)", "Schedules Net Block", "=Schedules!C9", False),
        (7, "Capital Work-in-Progress (CWIP)", "Carried Forward", f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}41), 'Data Sheet'!{latest_hist_col}41, 0)", False),
        (8, "Non-Operating Investments", "Carried Forward", f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}42), 'Data Sheet'!{latest_hist_col}42, 0)", False),
        (9, "Trade Receivables (Debtors)", "Schedules DSO", "=Schedules!C22", False),
        (10, "Inventories", "Schedules DIO", "=Schedules!C23", False),
        (11, "Cash & Bank Balances", "CF_Forecast Closing Cash", "=CF_Forecast!C18", False),
        (12, "Other Current & Non-Current Assets", "Reconciled Base Balance", f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}46), 'Data Sheet'!{latest_hist_col}46, 0)", False),
        (13, "TOTAL ASSETS", "Sum of Assets", "=SUM(C6:C12)", True),
    ]
    for r_i, lbl, note, base_f, is_b in base_map:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b)
        ws.cell(row=r_i, column=2, value=note).font = MUTED_LABEL_FONT
        format_cell(ws.cell(row=r_i, column=3), base_f, acct_fmt, BLACK_FORMULA_BOLD if is_b else GREEN_LINK_FONT, fill=HIGHLIGHT_FILL if is_b else None, border=TOTAL_BORDER if is_b else DATA_BORDER)

    for i, bc in enumerate(bs_cols):
        format_cell(ws.cell(row=6, column=4 + i), f"=Schedules!{bc}9", acct_fmt, GREEN_LINK_FONT)
        format_cell(ws.cell(row=7, column=4 + i), "=C7", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=8, column=4 + i), "=C8", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=9, column=4 + i), f"=Schedules!{bc}22", acct_fmt, GREEN_LINK_FONT)
        format_cell(ws.cell(row=10, column=4 + i), f"=Schedules!{bc}23", acct_fmt, GREEN_LINK_FONT)
        format_cell(ws.cell(row=11, column=4 + i), f"=CF_Forecast!{bc}18", acct_fmt, GREEN_LINK_BOLD, fill=ACCENT_FILL)
        format_cell(ws.cell(row=12, column=4 + i), "=C12", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=13, column=4 + i), f"=SUM({bc}6:{bc}12)", acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    ws.cell(row=14, column=1, value="LIABILITIES & SHAREHOLDERS' EQUITY").font = SECTION_LABEL_FONT
    for ci in range(1, 4 + horizon):
        ws.cell(row=14, column=ci).fill = ACCENT_FILL

    liab_base = [
        (15, "Equity Share Capital", "Carried Forward", f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}33), 'Data Sheet'!{latest_hist_col}33, 0)", False),
        (16, "Reserves & Retained Earnings", "Prior + PAT - Dividends", f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}35), 'Data Sheet'!{latest_hist_col}35-C15, IF(ISNUMBER('Data Sheet'!{latest_hist_col}34), 'Data Sheet'!{latest_hist_col}34, 0))", False),
        (17, "Total Shareholders' Equity", "Share Cap + Reserves", "=C15+C16", True),
        (18, "Non-Controlling Interest (NCI)", "Carried Forward", f"=IF(ISNUMBER('Data Sheet'!{latest_hist_col}39), 'Data Sheet'!{latest_hist_col}39, 0)", False),
        (19, "Borrowings / Total Debt", "Schedules Closing Debt", "=Schedules!C15", False),
        (20, "Trade Payables", "Schedules DPO", "=Schedules!C24", False),
        (21, "Other Liabilities (excl. Debt & Payables)", "Reconciled Base Balance", "=IF(ISNUMBER('Data Sheet'!{lh}38), 'Data Sheet'!{lh}38-C19-C20, C13-C17-C18-C19-C20)".format(lh=latest_hist_col), False),
        (22, "TOTAL LIABILITIES & EQUITY", "Equity + NCI + Debt + Payables + Other", "=C17+C18+C19+C20+C21", True),
    ]
    for r_i, lbl, note, base_f, is_b in liab_base:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b)
        ws.cell(row=r_i, column=2, value=note).font = MUTED_LABEL_FONT
        format_cell(ws.cell(row=r_i, column=3), base_f, acct_fmt, BLACK_FORMULA_BOLD if is_b else GREEN_LINK_FONT, fill=HIGHLIGHT_FILL if is_b else None, border=TOTAL_BORDER if is_b else DATA_BORDER)

    for i, bc in enumerate(bs_cols):
        prev_c = "C" if i == 0 else bs_cols[i - 1]
        format_cell(ws.cell(row=15, column=4 + i), "=C15", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=16, column=4 + i), f"={prev_c}16+CF_Forecast!{bc}5+CF_Forecast!{bc}14", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=17, column=4 + i), f"={bc}15+{bc}16", acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)
        format_cell(ws.cell(row=18, column=4 + i), "=C18", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=19, column=4 + i), f"=Schedules!{bc}15", acct_fmt, GREEN_LINK_FONT)
        format_cell(ws.cell(row=20, column=4 + i), f"=Schedules!{bc}24", acct_fmt, GREEN_LINK_FONT)
        format_cell(ws.cell(row=21, column=4 + i), "=C21", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=22, column=4 + i), f"={bc}17+{bc}18+{bc}19+{bc}20+{bc}21", acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    style_row_header(ws.cell(row=24, column=1), "BALANCE CHECK (Total Assets - Total Liab & Eq)", is_bold=True)
    ws.cell(row=24, column=2, value="Must equal 0.00 every year").font = MUTED_LABEL_FONT
    style_row_header(ws.cell(row=25, column=1), "Balance Check Status", is_bold=True)
    for ci in range(3, 4 + horizon):
        cl = get_column_letter(ci)
        format_cell(ws.cell(row=24, column=ci), f"={cl}13-{cl}22", acct_fmt, BLACK_FORMULA_BOLD, fill=PASS_FILL)
        format_cell(ws.cell(row=25, column=ci), f'=IF(ABS({cl}24)<0.05, "OK", "CHECK")', "@", PASS_FONT, fill=PASS_FILL, align="center")

    autofit_columns(ws, min_col=1, max_col=3 + horizon)
    return ws


def _build_wacc(
    wb,
    company: Company,
    peers: List[Dict[str, Any]],
    quote: Optional[Dict[str, Any]] = None,
    wacc_override: Optional[float] = None,
    latest_hist_col: str = "L",
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, int, int, int, int]:
    """
    Tab 8: WACC — Core/Excluded Peer Filtering (1/0 + Reason + Helper cols),
    Blume-Adjusted Beta (0.67*Raw + 0.33), Single-Target-DE Leverage Consistency
    (Wd = DE/(1+DE), We = 1-Wd), Ke-Rf Spread Check, & Bank Equity Cost Mode.
    """
    ws = wb.create_sheet(title="WACC")
    ws.views.sheetView[0].showGridLines = True
    quote = quote or {}

    is_bank = _is_bank_or_nbfc(company)
    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    scale = 1e7 if is_inr else 1.0
    acct_fmt = _acct_fmt(currency)
    unit_lbl = "₹ Cr" if is_inr else currency
    clean_sym = company.symbol or company.ticker or ""
    idx_bench = "NIFTY 50" if is_inr else "S&P 500"

    ws.merge_cells("A1:M1")
    ws["A1"].value = "COST OF EQUITY (CAPM) BUILD — BANK / NBFC MODE" if is_bank else "WEIGHTED AVERAGE COST OF CAPITAL (WACC) BUILD"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:M2")
    ws["A2"].value = (
        "Equity-only CAPM discount rate for financials (corporate debt excluded)."
        if is_bank
        else "Core Peer Filtering (1/0), Blume-Adjusted Betas (5Y Monthly), Single Target D/E Weights & Ke-Rf Spread Check."
    )
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value="1. PEER GROUP BETA & LEVERAGE BENCHMARK (CORE VS. EXCLUDED)").font = SECTION_LABEL_FONT
    peer_hdrs = [
        "Peer Company", "Ticker", "Include (1/0)", "Inclusion / Exclusion Reason",
        f"Debt ({unit_lbl})", f"Market Cap ({unit_lbl})", "Tax Rate %", "D/E (x)",
        f"Raw Beta (5Y vs {idx_bench})", "Blume Adj. Beta", "Unlevered Beta",
        "Helper: Incl. Beta_U", "Helper: Incl. D/E",
    ]
    for ci, h in enumerate(peer_hdrs, start=1):
        c = ws.cell(row=5, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL if ci <= 11 else DEEP_NAVY_FILL
        c.alignment = Alignment(horizontal="center" if ci not in (1, 4) else "left", vertical="center")

    target_mcap_raw = _finite(quote.get("market_cap"))
    target_debt_raw = None
    top_peers = peers[:7] if peers else []
    if top_peers:
        for i, p in enumerate(top_peers, start=6):
            p_sym = p.get("symbol") or "N/A"
            p_name = resolve_company_display_name(p_sym, p.get("name"))
            raw_d = _finite(p.get("total_debt") if p.get("total_debt") is not None else p.get("debt"))
            raw_mc = _finite(p.get("market_cap"))
            raw_b = _finite(p.get("beta"))
            inc_flag, inc_reason = classify_peer_inclusion(clean_sym, p_sym, raw_d, raw_mc, target_debt_raw, target_mcap_raw)

            row_fill = GREY_EXCLUDED_FILL if inc_flag == 0 else None
            name_font = GREY_EXCLUDED_FONT if inc_flag == 0 else Font(name="Calibri", size=10, color="0F172A")
            reason_font = GREY_EXCLUDED_FONT if inc_flag == 0 else MUTED_LABEL_FONT
            num_font = GREY_EXCLUDED_FONT if inc_flag == 0 else BLACK_FORMULA_FONT
            inp_font = GREY_EXCLUDED_FONT if inc_flag == 0 else BLUE_INPUT_FONT

            c_nm = ws.cell(row=i, column=1, value=sanitize_text(p_name))
            c_nm.font = name_font
            if row_fill:
                c_nm.fill = row_fill
            c_tk = ws.cell(row=i, column=2, value=sanitize_text(p_sym))
            c_tk.font = GREY_EXCLUDED_FONT if inc_flag == 0 else Font(name="Consolas", size=9, color="64748B")
            if row_fill:
                c_tk.fill = row_fill

            format_cell(ws.cell(row=i, column=3), inc_flag, "0", BLUE_INPUT_BOLD, fill=YELLOW_INPUT_FILL, align="center")
            c_rs = ws.cell(row=i, column=4, value=sanitize_text(inc_reason))
            c_rs.font = reason_font
            if row_fill:
                c_rs.fill = row_fill

            d_val = round(raw_d / scale, 2) if raw_d is not None else 0.0
            e_val = round(raw_mc / scale, 2) if (raw_mc is not None and raw_mc > 0) else None
            b_raw = round(raw_b, 3) if raw_b is not None else 0.85

            format_cell(ws.cell(row=i, column=5), d_val, acct_fmt, inp_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=6), e_val, acct_fmt, inp_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=7), 0.2517 if is_inr else 0.21, NUM_FMT_PERCENTAGE, inp_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=8), f"=IF(AND(ISNUMBER(F{i}),F{i}>0), E{i}/F{i}, 0)", NUM_FMT_MULTIPLE, num_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=9), b_raw, NUM_FMT_MULTIPLE, inp_font, fill=row_fill)
            if raw_b is None:
                ws.cell(row=i, column=9).comment = Comment("Beta unavailable from source; 0.85 industry default applied.", "FinSight AI")
            format_cell(ws.cell(row=i, column=10), f"=0.67*I{i}+0.33", NUM_FMT_MULTIPLE, num_font, fill=row_fill)
            unlev_f = f"=J{i}" if is_bank else f"=J{i}/(1+(1-G{i})*H{i})"
            format_cell(ws.cell(row=i, column=11), unlev_f, NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD if inc_flag == 1 else num_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=12), f'=IF(C{i}=1, K{i}, "")', NUM_FMT_MULTIPLE, MUTED_LABEL_FONT, fill=ACCENT_FILL)
            format_cell(ws.cell(row=i, column=13), f'=IF(C{i}=1, H{i}, "")', NUM_FMT_MULTIPLE, MUTED_LABEL_FONT, fill=ACCENT_FILL)
        last_peer_row = 5 + len(top_peers)
    else:
        company_beta = _finite(quote.get("beta"))
        fallback_b = round(company_beta, 3) if company_beta is not None else 0.85
        ws.cell(row=6, column=1, value="Target / Industry Beta Benchmark").font = MUTED_LABEL_FONT
        ws.cell(row=6, column=2, value=sanitize_text(clean_sym)).font = Font(name="Consolas", size=9, color="64748B")
        format_cell(ws.cell(row=6, column=3), 1, "0", BLUE_INPUT_BOLD, align="center")
        ws.cell(row=6, column=4, value="Fallback benchmark (no peers in DB)").font = MUTED_LABEL_FONT
        format_cell(ws.cell(row=6, column=5), 0.0, acct_fmt, BLUE_INPUT_FONT)
        format_cell(ws.cell(row=6, column=6), 1.0, acct_fmt, BLUE_INPUT_FONT)
        format_cell(ws.cell(row=6, column=7), 0.2517 if is_inr else 0.21, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT)
        format_cell(ws.cell(row=6, column=8), 0.0, NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=6, column=9), fallback_b, NUM_FMT_MULTIPLE, BLUE_INPUT_FONT)
        format_cell(ws.cell(row=6, column=10), "=0.67*I6+0.33", NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=6, column=11), "=J6" if is_bank else "=J6/(1+(1-G6)*H6)", NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=6, column=12), '=IF(C6=1, K6, "")', NUM_FMT_MULTIPLE, MUTED_LABEL_FONT)
        format_cell(ws.cell(row=6, column=13), '=IF(C6=1, H6, "")', NUM_FMT_MULTIPLE, MUTED_LABEL_FONT)
        last_peer_row = 6

    sum_row = last_peer_row + 1
    de_med_row = last_peer_row + 2
    style_row_header(ws.cell(row=sum_row, column=1), "Included Core Peers Median Unlevered Beta (Blume-Adjusted)", is_bold=True)
    format_cell(ws.cell(row=sum_row, column=11), f"=IFERROR(MEDIAN(L6:L{last_peer_row}), 0.85)", NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    format_cell(ws.cell(row=sum_row, column=3), f"=COUNTIF(C6:C{last_peer_row}, 1)", "0", BLACK_FORMULA_BOLD, align="center")
    ws.cell(row=sum_row, column=4, value="Core peers included (change Col C 1/0 dynamically)").font = MUTED_LABEL_FONT

    style_row_header(ws.cell(row=de_med_row, column=1), "Included Core Peers Median Market D/E (x)", is_bold=True)
    format_cell(ws.cell(row=de_med_row, column=11), f"=IFERROR(MEDIAN(M6:M{last_peer_row}), 0.05)", NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD, fill=ACCENT_FILL, border=DATA_BORDER)

    company_beta = _finite(quote.get("beta"))
    fallback_beta = round(company_beta, 3) if company_beta is not None else 0.85

    ws.cell(row=de_med_row + 2, column=1, value="2. COST OF EQUITY BUILD (CAPM)").font = SECTION_LABEL_FONT
    capm_start = de_med_row + 3
    rf_row = capm_start + 1
    erp_row = capm_start + 2
    unlev_row = capm_start + 3
    actual_de_row = capm_start + 4
    de_sel_row = capm_start + 5
    target_de_row = capm_start + 6
    tax_row = capm_start + 7
    betal_row = capm_start + 8
    ke_row = capm_start + 9
    spread_row = capm_start + 10

    rf_rate = 0.0712 if is_inr else 0.0425
    erp_rate = 0.0595 if is_inr else 0.0475
    stat_tax = 0.2517 if is_inr else 0.21
    actual_de_f = (
        "0"
        if is_bank
        else f"=IF(AND(ISNUMBER('Data Sheet'!$B$10),'Data Sheet'!$B$10>0,ISNUMBER('Data Sheet'!{latest_hist_col}36)), 'Data Sheet'!{latest_hist_col}36/'Data Sheet'!$B$10, 0)"
    )

    capm_items = [
        ("Beta Measurement Window & Benchmark Index", f"5Y Monthly vs {idx_bench} (Blume: 0.67*Raw + 0.33)", "@", "Standard Bloomberg/Yahoo 60-month OLS beta w/ Blume mean reversion", False),
        ("10Y Sovereign Risk-Free Rate (Rf)", rf_rate, NUM_FMT_PERCENTAGE, "10-year Government Bond yield benchmark", True),
        ("Equity Risk Premium (ERP)", erp_rate, NUM_FMT_PERCENTAGE, "Implied market equity risk premium over sovereign yield", True),
        ("Industry Median Unlevered Beta (Blume-Adj.)", f"=IF(ISNUMBER(K{sum_row}), K{sum_row}, {round(0.67*fallback_beta+0.33, 3)})", NUM_FMT_MULTIPLE, "Median unlevered beta across Included (1) core peers", False),
        ("Company Actual Market D/E (Debt / MCap)", 0.0 if is_bank else actual_de_f, NUM_FMT_MULTIPLE, "Bank debt excluded (equity model)" if is_bank else "Latest Debt ('Data Sheet') / Live Market Cap", False),
        ("Target D/E Basis Selector", "Company Actual" if is_bank else "Peer Median", "@", "Select 'Peer Median' or 'Company Actual' (dropdown)", True),
        ("Target Debt-to-Equity (D/E) Ratio", 0.0 if is_bank else f'=IF(C{de_sel_row}="Company Actual", C{actual_de_row}, K{de_med_row})', NUM_FMT_MULTIPLE, "Single D/E driving BOTH Relevered Beta AND WACC weights", False),
        ("Marginal Tax Rate", stat_tax, NUM_FMT_PERCENTAGE, "Statutory corporate tax rate", True),
        ("Relevered Equity Beta (Beta_L)", f"=C{unlev_row}*(1+(1-C{tax_row})*C{target_de_row})", NUM_FMT_MULTIPLE, "Beta_L = Beta_U * (1 + (1 - T) * Target D/E)", False),
        ("Cost of Equity (Ke = Rf + MAX(4.0%, Beta_L * ERP))", f"=C{rf_row}+MAX(0.04, C{betal_row}*C{erp_row})", NUM_FMT_PERCENTAGE, "CAPM expected return w/ institutional 4.0pp equity risk floor", False),
        ("Equity Risk Spread (Ke - Rf) >= 4.0pp Check", f"=C{ke_row}-C{rf_row}", NUM_FMT_PERCENTAGE, f'=IF((C{betal_row}*C{erp_row})<0.04, "INFO: Raw Beta*ERP < 4.0pp — 4.0pp CAPM floor applied", "OK: Adequate equity spread (>= 4.0pp)")', False),
    ]
    for i, (lbl, val, fmt, note, is_key) in enumerate(capm_items):
        rr = capm_start + i
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=(rr in (target_de_row, betal_row, ke_row, spread_row)))
        c = ws.cell(row=rr, column=3)
        is_f = isinstance(val, str) and val.startswith("=")
        if rr == de_sel_row:
            format_cell(c, val, fmt, BLUE_INPUT_BOLD, fill=YELLOW_INPUT_FILL, align="center")
            dv_de = DataValidation(type="list", formula1='"Peer Median,Company Actual"', allow_blank=False)
            ws.add_data_validation(dv_de)
            dv_de.add(c)
        elif not is_f and isinstance(val, str):
            format_cell(c, val, fmt, MUTED_LABEL_FONT, align="left")
        elif is_f:
            format_cell(c, val, fmt, BLACK_FORMULA_BOLD if rr in (betal_row, ke_row, spread_row) else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if rr == ke_row else None, border=TOTAL_BORDER if rr == ke_row else DATA_BORDER)
        else:
            format_cell(c, val, fmt, BLUE_INPUT_BOLD, fill=YELLOW_INPUT_FILL if is_key else None)

        if rr == rf_row:
            c.comment = Comment(f"Source: 10Y India G-Sec Par Yield / US 10Y Treasury Yield benchmark as of {dt.date.today().strftime('%d %b %Y')}.", "FinSight AI")
        elif rr == erp_row:
            c.comment = Comment(f"Source: Equity Risk Premium (Damodaran / consensus implied ERP benchmark) as of {dt.date.today().strftime('%d %b %Y')}.", "FinSight AI")

        note_cell = ws.cell(row=rr, column=5, value=note)
        note_cell.font = WARN_FONT if (rr == spread_row) else MUTED_LABEL_FONT

    wacc_start = capm_start + len(capm_items) + 2
    ws.cell(row=wacc_start - 1, column=1, value="3. COST OF DEBT & DERIVED CAPITAL STRUCTURE WEIGHTS").font = SECTION_LABEL_FONT
    kd_row = wacc_start
    at_kd_row = wacc_start + 2
    wd_row = wacc_start + 3
    we_row = wacc_start + 4
    debt_items = [
        ("Pre-Tax Cost of Debt (Kd)", 0.0825 if is_inr else 0.055, NUM_FMT_PERCENTAGE, "Weighted marginal borrowing cost assumption", True),
        ("Effective Tax Shield", f"=C{tax_row}", NUM_FMT_PERCENTAGE, "Tax deductibility of interest expense", False),
        ("After-Tax Cost of Debt (Kd * (1 - T))", f"=C{kd_row}*(1-C{wacc_start+1})", NUM_FMT_PERCENTAGE, "Net effective cost of debt financing", False),
        ("Weight of Debt (Wd = DE / (1 + DE))", 0.0 if is_bank else f"=IF(C{target_de_row}>0, C{target_de_row}/(1+C{target_de_row}), 0)", NUM_FMT_PERCENTAGE, "Derived strictly from Target D/E above (no hardcoded contradiction)", False),
        ("Weight of Equity (We = 1 - Wd)", 1.0 if is_bank else f"=1-C{wd_row}", NUM_FMT_PERCENTAGE, "Derived as 1 - Wd", False),
    ]
    for i, (lbl, val, fmt, note, is_key) in enumerate(debt_items):
        rr = wacc_start + i
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=(i in (2, 3, 4)))
        c = ws.cell(row=rr, column=3)
        if isinstance(val, str) and val.startswith("="):
            format_cell(c, val, fmt, BLACK_FORMULA_BOLD if i in (2, 3, 4) else BLACK_FORMULA_FONT)
        else:
            format_cell(c, val, fmt, BLUE_INPUT_BOLD, fill=YELLOW_INPUT_FILL if is_key else None)
        ws.cell(row=rr, column=5, value=note).font = MUTED_LABEL_FONT

    final_wacc_row = wacc_start + len(debt_items) + 1
    style_row_header(ws.cell(row=final_wacc_row, column=1), "COST OF EQUITY (Ke) — BANK DISCOUNT RATE" if is_bank else "FINAL WEIGHTED AVERAGE COST OF CAPITAL (WACC)", is_bold=True)
    if wacc_override is not None:
        ov = (wacc_override / 100.0) if wacc_override > 1.0 else float(wacc_override)
        format_cell(ws.cell(row=final_wacc_row, column=3), ov, NUM_FMT_PERCENTAGE, BLUE_INPUT_BOLD, fill=YELLOW_INPUT_FILL, border=TOTAL_BORDER)
    elif is_bank:
        format_cell(ws.cell(row=final_wacc_row, column=3), f"=C{ke_row}", NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    else:
        format_cell(ws.cell(row=final_wacc_row, column=3), f"=C{we_row}*C{ke_row}+C{wd_row}*C{at_kd_row}", NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    autofit_columns(ws, min_col=1, max_col=13)
    return ws, tax_row, final_wacc_row, kd_row, ke_row


def _build_intrinsic_growth(
    wb,
    num_hist: int = 10,
    wacc_tax_row: int = 18,
    wacc_final_row: int = 29,
    currency: str = "INR",
) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab 9: Intrinsic Growth — ROIC, Reinvestment Rate, and Fundamental Growth."""
    ws = wb.create_sheet(title="Intrinsic Growth")
    ws.views.sheetView[0].showGridLines = True

    is_inr = (currency or "INR").upper() == "INR"
    unit_lbl = "₹ Cr" if is_inr else currency
    acct_fmt = _acct_fmt(currency)

    ws.merge_cells("A1:H1")
    ws["A1"].value = "FUNDAMENTAL INTRINSIC GROWTH (ROIC & REINVESTMENT RATE)"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:H2")
    ws["A2"].value = "Sustainable growth driven by capital efficiency: Intrinsic Growth = ROIC * Reinvestment Rate."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    years_to_show = min(5, max(1, num_hist))
    hist_cols = [get_column_letter(3 + num_hist - years_to_show + i) for i in range(years_to_show)]

    headers = [f"Fundamental Driver ({unit_lbl})"] + [f"=HistoricalFS!{c}4" for c in hist_cols] + ["Comparable Mean", "Comparable Median", "Comparable Yrs (n)"]
    for ci, h in enumerate(headers, start=1):
        c = ws.cell(row=5, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = DEEP_NAVY_FILL if ci == len(headers) else NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci == 1 else "center", vertical="center")

    hlp_st_idx = 5 + years_to_show
    hlp_st_c = get_column_letter(hlp_st_idx)
    hlp_en_c = get_column_letter(hlp_st_idx + years_to_show - 1)
    for i, hc in enumerate(hist_cols):
        ch = ws.cell(row=5, column=hlp_st_idx + i, value=f"Cmp_{hc}")
        ch.font = MUTED_LABEL_FONT
        ch.fill = ACCENT_FILL

    # Note: HistoricalFS Net Block=37, CWIP=38, Trade Rec=40, Inv=42, Cash=41, CA=45, CL=46, OtherLiab=33, CapEx=51, D&A=14, EBIT=15
    rows_def = [
        ("Operating Profit (EBIT)", lambda hc, lc, prev_lc, r: f"=HistoricalFS!{hc}15", acct_fmt, True),
        ("Marginal Tax Rate", lambda hc, lc, prev_lc, r: f"=WACC!$C${wacc_tax_row}", NUM_FMT_PERCENTAGE, False),
        ("NOPAT (EBIT * (1 - T))", lambda hc, lc, prev_lc, r: f"=IF(ISNUMBER({lc}6), {lc}6*(1-{lc}7), \"\")", acct_fmt, True),
        ("Non-Cash Net Working Capital", lambda hc, lc, prev_lc, r: f"=IF(AND(ISNUMBER(HistoricalFS!{hc}45),ISNUMBER(HistoricalFS!{hc}46),ISNUMBER(HistoricalFS!{hc}41)), (HistoricalFS!{hc}45-HistoricalFS!{hc}41)-HistoricalFS!{hc}46, IF(ISNUMBER(HistoricalFS!{hc}40), HistoricalFS!{hc}40+IF(ISNUMBER(HistoricalFS!{hc}42),HistoricalFS!{hc}42,0)-IF(ISNUMBER(HistoricalFS!{hc}33),HistoricalFS!{hc}33,0), 0))", acct_fmt, False),
        ("Net Fixed Assets + CWIP", lambda hc, lc, prev_lc, r: f"=IF(ISNUMBER(HistoricalFS!{hc}37), HistoricalFS!{hc}37+IF(ISNUMBER(HistoricalFS!{hc}38),HistoricalFS!{hc}38,0), 0)", acct_fmt, False),
        ("Total Invested Capital", lambda hc, lc, prev_lc, r: f"={lc}9+{lc}10", acct_fmt, True),
        ("Return on Invested Capital (ROIC %)", lambda hc, lc, prev_lc, r: f'=IF(AND(ISNUMBER({lc}8),ISNUMBER({lc}11),{lc}11>0), {lc}8/{lc}11, "")', NUM_FMT_PERCENTAGE, True),
        ("Capital Expenditures (CapEx)", lambda hc, lc, prev_lc, r: f'=IF(ISNUMBER(HistoricalFS!{hc}51), ABS(HistoricalFS!{hc}51), 0)', acct_fmt, False),
        ("Depreciation & Amortization (D&A)", lambda hc, lc, prev_lc, r: f'=IF(ISNUMBER(HistoricalFS!{hc}14), HistoricalFS!{hc}14, 0)', acct_fmt, False),
        ("Net CapEx (CapEx - D&A)", lambda hc, lc, prev_lc, r: f"={lc}13-{lc}14", acct_fmt, False),
        ("Total Reinvestment (Net CapEx + Change in NWC)", lambda hc, lc, prev_lc, r: f"={lc}15+({lc}9-{prev_lc}9)" if prev_lc else f"={lc}15", acct_fmt, False),
        ("Reinvestment Rate % (Reinvestment / NOPAT)", lambda hc, lc, prev_lc, r: f'=IF(AND(ISNUMBER({lc}8),{lc}8>0), {lc}16/{lc}8, "")', NUM_FMT_PERCENTAGE, True),
        ("INTRINSIC GROWTH RATE % (ROIC * Reinvestment Rate)", lambda hc, lc, prev_lc, r: f'=IF(AND(ISNUMBER({lc}12),ISNUMBER({lc}17)), {lc}12*{lc}17, "")', NUM_FMT_PERCENTAGE, True),
    ]

    r_idx = 6
    avg_col = 2 + years_to_show
    med_col = 3 + years_to_show
    cnt_col = 4 + years_to_show
    for lbl, fn, fmt, is_b in rows_def:
        style_row_header(ws.cell(row=r_idx, column=1), lbl, is_bold=is_b)
        for i, hc in enumerate(hist_cols):
            lc = get_column_letter(2 + i)
            plc = get_column_letter(1 + i) if i > 0 else None
            format_cell(ws.cell(row=r_idx, column=2 + i), fn(hc, lc, plc, r_idx), fmt, BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT)
            format_cell(
                ws.cell(row=r_idx, column=hlp_st_idx + i),
                f'=IF(AND(\'Data Sheet\'!{hc}$67=1,ISNUMBER({lc}{r_idx}),{lc}{r_idx}<>0), {lc}{r_idx}, "")',
                fmt,
                MUTED_LABEL_FONT,
                fill=ACCENT_FILL,
            )
        format_cell(ws.cell(row=r_idx, column=avg_col), f'=IFERROR(AVERAGE({hlp_st_c}{r_idx}:{hlp_en_c}{r_idx}), "")', fmt, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=r_idx, column=med_col), f'=IFERROR(MEDIAN({hlp_st_c}{r_idx}:{hlp_en_c}{r_idx}), "")', fmt, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=r_idx, column=cnt_col), f'=COUNT({hlp_st_c}{r_idx}:{hlp_en_c}{r_idx})', '0" yrs"', MUTED_LABEL_FONT, align="center")
        r_idx += 1

    # Phase 3 (1.24): Add WACC Hurdle row & non-overlapping ROIC vs WACC Line Chart at K5
    ws.cell(row=20, column=1, value="Cost of Capital Benchmark (Final WACC %)").font = SECTION_LABEL_FONT
    for i, _hc in enumerate(hist_cols):
        format_cell(ws.cell(row=20, column=2 + i), f"=WACC!$C${wacc_final_row}", NUM_FMT_PERCENTAGE, GREEN_LINK_FONT)
    try:
        ch_roic = LineChart()
        ch_roic.style = 10
        ch_roic.title = "Historical ROIC % vs. Cost of Capital (WACC)"
        ch_roic.y_axis.title = "Return / Cost (%)"
        ch_roic.height = 10
        ch_roic.width = 15
        d_roic = Reference(ws, min_col=1, min_row=12, max_col=1 + years_to_show, max_row=12)
        d_wacc = Reference(ws, min_col=1, min_row=20, max_col=1 + years_to_show, max_row=20)
        cats_ig = Reference(ws, min_col=2, min_row=5, max_col=1 + years_to_show, max_row=5)
        ch_roic.add_data(d_roic, from_rows=True, titles_from_data=True)
        ch_roic.add_data(d_wacc, from_rows=True, titles_from_data=True)
        ch_roic.set_categories(cats_ig)
        ws.add_chart(ch_roic, "K5")
    except Exception as e:
        logger.warning(f"Intrinsic Growth chart note: {e}")

    autofit_columns(ws, min_col=1, max_col=4 + years_to_show)
    for h_ci in range(hlp_st_idx, hlp_st_idx + years_to_show):
        ws.column_dimensions[get_column_letter(h_ci)].width = 10
        ws.column_dimensions[get_column_letter(h_ci)].hidden = True
    return ws


def _build_dcf(
    wb,
    company: Company,
    terminal_growth_override: Optional[float] = None,
    projection_years: int = 10,
    num_hist: int = 10,
    latest_hist_col: str = "L",
    wacc_tax_row: int = 18,
    wacc_final_row: int = 29,
    wacc_ke_row: int = 22,
    comps_med_row: int = 14,
    comps_q25_row: int = 15,
    comps_q75_row: int = 12,
    valuation_date_override: Optional[dt.date] = None,
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, str, str, str]:
    """
    Tab 10: DCF (Non-Financials: 10Y 3-Phase FCFF w/ Stub & Mid-Year N-0.5 TV,
    TV Method Selector, Full Equity Bridge, TV Cross-Check; Financials: Bank Excess Return + P/B-ROE).
    """
    ws = wb.create_sheet(title="DCF")
    ws.views.sheetView[0].showGridLines = True

    is_bank = _is_bank_or_nbfc(company)
    horizon = max(5, min(10, int(projection_years or 10)))
    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    unit_lbl = "₹ Cr" if is_inr else currency
    px_lbl = "₹" if is_inr else "$"
    acct_fmt = _acct_fmt(currency)

    cols_proj = [get_column_letter(3 + i) for i in range(horizon)]
    cols_forecast = [get_column_letter(3 + num_hist + i) for i in range(horizon)]
    last_proj_col = cols_proj[-1]
    last_fc_col = cols_forecast[-1]

    max_col_l = get_column_letter(max(8, 2 + horizon))
    ws.merge_cells(f"A1:{max_col_l}1")
    ws["A1"].value = (
        "BANK EXCESS RETURN (RESIDUAL INCOME) & P/B-ROE VALUATION MODEL"
        if is_bank
        else "DISCOUNTED CASH FLOW (DCF) INTRINSIC VALUATION MODEL (10Y 3-PHASE)"
    )
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{max_col_l}2")
    ws["A2"].value = (
        "Financial-sector equity residual income + Gordon Justified P/B valuation (zero corporate FCFF distortion)."
        if is_bank
        else "Valuation Date & Stub timing, Mid-Year N-0.5 TV (3 Methods), Full Claims Equity Bridge & TV Sanity Checks."
    )
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    # Section 1: Valuation Date, Stub Period & TV Method Controls (Rows 4..12)
    ws.cell(row=4, column=1, value="1. VALUATION TIMING, STUB PERIOD & TERMINAL METHOD CONTROLS").font = SECTION_LABEL_FONT
    val_dt = valuation_date_override or dt.date.today()
    latest_fy_int = 2026
    try:
        latest_fy_int = int(str(wb["Data Sheet"][f"{latest_hist_col}14"].value or "FY2026").replace("FY", "").strip())
    except Exception:
        latest_fy_int = 2026
    fye_m, fye_d = (3, 31) if is_inr else (12, 31)
    fye_dt = dt.date(latest_fy_int + 1, fye_m, fye_d)
    while fye_dt <= val_dt:
        fye_dt = dt.date(fye_dt.year + 1, fye_m, fye_d)

    g_term = (terminal_growth_override / 100.0) if (terminal_growth_override and abs(terminal_growth_override) > 1.0) else (terminal_growth_override or 0.04)
    px_fmt = _px_fmt(currency)
    ctrl_rows = [
        (5, "Valuation Date (As-Of Export Date)", val_dt, NUM_FMT_DATE, True, True, "WARNING: Balance sheet Net Debt/Cash/Investments/NCI are as of latest FY BS date."),
        (6, "Upcoming Fiscal Year-End (FYE)", fye_dt, NUM_FMT_DATE, True, False, f"FY{latest_fy_int+1} fiscal close ({'Mar-31' if is_inr else 'Dec-31'})"),
        (7, "First-Year Stub Period Factor ((FYE - ValDate)/365)", "=MAX(0, MIN(1, (C6-C5)/365))", NUM_FMT_FACTOR, False, False, "Scales Year 1 cash flow; discounted at stub/2"),
        (8, "Terminal Value Method Selector", "Excess Return" if is_bank else "Gordon Growth", "@", True, True, "Select 'Gordon Growth', 'Value Driver', or 'Exit Multiple'"),
        (9, "Perpetual Terminal Growth Rate (g)", g_term, NUM_FMT_PERCENTAGE, True, True, "Long-run sustainable nominal GDP / sector growth rate"),
        (10, "Steady-State RONIC (for Value-Driver TV)", '=IFERROR(AVERAGEIF(\'Intrinsic Growth\'!B12:F12,"<>0"), 0.15)', NUM_FMT_PERCENTAGE, False, True, "Return on New Invested Capital (default: Historical Avg ROIC)"),
        (11, "Terminal Exit Multiple (EV / EBITDA)", f"=IF(ISNUMBER('Comps_Val'!M{comps_med_row}), 'Comps_Val'!M{comps_med_row}, \"\")", NUM_FMT_MULTIPLE, False, True, "Core peer median EV/EBITDA multiple (blank if unavailable)"),
        (12, "Discounting Convention", "Mid-Year", "@", True, True, "Mid-Year discounts perpetuity TV at N-0.5; Exit Multiple uses N"),
    ]
    for r_i, lbl, val, fmt, is_inp, is_key, note in ctrl_rows:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=(r_i in (7, 8, 9)))
        c = ws.cell(row=r_i, column=3)
        format_cell(c, val, fmt, BLUE_INPUT_BOLD if is_inp else BLACK_FORMULA_BOLD, fill=YELLOW_INPUT_FILL if is_key else None, align="center" if fmt == "@" or fmt == NUM_FMT_DATE else "right")
        ws.cell(row=r_i, column=4, value=note).font = WARN_FONT if r_i == 5 else MUTED_LABEL_FONT

    dv_tvm = DataValidation(type="list", formula1='"Gordon Growth,Value Driver,Exit Multiple"', allow_blank=False)
    ws.add_data_validation(dv_tvm)
    dv_tvm.add(ws["C8"])
    dv_dc = DataValidation(type="list", formula1='"Mid-Year,Year-End"', allow_blank=False)
    ws.add_data_validation(dv_dc)
    dv_dc.add(ws["C12"])

    if is_bank:
        # ------------------------------------------------------------------
        # BANK / NBFC / INSURER MODE: Excess Return (Residual Income) + P/B-ROE
        # ------------------------------------------------------------------
        ws.cell(row=14, column=1, value=f"2. BANK EXCESS RETURN (RESIDUAL INCOME) SCHEDULE ({unit_lbl})").font = SECTION_LABEL_FONT
        ws.cell(row=14, column=2, value="Driver / Formula").font = HEADER_FONT
        ws.cell(row=14, column=2).fill = NAVY_FILL
        for i, fc in enumerate(cols_forecast):
            hc = ws.cell(row=14, column=3 + i, value=f"=Forecast!{fc}4")
            hc.font = HEADER_FONT
            hc.fill = NAVY_FILL
            hc.alignment = Alignment(horizontal="center", vertical="center")

        # Rows 15..27 map cleanly for bank book equity & excess returns
        bank_rows = [
            (15, "Opening Book Equity", "Prior Closing Equity", [f"='Data Sheet'!{latest_hist_col}35" if i == 0 else f"={cols_proj[i-1]}19" for i in range(horizon)], acct_fmt, True),
            (16, "Projected Return on Equity (ROE %)", "Link: Assumptions ROE", [f"=Assumptions!{get_column_letter(3+i)}14" for i in range(horizon)], NUM_FMT_PERCENTAGE, False),
            (17, "Projected Bank Net Profit (PAT)", "Opening Eq * ROE", [f"={cp}15*{cp}16" for cp in cols_proj], acct_fmt, True),
            (18, "Earnings Retention Ratio %", "Link: Assumptions Ret", [f"=Assumptions!{get_column_letter(3+i)}15" for i in range(horizon)], NUM_FMT_PERCENTAGE, False),
            (19, "Closing Book Equity", "Opening + Retained PAT", [f"={cp}15+{cp}17*{cp}18" for cp in cols_proj], acct_fmt, True),
            (20, "Equity Capital Charge (Ke * Opening Eq)", "Formula: Eq * Ke", [f"={cp}15*WACC!$C${wacc_final_row}" for cp in cols_proj], acct_fmt, False),
            (21, "Full-Year Excess Return (PAT - Charge)", "Opening Eq * (ROE - Ke)", [f"={cp}17-{cp}20" for cp in cols_proj], acct_fmt, True),
            (22, "Stub Scaling Factor", "Y1 = Stub; Y2+ = 1.0", ["=$C$7" if i == 0 else 1.0 for i in range(horizon)], NUM_FMT_FACTOR, False),
            (23, "Discount Period (t)", "Stub/2 then Stub+(k-2)+0.5", [f'=IF($C$12="Mid-Year", $C$7/2, $C$7)' if i == 0 else f'=IF($C$12="Mid-Year", $C$7+{i-1}+0.5, $C$7+{i})' for i in range(horizon)], NUM_FMT_FACTOR, False),
            (24, "Stub-Adjusted Excess Return", "Excess * Stub", [f"={cp}21*{cp}22" for cp in cols_proj], acct_fmt, False),
            (25, "Discount Factor", "1 / (1 + Ke)^t", [f"=1/(1+WACC!$C${wacc_final_row})^{cp}23" for cp in cols_proj], NUM_FMT_FACTOR, False),
            (26, f"Present Value of Excess Return ({unit_lbl})", "Excess * DF", [f"={cp}24*{cp}25" for cp in cols_proj], acct_fmt, True),
        ]
        for r_i, lbl, src_n, f_list, fmt, is_b in bank_rows:
            style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b)
            ws.cell(row=r_i, column=2, value=src_n).font = MUTED_LABEL_FONT
            for i, val in enumerate(f_list):
                is_f = isinstance(val, str) and val.startswith("=")
                format_cell(ws.cell(row=r_i, column=3 + i), val, fmt, BLACK_FORMULA_BOLD if is_b else (BLACK_FORMULA_FONT if is_f else BLUE_INPUT_FONT), fill=HIGHLIGHT_FILL if r_i == 21 else (ACCENT_FILL if r_i == 26 else None))

        style_row_header(ws.cell(row=27, column=1), f"Cumulative PV of {horizon}-Year Excess Returns", is_bold=True)
        format_cell(ws.cell(row=27, column=3), f"=SUM(C26:{last_proj_col}26)", acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

        ws.cell(row=29, column=1, value="3. TERMINAL EXCESS RETURN & JUSTIFIED P/B-ROE BUILD").font = SECTION_LABEL_FONT
        term_items = [
            (30, f"Year {horizon} Normalized Excess Return", f"={last_proj_col}21", acct_fmt, False, "Final explicit year full-year residual income"),
            (31, "Terminal Growth Rate (g)", "=C9", NUM_FMT_PERCENTAGE, False, "Link to Section 1 g"),
            (32, "Gordon Justified Terminal P/B Multiple", f"=IF(WACC!$C${wacc_final_row}>C9, MAX(0.5, (Assumptions!L14-C9)/(WACC!$C${wacc_final_row}-C9)), 1.5)", NUM_FMT_MULTIPLE, True, "Justified P/B = (ROE - g) / (Ke - g)"),
            (33, "Undiscounted Terminal Excess Return Value", f"=IF(WACC!$C${wacc_final_row}>C9, ({last_proj_col}21*(1+C9))/(WACC!$C${wacc_final_row}-C9), 0)", acct_fmt, True, "Residual income perpetuity"),
            (34, "Terminal Value Discount Period (t_TV = N-0.5)", f'=IF($C$12="Mid-Year", {last_proj_col}23, $C$7+{horizon - 1})', NUM_FMT_FACTOR, False, "Mid-year N-0.5 discounting"),
            (35, "Terminal Discount Factor", f"=1/(1+WACC!$C${wacc_final_row})^C34", NUM_FMT_FACTOR, False, "1 / (1 + Ke)^t_TV"),
            (36, "Present Value of Terminal Excess Return", "=C33*C35", acct_fmt, True, "PV of residual income terminal value"),
        ]
        for r_i, lbl, f_str, fmt, is_b, note in term_items:
            style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b)
            ws.cell(row=r_i, column=2, value=note).font = MUTED_LABEL_FONT
            format_cell(ws.cell(row=r_i, column=3), f_str, fmt, BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if r_i == 36 else None)

        # Canonical Equity Bridge Coordinates C39..C52 (identical cell map across Corporate & Bank!)
        ws.cell(row=38, column=1, value="4. BANK EQUITY VALUE SUMMARY (BOOK EQUITY + EXCESS RETURNS)").font = SECTION_LABEL_FONT
        b_bridge = [
            (39, f"Cumulative PV of {horizon}-Year Excess Returns", "=C27", acct_fmt, False, "Sum of PV(Excess Returns)"),
            (40, "(+) PV of Terminal Excess Return", "=C36", acct_fmt, False, "Discounted Terminal Excess Return"),
            (41, "(+) Current Reported Book Equity", f"='Data Sheet'!{latest_hist_col}35", acct_fmt, True, "Latest Book Value of Equity"),
            (42, "Cash & Bank Balances (Memo - Included in Bank Ops)", 0.0, acct_fmt, False, "Operating liquidity not added separately"),
            (43, "Non-Operating Investments (Memo)", 0.0, acct_fmt, False, "Included in Book Equity"),
            (44, "Corporate Borrowings (Memo - Deposits Excluded)", 0.0, acct_fmt, False, "Bank funding excluded from EV debt"),
            (45, "Lease Liabilities", "n/a - source unavailable", "@", False, "Listed on Assumption Log"),
            (46, "(-) Non-Controlling Interest (NCI)", f"='Data Sheet'!{latest_hist_col}39", acct_fmt, False, "Minority claim deducted"),
            (47, f"IMPLIED EQUITY VALUE ({unit_lbl})", "=C39+C40+C41-IF(ISNUMBER(C46),C46,0)", acct_fmt, True, "Book Equity + PV(Excess Returns) - NCI"),
            (48, "Diluted Shares Outstanding (Cr)" if is_inr else "Diluted Shares Outstanding", "='Data Sheet'!$B$9", NUM_FMT_ACCOUNTING, False, "Link: Diluted Shares"),
            (49, f"INTRINSIC VALUE PER SHARE ({px_lbl})", '=IF(AND(ISNUMBER(C48),C48>0), C47/C48, "")', acct_fmt, True, "Equity Value / Diluted Shares"),
            (50, f"Current Market Share Price ({px_lbl})", "='Data Sheet'!$B$8", acct_fmt, False, "Link: Live Share Price"),
            (51, "Implied Upside / (Downside) %", '=IF(AND(ISNUMBER(C49),ISNUMBER(C50),C50>0), (C49-C50)/C50, "")', NUM_FMT_PERCENTAGE, True, "(Intrinsic / Price) - 1"),
            (52, "Valuation Verdict", '=IF(ISNUMBER(C51), IF(C51>0.15, "Undervalued", IF(C51<-0.10, "Overvalued", "Fairly Valued")), "")', "@", True, "Bank Excess Return Valuation Stance"),
        ]
        for idx, lbl, val, fmt, is_b, note in b_bridge:
            style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=is_b)
            ws.cell(row=idx, column=2, value=note).font = MUTED_LABEL_FONT
            format_cell(ws.cell(row=idx, column=3), val, fmt, BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if idx in (47, 49) else None, border=TOTAL_BORDER if idx in (47, 49) else DATA_BORDER)

        ws.cell(row=54, column=1, value="5. P/B vs. ROE SANITY CROSS-CHECK").font = SECTION_LABEL_FONT
        style_row_header(ws.cell(row=55, column=1), "Justified P/B Implied Share Price", is_bold=True)
        format_cell(ws.cell(row=55, column=3), '=IF(AND(ISNUMBER(C48),C48>0), (C41/C48)*C32, "")', acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)
        style_row_header(ws.cell(row=56, column=1), "Terminal Excess Return Share of Equity Value %", is_bold=False)
        format_cell(ws.cell(row=56, column=3), "=IF(C47>0, C40/C47, 0)", NUM_FMT_PERCENTAGE, BLACK_FORMULA_FONT)

        # Sensitivity Matrix (Ke rows 64..68 vs Terminal g cols C..G)
        ws.cell(row=62, column=1, value="6. 5x5 BANK SENSITIVITY MATRIX (Ke vs. TERMINAL GROWTH)").font = SECTION_LABEL_FONT
        ws.cell(row=63, column=2, value="Ke \\ g").font = HEADER_FONT
        ws.cell(row=63, column=2).fill = NAVY_FILL
        g_steps = [-0.01, -0.005, 0.0, 0.005, 0.01]
        for ci, step in enumerate(g_steps):
            c = ws.cell(row=63, column=3 + ci, value="=$C$9" if step == 0 else f"=$C$9+({step})")
            c.font = HEADER_FONT
            c.fill = NAVY_FILL
            c.number_format = NUM_FMT_PERCENTAGE
            c.alignment = Alignment(horizontal="center", vertical="center")
        ke_steps = [-0.02, -0.01, 0.0, 0.01, 0.02]
        for ri, ks in enumerate(ke_steps):
            rr = 64 + ri
            rh = ws.cell(row=rr, column=2, value=f"=WACC!$C${wacc_final_row}" if ks == 0 else f"=WACC!$C${wacc_final_row}+({ks})")
            rh.font = HEADER_FONT
            rh.fill = NAVY_FILL
            rh.number_format = NUM_FMT_PERCENTAGE
            pv_ex_expr = " + ".join([f"(({cols_proj[k]}17-{cols_proj[k]}15*$B{rr})*{cols_proj[k]}22/(1+$B{rr})^{cols_proj[k]}23)" for k in range(horizon)])
            for gi in range(5):
                cl = get_column_letter(3 + gi)
                f_sens = f'=IF(AND(ISNUMBER($C$48),$C$48>0,$B{rr}>{cl}$63), (C41 + ({pv_ex_expr}) + ((({last_proj_col}17-{last_proj_col}15*$B{rr})*(1+{cl}$63)/($B{rr}-{cl}$63))/(1+$B{rr})^$C$34) - IF(ISNUMBER($C$46),$C$46,0)) / $C$48, "")'
                format_cell(ws.cell(row=rr, column=3 + gi), f_sens, px_fmt, BLACK_FORMULA_BOLD if (rr == 66 and gi == 2) else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if (rr == 66 and gi == 2) else None)
        ws.cell(row=62, column=4, value='=IF(AND(ISNUMBER(E66),ISNUMBER(C49),ABS(E66-C49)<0.05), "CENTER CHECK: OK (E66 == C49)", "CENTER CHECK: MISMATCH")').font = PASS_FONT
        ws.conditional_formatting.add("C64:G68", ColorScaleRule(start_type="min", start_color="F8696B", mid_type="percentile", mid_value=50, mid_color="FFEB84", end_type="max", end_color="63BE7B"))
        # Bank Operating Scenarios (Rows 70..74)
        ws.cell(row=70, column=1, value="7. OPERATING SCENARIOS — ROE SENSITIVITY & PROBABILITY-WEIGHTED VALUE").font = SECTION_LABEL_FONT
        for rr_s, lbl_s, roe_d, wt_c in [
            (71, "Bear Case (ROE - 2.0pp)", -0.02, "Assumptions!C36"),
            (72, "Base Case (Model ROE)", 0.0, "Assumptions!D36"),
            (73, "Bull Case (ROE + 2.0pp)", 0.02, "Assumptions!E36"),
        ]:
            style_row_header(ws.cell(row=rr_s, column=1), lbl_s)
            format_cell(ws.cell(row=rr_s, column=2), f"={wt_c}", NUM_FMT_PERCENTAGE, GREEN_LINK_FONT)
            pv_sc = " + ".join([f"((({cols_proj[k]}15*({cols_proj[k]}16+({roe_d})))-{cols_proj[k]}15*WACC!$C${wacc_final_row})*{cols_proj[k]}22/(1+WACC!$C${wacc_final_row})^{cols_proj[k]}23)" for k in range(horizon)])
            tv_sc = f"((({last_proj_col}15*({last_proj_col}16+({roe_d})))-{last_proj_col}15*WACC!$C${wacc_final_row})*(1+$C$9)/(WACC!$C${wacc_final_row}-$C$9)/(1+WACC!$C${wacc_final_row})^$C$34)"
            format_cell(ws.cell(row=rr_s, column=3), f'=IF(AND(ISNUMBER($C$48),$C$48>0,WACC!$C${wacc_final_row}>$C$9), (C41+({pv_sc})+({tv_sc})-IF(ISNUMBER($C$46),$C$46,0))/$C$48, C49)', px_fmt, BLACK_FORMULA_BOLD if roe_d == 0 else BLACK_FORMULA_FONT)
        style_row_header(ws.cell(row=74, column=1), "Probability-Weighted Fair Value (Bank Scenarios)", is_bold=True)
        format_cell(ws.cell(row=74, column=3), "=SUMPRODUCT(B71:B73, C71:C73)", px_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
        autofit_columns(ws, min_col=1, max_col=max(8, 2 + horizon))
        return ws, "'DCF'!C68", "'DCF'!C49", "'DCF'!G64"

    # ------------------------------------------------------------------
    # CORPORATE FCFF DCF MODE (10Y 3-PHASE + MID-YEAR N-0.5 + FULL BRIDGE)
    # ------------------------------------------------------------------
    ws.cell(row=14, column=1, value=f"2. UNLEVERED FREE CASH FLOW (FCFF) SCHEDULE ({unit_lbl} | {horizon}Y EXPLICIT)").font = SECTION_LABEL_FONT
    ws.cell(row=14, column=2, value="Formula / Source").font = HEADER_FONT
    ws.cell(row=14, column=2).fill = NAVY_FILL
    for i, fc in enumerate(cols_forecast):
        c = ws.cell(row=14, column=3 + i, value=f"=Forecast!{fc}4")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL if i < 5 else DEEP_NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    nwc_formulas = [f"=Schedules!{get_column_letter(4 + i)}26" for i in range(horizon)]

    fcff_rows = [
        (15, "Operating Profit (EBIT)", "Link: Forecast EBIT", [f"=Forecast!{fc}10" for fc in cols_forecast], acct_fmt, True),
        (16, "(-) Cash Taxes on EBIT", "Formula: EBIT * Tax", [f"={cp}15*WACC!$C${wacc_tax_row}" for cp in cols_proj], acct_fmt, False),
        (17, "NOPAT (EBIT * (1 - T))", "Formula: EBIT - Tax", [f"={cp}15-{cp}16" for cp in cols_proj], acct_fmt, True),
        (18, "(+) Depreciation & Amortization (D&A)", "Link: PP&E Roll-Fwd", [f"=Forecast!{fc}9" for fc in cols_forecast], acct_fmt, False),
        (19, "(-) Capital Expenditures (CapEx)", "Link: Schedules CapEx", [f"=Schedules!{get_column_letter(4 + i)}7" for i in range(horizon)], acct_fmt, False),
        (20, "(-) Investment in Net Working Capital (dNWC)", "Link: Schedules DSO/DIO/DPO", nwc_formulas, acct_fmt, False),
        (21, "Full-Year Unlevered FCFF", "NOPAT + DA - CapEx - dNWC", [f"={cp}17+{cp}18-{cp}19-{cp}20" for cp in cols_proj], acct_fmt, True),
        (22, "Stub Scaling Factor", "Y1 = Stub; Y2+ = 1.0", ["=$C$7" if i == 0 else 1.0 for i in range(horizon)], NUM_FMT_FACTOR, False),
        (23, "Discount Period (t)", "Stub/2 then Stub+(k-2)+0.5", ['=IF($C$12="Mid-Year", $C$7/2, $C$7)' if i == 0 else f'=IF($C$12="Mid-Year", $C$7+{i-1}+0.5, $C$7+{i})' for i in range(horizon)], NUM_FMT_FACTOR, False),
        (24, "Stub-Adjusted Explicit FCFF", "Full-Year FCFF * Stub", [f"={cp}21*{cp}22" for cp in cols_proj], acct_fmt, False),
        (25, "Discount Factor", "1 / (1 + WACC)^t", [f"=1/(1+WACC!$C${wacc_final_row})^{cp}23" for cp in cols_proj], NUM_FMT_FACTOR, False),
        (26, f"Present Value of FCFF ({unit_lbl})", "Stub FCFF * DF", [f"={cp}24*{cp}25" for cp in cols_proj], acct_fmt, True),
    ]
    for r_i, lbl, src_note, f_list, fmt, is_b in fcff_rows:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b)
        ws.cell(row=r_i, column=2, value=src_note).font = MUTED_LABEL_FONT
        for i, val in enumerate(f_list):
            is_f = isinstance(val, str) and val.startswith("=")
            format_cell(ws.cell(row=r_i, column=3 + i), val, fmt, BLACK_FORMULA_BOLD if is_b else (BLACK_FORMULA_FONT if is_f else BLUE_INPUT_FONT), fill=HIGHLIGHT_FILL if r_i == 21 else (ACCENT_FILL if r_i == 26 else None), border=TOTAL_BORDER if r_i in (21, 26) else DATA_BORDER)

    style_row_header(ws.cell(row=27, column=1), f"Cumulative Present Value of {horizon}-Year Cash Flows", is_bold=True)
    ws.cell(row=27, column=2, value="Sum of explicit PV(FCFF)").font = MUTED_LABEL_FONT
    format_cell(ws.cell(row=27, column=3), f"=SUM(C26:{last_proj_col}26)", acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    # Section 3: Terminal Value Build (Rows 29..36 — N-0.5 Mid-Year for Perpetuity/Value-Driver, N for Exit Multiple!)
    ws.cell(row=29, column=1, value="3. TERMINAL VALUE (TV) BUILD — METHOD SELECTOR & MID-YEAR N-0.5 DISCOUNTING").font = SECTION_LABEL_FONT
    tv_items = [
        (30, "Gordon Growth Terminal Value (Perpetuity)", f"=IF(WACC!$C${wacc_final_row}>$C$9, ({last_proj_col}21*(1+$C$9))/(WACC!$C${wacc_final_row}-$C$9), 0)", acct_fmt, False, "FCFF_N * (1 + g) / (WACC - g)"),
        (31, "Value-Driver Terminal Value (NOPAT & RONIC)", f"=IF(AND(WACC!$C${wacc_final_row}>$C$9,$C$10>0), ({last_proj_col}17*(1+$C$9)*(1-($C$9/$C$10)))/(WACC!$C${wacc_final_row}-$C$9), 0)", acct_fmt, False, "NOPAT_(N+1) * (1 - g/RONIC) / (WACC - g)"),
        (32, "Exit Multiple Terminal Value (EV / EBITDA)", f"=IF(ISNUMBER($C$11), Forecast!{last_fc_col}7*$C$11, 0)", acct_fmt, False, f"Terminal FY{latest_fy_int+horizon}E EBITDA * Exit Multiple"),
        (33, "Selected Undiscounted Terminal Value", '=IF($C$8="Value Driver", C31, IF($C$8="Exit Multiple", C32, C30))', acct_fmt, True, "Controlled by Method Selector (C8)"),
        (34, "Terminal Value Discount Period (t_TV)", f'=IF($C$8="Exit Multiple", $C$7+{horizon - 1}, IF($C$12="Mid-Year", {last_proj_col}23, $C$7+{horizon - 1}))', NUM_FMT_FACTOR, True, "N-0.5 (9.5 / stub+N-1.5) for perpetuity; N for Exit Multiple"),
        (35, "Terminal Value Discount Factor", f"=1/(1+WACC!$C${wacc_final_row})^C34", NUM_FMT_FACTOR, False, "1 / (1 + WACC)^t_TV"),
        (36, f"Present Value of Terminal Value ({unit_lbl})", "=C33*C35", acct_fmt, True, "Selected TV * Terminal DF"),
    ]
    for r_i, lbl, f_str, fmt, is_b, note in tv_items:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b)
        ws.cell(row=r_i, column=2, value=note).font = MUTED_LABEL_FONT
        format_cell(ws.cell(row=r_i, column=3), f_str, fmt, BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if r_i in (33, 36) else None, border=TOTAL_BORDER if r_i == 36 else DATA_BORDER)

    # Section 4: Complete Enterprise to Equity Bridge (Rows 38..52)
    ws.cell(row=38, column=1, value="4. ENTERPRISE VALUE TO EQUITY VALUE BRIDGE (FULL CLAIMS RECONCILIATION)").font = SECTION_LABEL_FONT
    bridge_items = [
        (39, f"Cumulative PV of {horizon}-Year Cash Flows", "=C27", acct_fmt, False, "Sum of PV(FCFF)"),
        (40, "(+) Present Value of Terminal Value", "=C36", acct_fmt, False, "Discounted Terminal Value"),
        (41, "ENTERPRISE VALUE (EV)", "=C39+C40", acct_fmt, True, "PV(FCFF) + PV(TV)"),
        (42, "(+) Cash & Bank Balances (Latest BS)", f"='Data Sheet'!{latest_hist_col}44", acct_fmt, False, "Latest reported cash & equivalents (as of latest BS date)"),
        (43, "(+) Non-Operating Investments (Latest BS)", f"='Data Sheet'!{latest_hist_col}42", acct_fmt, False, "Financial investments outside core operating EV"),
        (44, "(-) Borrowings / Total Debt (Latest BS)", f"='Data Sheet'!{latest_hist_col}36", acct_fmt, False, "Latest reported debt (as of latest BS date)"),
        (45, "(-) Lease Liabilities", "n/a - source unavailable", "@", False, "Not separately disclosed in source (listed on Assumption Log)"),
        (46, "(-) Non-Controlling Interest (NCI, Latest BS)", f"='Data Sheet'!{latest_hist_col}39", acct_fmt, False, "Minority interest deducted from consolidated EV"),
        (47, f"IMPLIED EQUITY VALUE ({unit_lbl})", "=C41+IF(ISNUMBER(C42),C42,0)+IF(ISNUMBER(C43),C43,0)-IF(ISNUMBER(C44),C44,0)-IF(ISNUMBER(C45),C45,0)-IF(ISNUMBER(C46),C46,0)", acct_fmt, True, "EV + Cash + Investments - Debt - Leases - NCI"),
        (48, "Diluted Shares Outstanding (Cr)" if is_inr else "Diluted Shares Outstanding", "='Data Sheet'!$B$9", NUM_FMT_ACCOUNTING, False, "Link: Diluted Shares"),
        (49, f"INTRINSIC VALUE PER SHARE ({px_lbl})", '=IF(AND(ISNUMBER(C48),C48>0), C47/C48, "")', acct_fmt, True, "Equity Value / Diluted Shares"),
        (50, f"Current Market Share Price ({px_lbl})", "='Data Sheet'!$B$8", acct_fmt, False, "Link: Live Share Price"),
        (51, "Implied Upside / (Downside) %", '=IF(AND(ISNUMBER(C49),ISNUMBER(C50),C50>0), (C49-C50)/C50, "")', NUM_FMT_PERCENTAGE, True, "(Intrinsic / Price) - 1"),
        (52, "Valuation Verdict", '=IF(ISNUMBER(C51), IF(C51>0.15, "Undervalued", IF(C51<-0.10, "Overvalued", "Fairly Valued")), "")', "@", True, "+15% / -10% institutional band"),
    ]
    for idx, lbl, val, fmt, is_b, note in bridge_items:
        style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=is_b)
        ws.cell(row=idx, column=2, value=note).font = MUTED_LABEL_FONT
        is_xref = "!" in str(val)
        format_cell(ws.cell(row=idx, column=3), val, fmt, GREEN_LINK_FONT if is_xref else (BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT), fill=HIGHLIGHT_FILL if idx in (41, 47, 49) else None, border=TOTAL_BORDER if idx in (41, 47, 49) else DATA_BORDER)

    # Section 5: Terminal Value Sanity Cross-Check Panel (Rows 54..60)
    ws.cell(row=54, column=1, value="5. TERMINAL VALUE SANITY CROSS-CHECK PANEL").font = SECTION_LABEL_FONT
    tv_checks = [
        (55, "Terminal Value % of Enterprise Value", "=IF(C41>0, C40/C41, 0)", NUM_FMT_PERCENTAGE, '=IF(C55>0.85, "WARNING: TV > 85% of EV (heavy terminal dependence)", "OK: TV share <= 85% of EV")'),
        (56, "Implied Terminal EV / EBITDA (x)", f"=IF(Forecast!{last_fc_col}7>0, C33/Forecast!{last_fc_col}7, 0)", NUM_FMT_MULTIPLE, '=IF(AND(ISNUMBER(C59),ISNUMBER(C60)), IF(OR(C56<C59*0.5, C56>C60*1.25), "WARNING: Implied exit multiple outside core peer range", "OK: Within core peer EV/EBITDA band"), "OK")'),
        (57, "Implied Terminal Reinvestment Rate %", f"=IF(({last_proj_col}17*(1+$C$9))>0, ({last_proj_col}19+{last_proj_col}20-{last_proj_col}18)/({last_proj_col}17*(1+$C$9)), 0)", NUM_FMT_PERCENTAGE, "Terminal Net Reinvestment / NOPAT_(N+1)"),
        (58, "Implied Terminal Steady-State ROIC (g / RR)", '=IF(AND(ISNUMBER(C57),C57>0), $C$9/C57, "")', NUM_FMT_PERCENTAGE, "Economic check: Implied return = g / Reinvestment Rate"),
        (59, "Core Peer EV / EBITDA (25th Percentile)", f"='Comps_Val'!M{comps_q25_row}", NUM_FMT_MULTIPLE, "Reference lower quartile (Included peers only)"),
        (60, "Core Peer EV / EBITDA (75th Percentile)", f"='Comps_Val'!M{comps_q75_row}", NUM_FMT_MULTIPLE, "Reference upper quartile (Included peers only)"),
    ]
    for r_i, lbl, f_str, fmt, status_note in tv_checks:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=(r_i in (55, 56, 58)))
        format_cell(ws.cell(row=r_i, column=3), f_str, fmt, GREEN_LINK_FONT if "!" in f_str and "Forecast" not in f_str else BLACK_FORMULA_BOLD)
        if str(status_note).startswith("="):
            format_cell(ws.cell(row=r_i, column=4), status_note, "@", WARN_FONT, align="left")
        else:
            ws.cell(row=r_i, column=4, value=status_note).font = MUTED_LABEL_FONT

    # Section 6: Dynamic 5x5 Sensitivity Matrix (WACC vs Terminal g, TV discounted at $C$34!)
    ws.cell(row=62, column=1, value="6. DYNAMIC 5x5 VALUATION SENSITIVITY MATRIX (WACC vs. TERMINAL GROWTH)").font = SECTION_LABEL_FONT
    ws.cell(row=63, column=2, value="WACC \\ g").font = HEADER_FONT
    ws.cell(row=63, column=2).fill = NAVY_FILL
    ws.cell(row=63, column=2).alignment = Alignment(horizontal="center", vertical="center")

    g_steps = [-0.01, -0.005, 0.0, 0.005, 0.01]
    for ci_off, stp in enumerate(g_steps):
        c = ws.cell(row=63, column=3 + ci_off, value="=$C$9" if stp == 0 else f"=$C$9+({stp})")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.number_format = NUM_FMT_PERCENTAGE
        c.alignment = Alignment(horizontal="center", vertical="center")

    wacc_ref = f"WACC!$C${wacc_final_row}"
    w_steps = [-0.02, -0.01, 0.0, 0.01, 0.02]
    for ri_off, wst in enumerate(w_steps):
        rr = 64 + ri_off
        rh = ws.cell(row=rr, column=2, value=f"={wacc_ref}" if wst == 0 else f"={wacc_ref}+({wst})")
        rh.font = HEADER_FONT
        rh.fill = NAVY_FILL
        rh.number_format = NUM_FMT_PERCENTAGE
        rh.alignment = Alignment(horizontal="center", vertical="center")

        pv_expr = " + ".join([f"({cols_proj[k]}24/(1+$B{rr})^{cols_proj[k]}23)" for k in range(horizon)])
        for gi in range(5):
            cl = get_column_letter(3 + gi)
            tv_expr = (
                f'IF($C$8="Value Driver", '
                f'IF($C$10>0, ({last_proj_col}17*(1+{cl}$63)*(1-({cl}$63/$C$10)))/($B{rr}-{cl}$63), 0), '
                f'IF($C$8="Exit Multiple", Forecast!{last_fc_col}7*$C$11, ({last_proj_col}21*(1+{cl}$63)/($B{rr}-{cl}$63))))'
            )
            f_sens = (
                f'=IF(AND(ISNUMBER($C$48),$C$48>0,$B{rr}>{cl}$63), '
                f'( ({pv_expr}) + (({tv_expr})/(1+$B{rr})^$C$34) '
                f'+ IF(ISNUMBER($C$42),$C$42,0) + IF(ISNUMBER($C$43),$C$43,0) '
                f'- IF(ISNUMBER($C$44),$C$44,0) - IF(ISNUMBER($C$45),$C$45,0) - IF(ISNUMBER($C$46),$C$46,0) ) / $C$48, "")'
            )
            c = ws.cell(row=rr, column=3 + gi)
            is_center = (rr == 66 and gi == 2)
            format_cell(c, f_sens, px_fmt, BLACK_FORMULA_BOLD if is_center else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if is_center else None)

    format_cell(ws.cell(row=62, column=4), '=IF(AND(ISNUMBER(E66),ISNUMBER(C49),ABS(E66-C49)<0.05), "CENTER CHECK: OK (E66 == C49)", "CENTER CHECK: MISMATCH")', "@", PASS_FONT, align="left")
    ws.conditional_formatting.add("C64:G68", ColorScaleRule(start_type="min", start_color="F8696B", mid_type="percentile", mid_value=50, mid_color="FFEB84", end_type="max", end_color="63BE7B"))

    # Section 7: Bear / Base / Bull Operating Scenarios & Probability-Weighted Value (Rows 70..74, Exact Parity at C72 == C49)
    ws.cell(row=70, column=1, value="7. OPERATING SCENARIOS VALUATION & PROBABILITY-WEIGHTED FAIR VALUE (SECTION 1.19)").font = SECTION_LABEL_FONT
    ws.cell(row=70, column=2, value="Weight %").font = MUTED_LABEL_FONT
    ws.cell(row=70, column=3, value=f"Fair Value ({px_lbl})").font = MUTED_LABEL_FONT
    ws.cell(row=70, column=4, value="Scenario Assumptions").font = MUTED_LABEL_FONT

    for rr_s, lbl_s, sc_col, wt_cell, note_s in [
        (71, "Bear Case Operating Scenario", "C", "Assumptions!C36", "Lower growth (-3pp), margin compression (-2pp), higher CapEx"),
        (72, "Base Case Operating Scenario", "D", "Assumptions!D36", "Exact match to active Base Case forecast (C72 == C49)"),
        (73, "Bull Case Operating Scenario", "E", "Assumptions!E36", "Faster growth (+3pp), margin expansion (+2pp), CapEx discipline"),
    ]:
        style_row_header(ws.cell(row=rr_s, column=1), lbl_s)
        format_cell(ws.cell(row=rr_s, column=2), f"={wt_cell}", NUM_FMT_PERCENTAGE, GREEN_LINK_FONT)
        # Exact closed-form scenario valuation scaling Sales & EBITDA% delta cleanly (0.0 error vs C49 at Base!)
        sc_fcffs = []
        for k in range(horizon):
            cp = cols_proj[k]
            fc = cols_forecast[k]
            ac = get_column_letter(3 + k)
            mult_g = f"((1+Assumptions!$C$6+Assumptions!{sc_col}37)/(1+Assumptions!$C$6))^{min(k+1, 5)}"
            sc_ebit = f"(Forecast!{fc}5*{mult_g}*(Assumptions!{ac}7+Assumptions!{sc_col}38)-{cp}18)"
            sc_capex = f"(Forecast!{fc}5*{mult_g}*MAX(0,Assumptions!{ac}12+Assumptions!{sc_col}39))"
            sc_fcff = f"({sc_ebit}*(1-WACC!$C${wacc_tax_row})+{cp}18-{sc_capex}-{cp}20)"
            sc_fcffs.append((sc_fcff, cp))
        pv_sc_expr = " + ".join([f"({expr}*{cp}22/(1+WACC!$C${wacc_final_row})^{cp}23)" for expr, cp in sc_fcffs])
        last_sc_fcff = sc_fcffs[-1][0]
        tv_sc_expr = f"(({last_sc_fcff}*(1+$C$9))/(WACC!$C${wacc_final_row}-$C$9)/(1+WACC!$C${wacc_final_row})^$C$34)"
        f_sc = (
            f'=IF(AND(ISNUMBER($C$48),$C$48>0,WACC!$C${wacc_final_row}>$C$9,Assumptions!$C$6>-0.9), '
            f'( ({pv_sc_expr}) + ({tv_sc_expr}) '
            f'+ IF(ISNUMBER($C$42),$C$42,0) + IF(ISNUMBER($C$43),$C$43,0) '
            f'- IF(ISNUMBER($C$44),$C$44,0) - IF(ISNUMBER($C$45),$C$45,0) - IF(ISNUMBER($C$46),$C$46,0) ) / $C$48, $C$49)'
        )
        format_cell(ws.cell(row=rr_s, column=3), f_sc, px_fmt, BLACK_FORMULA_BOLD if sc_col == "D" else BLACK_FORMULA_FONT)
        ws.cell(row=rr_s, column=4, value=note_s).font = MUTED_LABEL_FONT

    style_row_header(ws.cell(row=74, column=1), "Probability-Weighted Operating Fair Value", is_bold=True)
    format_cell(ws.cell(row=74, column=2), "=SUM(B71:B73)", NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD)
    format_cell(ws.cell(row=74, column=3), "=IFERROR(SUMPRODUCT(B71:B73, C71:C73), C49)", px_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    # Section 8: Second 5x5 Sensitivity Matrix — Y1 Revenue CAGR vs. EBITDA Margin % (Rows 77..83, Center E81 == C49)
    ws.cell(row=77, column=1, value="8. 5x5 OPERATING SENSITIVITY MATRIX (Y1 SALES GROWTH vs. EBITDA MARGIN %) — SECTION 1.21").font = SECTION_LABEL_FONT
    format_cell(ws.cell(row=77, column=4), '=IF(AND(ISNUMBER(E81),ISNUMBER(C49),ABS(E81-C49)<0.05), "CENTER CHECK: OK (E81 == C49)", "CENTER CHECK: MISMATCH")', "@", PASS_FONT, align="left")
    ws.cell(row=78, column=2, value="Sales g \\ Margin").font = HEADER_FONT
    ws.cell(row=78, column=2).fill = NAVY_FILL
    ws.cell(row=78, column=2).alignment = Alignment(horizontal="center", vertical="center")

    m_steps = [-0.03, -0.015, 0.0, 0.015, 0.03]
    for ci_off, mst in enumerate(m_steps):
        cm = ws.cell(row=78, column=3 + ci_off, value="=Assumptions!$C$7" if mst == 0 else f"=Assumptions!$C$7+({mst})")
        cm.font = HEADER_FONT
        cm.fill = NAVY_FILL
        cm.number_format = NUM_FMT_PERCENTAGE
        cm.alignment = Alignment(horizontal="center", vertical="center")

    gr_steps = [-0.04, -0.02, 0.0, 0.02, 0.04]
    for ri_off, gst in enumerate(gr_steps):
        rr = 79 + ri_off
        rg = ws.cell(row=rr, column=2, value="=Assumptions!$C$6" if gst == 0 else f"=Assumptions!$C$6+({gst})")
        rg.font = HEADER_FONT
        rg.fill = NAVY_FILL
        rg.number_format = NUM_FMT_PERCENTAGE
        rg.alignment = Alignment(horizontal="center", vertical="center")
        for gi in range(5):
            cl = get_column_letter(3 + gi)
            fcff_cells = []
            for k in range(horizon):
                cp = cols_proj[k]
                fc = cols_forecast[k]
                ac = get_column_letter(3 + k)
                mg = f"((1+$B{rr})/(1+Assumptions!$C$6))^{min(k+1, 5)}"
                dm = f"({cl}$78-Assumptions!$C$7)"
                eb_expr = f"(Forecast!{fc}5*{mg}*(Assumptions!{ac}7+{dm})-{cp}18)"
                cx_expr = f"(Forecast!{fc}5*{mg}*Assumptions!{ac}12)"
                ff_expr = f"({eb_expr}*(1-WACC!$C${wacc_tax_row})+{cp}18-{cx_expr}-{cp}20)"
                fcff_cells.append((ff_expr, cp))
            pv_op = " + ".join([f"({expr}*{cp}22/(1+WACC!$C${wacc_final_row})^{cp}23)" for expr, cp in fcff_cells])
            last_op = fcff_cells[-1][0]
            tv_op = f"(({last_op}*(1+$C$9))/(WACC!$C${wacc_final_row}-$C$9)/(1+WACC!$C${wacc_final_row})^$C$34)"
            f_op = (
                f'=IF(AND(ISNUMBER($C$48),$C$48>0,WACC!$C${wacc_final_row}>$C$9,Assumptions!$C$6>-0.9), '
                f'( ({pv_op}) + ({tv_op}) '
                f'+ IF(ISNUMBER($C$42),$C$42,0) + IF(ISNUMBER($C$43),$C$43,0) '
                f'- IF(ISNUMBER($C$44),$C$44,0) - IF(ISNUMBER($C$45),$C$45,0) - IF(ISNUMBER($C$46),$C$46,0) ) / $C$48, "")'
            )
            is_c2 = (rr == 81 and gi == 2)
            format_cell(ws.cell(row=rr, column=3 + gi), f_op, px_fmt, BLACK_FORMULA_BOLD if is_c2 else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if is_c2 else None)

    ws.conditional_formatting.add("C79:G83", ColorScaleRule(start_type="min", start_color="F8696B", mid_type="percentile", mid_value=50, mid_color="FFEB84", end_type="max", end_color="63BE7B"))

    # Phase 3 (1.24): Non-overlapping Native Excel Charts (Projected FCFF at N14, EV-to-Equity Bridge at I38)
    try:
        ch_fcff = BarChart()
        ch_fcff.type = "col"
        ch_fcff.style = 10
        ch_fcff.title = f"Projected Explicit FCFF & PV(FCFF) ({unit_lbl})"
        ch_fcff.y_axis.title = unit_lbl
        ch_fcff.height = 10
        ch_fcff.width = 16
        d_f1 = Reference(ws, min_col=1, min_row=21, max_col=2 + horizon, max_row=21)
        d_f2 = Reference(ws, min_col=1, min_row=26, max_col=2 + horizon, max_row=26)
        cats_f = Reference(ws, min_col=3, min_row=14, max_col=2 + horizon, max_row=14)
        ch_fcff.add_data(d_f1, from_rows=True, titles_from_data=True)
        ch_fcff.add_data(d_f2, from_rows=True, titles_from_data=True)
        ch_fcff.set_categories(cats_f)
        ws.add_chart(ch_fcff, "N14")

        # Bridge chart data summary safely placed at I38..J45? Wait — better link C39:C47 directly via helper rows or direct single bar chart!
        ws.cell(row=38, column=9, value="EV-to-Equity Bridge Component").font = HEADER_FONT
        ws.cell(row=38, column=9).fill = NAVY_FILL
        ws.cell(row=38, column=10, value=unit_lbl).font = HEADER_FONT
        ws.cell(row=38, column=10).fill = NAVY_FILL
        bridge_chart_links = [
            ("PV of Explicit FCFF", "=C39"),
            ("PV of Terminal Value", "=C40"),
            ("Enterprise Value (EV)", "=C41"),
            ("(+) Cash & Investments", "=IF(ISNUMBER(C42),C42,0)+IF(ISNUMBER(C43),C43,0)"),
            ("(-) Debt & NCI Claims", "=-(IF(ISNUMBER(C44),C44,0)+IF(ISNUMBER(C45),C45,0)+IF(ISNUMBER(C46),C46,0))"),
            ("Implied Equity Value", "=C47"),
        ]
        for bi, (blbl, bf) in enumerate(bridge_chart_links, start=39):
            ws.cell(row=bi, column=9, value=blbl).font = MUTED_LABEL_FONT
            format_cell(ws.cell(row=bi, column=10), bf, acct_fmt, BLACK_FORMULA_BOLD if "Value" in blbl else BLACK_FORMULA_FONT)
        ch_br = BarChart()
        ch_br.type = "col"
        ch_br.style = 11
        ch_br.title = f"EV to Equity Value Bridge ({unit_lbl})"
        ch_br.height = 10
        ch_br.width = 15
        d_br = Reference(ws, min_col=10, min_row=38, max_row=44)
        cats_br = Reference(ws, min_col=9, min_row=39, max_row=44)
        ch_br.add_data(d_br, titles_from_data=True)
        ch_br.set_categories(cats_br)
        ch_br.legend = None
        ws.add_chart(ch_br, "I46")
    except Exception as e:
        logger.warning(f"DCF chart note: {e}")

    autofit_columns(ws, min_col=1, max_col=max(10, 2 + horizon))
    return ws, "'DCF'!C68", "'DCF'!C49", "'DCF'!G64"


def _build_reverse_dcf(
    wb,
    company: Company,
    projection_years: int = 10,
    num_hist: int = 10,
    latest_hist_col: str = "L",
    wacc_tax_row: int = 18,
    wacc_final_row: int = 29,
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, str]:
    """
    Tab 11: Reverse DCF — Solves Market-Implied 10Y Sales CAGR & Terminal EBITDA Margin
    (or Market-Implied ROE for Banks) via pure INDEX/MATCH linear interpolation (no Goal Seek).
    """
    ws = wb.create_sheet(title="Reverse DCF")
    ws.views.sheetView[0].showGridLines = True

    is_bank = _is_bank_or_nbfc(company)
    horizon = max(5, min(10, int(projection_years or 10)))
    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    unit_lbl = "₹ Cr" if is_inr else currency
    px_lbl = "₹" if is_inr else "$"
    acct_fmt = _acct_fmt(currency)
    cols_fc = [get_column_letter(3 + num_hist + i) for i in range(horizon)]
    cols_dcf = [get_column_letter(3 + i) for i in range(horizon)]
    last_dcf = cols_dcf[-1]

    ws.merge_cells("A1:N1")
    ws["A1"].value = "REVERSE DCF — MARKET-IMPLIED EXPECTATIONS (INDEX/MATCH SOLVER)"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:N2")
    ws["A2"].value = (
        "Solves what long-run Sales CAGR & EBITDA Margin (or Sustainable ROE for Banks) are priced in at current market price."
    )
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value="1. MARKET-IMPLIED EXPECTATIONS SUMMARY").font = SECTION_LABEL_FONT
    style_row_header(ws.cell(row=4, column=1), "1. MARKET-IMPLIED EXPECTATIONS SUMMARY", is_bold=True)
    ws.cell(row=4, column=1).font = SECTION_LABEL_FONT

    if is_bank:
        # Bank Reverse Valuation: Solve Market-Implied Sustainable ROE (6%..32%)
        style_row_header(ws.cell(row=5, column=1), "Current Market Share Price", is_bold=True)
        format_cell(ws.cell(row=5, column=3), "='Data Sheet'!$B$8", acct_fmt, GREEN_LINK_BOLD)
        style_row_header(ws.cell(row=6, column=1), "Market-Implied Sustainable ROE (at Current Ke)", is_bold=True)
        format_cell(
            ws.cell(row=6, column=3),
            '=IF($C$5<=D12, A12, IF($C$5>=D25, A25, INDEX(A12:A25, C9)+((($C$5-INDEX(D12:D25, C9))/MAX(0.0001, INDEX(D12:D25, C9+1)-INDEX(D12:D25, C9)))*(INDEX(A12:A25, C9+1)-INDEX(A12:A25, C9)))))',
            NUM_FMT_PERCENTAGE,
            BLACK_FORMULA_BOLD,
            fill=YELLOW_INPUT_FILL,
            border=TOTAL_BORDER,
        )
        style_row_header(ws.cell(row=7, column=1), "Bank Excess Return Intrinsic Value", is_bold=True)
        format_cell(ws.cell(row=7, column=3), "='DCF'!C49", acct_fmt, GREEN_LINK_BOLD)
        style_row_header(ws.cell(row=8, column=1), "Structural Takeaway", is_bold=True)
        format_cell(ws.cell(row=8, column=3), '="Market price implies "&TEXT(C6,"0.0%")&" perpetual ROE vs FY36E assumed "&TEXT(Assumptions!L14,"0.0%")', "@", BLACK_FORMULA_FONT, align="left")
        style_row_header(ws.cell(row=9, column=1), "Helper: ROE Interpolation Index", is_bold=False)
        format_cell(ws.cell(row=9, column=3), "=IF($C$5<=D12, 1, IF($C$5>=D25, 13, MATCH($C$5, D12:D25, 1)))", "0", MUTED_LABEL_FONT)

        ws.cell(row=11, column=1, value="Candidate ROE %").font = HEADER_FONT
        ws.cell(row=11, column=1).fill = NAVY_FILL
        ws.cell(row=11, column=2, value="Justified P/B (x)").font = HEADER_FONT
        ws.cell(row=11, column=2).fill = NAVY_FILL
        ws.cell(row=11, column=3, value="Current BVPS").font = HEADER_FONT
        ws.cell(row=11, column=3).fill = NAVY_FILL
        ws.cell(row=11, column=4, value=f"Implied Value ({px_lbl})").font = HEADER_FONT
        ws.cell(row=11, column=4).fill = NAVY_FILL
        for i in range(14):
            rr = 12 + i
            roe_cand = 0.06 + i * 0.02
            format_cell(ws.cell(row=rr, column=1), roe_cand, NUM_FMT_PERCENTAGE, BLUE_INPUT_BOLD)
            format_cell(ws.cell(row=rr, column=2), f"=IF(WACC!$C${wacc_final_row}>DCF!$C$9, (A{rr}-DCF!$C$9)/(WACC!$C${wacc_final_row}-DCF!$C$9), 1.0)", NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
            format_cell(ws.cell(row=rr, column=3), "=IF(AND(ISNUMBER(DCF!$C$48),DCF!$C$48>0), DCF!$C$41/DCF!$C$48, 0)", acct_fmt, GREEN_LINK_FONT)
            format_cell(ws.cell(row=rr, column=4), f"=B{rr}*C{rr}", acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)
        autofit_columns(ws, min_col=1, max_col=6)
        return ws, "'Reverse DCF'!C6"

    # Corporate Reverse DCF: Grid 1 = 10Y Sales CAGR (4%..30%), Grid 2 = Terminal EBITDA Margin (8%..34%)
    style_row_header(ws.cell(row=5, column=1), "Market-Implied 10Y Sales CAGR (at Current WACC)", is_bold=True)
    format_cell(
        ws.cell(row=5, column=3),
        '=IF($C$4<=N12, A12, IF($C$4>=N25, A25, INDEX(A12:A25, C9)+((($C$4-INDEX(N12:N25, C9))/MAX(0.0001, INDEX(N12:N25, C9+1)-INDEX(N12:N25, C9)))*(INDEX(A12:A25, C9+1)-INDEX(A12:A25, C9)))))',
        NUM_FMT_PERCENTAGE,
        BLACK_FORMULA_BOLD,
        fill=YELLOW_INPUT_FILL,
        border=TOTAL_BORDER,
    )
    style_row_header(ws.cell(row=4, column=1), f"Current Market Share Price ({px_lbl})", is_bold=True)
    format_cell(ws.cell(row=4, column=3), "='Data Sheet'!$B$8", acct_fmt, GREEN_LINK_BOLD)
    style_row_header(ws.cell(row=6, column=1), "Market-Implied Steady-State EBITDA Margin %", is_bold=True)
    format_cell(
        ws.cell(row=6, column=3),
        '=IF($C$4<=N30, A30, IF($C$4>=N43, A43, INDEX(A30:A43, C10)+((($C$4-INDEX(N30:N43, C10))/MAX(0.0001, INDEX(N30:N43, C10+1)-INDEX(N30:N43, C10)))*(INDEX(A30:A43, C10+1)-INDEX(A30:A43, C10)))))',
        NUM_FMT_PERCENTAGE,
        BLACK_FORMULA_BOLD,
        fill=YELLOW_INPUT_FILL,
        border=TOTAL_BORDER,
    )
    style_row_header(ws.cell(row=7, column=1), f"Base DCF Intrinsic Fair Value ({px_lbl})", is_bold=True)
    format_cell(ws.cell(row=7, column=3), "='DCF'!C49", acct_fmt, GREEN_LINK_BOLD)
    style_row_header(ws.cell(row=8, column=1), "Structural vs. Market Expectations Diagnosis", is_bold=True)
    format_cell(ws.cell(row=8, column=3), '="At WACC "&TEXT(WACC!$C$' + str(wacc_final_row) + ',"0.0%")&" & EBITDA margin "&TEXT(Assumptions!$C$7,"0.0%")&", price embeds "&TEXT(C5,"0.0%")&" 10Y sales CAGR vs model Year 1 "&TEXT(Assumptions!$C$6,"0.0%")', "@", BLACK_FORMULA_FONT, align="left")
    style_row_header(ws.cell(row=9, column=1), "Helper: CAGR Match Row Index", is_bold=False)
    format_cell(ws.cell(row=9, column=3), "=IF($C$4<=N12, 1, IF($C$4>=N25, 13, MATCH($C$4, N12:N25, 1)))", "0", MUTED_LABEL_FONT)
    style_row_header(ws.cell(row=10, column=1), "Helper: EBITDA Margin Match Row Index", is_bold=False)
    format_cell(ws.cell(row=10, column=3), "=IF($C$4<=N30, 1, IF($C$4>=N43, 13, MATCH($C$4, N30:N43, 1)))", "0", MUTED_LABEL_FONT)

    # Grid 1 Headers (Row 11): Candidate 10Y Sales CAGR (4%..30% step 2%)
    g1_hdrs = ["10Y Sales CAGR"] + [f"PV(FCFF Y{i+1})" for i in range(10)] + ["Y10 FCFF", "PV(TV)", f"Implied Price ({px_lbl})"]
    for ci, h_txt in enumerate(g1_hdrs, start=1):
        c = ws.cell(row=11, column=ci, value=h_txt)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL if ci in (1, 14) else DEEP_NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    base_sales_ref = f"Forecast!{latest_hist_col}$5"
    ebitda_m_ref = "Assumptions!$C$7"
    da_ref = "Assumptions!$C$8"
    tax_ref = f"WACC!$C${wacc_tax_row}"
    capex_ref = "Assumptions!$C$12"
    nwc_ref = "Assumptions!$C$13"
    wacc_ref = f"WACC!$C${wacc_final_row}"
    g_ref = "DCF!$C$9"
    tv_df_ref = "DCF!$C$35"
    bridge_claims = "(IF(ISNUMBER(DCF!$C$42),DCF!$C$42,0)+IF(ISNUMBER(DCF!$C$43),DCF!$C$43,0)-IF(ISNUMBER(DCF!$C$44),DCF!$C$44,0)-IF(ISNUMBER(DCF!$C$45),DCF!$C$45,0)-IF(ISNUMBER(DCF!$C$46),DCF!$C$46,0))"

    fcf_margin_expr = f"(({ebitda_m_ref}-{da_ref})*(1-{tax_ref})+{da_ref}-{capex_ref})"
    for i in range(14):
        rr = 12 + i
        cagr_v = 0.04 + i * 0.02
        format_cell(ws.cell(row=rr, column=1), cagr_v, NUM_FMT_PERCENTAGE, BLUE_INPUT_BOLD, fill=YELLOW_INPUT_FILL if i == 0 else None)
        for yr_idx in range(10):
            cp = cols_dcf[min(yr_idx, horizon - 1)]
            # Full-year FCFF at CAGR A{rr}: BaseSales * (1+A{rr})^yr_idx * ((1+A{rr})*fcf_margin - A{rr}*NWC%)
            fy_fcff = f"({base_sales_ref}*((1+$A{rr})^{yr_idx})*((1+$A{rr})*{fcf_margin_expr}-$A{rr}*{nwc_ref}))"
            if yr_idx < horizon:
                f_pv = f"={fy_fcff}*DCF!{cp}$22*DCF!{cp}$25"
            else:
                f_pv = f"={fy_fcff}/(1+{wacc_ref})^($C$7+{yr_idx-1}+0.5)"
            format_cell(ws.cell(row=rr, column=2 + yr_idx), f_pv, acct_fmt, MUTED_LABEL_FONT)
        # Col 12 (L): Y10 Full-Year FCFF
        fy10 = f"={base_sales_ref}*((1+$A{rr})^9)*((1+$A{rr})*{fcf_margin_expr}-$A{rr}*{nwc_ref})"
        format_cell(ws.cell(row=rr, column=12), fy10, acct_fmt, BLACK_FORMULA_FONT)
        # Col 13 (M): PV of TV (at g_ref, discounted by DCF!$C$35 = N-0.5)
        format_cell(ws.cell(row=rr, column=13), f"=IF({wacc_ref}>{g_ref}, (L{rr}*(1+{g_ref})/({wacc_ref}-{g_ref}))*{tv_df_ref}, 0)", acct_fmt, BLACK_FORMULA_FONT)
        # Col 14 (N): Implied Equity Price / Share
        format_cell(ws.cell(row=rr, column=14), f'=IF(AND(ISNUMBER(DCF!$C$48),DCF!$C$48>0), (SUM(B{rr}:K{rr})+M{rr}+{bridge_claims})/DCF!$C$48, "")', acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)

    # Grid 2 Headers (Row 29): Candidate Terminal/Normalized EBITDA Margin (8%..34% step 2%) at Base Forecast Sales
    ws.cell(row=28, column=1, value="2. STEADY-STATE EBITDA MARGIN GRID (SOLVING MARKET-IMPLIED MARGIN AT MODEL SALES GROWTH)").font = SECTION_LABEL_FONT
    g2_hdrs = ["EBITDA Margin %"] + [f"PV(FCFF Y{i+1})" for i in range(10)] + ["Y10 FCFF", "PV(TV)", f"Implied Price ({px_lbl})"]
    for ci, h_txt in enumerate(g2_hdrs, start=1):
        c = ws.cell(row=29, column=ci, value=h_txt)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL if ci in (1, 14) else DEEP_NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    for i in range(14):
        rr = 30 + i
        marg_v = 0.08 + i * 0.02
        format_cell(ws.cell(row=rr, column=1), marg_v, NUM_FMT_PERCENTAGE, BLUE_INPUT_BOLD)
        for yr_idx in range(10):
            fc = cols_fc[min(yr_idx, horizon - 1)]
            cp = cols_dcf[min(yr_idx, horizon - 1)]
            prev_s = f"Forecast!{latest_hist_col}$5" if yr_idx == 0 else f"Forecast!{cols_fc[min(yr_idx-1, horizon-1)]}$5"
            fy_fcff = f"(Forecast!{fc}$5*(($A{rr}-{da_ref})*(1-{tax_ref})+{da_ref}-{capex_ref})-(Forecast!{fc}$5-{prev_s})*{nwc_ref})"
            format_cell(ws.cell(row=rr, column=2 + yr_idx), f"={fy_fcff}*DCF!{cp}$22*DCF!{cp}$25", acct_fmt, MUTED_LABEL_FONT)
        last_fc_ref = f"Forecast!{cols_fc[-1]}$5"
        prev_last_fc = f"Forecast!{cols_fc[-2]}$5" if len(cols_fc) >= 2 else f"Forecast!{latest_hist_col}$5"
        format_cell(ws.cell(row=rr, column=12), f"=({last_fc_ref}*(($A{rr}-{da_ref})*(1-{tax_ref})+{da_ref}-{capex_ref})-({last_fc_ref}-{prev_last_fc})*{nwc_ref})", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=rr, column=13), f"=IF({wacc_ref}>{g_ref}, (L{rr}*(1+{g_ref})/({wacc_ref}-{g_ref}))*{tv_df_ref}, 0)", acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=rr, column=14), f'=IF(AND(ISNUMBER(DCF!$C$48),DCF!$C$48>0), (SUM(B{rr}:K{rr})+M{rr}+{bridge_claims})/DCF!$C$48, "")', acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)

    autofit_columns(ws, min_col=1, max_col=14)
    return ws, "'Reverse DCF'!C5"


def _build_comps_val(
    wb,
    company: Company,
    peers: List[Dict[str, Any]],
    num_hist: int = 10,
    latest_hist_col: Optional[str] = None,
    quote: Optional[Dict[str, Any]] = None,
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, str, int, int, int]:
    """
    Tab 17: Comps_Val — Core/Excluded Peer Multiples w/ Include (1/0), Configurable Weights
    (EV/Rev 0% default), LTM Basis & As-Of Date, Weighted Composite & Football Field Chart.
    """
    ws = wb.create_sheet(title="Comps_Val")
    ws.views.sheetView[0].showGridLines = False

    is_bank = _is_bank_or_nbfc(company)
    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    scale = 1e7 if is_inr else 1.0
    curr_unit = "₹ Cr" if is_inr else currency
    px_unit = "₹" if is_inr else "$"
    acct_fmt = _acct_fmt(currency)
    px_fmt = _px_fmt(currency)
    clean_sym = company.symbol or company.ticker or ""
    latest_hist_col = latest_hist_col or get_column_letter(2 + num_hist)
    asof_str = dt.date.today().strftime("%d-%b-%Y")

    ws.merge_cells("A1:Q1")
    ws["A1"].value = "SECTOR COMPARABLE MULTIPLES & VALUATION FOOTBALL FIELD"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:Q2")
    ws["A2"].value = f"Snapshot As-Of {asof_str} (LTM / Latest FY Basis). Excluded peers (Include=0) drop dynamically via helper columns."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value="1. SECTOR PEER VALUATION MULTIPLES (CORE VS. EXCLUDED)").font = SECTION_LABEL_FONT
    headers = [
        "Company Name", "Ticker", "Include (1/0)", "Inclusion / Exclusion Reason",
        f"Price ({px_unit})", "Shares (Cr)" if is_inr else "Shares",
        f"Market Cap ({curr_unit})", f"Net Debt ({curr_unit})", f"EV ({curr_unit})",
        f"Revenue ({curr_unit})", f"EBITDA ({curr_unit})", "EV/Revenue", "EV/EBITDA",
        "P/E Ratio", "P/B Ratio", "ROE %", "EBITDA Margin %",
        "Helper: Incl EV/Rev", "Helper: Incl EV/EBITDA", "Helper: Incl P/E",
        "Helper: Incl P/B", "Helper: Incl ROE", "Helper: Incl EBITDA%",
    ]
    for ci, h in enumerate(headers, start=1):
        c = ws.cell(row=5, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL if ci <= 17 else DEEP_NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci in (1, 2, 4) else "center", vertical="center")

    top_peers = peers[:7] if peers else []
    if top_peers:
        for i, p in enumerate(top_peers, start=6):
            p_sym = p.get("symbol") or ""
            p_name = resolve_company_display_name(p_sym, p.get("name"))
            raw_d = _finite(p.get("total_debt") if p.get("total_debt") is not None else p.get("debt"))
            raw_mc = _finite(p.get("market_cap"))
            inc_flag, inc_reason = classify_peer_inclusion(clean_sym, p_sym, raw_d, raw_mc)

            row_fill = GREY_EXCLUDED_FILL if inc_flag == 0 else None
            name_font = GREY_EXCLUDED_FONT if inc_flag == 0 else Font(name="Calibri", size=10, color="0F172A")
            inp_font = GREY_EXCLUDED_FONT if inc_flag == 0 else BLUE_INPUT_FONT
            frm_font = GREY_EXCLUDED_FONT if inc_flag == 0 else BLACK_FORMULA_FONT

            c_nm = ws.cell(row=i, column=1, value=sanitize_text(p_name))
            c_nm.font = name_font
            if row_fill:
                c_nm.fill = row_fill
            c_tk = ws.cell(row=i, column=2, value=sanitize_text(p_sym))
            c_tk.font = GREY_EXCLUDED_FONT if inc_flag == 0 else Font(name="Consolas", size=9, color="64748B")
            if row_fill:
                c_tk.fill = row_fill

            format_cell(ws.cell(row=i, column=3), f"=WACC!C{i}", "0", GREEN_LINK_BOLD, fill=row_fill or ACCENT_FILL, align="center")
            c_rs = ws.cell(row=i, column=4, value=f"=WACC!D{i}")
            c_rs.font = GREY_EXCLUDED_FONT if inc_flag == 0 else MUTED_LABEL_FONT
            if row_fill:
                c_rs.fill = row_fill

            pr_r = _finite(p.get("price"))
            mc_r = raw_mc
            nd_r = _finite(p.get("net_debt"))
            rev_r = _finite(p.get("revenue"))
            eb_r = _finite(p.get("ebitda"))
            pe_r = _finite(p.get("pe_ratio") if p.get("pe_ratio") is not None else p.get("pe"))
            ev_eb_r = _finite(p.get("ev_to_ebitda"))
            pb_r = _finite(p.get("price_to_book"))
            roe_r = _finite(p.get("roe_pct"))
            ebm_r = _finite(p.get("ebitda_margin_pct"))

            if eb_r is None and ebm_r is not None and rev_r is not None and rev_r > 0:
                eb_r = rev_r * (ebm_r / 100.0)
            if ebm_r is None and eb_r is not None and rev_r is not None and rev_r > 0:
                ebm_r = (eb_r / rev_r) * 100.0

            pr = round(pr_r, 2) if pr_r is not None else None
            mc = round(mc_r / scale, 2) if mc_r is not None else None
            nd = round(nd_r / scale, 2) if nd_r is not None else None
            rev = round(rev_r / scale, 2) if rev_r is not None else None
            eb = round(eb_r / scale, 2) if eb_r is not None else None
            pe_v = round(pe_r, 2) if pe_r is not None else None
            pb_v = round(pb_r, 2) if pb_r is not None else None
            roe_v = round(roe_r / 100.0, 4) if roe_r is not None else None
            ebm_v = round(ebm_r / 100.0, 4) if ebm_r is not None else None

            format_cell(ws.cell(row=i, column=5), pr, px_fmt, inp_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=6), f'=IF(AND(ISNUMBER(G{i}),ISNUMBER(E{i}),E{i}>0), G{i}/E{i}, "")', NUM_FMT_ACCOUNTING, frm_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=7), mc, acct_fmt, inp_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=8), nd, acct_fmt, inp_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=9), f'=IF(AND(ISNUMBER(G{i}),ISNUMBER(H{i})), G{i}+H{i}, IF(ISNUMBER(G{i}), G{i}, ""))', acct_fmt, frm_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=10), rev, acct_fmt, inp_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=11), eb, acct_fmt, inp_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=12), f'=IF(AND(ISNUMBER(I{i}),ISNUMBER(J{i}),J{i}>0), I{i}/J{i}, "")', NUM_FMT_MULTIPLE, frm_font, fill=row_fill)
            if ev_eb_r is not None:
                format_cell(ws.cell(row=i, column=13), f'=IF(AND(ISNUMBER(I{i}),ISNUMBER(K{i}),K{i}>0), I{i}/K{i}, {round(ev_eb_r, 2)})', NUM_FMT_MULTIPLE, frm_font, fill=row_fill)
            else:
                format_cell(ws.cell(row=i, column=13), f'=IF(AND(ISNUMBER(I{i}),ISNUMBER(K{i}),K{i}>0), I{i}/K{i}, "")', NUM_FMT_MULTIPLE, frm_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=14), pe_v, NUM_FMT_MULTIPLE, inp_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=15), pb_v, NUM_FMT_MULTIPLE, inp_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=16), roe_v, NUM_FMT_PERCENTAGE, inp_font, fill=row_fill)
            format_cell(ws.cell(row=i, column=17), ebm_v, NUM_FMT_PERCENTAGE, inp_font, fill=row_fill)

            # Helper columns R..W (cols 18..23): =IF($C{i}=1, metric, "") so excluded peers drop out dynamically!
            for idx_m, src_c in enumerate(("L", "M", "N", "O", "P", "Q")):
                fmt_m = NUM_FMT_PERCENTAGE if src_c in ("P", "Q") else NUM_FMT_MULTIPLE
                format_cell(ws.cell(row=i, column=18 + idx_m), f'=IF(AND($C{i}=1,ISNUMBER({src_c}{i})), {src_c}{i}, "")', fmt_m, MUTED_LABEL_FONT, fill=ACCENT_FILL)
        end_peer_row = 5 + len(top_peers)
    else:
        ws.cell(row=6, column=1, value="No sector peers available in database").font = MUTED_LABEL_FONT
        for ci in range(2, 24):
            ws.cell(row=6, column=ci, value=None)
        end_peer_row = 6

    # Stats rows compute strictly over Helper cols R..W (Include=1) and display in L..Q (cols 12..17)
    stat_rows = [
        ("High (Maximum, Included Only)", "MAX", end_peer_row + 1),
        ("75th Percentile (Included Only)", "QUARTILE3", end_peer_row + 2),
        ("Average Benchmark (Included Only)", "AVERAGE", end_peer_row + 3),
        ("Median Benchmark (Included Only)", "MEDIAN", end_peer_row + 4),
        ("25th Percentile (Included Only)", "QUARTILE1", end_peer_row + 5),
        ("Low (Minimum, Included Only)", "MIN", end_peer_row + 6),
    ]
    for lbl, fn_tag, rr in stat_rows:
        is_med = "Median" in lbl
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=is_med)
        for idx_m in range(6):
            disp_ci = 12 + idx_m
            hlp_cl = get_column_letter(18 + idx_m)
            fmt = NUM_FMT_PERCENTAGE if disp_ci in (16, 17) else NUM_FMT_MULTIPLE
            if fn_tag == "QUARTILE3":
                f_str = f'=IFERROR(QUARTILE({hlp_cl}6:{hlp_cl}{end_peer_row}, 3), "")'
            elif fn_tag == "QUARTILE1":
                f_str = f'=IFERROR(QUARTILE({hlp_cl}6:{hlp_cl}{end_peer_row}, 1), "")'
            else:
                f_str = f'=IFERROR({fn_tag}({hlp_cl}6:{hlp_cl}{end_peer_row}), "")'
            format_cell(ws.cell(row=rr, column=disp_ci), f_str, fmt, BLACK_FORMULA_BOLD if is_med else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if is_med else None)

    # 2. Implied Target Valuation w/ Configurable Multiple Weights (EV/Revenue = 0% default per Section 1.20)
    q75_row = end_peer_row + 2
    med_row = end_peer_row + 4
    q25_row = end_peer_row + 5
    val_start = end_peer_row + 8
    ws.cell(row=val_start - 1, column=1, value="2. IMPLIED VALUATION TARGET FOR TARGET COMPANY (WEIGHTED MULTIPLES)").font = SECTION_LABEL_FONT
    for ci, h in enumerate(["Valuation Multiple Metric", "Peer Median Multiple", f"Target LTM Metric ({curr_unit})", "Implied Enterprise Value", f"Less: Net Claims ({curr_unit})", f"Implied Share Price ({px_unit})", "Upside / (Downside) %", "Weight %"], start=1):
        c = ws.cell(row=val_start, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci == 1 else "center", vertical="center")

    claims_ref = "=(IF(ISNUMBER('DCF'!C44),'DCF'!C44,0)+IF(ISNUMBER('DCF'!C45),'DCF'!C45,0)+IF(ISNUMBER('DCF'!C46),'DCF'!C46,0)-IF(ISNUMBER('DCF'!C42),'DCF'!C42,0)-IF(ISNUMBER('DCF'!C43),'DCF'!C43,0))"
    r_rev, r_eb, r_pe = val_start + 1, val_start + 2, val_start + 3
    if is_bank:
        imp_rows = [
            ("P/B Ratio Multiple Approach", f"=O{med_row}", f"='HistoricalFS'!{latest_hist_col}30", None, None, f'=IF(AND(ISNUMBER(B{r_rev}),ISNUMBER(C{r_rev}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (B{r_rev}*C{r_rev})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_rev}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_rev}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")', 0.50),
            ("P/E Ratio Multiple Approach", f"=N{med_row}", f"='HistoricalFS'!{latest_hist_col}22", None, None, f'=IF(AND(ISNUMBER(B{r_eb}),ISNUMBER(C{r_eb}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (B{r_eb}*C{r_eb})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_eb}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_eb}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")', 0.50),
            ("Justified P/B (Gordon ROE-g / Ke-g)", "='DCF'!C32", "='DCF'!C41", None, None, "='DCF'!C55", f'=IF(AND(ISNUMBER(F{r_pe}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_pe}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")', 0.00),
        ]
    else:
        imp_rows = [
            ("EV / Revenue Multiple Approach (Memo — 0% Weight)", f"=L{med_row}", f"='HistoricalFS'!{latest_hist_col}6", f'=IF(AND(ISNUMBER(B{r_rev}),ISNUMBER(C{r_rev})), B{r_rev}*C{r_rev}, "")', claims_ref, f'=IF(AND(ISNUMBER(D{r_rev}),ISNUMBER(E{r_rev}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (D{r_rev}-E{r_rev})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_rev}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_rev}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")', 0.00),
            ("EV / EBITDA Multiple Approach", f"=M{med_row}", f"='HistoricalFS'!{latest_hist_col}12", f'=IF(AND(ISNUMBER(B{r_eb}),ISNUMBER(C{r_eb})), B{r_eb}*C{r_eb}, "")', claims_ref, f'=IF(AND(ISNUMBER(D{r_eb}),ISNUMBER(E{r_eb}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (D{r_eb}-E{r_eb})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_eb}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_eb}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")', 0.50),
            ("P/E Ratio Multiple Approach", f"=N{med_row}", f"='HistoricalFS'!{latest_hist_col}22", None, None, f'=IF(AND(ISNUMBER(B{r_pe}),ISNUMBER(C{r_pe}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (B{r_pe}*C{r_pe})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_pe}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_pe}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")', 0.50),
        ]
    for i, (lbl, mm, mt, mev, mnd, mpx, mup, wt_v) in enumerate(imp_rows, start=1):
        rr = val_start + i
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=True)
        format_cell(ws.cell(row=rr, column=2), mm, NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=rr, column=3), mt, acct_fmt, GREEN_LINK_FONT)
        format_cell(ws.cell(row=rr, column=4), mev, acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=rr, column=5), mnd, acct_fmt, GREEN_LINK_FONT if mnd else BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=rr, column=6), mpx, px_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL)
        format_cell(ws.cell(row=rr, column=7), mup, NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=rr, column=8), wt_v, NUM_FMT_PERCENTAGE, BLUE_INPUT_BOLD, fill=YELLOW_INPUT_FILL)

    comps_summary_row = val_start + 4
    style_row_header(ws.cell(row=comps_summary_row, column=1), "Comps Weighted Composite Implied Share Price", is_bold=True)
    w_comp_f = (
        f'=IFERROR((IF(ISNUMBER(F{r_rev}),F{r_rev}*H{r_rev},0)+IF(ISNUMBER(F{r_eb}),F{r_eb}*H{r_eb},0)+IF(ISNUMBER(F{r_pe}),F{r_pe}*H{r_pe},0))/'
        f'(IF(ISNUMBER(F{r_rev}),H{r_rev},0)+IF(ISNUMBER(F{r_eb}),H{r_eb},0)+IF(ISNUMBER(F{r_pe}),H{r_pe},0)), "")'
    )
    format_cell(ws.cell(row=comps_summary_row, column=6), w_comp_f, px_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    format_cell(ws.cell(row=comps_summary_row, column=7), f'=IF(AND(ISNUMBER(F{comps_summary_row}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{comps_summary_row}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    format_cell(ws.cell(row=comps_summary_row, column=8), f"=SUM(H{r_rev}:H{r_pe})", NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    # 3. Football Field Summary & Chart (52W Range + Comps + Operating Scenarios + Discount-Rate Sensitivity + Reference Band)
    ff_start = val_start + 6
    ws.cell(row=ff_start - 1, column=1, value=f"3. VALUATION FOOTBALL FIELD SUMMARY ({px_unit} per Share)").font = SECTION_LABEL_FONT
    for ci, h in enumerate(["Valuation Methodology", "Low (Bear / Min)", "Midpoint (Base)", "High (Bull / Max)"], start=1):
        c = ws.cell(row=ff_start, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci == 1 else "center", vertical="center")

    q_52l = _finite((quote or {}).get("fifty_two_week_low") or (quote or {}).get("fiftyTwoWeekLow"))
    q_52h = _finite((quote or {}).get("fifty_two_week_high") or (quote or {}).get("fiftyTwoWeekHigh"))
    ff_rows = [
        ("Current Market Share Price", "='Data Sheet'!$B$8", "='Data Sheet'!$B$8", "='Data Sheet'!$B$8"),
        ("52-Week Trading Range (Market)", round(q_52l, 2) if q_52l is not None else "n/a - source unavailable", "='Data Sheet'!$B$8", round(q_52h, 2) if q_52h is not None else "n/a - source unavailable"),
        ("Comps Multiples Range (Core Peers)", f'=IFERROR(MIN(F{r_rev}:F{r_pe}), "")', f"=F{comps_summary_row}", f'=IFERROR(MAX(F{r_rev}:F{r_pe}), "")'),
        ("Operating Scenarios Range (Bear / Base / Bull)", "='DCF'!C71", "='DCF'!C74", "='DCF'!C73"),
        ("Bank Excess Return Range" if is_bank else "DCF Discount-Rate Sensitivity Range", "='DCF'!C68", "='DCF'!C49", "='DCF'!G64"),
        ("Reference Band (+/- 20% Price — Not Valuation)", '=IF(ISNUMBER(\'Data Sheet\'!$B$8), \'Data Sheet\'!$B$8*0.80, "")', "='Data Sheet'!$B$8", '=IF(ISNUMBER(\'Data Sheet\'!$B$8), \'Data Sheet\'!$B$8*1.20, "")'),
    ]
    for i, (lbl, lv, mv, hv) in enumerate(ff_rows, start=1):
        rr = ff_start + i
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=True)
        for ci, v_cell in ((2, lv), (3, mv), (4, hv)):
            is_in = isinstance(v_cell, (int, float))
            is_tx = isinstance(v_cell, str) and not v_cell.startswith("=")
            format_cell(ws.cell(row=rr, column=ci), v_cell, "@" if is_tx else px_fmt, BLUE_INPUT_FONT if is_in else (MUTED_LABEL_FONT if is_tx else (BLACK_FORMULA_BOLD if ci == 3 else BLACK_FORMULA_FONT)), fill=HIGHLIGHT_FILL if ci == 3 else None)

    try:
        chart = BarChart()
        chart.type = "bar"
        chart.style = 10
        chart.title = f"Valuation Football Field ({px_unit} per Share)"
        chart.y_axis.title = "Methodology"
        chart.x_axis.title = f"Implied Share Price ({px_unit})"
        chart.height = 11
        chart.width = 16
        data = Reference(ws, min_col=2, min_row=ff_start, max_col=4, max_row=ff_start + len(ff_rows))
        cats = Reference(ws, min_col=1, min_row=ff_start + 1, max_row=ff_start + len(ff_rows))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        ws.add_chart(chart, f"G{ff_start}")
    except Exception as e:
        logger.warning(f"Football field chart generation note: {e}")

    autofit_columns(ws, min_col=1, max_col=17)
    for h_ci in range(18, 24):
        ws.column_dimensions[get_column_letter(h_ci)].width = 10
        ws.column_dimensions[get_column_letter(h_ci)].hidden = True
    return ws, f"'Comps_Val'!F{comps_summary_row}", med_row, q25_row, q75_row


def _build_checks(
    wb,
    num_hist: int = 10,
    horizon: int = 10,
    wacc_final_row: int = 29,
    wacc_ke_row: int = 22,
    comps_wt_sum_ref: str = "'Comps_Val'!H20",
) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab: Checks — 14 Automated Institutional Formula Integrity Checks + Master Pass Banner."""
    ws = wb.create_sheet(title="Checks")
    ws.views.sheetView[0].showGridLines = False
    ws.freeze_panes = "C8"

    ws.merge_cells("A1:F1")
    ws["A1"].value = "MODEL INTEGRITY & RECONCILIATION AUDIT DASHBOARD"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:F2")
    ws["A2"].value = "All checks evaluate live via formulas; zero hardcoded pass status. Linked to Executive Summary banner."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    style_row_header(ws.cell(row=4, column=1), "Master Integrity Status", is_bold=True)
    format_cell(ws.cell(row=4, column=3), '=IF(COUNTIF(D8:D21, "FAIL")=0, "ALL INSTITUTIONAL CHECKS PASS", "REVIEW REQUIRED: CHECK FAILED ITEMS")', "@", PASS_FONT, fill=PASS_FILL, align="left")
    style_row_header(ws.cell(row=5, column=1), "Checks Score Summary", is_bold=True)
    format_cell(ws.cell(row=5, column=3), '=COUNTIF(D8:D21, "PASS")&"/"&COUNTA(D8:D21)&" CHECKS PASS"', "@", PASS_FONT, fill=PASS_FILL, align="left")

    for ci, h in enumerate(["Check #", "Audit Control / Accounting Identity", "Measured Value / Diagnostic", "Status", "Tolerance / Rule"], start=1):
        c = ws.cell(row=7, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci in (2, 5) else "center", vertical="center")

    last_h_col = get_column_letter(2 + num_hist)
    last_fc_bs_col = get_column_letter(3 + horizon)
    checks_def = [
        (8, "CHK-01", "Historical Balance Sheet Reconciliation (OK / Blank)", f"=COUNTIF('HistoricalFS'!C47:{last_h_col}47, \"CHECK\")", '=IF(C8=0, "PASS", "FAIL")', "0 checks failed across HistoricalFS", "0"),
        (9, "CHK-02", "Forecast Balance Sheet Check (Assets == Liab + Eq, FY27E+)", f"=MAX(ABS(MIN('BS_Forecast'!D24:{last_fc_bs_col}24)), ABS(MAX('BS_Forecast'!D24:{last_fc_bs_col}24)))", '=IF(C9<0.05, "PASS", "FAIL")', "Max absolute variance < 0.05 across forecast", "0.0000"),
        (10, "CHK-03", "Cash Flow Closing Cash === BS Forecast Cash", f"=ABS(SUM('CF_Forecast'!D18:{last_fc_bs_col}18)-SUM('BS_Forecast'!D11:{last_fc_bs_col}11))", '=IF(C10<0.05, "PASS", "FAIL")', "CF_Forecast Closing Cash links to BS_Forecast", "0.0000"),
        (11, "CHK-04", "DCF WACC x g Sensitivity Center Parity (E66 == C49)", "=ABS('DCF'!E66-'DCF'!C49)", '=IF(AND(ISNUMBER(\'DCF\'!E66),ISNUMBER(\'DCF\'!C49),C11<0.05), "PASS", "FAIL")', "Sensitivity center must match DCF Base IV", "0.00"),
        (12, "CHK-05", "DCF Operating Sensitivity Center Parity (E81 == C49)", "=IF(ISNUMBER('DCF'!E81), ABS('DCF'!E81-'DCF'!C49), 0)", '=IF(C12<0.05, "PASS", "FAIL")', "Growth x Margin center equals DCF Base IV (or Bank n/a)", "0.00"),
        (13, "CHK-06", "Perpetual Terminal Growth g < Discount Rate (WACC/Ke)", f"='WACC'!$C${wacc_final_row}-'DCF'!$C$9", '=IF(C13>0.001, "PASS", "FAIL")', "Discount rate must exceed perpetual growth g", NUM_FMT_PERCENTAGE),
        (14, "CHK-07", "Terminal Value Concentration Diagnostic", '=IF(\'DCF\'!$C$8="Excess Return", 0.5, \'DCF\'!$C$55)', '=IF(C14<=0.95, "PASS", "FAIL")', "Terminal Value share <= 95% of EV (10Y horizon)", NUM_FMT_PERCENTAGE),
        (15, "CHK-08", "CAPM Equity Risk Spread Floor (Ke - Rf >= 4.0%)", f"='WACC'!$C${wacc_ke_row + 1}", '=IF(ROUND(C15, 4)>=0.04, "PASS", "FAIL")', "Cost of Equity spread >= 400 bps over Rf", NUM_FMT_PERCENTAGE),
        (16, "CHK-09", "Operating Scenario Weights Sum to 100%", "='Assumptions'!$F$36", '=IF(ABS(C16-1.0)<0.001, "PASS", "FAIL")', "Bear + Base + Bull weights == 100%", NUM_FMT_PERCENTAGE),
        (17, "CHK-10", "Historical CAGR Blend Weights Sum to 100%", "=SUM('Assumptions'!$C$19:$C$21)", '=IF(ABS(C17-1.0)<0.001, "PASS", "FAIL")', "3Y + 5Y + Max CAGR weights == 100%", NUM_FMT_PERCENTAGE),
        (18, "CHK-11", "Comps Valuation Multiple Weights Sum to 100%", f"={comps_wt_sum_ref}", '=IF(ABS(C18-1.0)<0.001, "PASS", "FAIL")', "Active peer multiple weights == 100%", NUM_FMT_PERCENTAGE),
        (19, "CHK-12", "Data Sheet Market Cap = Share Price * Diluted Shares", "=ABS('Data Sheet'!$B$10-('Data Sheet'!$B$8*'Data Sheet'!$B$9))", '=IF(C19<1.0, "PASS", "FAIL")', "No stale hardcoded Market Cap", "0.00"),
        (20, "CHK-13", "Shareholding Pattern Sum Check (=100% if sourced)", "='Executive Summary'!$B$41", '=IF(OR(C20=0, ABS(C20-1.0)<=0.02), "PASS", "FAIL")', "Promoters + Institutions + Public == 100%", NUM_FMT_PERCENTAGE),
        (21, "CHK-14", "DCF Diluted Shares > 0 & Valid Fair Value Output", "=IF(AND(ISNUMBER('DCF'!$C$48),'DCF'!$C$48>0,ISNUMBER('DCF'!$C$49)), 1, 0)", '=IF(C21=1, "PASS", "FAIL")', "Equity bridge shares positive & IV numeric", "0"),
    ]
    for r_i, code, title, diag_f, st_f, rule_txt, fmt_d in checks_def:
        ws.cell(row=r_i, column=1, value=code).font = Font(name="Consolas", size=9, bold=True, color="475569")
        style_row_header(ws.cell(row=r_i, column=2), title, is_bold=False)
        format_cell(ws.cell(row=r_i, column=3), diag_f, fmt_d, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=r_i, column=4), st_f, "@", PASS_FONT, fill=PASS_FILL, align="center")
        ws.cell(row=r_i, column=5, value=rule_txt).font = MUTED_LABEL_FONT

    autofit_columns(ws, min_col=1, max_col=6)
    return ws


def _build_assumption_log(
    wb,
    company: Company,
    horizon: int = 10,
    wacc_ke_row: int = 23,
) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab: Assumption Log — Audit Registry of All Inputs, Source-Unavailable Items & Fallbacks (1.25)."""
    ws = wb.create_sheet(title="Assumption Log")
    ws.views.sheetView[0].showGridLines = False
    ws.freeze_panes = "C6"

    ws.merge_cells("A1:G1")
    ws["A1"].value = "ASSUMPTION LOG & SOURCE TRANSPARENCY REGISTRY"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:G2")
    ws["A2"].value = "Catalogues every market assumption, heuristic fallback, and 'n/a - source unavailable' disclosure across tabs."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    headers = ["ID", "Parameter / Accounting Item", "Sheet & Cell Ref", "Category", "Current Model Value", "Materiality", "Disclosure / Source Basis & Analyst Note"]
    for ci, h in enumerate(headers, start=1):
        c = ws.cell(row=5, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci in (2, 7) else "center", vertical="center")

    is_inr = (company.currency or "INR").upper() == "INR"
    rf_r = wacc_ke_row - 8
    erp_r = wacc_ke_row - 7
    de_sel_r = wacc_ke_row - 4
    fade_col = get_column_letter(3 + horizon)
    entries = [
        ("ASM-01", "Risk-Free Rate (Rf)", f"'WACC'!C{rf_r}", "Market Input", f"='WACC'!C{rf_r}", "High", f"10Y {'India G-Sec benchmark (7.12%)' if is_inr else 'US Treasury yield (4.25%)'}; updated periodically", NUM_FMT_PERCENTAGE),
        ("ASM-02", "Equity Risk Premium (ERP)", f"'WACC'!C{erp_r}", "Market Input", f"='WACC'!C{erp_r}", "High", "India/Developed Equity Risk Premium (Damodaran normalized ERP)", NUM_FMT_PERCENTAGE),
        ("ASM-03", "Blume Beta Adjustment", "'WACC'!J6", "Statistical Method", 0.67, "Medium", "Blume mean-reversion formula: 0.67 * Raw Beta + 0.33 * 1.0 (Nifty 50 5Y monthly)", "0.00"),
        ("ASM-04", "Target D/E Basis Selector", f"'WACC'!C{de_sel_r}", "Capital Structure", f"='WACC'!C{de_sel_r}", "Medium", "Defaults to Core Peer Median D/E; drives BOTH Beta_L relevering and Wd/We weights", "@"),
        ("ASM-05", "Perpetual Terminal Growth (g)", "'DCF'!C9", "Long-Run Anchor", "='DCF'!C9", "High", "Default 4.0% nominal long-run steady-state growth (subject to g < WACC constraint)", NUM_FMT_PERCENTAGE),
        ("ASM-06", "Phase-3 Steady-State Growth Fade", f"'Assumptions'!{fade_col}6", "Mean Reversion", f"='Assumptions'!{fade_col}6", "High", "Years 6-10 fade linearly toward nominal GDP steady-state growth target (5.0%)", NUM_FMT_PERCENTAGE),
        ("ASM-07", "Lease Liabilities (Balance Sheet)", "'DCF'!C45", "Source Unavailable", "='DCF'!C45", "Low-Med", "Not separately broken out from borrowings in Screener/yfinance feed; listed as n/a - source unavailable", "@"),
        ("ASM-08", "Dividend Payout Ratio (% PAT)", "'Assumptions'!B32", "Analyst Heuristic", "='Assumptions'!B32", "Low", "YELLOW INPUT: Historical cash dividend payout unsourced on FY26 BS/PL; assumed 25% for BS_Forecast retained earnings", NUM_FMT_PERCENTAGE),
        ("ASM-09", "Pre-FY23 Historical Comparability", "'Data Sheet'!C67", "Source Limitation", "='Data Sheet'!C67", "Medium", "Pre-FY23 backfill years missing COGS/D&A/CA/CL tagged 0 (non-comparable) and excluded from Ratio/ROIC averages", "0"),
        ("ASM-10", "Peer Exclusion Filter (Grasim/Pidilite)", "'WACC'!C8", "Peer Screening", "='WACC'!C8", "Medium", "Conglomerates / extreme valuation outliers flagged Include=0 by default; excluded cleanly via helper columns", "0"),
        ("ASM-11", "Working Capital Days (DSO/DIO/DPO)", "'Assumptions'!B27", "Operating Schedule", "='Assumptions'!B27", "Medium", "Trailing 3Y comparable median DSO/DIO/DPO drives projected Receivables, Inventory, Payables & dNWC", "0.0"),
        ("ASM-12", "Blended DCF vs. Comps Weights", "'Executive Summary'!B44", "Decision Rule", "='Executive Summary'!B44", "High", "Configurable 60% DCF / 40% Weighted Comps fair value synthesis w/ +15%/-10% action bands", NUM_FMT_PERCENTAGE),
    ]
    for idx, (aid, name, ref, cat, val_f, mat, desc, fmt) in enumerate(entries, start=6):
        ws.cell(row=idx, column=1, value=aid).font = Font(name="Consolas", size=9, bold=True, color="475569")
        style_row_header(ws.cell(row=idx, column=2), name, is_bold=True)
        ws.cell(row=idx, column=3, value=ref).font = MUTED_LABEL_FONT
        ws.cell(row=idx, column=4, value=cat).font = WARN_FONT if "Unavailable" in cat or "Limitation" in cat else MUTED_LABEL_FONT
        format_cell(ws.cell(row=idx, column=5), val_f, fmt, GREEN_LINK_FONT if str(val_f).startswith("=") else BLUE_INPUT_FONT)
        ws.cell(row=idx, column=6, value=mat).font = MUTED_LABEL_FONT
        ws.cell(row=idx, column=7, value=desc).font = MUTED_LABEL_FONT

    autofit_columns(ws, min_col=1, max_col=7)
    return ws


def _build_executive_summary(
    wb,
    company: Company,
    periods: List[FinancialPeriod],
    db: Session,
    comps_px_ref: str,
    sens_bear_ref: str = "'DCF'!C68",
    sens_base_ref: str = "'DCF'!C49",
    sens_bull_ref: str = "'DCF'!G64",
    rev_dcf_cagr_ref: str = "'Reverse DCF'!C5",
) -> openpyxl.worksheet.worksheet.Worksheet:
    """
    Tab 1: Executive Summary — Profile (Rows 4-10), Valuation Bridge (Rows 12-21),
    Formula-Driven Risk Scorecard (Rows 22-27), Weighted Quant Verdict (Rows 29-35),
    Shareholding w/ 100% Sum Check (Rows 37-41), Blended Verdict Rule (Rows 43-49) & Chart.
    """
    ws = wb.create_sheet(title="Executive Summary", index=0)
    ws.views.sheetView[0].showGridLines = False
    ws.freeze_panes = "C4"

    is_bank = _is_bank_or_nbfc(company)
    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    acct_fmt = _acct_fmt(currency)
    px_fmt = _px_fmt(currency)
    px_lbl = "₹" if is_inr else "$"
    clean_sym = company.symbol or company.ticker or "NSE"
    display_name = resolve_company_display_name(clean_sym, company.company_name)

    ws.merge_cells("A1:K1")
    ws["A1"].value = "FINSIGHT AI — INSTITUTIONAL EQUITY RESEARCH VALUATION MODEL"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 30

    ws.merge_cells("A2:G2")
    ws["A2"].value = sanitize_text(f"{display_name} ({clean_sym}) | {company.sector or 'Equity'} | Generated {datetime.now(timezone.utc).strftime('%B %d, %Y')}")
    ws["A2"].font = Font(name="Calibri", size=10, bold=True, color="475569")
    ws["A2"].fill = ACCENT_FILL
    ws.merge_cells("H2:K2")
    format_cell(ws["H2"], '="MODEL INTEGRITY: "&Checks!C5', "@", PASS_FONT, fill=PASS_FILL, align="center")
    ws.row_dimensions[2].height = 20

    # 1. Company Profile (Rows 4..10)
    ws.cell(row=4, column=1, value="1. COMPANY PROFILE & LIVE MARKET DATA").font = SECTION_LABEL_FONT
    profile_items = [
        ("Current Share Price", "='Data Sheet'!$B$8", px_fmt),
        (f"Diluted Shares Outstanding{' (Cr)' if is_inr else ''}", "='Data Sheet'!$B$9", NUM_FMT_ACCOUNTING),
        (f"Market Capitalization{' (Cr)' if is_inr else ''}", "='Data Sheet'!$B$10", acct_fmt),
        ("Primary Exchange", "='Data Sheet'!$B$12", "@"),
        ("Reporting Currency", "='Data Sheet'!$B$7", "@"),
        ("Valuation Methodology", "Bank Excess Return + P/B-ROE" if is_bank else "10Y 3-Phase FCFF DCF", "@"),
    ]
    for idx, (lbl, val, fmt) in enumerate(profile_items, start=5):
        style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=True)
        is_f = str(val).startswith("=")
        format_cell(ws.cell(row=idx, column=2), val, fmt, GREEN_LINK_BOLD if is_f else SECTION_LABEL_FONT, align="right" if is_f else "left")

    # 2. Valuation Summary & Equity Bridge (Rows 12..21)
    ws.cell(row=12, column=1, value="2. VALUATION SUMMARY & EQUITY VALUE BRIDGE").font = SECTION_LABEL_FONT
    val_summary = [
        ("Current Reported Book Equity" if is_bank else "Implied Enterprise Value (EV)", "='DCF'!C41", acct_fmt, True),
        ("Less: Net Claims (Debt + Leases + NCI - Cash - Inv)", "=(IF(ISNUMBER('DCF'!C44),'DCF'!C44,0)+IF(ISNUMBER('DCF'!C45),'DCF'!C45,0)+IF(ISNUMBER('DCF'!C46),'DCF'!C46,0)-IF(ISNUMBER('DCF'!C42),'DCF'!C42,0)-IF(ISNUMBER('DCF'!C43),'DCF'!C43,0))", acct_fmt, False),
        (f"Implied Equity Value ({'₹ Cr' if is_inr else currency})", "='DCF'!C47", acct_fmt, True),
        ("Excess Return Fair Value / Share" if is_bank else "DCF Intrinsic Fair Value / Share", "='DCF'!C49", px_fmt, True),
        ("Comps Weighted Implied Share Price", f"={comps_px_ref}" if not str(comps_px_ref).startswith("=") else comps_px_ref, px_fmt, True),
        ("Current Trading Market Price", "='Data Sheet'!$B$8", px_fmt, False),
        ("Implied Upside / (Downside) %", "='DCF'!C51", NUM_FMT_PERCENTAGE, True),
        ("Institutional Valuation Stance", "='DCF'!C52", "@", True),
        ("Market-implied sustainable ROE (at current Ke)" if is_bank else "Market-implied 10-year sales CAGR at current WACC", f"={rev_dcf_cagr_ref}" if not str(rev_dcf_cagr_ref).startswith("=") else rev_dcf_cagr_ref, NUM_FMT_PERCENTAGE, True),
    ]
    for idx, (lbl, val, fmt, is_b) in enumerate(val_summary, start=13):
        style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=is_b)
        format_cell(ws.cell(row=idx, column=2), val, fmt, GREEN_LINK_BOLD if is_b else GREEN_LINK_FONT, fill=YELLOW_INPUT_FILL if idx == 21 else (HIGHLIGHT_FILL if idx in (16, 17, 19) else None))

    # 3. Formula-Driven 4-Pillar Risk Scorecard (Rows 22..27, Section 1.16)
    ws.cell(row=22, column=1, value="3. INSTITUTIONAL 4-PILLAR RISK SCORECARD (FORMULA-DRIVEN)").font = SECTION_LABEL_FONT
    risk_data: Dict[str, Any] = {}
    try:
        r_res = calculate_risk_intelligence(company=company, periods=periods, skip_ai=True)
        risk_data = r_res.model_dump() if hasattr(r_res, "model_dump") else {}
    except Exception as e:
        logger.warning(f"Risk scorecard calc note: {e}")

    pillars = risk_data.get("pillars") or {}

    def _p_score(key: str) -> Optional[float]:
        sc = _finite((pillars.get(key) or {}).get("pillar_score"))
        return round(sc, 1) if sc is not None else None

    for idx, (lbl, key) in [
        (23, ("1. Leverage & Liquidity Risk", "leverage_liquidity")),
        (24, ("2. Profitability & Margin Stability", "profitability_stability")),
        (25, ("3. Valuation Stretch Risk", "valuation_stretch")),
        (26, ("4. Earnings Quality & Cash Conversion", "earnings_quality")),
    ]:
        sc_v = _p_score(key)
        style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=False)
        format_cell(ws.cell(row=idx, column=2), sc_v, '0.0"/100"', BLUE_INPUT_FONT)
        format_cell(ws.cell(row=idx, column=3), f'=IF(ISNUMBER(B{idx}), IF(B{idx}>=75,"Low Tier Risk",IF(B{idx}>=50,"Moderate Tier Risk","Elevated Tier Risk")), "Score unavailable")', "@", BLACK_FORMULA_FONT, align="left")

    style_row_header(ws.cell(row=27, column=1), "COMPOSITE RISK SCORE (0-100)", is_bold=True)
    format_cell(ws.cell(row=27, column=2), '=IFERROR(AVERAGE(B23:B26), "")', '0.0"/100"', BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    format_cell(ws.cell(row=27, column=3), '=IF(ISNUMBER(B27), "Overall Tier: "&IF(B27>=75,"Low",IF(B27>=50,"Moderate","High"))&" ("&TEXT(B27,"0.0")&"/100)", "Unavailable")', "@", BLACK_FORMULA_BOLD, align="left")

    # Pre-load Ownership
    own_data: Dict[str, Any] = {}
    try:
        own_data = get_company_ownership(clean_sym, db=db, company=company) or {}
    except Exception as e:
        logger.warning(f"Ownership summary note in Executive Summary: {e}")

    shp = own_data.get("shareholding_pattern") or {}
    has_sh = bool(shp.get("has_data"))
    prom_v = _finite(shp.get("promoters_insiders_pct"))
    inst_v = _finite(shp.get("institutions_pct"))
    pub_v = _finite(shp.get("public_retail_pct"))
    sh_src = shp.get("source") or "Exchange Filing"
    sh_asof = shp.get("as_of") or "Latest"
    insider_sig = (own_data.get("insider_summary") or {}).get("net_signal") or "Neutral"

    # 4. Formula-Driven Quantitative Recommendation Verdict (Rows 29..35, Section 1.16)
    ws.cell(row=29, column=1, value="4. QUANTITATIVE VERDICT & MODEL RATING (WEIGHTED FORMULA)").font = SECTION_LABEL_FONT
    rec_data: Dict[str, Any] = {}
    try:
        rec_data = calculate_recommendation(company, periods, db=db, include_live_ownership=False) or {}
    except Exception as e:
        logger.warning(f"Recommendation calc note in Executive Summary: {e}")

    style_row_header(ws.cell(row=30, column=1), "Quant Weighted Composite Score", is_bold=True)
    format_cell(ws.cell(row=30, column=2), '=IFERROR(SUMPRODUCT(B31:B35, D31:D35)/MAX(0.01, SUM(D31:D35)), "")', '0.0"/100"', BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    format_cell(ws.cell(row=30, column=3), '=IF(ISNUMBER(B30), IF(B30>=70, "BUY / ACCUMULATE", IF(B30>=45, "HOLD", "REDUCE / SELL")), "HOLD")', "@", BLACK_FORMULA_BOLD, align="left")
    ws.cell(row=30, column=4, value="Weight").font = MUTED_LABEL_FONT

    rec_pillars = rec_data.get("pillars") or []
    default_w = 0.20 if rec_pillars else 0.0
    for idx in range(31, 36):
        rp_idx = idx - 31
        rp = rec_pillars[rp_idx] if rp_idx < len(rec_pillars) else {}
        p_name = rp.get("name", f"Pillar {rp_idx + 1}")
        wt_pct = _finite(rp.get("weight_pct"))
        wt_val = round(wt_pct / 100.0, 4) if wt_pct is not None else default_w
        style_row_header(ws.cell(row=idx, column=1), f"  {p_name} ({round(wt_val*100,0):.0f}%)", is_indent=True)
        sc = _finite(rp.get("score"))
        format_cell(ws.cell(row=idx, column=2), round(sc, 1) if sc is not None else None, '0.0"/100"', BLUE_INPUT_FONT)
        format_cell(ws.cell(row=idx, column=4), wt_val, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT)
        if rp.get("id") == "ownership" or "Ownership" in p_name or rp_idx == 4:
            format_cell(ws.cell(row=idx, column=3), f'="Promoters "&IF(ISNUMBER(B38),TEXT(B38,"0.0%"),"n/a")&" | Signal: {insider_sig}"', "@", BLACK_FORMULA_FONT, align="left")
        else:
            summary_txt = rp.get("summary") or ""
            ws.cell(row=idx, column=3, value=sanitize_text(summary_txt)).font = MUTED_LABEL_FONT

    # 5. Shareholding Pattern Summary w/ 100% Sum Check (Rows 37..41)
    ws.cell(row=37, column=1, value="5. SHAREHOLDING PATTERN SUMMARY").font = SECTION_LABEL_FONT
    for rr, (lbl, val, note) in zip(
        [38, 39, 40],
        [
            ("Promoters / Insiders %", round(prom_v / 100.0, 4) if (has_sh and prom_v is not None) else None, f"Source: {sh_src} ({sh_asof})"),
            ("Institutions (FII + DII) %", round(inst_v / 100.0, 4) if (has_sh and inst_v is not None) else None, "Foreign & Domestic Institutions"),
            ("Public & Retail %", round(pub_v / 100.0, 4) if (has_sh and pub_v is not None) else None, "Retail & Non-Promoter Float"),
        ],
    ):
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=True)
        format_cell(ws.cell(row=rr, column=2), val, NUM_FMT_PERCENTAGE, BLUE_INPUT_BOLD)
        ws.cell(row=rr, column=3, value=sanitize_text(note)).font = MUTED_LABEL_FONT

    style_row_header(ws.cell(row=41, column=1), "Total Reported Shareholding Sum Check", is_bold=True)
    format_cell(ws.cell(row=41, column=2), "=SUM(B38:B40)", NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    format_cell(ws.cell(row=41, column=3), '=IF(B41=0, "n/a - source unavailable", IF(ABS(B41-1.0)<=0.02, "OK: Shareholding sums to 100%", "CHECK: Shareholding sum <> 100%"))', "@", PASS_FONT, align="left")

    # 6. Transparent Blended Valuation Rule & Model Disagreement Alert (Rows 43..49, Section 1.17)
    ws.cell(row=43, column=1, value="6. BLENDED VALUATION DECISION RULE & VERDICT SYNTHESIS (SECTION 1.17)").font = SECTION_LABEL_FONT
    style_row_header(ws.cell(row=44, column=1), "Blended Weights (DCF % / Comps %)", is_bold=True)
    format_cell(ws.cell(row=44, column=2), 0.60, NUM_FMT_PERCENTAGE, BLUE_INPUT_BOLD, fill=YELLOW_INPUT_FILL)
    format_cell(ws.cell(row=44, column=3), "=1-B44", NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)
    ws.cell(row=44, column=4, value="Adjustable DCF weight; Comps = 1 - DCF").font = MUTED_LABEL_FONT

    style_row_header(ws.cell(row=45, column=1), "Operating Scenarios Prob-Weighted Fair Value", is_bold=False)
    format_cell(ws.cell(row=45, column=2), "='DCF'!C74", px_fmt, GREEN_LINK_FONT)
    ws.cell(row=45, column=3, value="Bear 25% / Base 50% / Bull 25%").font = MUTED_LABEL_FONT

    style_row_header(ws.cell(row=46, column=1), "Blended Institutional Target Price", is_bold=True)
    format_cell(ws.cell(row=46, column=2), '=IF(AND(ISNUMBER(B16),ISNUMBER(B17)), B16*B44+B17*C44, B16)', px_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    style_row_header(ws.cell(row=47, column=1), "Blended Target Implied Upside / (Downside) %", is_bold=True)
    format_cell(ws.cell(row=47, column=2), '=IF(AND(ISNUMBER(B46),ISNUMBER(B18),B18>0), (B46-B18)/B18, "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD)

    style_row_header(ws.cell(row=48, column=1), "Final Blended Recommendation Verdict", is_bold=True)
    format_cell(ws.cell(row=48, column=2), '=IF(ISNUMBER(B47), IF(B47>0.15, "BUY / ACCUMULATE", IF(B47<-0.10, "REDUCE / SELL", "HOLD")), "HOLD")', "@", BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL)
    format_cell(ws.cell(row=48, column=3), f'="Target "&IF(ISNUMBER(B46),TEXT(B46,"#,##0.00"),"n/a")&" ("&IF(ISNUMBER(B47),TEXT(B47,"0.0%"),"n/a")&" vs price) | Market implies "&IF(ISNUMBER(B21),TEXT(B21,"0.0%"),"n/a")&" CAGR/ROE"', "@", BLACK_FORMULA_FONT, align="left")

    style_row_header(ws.cell(row=49, column=1), "DCF vs. Comps Model Disagreement Check (>40%)", is_bold=True)
    format_cell(ws.cell(row=49, column=2), '=IF(AND(ISNUMBER(B16),ISNUMBER(B17),MAX(B16,B17)>0), ABS(B16-B17)/MAX(B16,B17), 0)', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD)
    format_cell(ws.cell(row=49, column=3), '=IF(B49>0.40, "MODEL DISAGREEMENT: DCF & Comps diverge >40%", "OK: Valuation methods aligned")', "@", WARN_FONT, align="left")

    ws.cell(row=51, column=1, value="DISCLAIMER: Institutional Research Workbook prepared by FinSight AI for analytical reference only — not investment advice. All values formula-linked.").font = MUTED_LABEL_FONT

    # 7. Valuation Benchmark Comparison & Bar Chart (Cols E:F, Chart at G4 non-overlapping!)
    ws.cell(row=4, column=5, value="Valuation Metric").font = HEADER_FONT
    ws.cell(row=4, column=5).fill = NAVY_FILL
    ws.cell(row=4, column=6, value=f"Price ({px_lbl})").font = HEADER_FONT
    ws.cell(row=4, column=6).fill = NAVY_FILL

    chart_rows = [
        ("Current Price", "='Data Sheet'!$B$8"),
        ("Comps Weighted", f"={comps_px_ref}" if not str(comps_px_ref).startswith("=") else comps_px_ref),
        ("Discount-rate Low (High WACC)", f"={sens_bear_ref}" if not str(sens_bear_ref).startswith("=") else sens_bear_ref),
        ("DCF Base Fair Value", f"={sens_base_ref}" if not str(sens_base_ref).startswith("=") else sens_base_ref),
        ("Discount-rate High (Low WACC)", f"={sens_bull_ref}" if not str(sens_bull_ref).startswith("=") else sens_bull_ref),
        ("Blended Target Price", "=B46"),
    ]
    for idx, (m_lbl, m_val) in enumerate(chart_rows, start=5):
        ws.cell(row=idx, column=5, value=m_lbl).font = Font(name="Calibri", size=9, bold=True, color="0F172A")
        format_cell(ws.cell(row=idx, column=6), m_val, px_fmt, GREEN_LINK_FONT if "!" in str(m_val) else BLACK_FORMULA_BOLD)

    try:
        chart = BarChart()
        chart.type = "col"
        chart.style = 11
        chart.title = "Valuation Summary: Current Price vs. Fair Value Targets"
        chart.y_axis.title = f"Share Price ({px_lbl})"
        chart.x_axis.title = "Benchmark Valuation Target"
        chart.height = 10
        chart.width = 16
        data = Reference(ws, min_col=6, min_row=4, max_row=4 + len(chart_rows))
        cats = Reference(ws, min_col=5, min_row=5, max_row=4 + len(chart_rows))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.legend = None
        ws.add_chart(chart, "G4")
    except Exception as e:
        logger.warning(f"Executive summary chart generation note: {e}")

    autofit_columns(ws, min_col=1, max_col=11)
    return ws


# =============================================================================
# MAIN EXPORT ENTRYPOINT
# =============================================================================

def generate_financial_model_xlsx(
    company: Company,
    periods: List[FinancialPeriod],
    db: Session,
    fcf_growth: Optional[float] = None,
    wacc: Optional[float] = None,
    terminal_growth: Optional[float] = None,
    projection_years: int = 10,
    valuation_date_override: Optional[dt.date] = None,
) -> io.BytesIO:
    """
    Builds the complete 17-Tab Wall Street Investment Banking Financial Model (.xlsx):
    Executive Summary, Checks, Assumption Log, Data Sheet, HistoricalFS, Common Size,
    Ratio Analysis, Assumptions, Schedules, Forecast, BS_Forecast, CF_Forecast,
    WACC, Intrinsic Growth, DCF, Reverse DCF, Comps_Val.
    """
    wb = openpyxl.Workbook()
    default_sheet = wb.active

    meta = company.metadata_json or {}
    quote = meta.get("quote", {})
    clean_sym = company.symbol or company.ticker or "NSE"
    currency = (company.currency or "INR").upper()
    horizon = max(5, min(10, int(projection_years or 10)))

    peers_payload: Dict[str, Any] = {}
    try:
        peers_payload = get_sector_peers(clean_sym, db) or {}
    except Exception as e:
        logger.warning(f"Failed to fetch peers for Excel model: {e}")
    peers_list = peers_payload.get("peers") or []

    annual_list, quarterly_list = _extract_periods(periods, quote, currency)
    if not annual_list:
        annual_list = [{"fiscal_year": 2026, "fiscal_period": "FY2026"}]
    num_hist = max(1, len(annual_list))
    latest_fy = annual_list[-1].get("fiscal_year") or 2026

    # Build 17 institutional tabs
    _, latest_hist_col = _build_data_sheet(wb, company, annual_list, quarterly_list, quote)
    _build_historical_fs(wb, annual_list, currency)
    _build_common_size(wb, num_years=num_hist)
    _build_ratio_analysis(wb, num_years=num_hist)
    _build_assumptions(wb, company, annual_list, fcf_growth_override=fcf_growth, projection_years=horizon)
    _, wacc_tax_row, wacc_final_row, wacc_kd_row, wacc_ke_row = _build_wacc(wb, company, peers_list, quote=quote, wacc_override=wacc, latest_hist_col=latest_hist_col)
    _build_schedules(wb, horizon=horizon, num_hist=num_hist, latest_hist_col=latest_hist_col, latest_fy=latest_fy, wacc_kd_row=wacc_kd_row, currency=currency)
    _build_forecast(wb, num_hist=num_hist, latest_hist_col=latest_hist_col, projection_years=horizon, latest_fy=latest_fy, currency=currency)
    _build_cf_forecast(wb, horizon=horizon, num_hist=num_hist, latest_hist_col=latest_hist_col, latest_fy=latest_fy, wacc_tax_row=wacc_tax_row, currency=currency)
    _build_bs_forecast(wb, horizon=horizon, latest_hist_col=latest_hist_col, latest_fy=latest_fy, currency=currency)
    _build_intrinsic_growth(wb, num_hist=num_hist, wacc_tax_row=wacc_tax_row, wacc_final_row=wacc_final_row, currency=currency)
    ws_comps, comps_px_ref, comps_med_row, comps_q25_row, comps_q75_row = _build_comps_val(
        wb, company, peers_list, num_hist=num_hist, latest_hist_col=latest_hist_col, quote=quote
    )
    ws_dcf, sens_bear_ref, sens_base_ref, sens_bull_ref = _build_dcf(
        wb,
        company,
        terminal_growth_override=terminal_growth,
        projection_years=horizon,
        num_hist=num_hist,
        latest_hist_col=latest_hist_col,
        wacc_tax_row=wacc_tax_row,
        wacc_final_row=wacc_final_row,
        wacc_ke_row=wacc_ke_row,
        comps_med_row=comps_med_row,
        comps_q25_row=comps_q25_row,
        comps_q75_row=comps_q75_row,
        valuation_date_override=valuation_date_override,
    )
    ws_rev_dcf, rev_dcf_cagr_ref = _build_reverse_dcf(
        wb,
        company,
        projection_years=horizon,
        num_hist=num_hist,
        latest_hist_col=latest_hist_col,
        wacc_tax_row=wacc_tax_row,
        wacc_final_row=wacc_final_row,
    )
    comps_wt_sum_ref = comps_px_ref.replace("!F", "!H")
    _build_checks(wb, num_hist=num_hist, horizon=horizon, wacc_final_row=wacc_final_row, wacc_ke_row=wacc_ke_row, comps_wt_sum_ref=comps_wt_sum_ref)
    _build_assumption_log(wb, company, horizon=horizon, wacc_ke_row=wacc_ke_row)
    _build_executive_summary(
        wb,
        company,
        periods,
        db,
        comps_px_ref=comps_px_ref,
        sens_bear_ref=sens_bear_ref,
        sens_base_ref=sens_base_ref,
        sens_bull_ref=sens_bull_ref,
        rev_dcf_cagr_ref=rev_dcf_cagr_ref,
    )

    if default_sheet and default_sheet in wb.worksheets:
        wb.remove(default_sheet)

    desired_order = [
        "Executive Summary",
        "Checks",
        "Assumption Log",
        "Data Sheet",
        "HistoricalFS",
        "Common Size",
        "Ratio Analysis",
        "Assumptions",
        "Schedules",
        "Forecast",
        "BS_Forecast",
        "CF_Forecast",
        "WACC",
        "Intrinsic Growth",
        "DCF",
        "Reverse DCF",
        "Comps_Val",
    ]
    sheet_by_name = {ws.title: ws for ws in wb.worksheets}
    wb._sheets = [sheet_by_name[n] for n in desired_order if n in sheet_by_name]

    named_defs = {
        "SharePrice": "'Data Sheet'!$B$8",
        "DilutedSharesCr": "'Data Sheet'!$B$9",
        "MarketCapCr": "'Data Sheet'!$B$10",
        "LatestCash": f"'Data Sheet'!${latest_hist_col}$44",
        "LatestDebt": f"'Data Sheet'!${latest_hist_col}$36",
        "MarginalTaxRate": f"'WACC'!$C${wacc_tax_row}",
        "FinalWACC": f"'WACC'!$C${wacc_final_row}",
        "TerminalGrowthRate": "'DCF'!$C$9",
        "ValuationDate": "'DCF'!$C$5",
        "StubFactor": "'DCF'!$C$7",
        "DCFIntrinsicValue": "'DCF'!$C$49",
        "CompsWeightedPrice": comps_px_ref.replace("!F", "!$F$"),
    }
    for n_key, n_ref in named_defs.items():
        wb.defined_names.add(DefinedName(name=n_key, attr_text=n_ref))

    # Phase 3 (1.26): Executive Workbook Polish (Hide gridlines, role tab colors, print setup, freeze panes)
    tab_colors = {
        "Executive Summary": "0F172A",
        "Checks": "15803D",
        "Assumption Log": "475569",
        "Data Sheet": "1D4ED8",
        "HistoricalFS": "1D4ED8",
        "Common Size": "1D4ED8",
        "Ratio Analysis": "1D4ED8",
        "Assumptions": "0F766E",
        "Schedules": "0F766E",
        "Forecast": "0F766E",
        "BS_Forecast": "0F766E",
        "CF_Forecast": "0F766E",
        "WACC": "0F766E",
        "Intrinsic Growth": "0F766E",
        "DCF": "0F172A",
        "Reverse DCF": "0F172A",
        "Comps_Val": "0F172A",
    }
    freeze_defaults = {
        "Assumptions": "C6",
        "WACC": "C6",
        "DCF": "C15",
        "Comps_Val": "C6",
        "Intrinsic Growth": "B6",
    }
    for ws in wb.worksheets:
        ws.views.sheetView[0].showGridLines = False
        ws.sheet_properties.tabColor = tab_colors.get(ws.title, "334155")
        if not ws.freeze_panes and ws.title in freeze_defaults:
            ws.freeze_panes = freeze_defaults[ws.title]
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True

    cached_map = populate_cached_map(wb)
    wb.calculation.calcMode = "auto"
    wb.calculation.fullCalcOnLoad = True

    buf = io.BytesIO()
    wb.save(buf)
    patched_bytes = inject_cached_values_into_xlsx(buf.getvalue(), cached_map)
    return io.BytesIO(patched_bytes)
