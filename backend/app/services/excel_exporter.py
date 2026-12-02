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

import io
import logging
import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.workbook.defined_name import DefinedName
from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.services.excel_formula_cache import (
    inject_cached_values_into_xlsx,
    populate_cached_map,
    set_formula,
)
from app.services.ownership_engine import get_company_ownership
from app.services.peer_engine import get_sector_peers
from app.services.recommendation_engine import calculate_recommendation
from app.services.risk_engine import calculate_risk_intelligence
from app.services.sector_taxonomy import resolve_company_display_name

logger = logging.getLogger(__name__)

# -------------------------------------------------------------
# Color & Style Constants
# -------------------------------------------------------------
NAVY_FILL = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
DEEP_NAVY_FILL = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
SUBHEADER_FILL = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
ACCENT_FILL = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
HIGHLIGHT_FILL = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")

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

NUM_FMT_INR = '"₹" #,##0.00;("₹" #,##0.00);"-"'
NUM_FMT_USD = '"$" #,##0.00;("$" #,##0.00);"-"'
NUM_FMT_ACCOUNTING = '_(* #,##0.00_);_(* (#,##0.00);_(* "-"??_);_(@_)'
NUM_FMT_PERCENTAGE = "0.00%"
NUM_FMT_MULTIPLE = '0.00"x"'
NUM_FMT_INTEGER = "#,##0"
NUM_FMT_FACTOR = "0.0000"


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
        cogs = _finite(m.get("cost_of_revenue"))
        if cogs is not None and cogs <= 0:
            cogs = None
        gp = (rev - cogs) if (cogs is not None and rev is not None) else None

        da = _finite(m.get("depreciation_amortization"))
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

        # Fix 3: OpEx strictly EXCLUDING D&A so GP - OpEx = EBITDA & EBITDA - D&A = EBIT
        opex_excl_da: Optional[float] = None
        if ebitda is not None:
            if gp is not None:
                opex_excl_da = gp - ebitda
            elif rev is not None:
                opex_excl_da = rev - ebitda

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
        capex = _finite(m.get("capital_expenditure"))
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

        norm = {
            "fiscal_year": int(fy) if fy else None,
            "fiscal_period": fp or (f"FY{fy}" if fy else ""),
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
        ("Current Share Price", price_val, acct_fmt if price_val is not None else "@"),
        (f"Diluted Shares Outstanding{' (Cr)' if is_inr else ''}", shares_val, NUM_FMT_ACCOUNTING if shares_val is not None else "@"),
        (f"Market Capitalization{' (Cr)' if is_inr else ''}", mcap_val, acct_fmt if mcap_val is not None else "@"),
        ("Sector", sanitize_text(company.sector or "Equities"), "@"),
        ("Primary Exchange", sanitize_text(company.exchange or "NSE"), "@"),
    ]
    ws.cell(row=4, column=1, value="META PARAMETERS").font = SECTION_LABEL_FONT
    for r_i, (lbl, val, fmt) in enumerate(meta_rows, start=5):
        ws.cell(row=r_i, column=1, value=lbl).font = Font(name="Calibri", size=9, bold=True, color="475569")
        c = ws.cell(row=r_i, column=2, value=val)
        c.font = BLUE_INPUT_BOLD if isinstance(val, (int, float)) else Font(name="Calibri", size=10, bold=True, color="0F172A")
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

    # Quarterly Block (Rows 58..63)
    if quarterly_list:
        ws.cell(row=58, column=1, value=f"QUARTERLY FINANCIAL RESULTS (Last {len(quarterly_list)} Quarters)").font = HEADER_FONT
        ws.cell(row=58, column=1).fill = SUBHEADER_FILL
        ws.cell(row=58, column=2).fill = SUBHEADER_FILL
        for i, q in enumerate(quarterly_list):
            c = ws.cell(row=58, column=3 + i, value=q.get("fiscal_period") or f"Q{i+1}")
            c.font = HEADER_FONT
            c.fill = SUBHEADER_FILL
            c.alignment = Alignment(horizontal="center", vertical="center")
        for lbl, key, r_i in [
            ("Quarterly Revenue", "revenue", 59),
            ("Quarterly Operating Profit", "operating_income", 60),
            ("Quarterly Net Profit", "net_income", 61),
            ("Quarterly Diluted EPS", "eps", 62),
        ]:
            ws.cell(row=r_i, column=1, value=lbl).font = Font(name="Calibri", size=10, color="0F172A")
            ws.cell(row=r_i, column=2, value=key).font = MUTED_LABEL_FONT
            for i, q in enumerate(quarterly_list):
                v = q.get(key)
                val = _scaled(v, scale) if (v is not None and key != "eps") else (round(float(v), 2) if v is not None else None)
                format_cell(ws.cell(row=r_i, column=3 + i), val, acct_fmt, BLUE_INPUT_FONT)

    latest_hist_col = get_column_letter(2 + len(annual_list)) if annual_list else "C"
    for offset in range(len(annual_list) - 1, -1, -1):
        ap = annual_list[offset]
        if any(ap.get(k) is not None for k in ("cash_and_equivalents", "total_debt", "total_assets", "revenue")):
            latest_hist_col = get_column_letter(3 + offset)
            break

    autofit_columns(ws, min_col=1, max_col=14)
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
    ws.cell(row=4, column=3 + num_years, value=f"{num_years}Y Mean").font = HEADER_FONT
    ws.cell(row=4, column=3 + num_years).fill = NAVY_FILL
    ws.cell(row=4, column=4 + num_years, value=f"{num_years}Y Median").font = HEADER_FONT
    ws.cell(row=4, column=4 + num_years).fill = NAVY_FILL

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
            format_cell(ws.cell(row=curr_row, column=3 + num_years), f'=IFERROR(AVERAGEIF({start_c}{curr_row}:{end_c}{curr_row}, "<>0"), "")', fmt, BLACK_FORMULA_BOLD)
            format_cell(ws.cell(row=curr_row, column=4 + num_years), f'=IFERROR(MEDIAN({start_c}{curr_row}:{end_c}{curr_row}), "")', fmt, BLACK_FORMULA_BOLD)
            curr_row += 1
        curr_row += 1

    autofit_columns(ws, min_col=1, max_col=16)
    return ws


