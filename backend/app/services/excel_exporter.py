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
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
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

NUM_FMT_INR = '"₹" #,##0.00;("₹" #,##0.00);"-"'
NUM_FMT_USD = '"$" #,##0.00;("$" #,##0.00);"-"'
NUM_FMT_ACCOUNTING = '_(* #,##0.00_);_(* (#,##0.00);_(* "-"??_);_(@_)'
NUM_FMT_PERCENTAGE = "0.00%"
NUM_FMT_MULTIPLE = '0.00"x"'
NUM_FMT_INTEGER = "#,##0"
NUM_FMT_FACTOR = "0.0000"
NUM_FMT_DATE = "dd-mmm-yyyy"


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
    projection_years: int = 10,
) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab 6: Assumptions — 3-Phase 10Y Forecast Drivers (Y1-Y5 Inputs + Y6-Y10 Linear Fade + Steady Target)."""
    ws = wb.create_sheet(title="Assumptions")
    ws.views.sheetView[0].showGridLines = True

    horizon = max(5, min(10, int(projection_years or 10)))
    is_bank = _is_bank_or_nbfc(company)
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
    ws["A2"].value = "YELLOW fill = Key Assumptions (Blue inputs Y1-Y5); Y6-Y10 (Black formulas) fade linearly toward Phase-3 Steady-State Target."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    headers = ["Driver / Assumption Parameter", "Benchmark / Unit"] + proj_lbls + ["Fade Target (Yr 10)", "Rationale / Analytical Driver"]
    for ci, h_txt in enumerate(headers, start=1):
        c = ws.cell(row=5, column=ci, value=h_txt)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL if ci <= 7 or ci >= target_col else DEEP_NAVY_FILL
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

    phase1_years = min(5, horizon)
    fade_years = max(0, horizon - 5)

    def _make_row_vals(r_i: int, p1_vals: List[float], fade_tgt: float):
        vals: List[Any] = list(p1_vals)
        if fade_years > 0:
            for k in range(1, fade_years + 1):
                vals.append(f"=G{r_i}+(${target_col_l}{r_i}-G{r_i})*({k}/{fade_years})")
        return vals

    # Default nominal GDP fade target 5.0% (or scaled when g override explicitly low)
    rev_fade_tgt = round(min(g, 0.05) if fcf_growth_override is None and g < 0.05 else 0.05, 4)

    rows_def = [
        ("Revenue / Sales Growth Rate %", "% YoY", [round(g * max(0.75, 1.0 - 0.05 * i), 4) for i in range(phase1_years)], rev_fade_tgt, NUM_FMT_PERCENTAGE, 6, True, "Y1-Y5 historical CAGR taper; Y6-Y10 fades linearly toward nominal GDP steady-state target."),
        ("EBITDA Margin %", "% of Sales", [ebitda_m] * phase1_years, ebitda_m, NUM_FMT_PERCENTAGE, 7, True, "Calibrated to trailing 5Y average EBITDA margin from HistoricalFS."),
        ("D&A as % of Sales", "% of Sales", [da_pct] * phase1_years, da_pct, NUM_FMT_PERCENTAGE, 8, False, "Aligned with company historical depreciation cadence."),
        ("Other Income as % of Sales", "% of Sales", [oi_pct] * phase1_years, oi_pct, NUM_FMT_PERCENTAGE, 9, False, "Aligned with historical non-operating / treasury income ratio."),
        ("Interest Expense as % of Sales", "% of Sales", [int_pct] * phase1_years, int_pct, NUM_FMT_PERCENTAGE, 10, False, "Calibrated to trailing finance cost burden as % of sales."),
        ("Effective Corporate Tax Rate %", "% of EBT", [eff_tax] * phase1_years, eff_tax, NUM_FMT_PERCENTAGE, 11, False, "Trailing effective corporate tax rate on Profit Before Tax."),
        ("Capital Expenditures (CapEx) % Sales", "% of Sales", [capex_pct] * phase1_years, capex_pct, NUM_FMT_PERCENTAGE, 12, True, "Reinvestment rate based on historical CapEx intensity."),
        ("Net Working Capital (NWC) % Sales", "% of Sales", [nwc_pct] * phase1_years, nwc_pct, NUM_FMT_PERCENTAGE, 13, True, "Incremental NWC requirement as % of incremental annual revenue."),
    ]
    if is_bank:
        roe_ratios = [
            max(0.05, min(0.30, ap["net_income"] / ap["total_equity"]))
            for ap in annual_list[-5:]
            if ap.get("total_equity") and ap["total_equity"] > 0 and ap.get("net_income") is not None
        ]
        bank_roe = round(sum(roe_ratios) / len(roe_ratios), 4) if roe_ratios else 0.165
        rows_def.extend([
            ("Bank Return on Equity (ROE) %", "% Equity", [bank_roe] * phase1_years, max(0.11, round(bank_roe * 0.90, 4)), NUM_FMT_PERCENTAGE, 14, True, "Trailing average ROE driving Bank Excess Return & P/B-ROE model."),
            ("Bank Earnings Retention Ratio %", "% PAT", [0.78] * phase1_years, 0.72, NUM_FMT_PERCENTAGE, 15, False, "Portion of net profit reinvested into Tier-1 Book Equity."),
        ])

    for lbl, unit, p1_vals, f_tgt, fmt, r_i, is_key, why in rows_def:
        ws.row_dimensions[r_i].height = 22
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=True)
        ws.cell(row=r_i, column=2, value=unit).font = MUTED_LABEL_FONT
        row_vals = _make_row_vals(r_i, p1_vals, f_tgt)
        for i, v in enumerate(row_vals):
            is_f = isinstance(v, str) and v.startswith("=")
            fill_use = None if is_f else (YELLOW_INPUT_FILL if is_key else None)
            font_use = BLACK_FORMULA_FONT if is_f else BLUE_INPUT_BOLD
            format_cell(ws.cell(row=r_i, column=3 + i), v, fmt, font_use, fill=fill_use)
        format_cell(ws.cell(row=r_i, column=target_col), f_tgt, fmt, BLUE_INPUT_BOLD, fill=YELLOW_INPUT_FILL if is_key else ACCENT_FILL)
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
            format_cell(ws.cell(row=i, column=11), f"=J{i}/(1+(1-G{i})*H{i})", NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD if inc_flag == 1 else num_font, fill=row_fill)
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
        format_cell(ws.cell(row=6, column=11), "=J6/(1+(1-G6)*H6)", NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD)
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
        ("Cost of Equity (Ke = Rf + Beta_L * ERP)", f"=C{rf_row}+C{betal_row}*C{erp_row}", NUM_FMT_PERCENTAGE, "CAPM expected equity return", False),
        ("Equity Risk Spread (Ke - Rf) >= 4.0pp Check", f"=C{ke_row}-C{rf_row}", NUM_FMT_PERCENTAGE, f'=IF((C{ke_row}-C{rf_row})<0.04, "WARNING: Ke - Rf spread < 4.0pp (thin equity premium)", "OK: Adequate equity spread (>= 4.0pp)")', False),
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
    ctrl_rows = [
        (5, "Valuation Date (As-Of Export Date)", val_dt, NUM_FMT_DATE, True, True, "WARNING: Balance sheet Net Debt/Cash/Investments/NCI are as of latest FY BS date."),
        (6, "Upcoming Fiscal Year-End (FYE)", fye_dt, NUM_FMT_DATE, True, False, f"FY{latest_fy_int+1} fiscal close ({'Mar-31' if is_inr else 'Dec-31'})"),
        (7, "First-Year Stub Period Factor ((FYE - ValDate)/365)", "=MAX(0, MIN(1, (C6-C5)/365))", NUM_FMT_FACTOR, False, False, "Scales Year 1 cash flow; discounted at stub/2"),
        (8, "Terminal Value Method Selector", "Excess Return" if is_bank else "Gordon Growth", "@", True, True, "Select 'Gordon Growth', 'Value Driver', or 'Exit Multiple'"),
        (9, "Perpetual Terminal Growth Rate (g)", g_term, NUM_FMT_PERCENTAGE, True, True, "Long-run sustainable nominal GDP / sector growth rate"),
        (10, "Steady-State RONIC (for Value-Driver TV)", '=IFERROR(AVERAGEIF(\'Intrinsic Growth\'!B12:F12,"<>0"), 0.15)', NUM_FMT_PERCENTAGE, False, True, "Return on New Invested Capital (default: Historical Avg ROIC)"),
        (11, "Terminal Exit Multiple (EV / EBITDA)", f"=IFERROR('Comps_Val'!M{comps_med_row}, 18.0)", NUM_FMT_MULTIPLE, False, True, "Core peer median EV/EBITDA multiple"),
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
                format_cell(ws.cell(row=rr, column=3 + gi), f_sens, acct_fmt, BLACK_FORMULA_BOLD if (rr == 66 and gi == 2) else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if (rr == 66 and gi == 2) else None)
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

    nwc_formulas = []
    for i in range(horizon):
        prev_sales_col = latest_hist_col if i == 0 else cols_forecast[i - 1]
        curr_sales_col = cols_forecast[i]
        ac = get_column_letter(3 + i)
        nwc_formulas.append(f"=(Forecast!{curr_sales_col}5-Forecast!{prev_sales_col}5)*Assumptions!{ac}13")

    fcff_rows = [
        (15, "Operating Profit (EBIT)", "Link: Forecast EBIT", [f"=Forecast!{fc}10" for fc in cols_forecast], acct_fmt, True),
        (16, "(-) Cash Taxes on EBIT", "Formula: EBIT * Tax", [f"={cp}15*WACC!$C${wacc_tax_row}" for cp in cols_proj], acct_fmt, False),
        (17, "NOPAT (EBIT * (1 - T))", "Formula: EBIT - Tax", [f"={cp}15-{cp}16" for cp in cols_proj], acct_fmt, True),
        (18, "(+) Depreciation & Amortization (D&A)", "Link: Forecast D&A", [f"=Forecast!{fc}9" for fc in cols_forecast], acct_fmt, False),
        (19, "(-) Capital Expenditures (CapEx)", "Link: CapEx % Sales", [f"=Forecast!{fc}5*Assumptions!{get_column_letter(3+i)}12" for i, fc in enumerate(cols_forecast)], acct_fmt, False),
        (20, "(-) Investment in Net Working Capital (dNWC)", "Formula: dSales * NWC%", nwc_formulas, acct_fmt, False),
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
        (32, "Exit Multiple Terminal Value (EV / EBITDA)", f"=Forecast!{last_fc_col}7*$C$11", acct_fmt, False, f"Terminal FY{latest_fy_int+horizon}E EBITDA * Exit Multiple"),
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
            format_cell(c, f_sens, acct_fmt, BLACK_FORMULA_BOLD if is_center else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if is_center else None)

    autofit_columns(ws, min_col=1, max_col=max(8, 2 + horizon))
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
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, str, int, int, int]:
    """
    Tab 12: Comps_Val — Core/Excluded Peer Multiples w/ Include (1/0), Reason & Helper Cols,
    QUARTILE(helper, 3/1) Stats, Full-Claims Implied Valuation & Football Field Chart.
    """
    ws = wb.create_sheet(title="Comps_Val")
    ws.views.sheetView[0].showGridLines = True

    is_bank = _is_bank_or_nbfc(company)
    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    scale = 1e7 if is_inr else 1.0
    curr_unit = "₹ Cr" if is_inr else currency
    px_unit = "₹" if is_inr else "$"
    acct_fmt = _acct_fmt(currency)
    clean_sym = company.symbol or company.ticker or ""
    latest_hist_col = latest_hist_col or get_column_letter(2 + num_hist)

    ws.merge_cells("A1:Q1")
    ws["A1"].value = "SECTOR COMPARABLE MULTIPLES & VALUATION FOOTBALL FIELD"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:Q2")
    ws["A2"].value = "Core Peer filtering via WACC Include (1/0) helper columns, QUARTILE stats, and Football Field chart."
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

            format_cell(ws.cell(row=i, column=5), pr, acct_fmt, inp_font, fill=row_fill)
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

    # 2. Implied Target Valuation
    q75_row = end_peer_row + 2
    med_row = end_peer_row + 4
    q25_row = end_peer_row + 5
    val_start = end_peer_row + 8
    ws.cell(row=val_start - 1, column=1, value="2. IMPLIED VALUATION TARGET FOR TARGET COMPANY").font = SECTION_LABEL_FONT
    for ci, h in enumerate(["Valuation Multiple Metric", "Peer Median Multiple", f"Target LTM Metric ({curr_unit})", "Implied Enterprise Value", f"Less: Net Claims ({curr_unit})", f"Implied Share Price ({px_unit})", "Upside / (Downside) %"], start=1):
        c = ws.cell(row=val_start, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci == 1 else "center", vertical="center")

    claims_ref = "=(IF(ISNUMBER('DCF'!C44),'DCF'!C44,0)+IF(ISNUMBER('DCF'!C45),'DCF'!C45,0)+IF(ISNUMBER('DCF'!C46),'DCF'!C46,0)-IF(ISNUMBER('DCF'!C42),'DCF'!C42,0)-IF(ISNUMBER('DCF'!C43),'DCF'!C43,0))"
    r_rev, r_eb, r_pe = val_start + 1, val_start + 2, val_start + 3
    if is_bank:
        imp_rows = [
            ("P/B Ratio Multiple Approach", f"=O{med_row}", f"='HistoricalFS'!{latest_hist_col}30", None, None, f'=IF(AND(ISNUMBER(B{r_rev}),ISNUMBER(C{r_rev}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (B{r_rev}*C{r_rev})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_rev}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_rev}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")'),
            ("P/E Ratio Multiple Approach", f"=N{med_row}", f"='HistoricalFS'!{latest_hist_col}22", None, None, f'=IF(AND(ISNUMBER(B{r_eb}),ISNUMBER(C{r_eb}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (B{r_eb}*C{r_eb})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_eb}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_eb}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")'),
            ("Justified P/B (Gordon ROE-g / Ke-g)", "='DCF'!C32", "='DCF'!C41", None, None, "='DCF'!C55", f'=IF(AND(ISNUMBER(F{r_pe}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_pe}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")'),
        ]
    else:
        imp_rows = [
            ("EV / Revenue Multiple Approach", f"=L{med_row}", f"='HistoricalFS'!{latest_hist_col}6", f'=IF(AND(ISNUMBER(B{r_rev}),ISNUMBER(C{r_rev})), B{r_rev}*C{r_rev}, "")', claims_ref, f'=IF(AND(ISNUMBER(D{r_rev}),ISNUMBER(E{r_rev}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (D{r_rev}-E{r_rev})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_rev}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_rev}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")'),
            ("EV / EBITDA Multiple Approach", f"=M{med_row}", f"='HistoricalFS'!{latest_hist_col}12", f'=IF(AND(ISNUMBER(B{r_eb}),ISNUMBER(C{r_eb})), B{r_eb}*C{r_eb}, "")', claims_ref, f'=IF(AND(ISNUMBER(D{r_eb}),ISNUMBER(E{r_eb}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (D{r_eb}-E{r_eb})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_eb}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_eb}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")'),
            ("P/E Ratio Multiple Approach", f"=N{med_row}", f"='HistoricalFS'!{latest_hist_col}22", None, None, f'=IF(AND(ISNUMBER(B{r_pe}),ISNUMBER(C{r_pe}),ISNUMBER(\'Data Sheet\'!$B$9),\'Data Sheet\'!$B$9>0), (B{r_pe}*C{r_pe})/\'Data Sheet\'!$B$9, "")', f'=IF(AND(ISNUMBER(F{r_pe}),ISNUMBER(\'Data Sheet\'!$B$8),\'Data Sheet\'!$B$8>0), (F{r_pe}-\'Data Sheet\'!$B$8)/\'Data Sheet\'!$B$8, "")'),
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

    # 3. Football Field Summary & Chart (DCF Low=C68 < Base=C49 < High=G64)
    ff_start = val_start + 6
    ws.cell(row=ff_start - 1, column=1, value=f"3. VALUATION FOOTBALL FIELD SUMMARY ({px_unit} per Share)").font = SECTION_LABEL_FONT
    for ci, h in enumerate(["Valuation Methodology", "Low (Discount High / Min)", "Midpoint (Base)", "High (Discount Low / Max)"], start=1):
        c = ws.cell(row=ff_start, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci == 1 else "center", vertical="center")

    ff_rows = [
        ("Current Market Share Price", "='Data Sheet'!$B$8", "='Data Sheet'!$B$8", "='Data Sheet'!$B$8"),
        ("Comps Multiples Range", f'=IFERROR(MIN(F{r_rev}:F{r_pe}), "")', f"=F{comps_summary_row}", f'=IFERROR(MAX(F{r_rev}:F{r_pe}), "")'),
        ("Bank Excess Return Range" if is_bank else "DCF Discount-Rate Sensitivity Range", "='DCF'!C68", "='DCF'!C49", "='DCF'!G64"),
        ("Reference Band (+/- 20% Current Price)", '=IF(ISNUMBER(\'Data Sheet\'!$B$8), \'Data Sheet\'!$B$8*0.80, "")', "='Data Sheet'!$B$8", '=IF(ISNUMBER(\'Data Sheet\'!$B$8), \'Data Sheet\'!$B$8*1.20, "")'),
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

    autofit_columns(ws, min_col=1, max_col=23)
    return ws, f"'Comps_Val'!F{comps_summary_row}", med_row, q25_row, q75_row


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
    4-Pillar Risk Scorecard, Quant Verdict, Shareholding Summary, & Chart.
    """
    ws = wb.create_sheet(title="Executive Summary", index=0)
    ws.views.sheetView[0].showGridLines = True

    is_bank = _is_bank_or_nbfc(company)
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
        ("Excess Return Fair Value / Share" if is_bank else "DCF Intrinsic Fair Value / Share", "='DCF'!C49", acct_fmt, True),
        ("Comps Median Implied Share Price", f"={comps_px_ref}" if not str(comps_px_ref).startswith("=") else comps_px_ref, acct_fmt, True),
        ("Current Trading Market Price", "='Data Sheet'!$B$8", acct_fmt, False),
        ("Implied Upside / (Downside) %", "='DCF'!C51", NUM_FMT_PERCENTAGE, True),
        ("Institutional Valuation Stance", "='DCF'!C52", "@", True),
        ("Market-implied sustainable ROE (at current Ke)" if is_bank else "Market-implied 10-year sales CAGR at current WACC", f"={rev_dcf_cagr_ref}" if not str(rev_dcf_cagr_ref).startswith("=") else rev_dcf_cagr_ref, NUM_FMT_PERCENTAGE, True),
    ]
    for idx, (lbl, val, fmt, is_b) in enumerate(val_summary, start=13):
        style_row_header(ws.cell(row=idx, column=1), lbl, is_bold=is_b)
        format_cell(ws.cell(row=idx, column=2), val, fmt, GREEN_LINK_BOLD if is_b else GREEN_LINK_FONT, fill=YELLOW_INPUT_FILL if idx == 21 else (HIGHLIGHT_FILL if idx in (16, 17, 19) else None))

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

    # 6. Valuation Benchmark Comparison & Bar Chart (Cols E:F, dynamic sensitivity & base links)
    ws.cell(row=4, column=5, value="Valuation Metric").font = HEADER_FONT
    ws.cell(row=4, column=5).fill = NAVY_FILL
    ws.cell(row=4, column=6, value=f"Price ({px_lbl})").font = HEADER_FONT
    ws.cell(row=4, column=6).fill = NAVY_FILL

    chart_rows = [
        ("Current Price", "='Data Sheet'!$B$8"),
        ("Comps Median", f"={comps_px_ref}" if not str(comps_px_ref).startswith("=") else comps_px_ref),
        ("Discount-rate Low (High WACC)", f"={sens_bear_ref}" if not str(sens_bear_ref).startswith("=") else sens_bear_ref),
        ("DCF Base Fair Value", f"={sens_base_ref}" if not str(sens_base_ref).startswith("=") else sens_base_ref),
        ("Discount-rate High (Low WACC)", f"={sens_bull_ref}" if not str(sens_bull_ref).startswith("=") else sens_bull_ref),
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
    projection_years: int = 10,
    valuation_date_override: Optional[dt.date] = None,
) -> io.BytesIO:
    """
    Builds the complete 12-Tab Wall Street Investment Banking Financial Model (.xlsx):
    1. Executive Summary
    2. Data Sheet
    3. HistoricalFS
    4. Common Size
    5. Ratio Analysis
    6. Assumptions
    7. Forecast
    8. WACC
    9. Intrinsic Growth
    10. DCF (10Y 3-Phase FCFF or Bank Excess Return)
    11. Reverse DCF
    12. Comps_Val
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

    # Build 12 tabs cleanly
    _, latest_hist_col = _build_data_sheet(wb, company, annual_list, quarterly_list, quote)
    _build_historical_fs(wb, annual_list, currency)
    _build_common_size(wb, num_years=num_hist)
    _build_ratio_analysis(wb, num_years=num_hist)
    _build_assumptions(wb, company, annual_list, fcf_growth_override=fcf_growth, projection_years=horizon)
    _build_forecast(wb, num_hist=num_hist, latest_hist_col=latest_hist_col, projection_years=horizon, latest_fy=latest_fy, currency=currency)
    _, wacc_tax_row, wacc_final_row, _, wacc_ke_row = _build_wacc(wb, company, peers_list, quote=quote, wacc_override=wacc, latest_hist_col=latest_hist_col)
    _build_intrinsic_growth(wb, num_hist=num_hist, wacc_tax_row=wacc_tax_row, currency=currency)
    ws_comps, comps_px_ref, comps_med_row, comps_q25_row, comps_q75_row = _build_comps_val(
        wb, company, peers_list, num_hist=num_hist, latest_hist_col=latest_hist_col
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

    # Order sheets logically: DCF -> Reverse DCF -> Comps_Val
    desired_order = [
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
        "DCFIntrinsicValue": "'DCF'!$C$49",
    }
    for n_key, n_ref in named_defs.items():
        wb.defined_names.add(DefinedName(name=n_key, attr_text=n_ref))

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