def _build_assumptions(
    wb,
    company: Company,
    annual_list: List[Dict[str, Any]],
    fcf_growth_override: Optional[float] = None,
    projection_years: int = 5,
) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab 6: Assumptions — Editable Forecast Drivers with Dynamic Rationale."""
    ws = wb.create_sheet(title="Assumptions")
    ws.views.sheetView[0].showGridLines = True

    horizon = max(5, min(10, int(projection_years or 5)))
    latest_fy = annual_list[-1].get("fiscal_year") or 2026 if annual_list else 2026
    proj_lbls = [f"FY{str(latest_fy + 1 + i)[-2:]}E" for i in range(horizon)]
    rat_col = 3 + horizon
    max_hdr_l = get_column_letter(rat_col)

    ws.merge_cells(f"A1:{max_hdr_l}1")
    ws["A1"].value = f"FORWARD FINANCIAL MODEL FORECAST ASSUMPTIONS ({proj_lbls[0]} – {proj_lbls[-1]})"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{max_hdr_l}2")
    ws["A2"].value = "Editable inputs in BLUE font (#0000FF). Directly drives Forecast and DCF schedules."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    headers = ["Driver / Assumption Parameter", "Benchmark / Unit"] + proj_lbls + ["Rationale / Analytical Driver"]
    for ci, h_txt in enumerate(headers, start=1):
        c = ws.cell(row=5, column=ci, value=h_txt)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci in (1, rat_col) else "center", vertical="center")

    rev_list = [ap["revenue"] for ap in annual_list if ap.get("revenue") and ap["revenue"] > 0]

    def _ratio_avg(key: str, default_v: float, lo: float = 0.0, hi: float = 0.85, take_abs: bool = False) -> float:
        ratios = []
        for ap in annual_list[-5:]:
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

    is_inr = (company.currency or "INR").upper() == "INR"
    tax_ratios = [
        max(0.0, min(0.45, ap["tax_expense"] / ap["profit_before_tax"]))
        for ap in annual_list[-5:]
        if ap.get("profit_before_tax") and ap["profit_before_tax"] > 0 and ap.get("tax_expense") is not None and ap["tax_expense"] >= 0
    ]
    eff_tax = round(sum(tax_ratios) / len(tax_ratios), 4) if tax_ratios else (0.2517 if is_inr else 0.21)

    nwc_ratios = []
    for ap in annual_list[-5:]:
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

    rows_def = [
        ("Revenue / Sales Growth Rate %", "% YoY", [round(g * max(0.75, 1.0 - 0.05 * i), 4) for i in range(horizon)], NUM_FMT_PERCENTAGE, 6, "Based on company historical revenue CAGR (or override), tapering smoothly."),
        ("EBITDA Margin %", "% of Sales", [ebitda_m] * horizon, NUM_FMT_PERCENTAGE, 7, "Calibrated to trailing 5Y average EBITDA margin from HistoricalFS."),
        ("D&A as % of Sales", "% of Sales", [da_pct] * horizon, NUM_FMT_PERCENTAGE, 8, "Aligned with company historical depreciation cadence."),
        ("Other Income as % of Sales", "% of Sales", [oi_pct] * horizon, NUM_FMT_PERCENTAGE, 9, "Aligned with historical non-operating / treasury income ratio."),
        ("Interest Expense as % of Sales", "% of Sales", [int_pct] * horizon, NUM_FMT_PERCENTAGE, 10, "Calibrated to trailing finance cost burden as % of sales."),
        ("Effective Corporate Tax Rate %", "% of EBT", [eff_tax] * horizon, NUM_FMT_PERCENTAGE, 11, "Trailing effective corporate tax rate on Profit Before Tax."),
        ("Capital Expenditures (CapEx) % Sales", "% of Sales", [capex_pct] * horizon, NUM_FMT_PERCENTAGE, 12, "Reinvestment rate based on historical CapEx intensity."),
        ("Net Working Capital (NWC) % Sales", "% of Sales", [nwc_pct] * horizon, NUM_FMT_PERCENTAGE, 13, "Incremental NWC requirement as % of incremental annual revenue."),
    ]
    for lbl, unit, vals, fmt, r_i, why in rows_def:
        ws.row_dimensions[r_i].height = 22
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=True)
        ws.cell(row=r_i, column=2, value=unit).font = MUTED_LABEL_FONT
        for i, v in enumerate(vals):
            format_cell(ws.cell(row=r_i, column=3 + i), v, fmt, BLUE_INPUT_BOLD)
        ws.cell(row=r_i, column=rat_col, value=why).font = Font(name="Calibri", size=9, italic=True, color="334155")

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
        (6, "  Sales Growth Rate %", True, lambda c: f'=IF(ISNUMBER(HistoricalFS!{c}7), HistoricalFS!{c}7, "")', lambda c, ac: f"=Assumptions!{ac}6", NUM_FMT_PERCENTAGE, False),
        (7, "EBITDA", False, lambda c: f"=HistoricalFS!{c}12", lambda c, ac: f"={c}5*Assumptions!{ac}7", acct_fmt, True),
        (8, "  EBITDA Margin %", True, lambda c: f"=HistoricalFS!{c}13", lambda c, ac: f"={c}7/{c}5", NUM_FMT_PERCENTAGE, False),
        (9, "Depreciation & Amortization (D&A)", True, lambda c: f"=HistoricalFS!{c}14", lambda c, ac: f"={c}5*Assumptions!{ac}8", acct_fmt, False),
        (10, "Operating Profit (EBIT)", False, lambda c: f"=HistoricalFS!{c}15", lambda c, ac: f"={c}7-{c}9", acct_fmt, True),
        (11, "Other Income", True, lambda c: f"=HistoricalFS!{c}16", lambda c, ac: f"={c}5*Assumptions!{ac}9", acct_fmt, False),
        (12, "Interest Expense", True, lambda c: f"=HistoricalFS!{c}17", lambda c, ac: f"={c}5*Assumptions!{ac}10", acct_fmt, False),
        (13, "Profit Before Tax (EBT)", False, lambda c: f"=HistoricalFS!{c}18", lambda c, ac: f"={c}10+{c}11-{c}12", acct_fmt, True),
        (14, "Tax Expense", True, lambda c: f"=HistoricalFS!{c}19", lambda c, ac: f"=IF({c}13>0, {c}13*Assumptions!{ac}11, 0)", acct_fmt, False),
        (15, "Net Profit (PAT)", False, lambda c: f"=HistoricalFS!{c}22", lambda c, ac: f"={c}13-{c}14", acct_fmt, True),
    ]
    for r_i, lbl, ind, h_fn, p_fn, fmt, is_b in rows_fc:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b, is_indent=ind)
        for i, hc in enumerate(hist_cols):
            format_cell(ws.cell(row=r_i, column=3 + i), h_fn(hc), fmt, GREEN_LINK_BOLD if is_b else GREEN_LINK_FONT)
        for i, pc in enumerate(proj_cols):
            ac = get_column_letter(3 + i)
            format_cell(
                ws.cell(row=r_i, column=3 + num_hist + i),
                p_fn(pc, ac),
                fmt,
                BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT,
                fill=HIGHLIGHT_FILL if r_i == 15 else (ACCENT_FILL if is_b else None),
                border=TOTAL_BORDER if r_i == 15 else DATA_BORDER,
            )

    autofit_columns(ws, min_col=1, max_col=2 + num_hist + horizon)
    return ws


def _build_wacc(
    wb,
    company: Company,
    peers: List[Dict[str, Any]],
    quote: Optional[Dict[str, Any]] = None,
    wacc_override: Optional[float] = None,
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, int, int]:
    """Tab 8: WACC — CAPM + Peer Unlevered Betas (0.85 fallback, zero N/A)."""
    ws = wb.create_sheet(title="WACC")
    ws.views.sheetView[0].showGridLines = True
    quote = quote or {}

    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    scale = 1e7 if is_inr else 1.0
    acct_fmt = _acct_fmt(currency)
    unit_lbl = "₹ Cr" if is_inr else currency

    ws.merge_cells("A1:H1")
    ws["A1"].value = "WEIGHTED AVERAGE COST OF CAPITAL (WACC) BUILD"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:H2")
    ws["A2"].value = "CAPM Cost of Equity + After-Tax Cost of Debt with Peer Unlevered Beta benchmark (0.85 fallback if beta missing)."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value="1. PEER GROUP UNLEVERED BETA BENCHMARK").font = SECTION_LABEL_FONT
    peer_hdrs = ["Peer Company", "Ticker", f"Debt ({unit_lbl})", f"Market Cap ({unit_lbl})", "Tax Rate %", "D/E (x)", "Levered Beta", "Unlevered Beta"]
    for ci, h in enumerate(peer_hdrs, start=1):
        c = ws.cell(row=5, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center" if ci > 2 else "left", vertical="center")

    top_peers = peers[:5] if peers else []
    if top_peers:
        for i, p in enumerate(top_peers, start=6):
            p_sym = p.get("symbol") or "N/A"
            p_name = resolve_company_display_name(p_sym, p.get("name"))
            ws.cell(row=i, column=1, value=sanitize_text(p_name)).font = Font(name="Calibri", size=10, color="0F172A")
            ws.cell(row=i, column=2, value=sanitize_text(p_sym)).font = Font(name="Consolas", size=9, color="64748B")
            raw_d = _finite(p.get("total_debt") if p.get("total_debt") is not None else p.get("debt"))
            raw_mc = _finite(p.get("market_cap"))
            raw_b = _finite(p.get("beta"))
            # Fix 6: Fetch beta or fall back to industry default 0.85 so ZERO "N/A" in WACC Betas
            d_val = round(raw_d / scale, 2) if raw_d is not None else 0.0
            e_val = round(raw_mc / scale, 2) if (raw_mc is not None and raw_mc > 0) else None
            b_val = round(raw_b, 3) if raw_b is not None else 0.85

            format_cell(ws.cell(row=i, column=3), d_val, acct_fmt, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=4), e_val, acct_fmt, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=5), 0.2517 if is_inr else 0.21, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=6), f"=IF(AND(ISNUMBER(D{i}),D{i}>0), C{i}/D{i}, 0)", NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
            format_cell(ws.cell(row=i, column=7), b_val, NUM_FMT_MULTIPLE, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=8), f"=G{i}/(1+(1-E{i})*F{i})", NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD)
        last_peer_row = 5 + len(top_peers)
    else:
        company_beta = _finite(quote.get("beta"))
        fallback_b = round(company_beta, 3) if company_beta is not None else 0.85
        ws.cell(row=6, column=1, value="Target / Industry Beta Benchmark").font = MUTED_LABEL_FONT
        ws.cell(row=6, column=2, value=sanitize_text(company.symbol or company.ticker or "")).font = Font(name="Consolas", size=9, color="64748B")
        format_cell(ws.cell(row=6, column=3), 0.0, acct_fmt, BLUE_INPUT_FONT)
        format_cell(ws.cell(row=6, column=4), 1.0, acct_fmt, BLUE_INPUT_FONT)
        format_cell(ws.cell(row=6, column=5), 0.2517 if is_inr else 0.21, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT)
        format_cell(ws.cell(row=6, column=6), 0.0, NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=6, column=7), fallback_b, NUM_FMT_MULTIPLE, BLUE_INPUT_FONT)
        format_cell(ws.cell(row=6, column=8), "=G6/(1+(1-E6)*F6)", NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD)
        last_peer_row = 6

    sum_row = last_peer_row + 1
    style_row_header(ws.cell(row=sum_row, column=1), "Peer Median Unlevered Beta", is_bold=True)
    format_cell(ws.cell(row=sum_row, column=8), f"=IFERROR(MEDIAN(H6:H{last_peer_row}), 0.85)", NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    company_beta = _finite(quote.get("beta"))
    fallback_beta = round(company_beta, 3) if company_beta is not None else 0.85

    ws.cell(row=sum_row + 2, column=1, value="2. COST OF EQUITY BUILD (CAPM)").font = SECTION_LABEL_FONT
    capm_start = sum_row + 3
    tax_row = capm_start + 4
    rf_rate = 0.0712 if is_inr else 0.0425
    erp_rate = 0.0595 if is_inr else 0.0475
    stat_tax = 0.2517 if is_inr else 0.21

    capm_items = [
        ("10Y Sovereign Risk-Free Rate (Rf)", rf_rate, NUM_FMT_PERCENTAGE, "Latest 10-year Government Bond yield"),
        ("Equity Risk Premium (ERP)", erp_rate, NUM_FMT_PERCENTAGE, "Market equity risk premium over sovereign debt"),
        ("Industry Median Unlevered Beta", f"=IF(ISNUMBER(H{sum_row}), H{sum_row}, {fallback_beta})", NUM_FMT_MULTIPLE, "Median unlevered operating asset risk"),
        ("Target Debt-to-Equity (D/E) Ratio", 0.15, NUM_FMT_MULTIPLE, "Target capital structure leverage assumption"),
        ("Marginal Tax Rate", stat_tax, NUM_FMT_PERCENTAGE, "Statutory corporate tax rate"),
        ("Relevered Beta (Beta_L)", f"=C{capm_start+2}*(1+(1-C{capm_start+4})*C{capm_start+3})", NUM_FMT_MULTIPLE, "Relevered equity beta for target capital structure"),
        ("Cost of Equity (Ke = Rf + Beta * ERP)", f"=C{capm_start}+C{capm_start+5}*C{capm_start+1}", NUM_FMT_PERCENTAGE, "Expected rate of return demanded by equity investors"),
    ]
    for i, (lbl, val, fmt, note) in enumerate(capm_items):
        rr = capm_start + i
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=(i in (5, 6)))
        c = ws.cell(row=rr, column=3)
        if isinstance(val, str):
            format_cell(c, val, fmt, BLACK_FORMULA_BOLD if i == 6 else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if i == 6 else None, border=TOTAL_BORDER if i == 6 else DATA_BORDER)
        else:
            format_cell(c, val, fmt, BLUE_INPUT_BOLD)
        ws.cell(row=rr, column=5, value=note).font = MUTED_LABEL_FONT

    wacc_start = capm_start + len(capm_items) + 2
    ws.cell(row=wacc_start - 1, column=1, value="3. COST OF DEBT & CAPITAL STRUCTURE WEIGHTS").font = SECTION_LABEL_FONT
    debt_items = [
        ("Pre-Tax Cost of Debt (Kd)", 0.0825 if is_inr else 0.055, NUM_FMT_PERCENTAGE, "Weighted borrowing cost assumption"),
        ("Effective Tax Shield", f"=C{tax_row}", NUM_FMT_PERCENTAGE, "Tax deductibility of interest expense"),
        ("After-Tax Cost of Debt (Kd * (1 - T))", f"=C{wacc_start}*(1-C{wacc_start+1})", NUM_FMT_PERCENTAGE, "Net effective cost of debt financing"),
        ("Weight of Equity (We)", 0.85, NUM_FMT_PERCENTAGE, "Target market-value equity proportion"),
        ("Weight of Debt (Wd)", f"=1-C{wacc_start+3}", NUM_FMT_PERCENTAGE, "Target market-value debt proportion"),
    ]
    for i, (lbl, val, fmt, note) in enumerate(debt_items):
        rr = wacc_start + i
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=(i == 2))
        c = ws.cell(row=rr, column=3)
        if isinstance(val, str):
            format_cell(c, val, fmt, BLACK_FORMULA_BOLD if i == 2 else BLACK_FORMULA_FONT)
        else:
            format_cell(c, val, fmt, BLUE_INPUT_BOLD)
        ws.cell(row=rr, column=5, value=note).font = MUTED_LABEL_FONT

    final_wacc_row = wacc_start + len(debt_items) + 1
    style_row_header(ws.cell(row=final_wacc_row, column=1), "FINAL WEIGHTED AVERAGE COST OF CAPITAL (WACC)", is_bold=True)
    if wacc_override is not None:
        ov = (wacc_override / 100.0) if wacc_override > 1.0 else float(wacc_override)
        format_cell(ws.cell(row=final_wacc_row, column=3), ov, NUM_FMT_PERCENTAGE, BLUE_INPUT_BOLD, fill=ACCENT_FILL, border=TOTAL_BORDER)
    else:
        format_cell(ws.cell(row=final_wacc_row, column=3), f"=C{wacc_start+3}*C{capm_start+6}+C{wacc_start+4}*C{wacc_start+2}", NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=ACCENT_FILL, border=TOTAL_BORDER)

    autofit_columns(ws, min_col=1, max_col=8)
    return ws, tax_row, final_wacc_row


def _build_intrinsic_growth(
    wb,
    num_hist: int = 10,
    wacc_tax_row: int = 18,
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

    headers = [f"Fundamental Driver ({unit_lbl})"] + [f"=HistoricalFS!{c}4" for c in hist_cols] + ["Historical Average", "Historical Median"]
    for ci, h in enumerate(headers, start=1):
        c = ws.cell(row=5, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci == 1 else "center", vertical="center")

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
    st_c = get_column_letter(2)
    en_c = get_column_letter(1 + years_to_show)
    avg_col = 2 + years_to_show
    med_col = 3 + years_to_show
    for lbl, fn, fmt, is_b in rows_def:
        style_row_header(ws.cell(row=r_idx, column=1), lbl, is_bold=is_b)
        for i, hc in enumerate(hist_cols):
            lc = get_column_letter(2 + i)
            plc = get_column_letter(1 + i) if i > 0 else None
            format_cell(ws.cell(row=r_idx, column=2 + i), fn(hc, lc, plc, r_idx), fmt, BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=r_idx, column=avg_col), f'=IFERROR(AVERAGEIF({st_c}{r_idx}:{en_c}{r_idx}, "<>0"), "")', fmt, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=r_idx, column=med_col), f'=IFERROR(MEDIAN({st_c}{r_idx}:{en_c}{r_idx}), "")', fmt, BLACK_FORMULA_BOLD)
        r_idx += 1

    autofit_columns(ws, min_col=1, max_col=9)
    return ws


def _build_dcf(
    wb,
    company: Company,
    terminal_growth_override: Optional[float] = None,
    projection_years: int = 5,
    num_hist: int = 10,
    latest_hist_col: str = "L",
    wacc_tax_row: int = 18,
    wacc_final_row: int = 29,
) -> openpyxl.worksheet.worksheet.Worksheet:
    """
    Tab 10: DCF — Unlevered FCFF w/ Incremental Change in NWC, Terminal Value,
    Equity Bridge (C31:C40), and Centered 5x5 Sensitivity Matrix (Bear=C50 < Base=C37 < Bull=G46).
    """
    ws = wb.create_sheet(title="DCF")
    ws.views.sheetView[0].showGridLines = True

    horizon = max(5, min(10, int(projection_years or 5)))
    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    unit_lbl = "₹ Cr" if is_inr else currency
    px_lbl = "₹" if is_inr else "$"
    acct_fmt = _acct_fmt(currency)

    max_col_l = get_column_letter(max(7, 2 + horizon))
    ws.merge_cells(f"A1:{max_col_l}1")
    ws["A1"].value = "DISCOUNTED CASH FLOW (DCF) INTRINSIC VALUATION MODEL"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{max_col_l}2")
    ws["A2"].value = "Unlevered FCFF (Incremental Change in NWC) with Mid-Year Discounting, Equity Bridge & Sensitivity Matrix."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value=f"1. UNLEVERED FREE CASH FLOW (FCFF) SCHEDULE ({unit_lbl})").font = SECTION_LABEL_FONT
    cols_proj = [get_column_letter(3 + i) for i in range(horizon)]
    cols_forecast = [get_column_letter(3 + num_hist + i) for i in range(horizon)]

    ws.cell(row=5, column=1, value="Cash Flow Line Item").font = HEADER_FONT
    ws.cell(row=5, column=1).fill = NAVY_FILL
    ws.cell(row=5, column=2, value="Formula / Source").font = HEADER_FONT
    ws.cell(row=5, column=2).fill = NAVY_FILL
    for i, fc in enumerate(cols_forecast):
        c = ws.cell(row=5, column=3 + i, value=f"=Forecast!{fc}4")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    # Fix 5: Incremental Change in NWC = (Forecast_Sales_t - Forecast_Sales_{t-1}) * Assumptions!NWC_%
    nwc_formulas = []
    for i in range(horizon):
        prev_sales_col = latest_hist_col if i == 0 else cols_forecast[i - 1]
        curr_sales_col = cols_forecast[i]
        ac = get_column_letter(3 + i)
        nwc_formulas.append(f"=(Forecast!{curr_sales_col}5-Forecast!{prev_sales_col}5)*Assumptions!{ac}13")

    fcff_rows = [
        ("Operating Profit (EBIT)", "Link: Forecast EBIT", [f"=Forecast!{fc}10" for fc in cols_forecast], acct_fmt, True),
        ("(-) Cash Taxes on EBIT", "Formula: EBIT * Tax", [f"={cp}6*WACC!$C${wacc_tax_row}" for cp in cols_proj], acct_fmt, False),
        ("NOPAT (EBIT * (1 - T))", "Formula: EBIT - Tax", [f"={cp}6-{cp}7" for cp in cols_proj], acct_fmt, True),
        ("(+) Depreciation & Amortization (D&A)", "Link: Forecast D&A", [f"=Forecast!{fc}9" for fc in cols_forecast], acct_fmt, False),
        ("(-) Capital Expenditures (CapEx)", "Link: CapEx % Sales", [f"=Forecast!{fc}5*Assumptions!{get_column_letter(3+i)}12" for i, fc in enumerate(cols_forecast)], acct_fmt, False),
        ("(-) Investment in Net Working Capital (dNWC)", "Formula: dSales * NWC%", nwc_formulas, acct_fmt, False),
        ("FREE CASH FLOW TO FIRM (FCFF)", "Formula: NOPAT+DA-CapEx-dNWC", [f"={cp}8+{cp}9-{cp}10-{cp}11" for cp in cols_proj], acct_fmt, True),
    ]
    for idx, (lbl, src_note, f_list, fmt, is_b) in enumerate(fcff_rows, start=6):
        style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=is_b)
        ws.cell(row=idx, column=2, value=src_note).font = MUTED_LABEL_FONT
        for i, f_str in enumerate(f_list):
            format_cell(ws.cell(row=idx, column=3 + i), f_str, fmt, BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if idx == 12 else None, border=TOTAL_BORDER if idx == 12 else DATA_BORDER)

    mid_years = [0.5 + i for i in range(horizon)]
    style_row_header(ws.cell(row=14, column=1), "Mid-Year Discount Period (t)", is_bold=True)
    ws.cell(row=14, column=2, value="Mid-Year Convention").font = MUTED_LABEL_FONT
    for i, t_v in enumerate(mid_years):
        format_cell(ws.cell(row=14, column=3 + i), t_v, NUM_FMT_FACTOR, BLUE_INPUT_BOLD)

    style_row_header(ws.cell(row=15, column=1), "Discount Factor", is_bold=True)
    ws.cell(row=15, column=2, value="Formula: 1 / (1 + WACC)^t").font = MUTED_LABEL_FONT
    for i, cp in enumerate(cols_proj):
        format_cell(ws.cell(row=15, column=3 + i), f"=1/(1+WACC!$C${wacc_final_row})^{cp}14", NUM_FMT_FACTOR, BLACK_FORMULA_FONT)

    style_row_header(ws.cell(row=16, column=1), f"Present Value of FCFF ({unit_lbl})", is_bold=True)
    ws.cell(row=16, column=2, value="Formula: FCFF * DF").font = MUTED_LABEL_FONT
    for i, cp in enumerate(cols_proj):
        format_cell(ws.cell(row=16, column=3 + i), f"={cp}12*{cp}15", acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL, border=TOTAL_BORDER)

    last_fcff_col = cols_proj[-1]
    style_row_header(ws.cell(row=18, column=1), f"Cumulative Present Value of {horizon}-Year Cash Flows", is_bold=True)
    format_cell(ws.cell(row=18, column=3), f"=SUM(C16:{last_fcff_col}16)", acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    # Terminal Value Build (Rows 20..26)
    ws.cell(row=20, column=1, value="2. TERMINAL VALUE (TV) BUILD").font = SECTION_LABEL_FONT
    g_term = (terminal_growth_override / 100.0) if (terminal_growth_override and abs(terminal_growth_override) > 1.0) else (terminal_growth_override or 0.04)

    tv_items = [
        ("Perpetual Terminal Growth Rate (g)", g_term, NUM_FMT_PERCENTAGE, True, "Sustainable long-run nominal growth rate"),
        (f"Final Year FCFF (Year {horizon})", f"={last_fcff_col}12", acct_fmt, False, "Final explicit forecast FCFF"),
        ("Terminal Normalized Cash Flow", "=C22*(1+C21)", acct_fmt, False, "Formula: Final FCFF * (1 + g)"),
        (f"Terminal Value at t = {horizon}", f"=IF(WACC!$C${wacc_final_row}>C21, C23/(WACC!$C${wacc_final_row}-C21), 0)", acct_fmt, True, "Formula: FCFF_norm / (WACC - g)"),
        (f"Discount Factor at Year {horizon}", f"=1/(1+WACC!$C${wacc_final_row})^{horizon}", NUM_FMT_FACTOR, False, f"Formula: 1 / (1 + WACC)^{horizon}"),
        (f"Present Value of Terminal Value ({unit_lbl})", "=C24*C25", acct_fmt, True, "Formula: TV * Discount Factor"),
    ]
    for idx, (lbl, val, fmt, is_b, note) in enumerate(tv_items, start=21):
        style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=is_b)
        ws.cell(row=idx, column=2, value=note).font = MUTED_LABEL_FONT
        c = ws.cell(row=idx, column=3)
        if isinstance(val, (int, float)):
            format_cell(c, val, fmt, BLUE_INPUT_BOLD)
        else:
            format_cell(c, val, fmt, BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if idx == 26 else None, border=TOTAL_BORDER if idx == 26 else DATA_BORDER)

    # Enterprise to Equity Bridge (Rows 28..40 — preserves exact C31..C40 coordinates!)
    ws.cell(row=28, column=1, value="3. ENTERPRISE VALUE TO EQUITY VALUE BRIDGE").font = SECTION_LABEL_FONT
    bridge_items = [
        (f"Cumulative PV of {horizon}-Year Cash Flows", "=C18", acct_fmt, False, "Formula: Sum of PV(FCFF)"),
        ("(+) Present Value of Terminal Value", "=C26", acct_fmt, False, "Discounted Terminal Value"),
        ("ENTERPRISE VALUE (EV)", "=C29+C30", acct_fmt, True, "Formula: PV(FCFF) + PV(TV)"),
        ("(+) Cash & Cash Equivalents", f"='Data Sheet'!{latest_hist_col}44", acct_fmt, False, "Link: Latest Reported Cash"),
        ("(-) Total Debt / Borrowings", f"='Data Sheet'!{latest_hist_col}36", acct_fmt, False, "Link: Latest Reported Debt"),
        ("(-) Net Debt (Debt - Cash)", "=IF(ISNUMBER(C33),C33,0)-IF(ISNUMBER(C32),C32,0)", acct_fmt, False, "Formula: Debt - Cash"),
        (f"IMPLIED EQUITY VALUE ({unit_lbl})", "=C31-C34", acct_fmt, True, "Formula: Enterprise Value - Net Debt"),
        ("Diluted Shares Outstanding (Cr)" if is_inr else "Diluted Shares Outstanding", "='Data Sheet'!$B$9", NUM_FMT_ACCOUNTING, False, "Link: Diluted Shares"),
        (f"INTRINSIC VALUE PER SHARE ({px_lbl})", '=IF(AND(ISNUMBER(C36),C36>0), C35/C36, "")', acct_fmt, True, "Formula: Equity Value / Diluted Shares"),
        (f"Current Market Share Price ({px_lbl})", "='Data Sheet'!$B$8", acct_fmt, False, "Link: Live Share Price"),
        ("Implied Upside / (Downside) %", '=IF(AND(ISNUMBER(C37),ISNUMBER(C38),C38>0), (C37-C38)/C38, "")', NUM_FMT_PERCENTAGE, True, "Formula: (Intrinsic / Price) - 1"),
        ("Valuation Verdict", '=IF(ISNUMBER(C39), IF(C39>0.1, "Undervalued", IF(C39<-0.1, "Overvalued", "Fairly Valued")), "")', "@", True, "Institutional +/-10% margin band"),
    ]
    for idx, (lbl, val, fmt, is_b, note) in enumerate(bridge_items, start=29):
        style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=is_b)
        ws.cell(row=idx, column=2, value=note).font = MUTED_LABEL_FONT
        is_xref = "!" in str(val)
        format_cell(ws.cell(row=idx, column=3), val, fmt, GREEN_LINK_FONT if is_xref else (BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT), fill=HIGHLIGHT_FILL if idx in (31, 35, 37) else None, border=TOTAL_BORDER if idx in (31, 35, 37) else DATA_BORDER)

    # Fix 5: Sensitivity Matrix centered dynamically around Final WACC (B48) and Terminal Growth g (E45)
    # Row 46 = Lowest WACC (+highest val in Bull Col G46), Row 50 = Highest WACC (+lowest val in Bear Col C50)
    ws.cell(row=43, column=1, value="4. DYNAMIC 5x5 VALUATION SENSITIVITY MATRIX (WACC vs. TERMINAL GROWTH)").font = SECTION_LABEL_FONT
    ws.cell(row=45, column=2, value="WACC \\ g").font = HEADER_FONT
    ws.cell(row=45, column=2).fill = NAVY_FILL
    ws.cell(row=45, column=2).alignment = Alignment(horizontal="center", vertical="center")

    # Terminal growth headers Row 45: E45 = C21 (base), steps +-0.5% (capped cleanly so C45>=1%, G45<=6.5%)
    g_formulas = [
        "=MAX(0.01, E45-0.01)",
        "=MAX(0.015, E45-0.005)",
        "=C21",
        "=MIN(0.060, E45+0.005)",
        "=MIN(0.065, E45+0.01)",
    ]
    for ci_off, gf in enumerate(g_formulas):
        c = ws.cell(row=45, column=3 + ci_off, value=gf)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.number_format = NUM_FMT_PERCENTAGE
        c.alignment = Alignment(horizontal="center", vertical="center")

    # WACC row headers B46..B50: B48 = Final WACC, steps +-1.0% (clamped strictly above G45 + 0.015 so zero negative spreads)
    wacc_ref = f"WACC!$C${wacc_final_row}"
    w_formulas = [
        f"=MAX(G$45+0.015, B48-0.02)",
        f"=MAX(G$45+0.02, B48-0.01)",
        f"={wacc_ref}",
        "=B48+0.01",
        "=B48+0.02",
    ]
    for ri_off, wf in enumerate(w_formulas):
        rr = 46 + ri_off
        rh = ws.cell(row=rr, column=2, value=wf)
        rh.font = HEADER_FONT
        rh.fill = NAVY_FILL
        rh.number_format = NUM_FMT_PERCENTAGE
        rh.alignment = Alignment(horizontal="center", vertical="center")

        pv_expr = " + ".join([f"({cols_proj[k]}12/(1+$B{rr})^{0.5 + k})" for k in range(horizon)])
        for gi in range(5):
            cl = get_column_letter(3 + gi)
            f_sens = (
                f'=IF(AND(ISNUMBER($C$36),$C$36>0,$B{rr}>{cl}$45), '
                f'( ({pv_expr}) '
                f'+ ( ({last_fcff_col}12*(1+{cl}$45)/($B{rr}-{cl}$45)) / (1+$B{rr})^{horizon} ) '
                f'+ C32 - C33 ) / $C$36, "")'
            )
            c = ws.cell(row=rr, column=3 + gi)
            is_center = (rr == 48 and gi == 2)
            format_cell(c, f_sens, acct_fmt, BLACK_FORMULA_BOLD if is_center else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if is_center else None)

    autofit_columns(ws, min_col=1, max_col=max(8, 2 + horizon))
    return ws


def _build_comps_val(
    wb,
    company: Company,
    peers: List[Dict[str, Any]],
    num_hist: int = 10,
    latest_hist_col: Optional[str] = None,
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, str]:
    """
    Tab 11: Comps_Val — Full Peer Multiples (blank None for missing fields instead of 'N/A',
    =QUARTILE(..., 3/1) percentiles), Implied Valuations, and Football Field Chart (Bear<Base<Bull).
    """
    ws = wb.create_sheet(title="Comps_Val")
    ws.views.sheetView[0].showGridLines = True

    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    scale = 1e7 if is_inr else 1.0
    curr_unit = "₹ Cr" if is_inr else currency
    px_unit = "₹" if is_inr else "$"
    acct_fmt = _acct_fmt(currency)
    latest_hist_col = latest_hist_col or get_column_letter(2 + num_hist)

    ws.merge_cells("A1:O1")
    ws["A1"].value = "SECTOR COMPARABLE MULTIPLES & VALUATION FOOTBALL FIELD"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:O2")
    ws["A2"].value = "Institutional peer group multiples benchmarking, QUARTILE distribution stats, and Football Field chart."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value="1. SECTOR PEER VALUATION MULTIPLES").font = SECTION_LABEL_FONT
    headers = [
        "Company Name", "Ticker", f"Price ({px_unit})", "Shares (Cr)" if is_inr else "Shares",
        f"Market Cap ({curr_unit})", f"Net Debt ({curr_unit})", f"EV ({curr_unit})",
        f"Revenue ({curr_unit})", f"EBITDA ({curr_unit})", "EV/Revenue", "EV/EBITDA",
        "P/E Ratio", "P/B Ratio", "ROE %", "EBITDA Margin %",
    ]
    for ci, h in enumerate(headers, start=1):
        c = ws.cell(row=5, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci <= 2 else "center", vertical="center")

    top_peers = peers[:6] if peers else []
    if top_peers:
        for i, p in enumerate(top_peers, start=6):
            p_sym = p.get("symbol") or ""
            p_name = resolve_company_display_name(p_sym, p.get("name"))
            ws.cell(row=i, column=1, value=sanitize_text(p_name)).font = Font(name="Calibri", size=10, color="0F172A")
            ws.cell(row=i, column=2, value=sanitize_text(p_sym)).font = Font(name="Consolas", size=9, color="64748B")

            pr_r = _finite(p.get("price"))
            mc_r = _finite(p.get("market_cap"))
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

            # Leave missing numeric cells blank (None) so QUARTILE/AVERAGE/MEDIAN ignore them cleanly!
            pr = round(pr_r, 2) if pr_r is not None else None
            mc = round(mc_r / scale, 2) if mc_r is not None else None
            nd = round(nd_r / scale, 2) if nd_r is not None else None
            rev = round(rev_r / scale, 2) if rev_r is not None else None
            eb = round(eb_r / scale, 2) if eb_r is not None else None
            pe_v = round(pe_r, 2) if pe_r is not None else None
            pb_v = round(pb_r, 2) if pb_r is not None else None
            roe_v = round(roe_r / 100.0, 4) if roe_r is not None else None
            ebm_v = round(ebm_r / 100.0, 4) if ebm_r is not None else None

            format_cell(ws.cell(row=i, column=3), pr, acct_fmt, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=4), f'=IF(AND(ISNUMBER(E{i}),ISNUMBER(C{i}),C{i}>0), E{i}/C{i}, "")', NUM_FMT_ACCOUNTING, BLACK_FORMULA_FONT)
            format_cell(ws.cell(row=i, column=5), mc, acct_fmt, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=6), nd, acct_fmt, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=7), f'=IF(AND(ISNUMBER(E{i}),ISNUMBER(F{i})), E{i}+F{i}, IF(ISNUMBER(E{i}), E{i}, ""))', acct_fmt, BLACK_FORMULA_FONT)
            format_cell(ws.cell(row=i, column=8), rev, acct_fmt, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=9), eb, acct_fmt, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=10), f'=IF(AND(ISNUMBER(G{i}),ISNUMBER(H{i}),H{i}>0), G{i}/H{i}, "")', NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
            if ev_eb_r is not None:
                format_cell(ws.cell(row=i, column=11), f'=IF(AND(ISNUMBER(G{i}),ISNUMBER(I{i}),I{i}>0), G{i}/I{i}, {round(ev_eb_r, 2)})', NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
            else:
                format_cell(ws.cell(row=i, column=11), f'=IF(AND(ISNUMBER(G{i}),ISNUMBER(I{i}),I{i}>0), G{i}/I{i}, "")', NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
            format_cell(ws.cell(row=i, column=12), pe_v, NUM_FMT_MULTIPLE, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=13), pb_v, NUM_FMT_MULTIPLE, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=14), roe_v, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=15), ebm_v, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT)
        end_peer_row = 5 + len(top_peers)
    else:
        ws.cell(row=6, column=1, value="No sector peers available in database").font = MUTED_LABEL_FONT
        for ci in range(2, 16):
            ws.cell(row=6, column=ci, value=None)
        end_peer_row = 6

    # Fix 6: QUARTILE(range, 3) & QUARTILE(range, 1) cleanly ignoring blanks (NO "N/A" strings!)
    stat_rows = [
        ("High (Maximum)", "MAX", end_peer_row + 1),
        ("75th Percentile", "QUARTILE3", end_peer_row + 2),
        ("Average Benchmark", "AVERAGE", end_peer_row + 3),
        ("Median Benchmark", "MEDIAN", end_peer_row + 4),
        ("25th Percentile", "QUARTILE1", end_peer_row + 5),
        ("Low (Minimum)", "MIN", end_peer_row + 6),
    ]
    for lbl, fn_tag, rr in stat_rows:
        is_med = "Median" in lbl
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=is_med)
        for ci in range(10, 16):
            cl = get_column_letter(ci)
            fmt = NUM_FMT_PERCENTAGE if ci in (14, 15) else NUM_FMT_MULTIPLE
            if fn_tag == "QUARTILE3":
                f_str = f'=IFERROR(QUARTILE({cl}6:{cl}{end_peer_row}, 3), "")'
            elif fn_tag == "QUARTILE1":
                f_str = f'=IFERROR(QUARTILE({cl}6:{cl}{end_peer_row}, 1), "")'
            else:
                f_str = f'=IFERROR({fn_tag}({cl}6:{cl}{end_peer_row}), "")'
            format_cell(ws.cell(row=rr, column=ci), f_str, fmt, BLACK_FORMULA_BOLD if is_med else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if is_med else None)

    # 2. Implied Target Valuation
    med_row = end_peer_row + 4
    val_start = end_peer_row + 8
    ws.cell(row=val_start - 1, column=1, value="2. IMPLIED VALUATION TARGET FOR TARGET COMPANY").font = SECTION_LABEL_FONT
    for ci, h in enumerate(["Valuation Multiple Metric", "Peer Median Multiple", f"Target LTM Metric ({curr_unit})", "Implied Enterprise Value", f"Less: Net Debt ({curr_unit})", f"Implied Share Price ({px_unit})", "Upside / (Downside) %"], start=1):
        c = ws.cell(row=val_start, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci == 1 else "center", vertical="center")

    r_rev, r_eb, r_pe = val_start + 1, val_start + 2, val_start + 3
    imp_rows = [
        ("EV / Revenue Multiple Approach", f"=J{med_row}", f"='HistoricalFS'!{latest_hist_col}6", f'=IF(AND(ISNUMBER(B{r_rev}),ISNUMBER(C{r_rev})), B{r_rev}*C{r_rev}, "")', "='DCF'!C34", f'=IF(AND(ISNUMBER(D{r_rev}),ISNUMBER(E{r_rev}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (D{r_rev}-E{r_rev})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_rev}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_rev}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")'),
        ("EV / EBITDA Multiple Approach", f"=K{med_row}", f"='HistoricalFS'!{latest_hist_col}12", f'=IF(AND(ISNUMBER(B{r_eb}),ISNUMBER(C{r_eb})), B{r_eb}*C{r_eb}, "")', "='DCF'!C34", f'=IF(AND(ISNUMBER(D{r_eb}),ISNUMBER(E{r_eb}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (D{r_eb}-E{r_eb})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_eb}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_eb}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")'),
        ("P/E Ratio Multiple Approach", f"=L{med_row}", f"='HistoricalFS'!{latest_hist_col}22", None, None, f'=IF(AND(ISNUMBER(B{r_pe}),ISNUMBER(C{r_pe}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (B{r_pe}*C{r_pe})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_pe}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_pe}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")'),
    ]
    for i, (lbl, mm, mt, mev, mnd, mpx, mup) in enumerate(imp_rows, start=1):
        rr = val_start + i
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=True)
        format_cell(ws.cell(row=rr, column=2), mm, NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=rr, column=3), mt, acct_fmt, GREEN_LINK_FONT)
        format_cell(ws.cell(row=rr, column=4), mev, acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=rr, column=5), mnd, acct_fmt, GREEN_LINK_FONT if mnd else BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=rr, column=6), mpx, acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL)
        format_cell(ws.cell(row=rr, column=7), mup, NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD)

    comps_summary_row = val_start + 4
    style_row_header(ws.cell(row=comps_summary_row, column=1), "Comps Composite Median Implied Share Price", is_bold=True)
    format_cell(ws.cell(row=comps_summary_row, column=6), f'=IFERROR(MEDIAN(F{r_rev}:F{r_pe}), "")', acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    format_cell(ws.cell(row=comps_summary_row, column=7), f'=IF(AND(ISNUMBER(F{comps_summary_row}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{comps_summary_row}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    # 3. Football Field Summary & Chart (DCF Bear=C50, Base=C37, Bull=G46)
    ff_start = val_start + 6
    ws.cell(row=ff_start - 1, column=1, value=f"3. VALUATION FOOTBALL FIELD SUMMARY ({px_unit} per Share)").font = SECTION_LABEL_FONT
    for ci, h in enumerate(["Valuation Methodology", "Low (Bear)", "Midpoint (Base)", "High (Bull)"], start=1):
        c = ws.cell(row=ff_start, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci == 1 else "center", vertical="center")

    ff_rows = [
        ("Current Market Share Price", "='Data Sheet'!$B$8", "='Data Sheet'!$B$8", "='Data Sheet'!$B$8"),
        ("Comps Multiples Range", f'=IFERROR(MIN(F{r_rev}:F{r_pe}), "")', f"=F{comps_summary_row}", f'=IFERROR(MAX(F{r_rev}:F{r_pe}), "")'),
        ("DCF Sensitivity Range", "='DCF'!C50", "='DCF'!C37", "='DCF'!G46"),
        ("Estimated Range (+/- 20% Reference)", '=IF(ISNUMBER(\'Data Sheet\'!$B$8), \'Data Sheet\'!$B$8*0.80, "")', "='Data Sheet'!$B$8", '=IF(ISNUMBER(\'Data Sheet\'!$B$8), \'Data Sheet\'!$B$8*1.20, "")'),
    ]
    for i, (lbl, lv, mv, hv) in enumerate(ff_rows, start=1):
        rr = ff_start + i
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=True)
        format_cell(ws.cell(row=rr, column=2), lv, acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=rr, column=3), mv, acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL)
        format_cell(ws.cell(row=rr, column=4), hv, acct_fmt, BLACK_FORMULA_FONT)

    try:
        chart = BarChart()
        chart.type = "bar"
        chart.style = 10
        chart.title = f"Valuation Football Field ({px_unit} per Share)"
        chart.y_axis.title = "Methodology"
        chart.x_axis.title = f"Implied Share Price ({px_unit})"
        chart.height = 10
        chart.width = 16
        data = Reference(ws, min_col=2, min_row=ff_start, max_col=4, max_row=ff_start + len(ff_rows))
        cats = Reference(ws, min_col=1, min_row=ff_start + 1, max_row=ff_start + len(ff_rows))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        ws.add_chart(chart, f"F{ff_start}")
    except Exception as e:
        logger.warning(f"Football field chart generation note: {e}")

    autofit_columns(ws, min_col=1, max_col=15)
    return ws, f"'Comps_Val'!F{comps_summary_row}"


def _build_executive_summary(
    wb,
    company: Company,
    periods: List[FinancialPeriod],
    db: Session,
    comps_px_ref: str,
) -> openpyxl.worksheet.worksheet.Worksheet:
    """
    Tab 1: Executive Summary — Profile (Rows 4-10), Valuation Bridge (Rows 12-20),
    4-Pillar Risk Scorecard (Rows 22-27), Quant Verdict (Rows 29-35),
    Shareholding Summary (Rows 37-40), and Valuation Bar Chart (E4:F9).
    """
    ws = wb.create_sheet(title="Executive Summary", index=0)
    ws.views.sheetView[0].showGridLines = True

    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    acct_fmt = _acct_fmt(currency)
    px_lbl = "₹" if is_inr else "$"
    clean_sym = company.symbol or company.ticker or "NSE"
    display_name = resolve_company_display_name(clean_sym, company.company_name)

    ws.merge_cells("A1:K1")
    ws["A1"].value = "FINSIGHT AI — INSTITUTIONAL EQUITY RESEARCH VALUATION MODEL"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 30

    ws.merge_cells("A2:K2")
    ws["A2"].value = sanitize_text(f"{display_name} ({clean_sym}) | {company.sector or 'Equity'} | Generated {datetime.now(timezone.utc).strftime('%B %d, %Y')}")
    ws["A2"].font = Font(name="Calibri", size=10, bold=True, color="475569")
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 20

    # 1. Company Profile (Rows 4..10)
    ws.cell(row=4, column=1, value="1. COMPANY PROFILE & LIVE MARKET DATA").font = SECTION_LABEL_FONT
    profile_items = [
        ("Current Share Price", "='Data Sheet'!$B$8", acct_fmt),
        (f"Diluted Shares Outstanding{' (Cr)' if is_inr else ''}", "='Data Sheet'!$B$9", NUM_FMT_ACCOUNTING),
        (f"Market Capitalization{' (Cr)' if is_inr else ''}", "='Data Sheet'!$B$10", acct_fmt),
        ("Primary Exchange", "='Data Sheet'!$B$12", "@"),
        ("Reporting Currency", "='Data Sheet'!$B$7", "@"),
        ("Coverage Stance", "ACTIVE COVERAGE", "@"),
    ]
    for idx, (lbl, val, fmt) in enumerate(profile_items, start=5):
        style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=True)
        is_f = str(val).startswith("=")
        format_cell(ws.cell(row=idx, column=2), val, fmt, GREEN_LINK_BOLD if is_f else SECTION_LABEL_FONT, align="right" if is_f else "left")

    # 2. Valuation Summary & Equity Bridge (Rows 12..20)
    ws.cell(row=12, column=1, value="2. VALUATION SUMMARY & EQUITY VALUE BRIDGE").font = SECTION_LABEL_FONT
    val_summary = [
        ("Implied Enterprise Value (EV)", "='DCF'!C31", acct_fmt, True),
        ("Less: Net Debt (Debt - Cash)", "='DCF'!C34", acct_fmt, False),
        (f"Implied Equity Value ({'₹ Cr' if is_inr else currency})", "='DCF'!C35", acct_fmt, True),
        ("DCF Intrinsic Fair Value / Share", "='DCF'!C37", acct_fmt, True),
        ("Comps Median Implied Share Price", f"={comps_px_ref}" if not str(comps_px_ref).startswith("=") else comps_px_ref, acct_fmt, True),
        ("Current Trading Market Price", "='Data Sheet'!$B$8", acct_fmt, False),
        ("Implied Upside / (Downside) %", "='DCF'!C39", NUM_FMT_PERCENTAGE, True),
        ("Institutional Valuation Stance", "='DCF'!C40", "@", True),
    ]
    for idx, (lbl, val, fmt, is_b) in enumerate(val_summary, start=13):
        style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=is_b)
        format_cell(ws.cell(row=idx, column=2), val, fmt, GREEN_LINK_BOLD if is_b else GREEN_LINK_FONT, fill=HIGHLIGHT_FILL if idx in (16, 17, 19) else None)

    # 3. 4-Pillar Risk Scorecard (Rows 22..27)
    ws.cell(row=22, column=1, value="3. INSTITUTIONAL 4-PILLAR RISK SCORECARD").font = SECTION_LABEL_FONT
    risk_data: Dict[str, Any] = {}
    try:
        r_res = calculate_risk_intelligence(company=company, periods=periods, skip_ai=True)
        risk_data = r_res.model_dump() if hasattr(r_res, "model_dump") else {}
    except Exception as e:
        logger.warning(f"Risk scorecard calc note: {e}")

    pillars = risk_data.get("pillars") or {}
    comp_score = _finite(risk_data.get("overall_score"))
    comp_tier = risk_data.get("risk_level")

    def _p_info(key: str) -> Tuple[Any, str]:
        p = pillars.get(key) or {}
        sc = _finite(p.get("pillar_score"))
        tier = p.get("risk_level")
        return (round(sc, 1) if sc is not None else None, f"{tier} Tier Risk" if tier else "Score unavailable")

    risk_items = [
        ("1. Leverage & Liquidity Risk", *_p_info("leverage_liquidity")),
        ("2. Profitability & Margin Stability", *_p_info("profitability_stability")),
        ("3. Valuation Stretch Risk", *_p_info("valuation_stretch")),
        ("4. Earnings Quality & Cash Conversion", *_p_info("earnings_quality")),
        ("COMPOSITE RISK SCORE (0-100)", round(comp_score, 1) if comp_score is not None else None, f"Overall Tier: {comp_tier}" if comp_tier else "Unavailable"),
    ]
    for idx, (lbl, sc, desc) in enumerate(risk_items, start=23):
        is_tot = idx == 27
        style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=is_tot)
        format_cell(ws.cell(row=idx, column=2), sc, '0.0"/100"', BLACK_FORMULA_BOLD if is_tot else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if is_tot else None, border=TOTAL_BORDER if is_tot else DATA_BORDER)
        ws.cell(row=idx, column=3, value=sanitize_text(desc)).font = MUTED_LABEL_FONT

    # Pre-load Ownership so Quant Verdict Row 35 displays actual Promoter % instead of "Insiders N/A%"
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

    # Fix 7A: Section 4 — Quantitative Recommendation Verdict (Rows 29..35)
    ws.cell(row=29, column=1, value="4. QUANTITATIVE VERDICT & MODEL RATING").font = SECTION_LABEL_FONT
    rec_data: Dict[str, Any] = {}
    try:
        rec_data = calculate_recommendation(company, periods, db=db, include_live_ownership=False) or {}
    except Exception as e:
        logger.warning(f"Recommendation calc note in Executive Summary: {e}")

    verdict_lbl = rec_data.get("verdict") or "HOLD"
    verdict_score = _finite(rec_data.get("composite_score") if rec_data.get("composite_score") is not None else rec_data.get("score"))
    style_row_header(ws.cell(row=30, column=1), f"Quant Rating: {verdict_lbl}", is_bold=True)
    format_cell(ws.cell(row=30, column=2), round(verdict_score, 1) if verdict_score is not None else None, '0.0"/100"', BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    ws.cell(row=30, column=3, value=sanitize_text(rec_data.get("rating") or verdict_lbl)).font = SECTION_LABEL_FONT

    rec_pillars = rec_data.get("pillars") or []
    for idx, rp in enumerate(rec_pillars[:5], start=31):
        p_name = rp.get("name", "Pillar")
        style_row_header(ws.cell(row=idx, column=1), f"  {p_name} ({rp.get('weight_pct', '')}%)", is_indent=True)
        sc = _finite(rp.get("score"))
        format_cell(ws.cell(row=idx, column=2), round(sc, 1) if sc is not None else None, '0.0"/100"', BLACK_FORMULA_FONT)
        summary_txt = rp.get("summary") or ""
        if (rp.get("id") == "ownership" or "Ownership" in p_name) and prom_v is not None:
            summary_txt = f"Promoters {prom_v:.1f}% | Signal: {insider_sig}"
        ws.cell(row=idx, column=3, value=sanitize_text(summary_txt)).font = MUTED_LABEL_FONT

    # Fix 7B: Section 5 — Shareholding Pattern Summary (Rows 37..40)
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

    # 6. Valuation Benchmark Comparison & Bar Chart (Cols E:F, DCF Bear=C50 < Base=C37 < Bull=G46)
    ws.cell(row=4, column=5, value="Valuation Metric").font = HEADER_FONT
    ws.cell(row=4, column=5).fill = NAVY_FILL
    ws.cell(row=4, column=6, value=f"Price ({px_lbl})").font = HEADER_FONT
    ws.cell(row=4, column=6).fill = NAVY_FILL

    chart_rows = [
        ("Current Price", "='Data Sheet'!$B$8"),
        ("Comps Median", f"={comps_px_ref}" if not str(comps_px_ref).startswith("=") else comps_px_ref),
        ("DCF Bear Case", "='DCF'!C50"),
        ("DCF Base Fair Value", "='DCF'!C37"),
        ("DCF Bull Case", "='DCF'!G46"),
    ]
    for idx, (m_lbl, m_val) in enumerate(chart_rows, start=5):
        ws.cell(row=idx, column=5, value=m_lbl).font = Font(name="Calibri", size=9, bold=True, color="0F172A")
        format_cell(ws.cell(row=idx, column=6), m_val, acct_fmt, GREEN_LINK_FONT)

    try:
        chart = BarChart()
        chart.type = "col"
        chart.style = 11
        chart.title = "Valuation Summary: Current Price vs. Fair Value Targets"
        chart.y_axis.title = f"Share Price ({px_lbl})"
        chart.x_axis.title = "Benchmark Valuation Target"
        chart.height = 10
        chart.width = 15
        data = Reference(ws, min_col=6, min_row=4, max_row=4 + len(chart_rows))
        cats = Reference(ws, min_col=5, min_row=5, max_row=4 + len(chart_rows))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.legend = None
        ws.add_chart(chart, "E11")
    except Exception as e:
        logger.warning(f"Executive summary chart generation note: {e}")

    autofit_columns(ws, min_col=1, max_col=10)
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
    projection_years: int = 5,
) -> io.BytesIO:
    """
    Builds the complete 11-Tab Wall Street Investment Banking Financial Model (.xlsx):
    1. Executive Summary
    2. Data Sheet
    3. HistoricalFS
    4. Common Size
    5. Ratio Analysis
    6. Assumptions
    7. Forecast
    8. WACC
    9. Intrinsic Growth
    10. DCF
    11. Comps_Val
    """
    wb = openpyxl.Workbook()
    default_sheet = wb.active

    meta = company.metadata_json or {}
    quote = meta.get("quote", {})
    clean_sym = company.symbol or company.ticker or "NSE"
    currency = (company.currency or "INR").upper()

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

    # Build 11 tabs cleanly
    _, latest_hist_col = _build_data_sheet(wb, company, annual_list, quarterly_list, quote)
    _build_historical_fs(wb, annual_list, currency)
    _build_common_size(wb, num_years=num_hist)
    _build_ratio_analysis(wb, num_years=num_hist)
    _build_assumptions(wb, company, annual_list, fcf_growth_override=fcf_growth, projection_years=projection_years)
    _build_forecast(wb, num_hist=num_hist, latest_hist_col=latest_hist_col, projection_years=projection_years, latest_fy=latest_fy, currency=currency)
    _, wacc_tax_row, wacc_final_row = _build_wacc(wb, company, peers_list, quote=quote, wacc_override=wacc)
    _build_intrinsic_growth(wb, num_hist=num_hist, wacc_tax_row=wacc_tax_row, currency=currency)
    _build_dcf(
        wb,
        company,
        terminal_growth_override=terminal_growth,
        projection_years=projection_years,
        num_hist=num_hist,
        latest_hist_col=latest_hist_col,
        wacc_tax_row=wacc_tax_row,
        wacc_final_row=wacc_final_row,
    )
    _, comps_px_ref = _build_comps_val(wb, company, peers_list, num_hist=num_hist, latest_hist_col=latest_hist_col)
    _build_executive_summary(wb, company, periods, db, comps_px_ref=comps_px_ref)

    named_defs = {
        "SharePrice": "'Data Sheet'!$B$8",
        "DilutedSharesCr": "'Data Sheet'!$B$9",
        "MarketCapCr": "'Data Sheet'!$B$10",
        "LatestCash": f"'Data Sheet'!${latest_hist_col}$44",
        "LatestDebt": f"'Data Sheet'!${latest_hist_col}$36",
        "MarginalTaxRate": f"'WACC'!$C${wacc_tax_row}",
        "FinalWACC": f"'WACC'!$C${wacc_final_row}",
        "DCFIntrinsicValue": "'DCF'!$C$37",
    }
    for n_key, n_ref in named_defs.items():
        wb.defined_names.add(DefinedName(name=n_key, attr_text=n_ref))

    if default_sheet and default_sheet in wb.worksheets:
        wb.remove(default_sheet)

    for ws in wb.worksheets:
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True

    # Pre-evaluate every formula in Python so Protected View / Drive / Mobile render cached <v> values immediately
    cached_map = populate_cached_map(wb)
    wb.calculation.calcMode = "auto"
    wb.calculation.fullCalcOnLoad = True

    buf = io.BytesIO()
    wb.save(buf)
    patched_bytes = inject_cached_values_into_xlsx(buf.getvalue(), cached_map)
    return io.BytesIO(patched_bytes)
