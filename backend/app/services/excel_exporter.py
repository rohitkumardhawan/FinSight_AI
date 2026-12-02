"""
FinSight AI — Institutional 8-Tab Wall Street Investment Banking Financial Model
==============================================================================
Builds an institutional, formula-driven, reconciled Excel workbook (.xlsx):
1. Executive Summary      : Profile, Equity Bridge, Quant Verdict (0-100 + 5 Pillars),
                            4-Pillar Risk Scorecard, Shareholding Summary & Bar Chart.
2. 3-Statement Financials : Market Meta Inputs + 10-12Y Annual P&L, Balance Sheet
                            (with NCI & Balance Check), Cash Flow + Quarterly Results.
3. Common Size            : 10-12Y Common Size P&L (% Sales) & Balance Sheet (% Assets)
                            with blank-safe Averages & Period Change.
4. Ratio Analysis         : 10-12Y Growth, Profitability, Returns (ROE/ROCE/ROIC), Solvency,
                            Working Capital Efficiency, and Cash Quality ratios.
5. Assumptions & Forecast : Editable 5Y Drivers with Analytical Rationale + 15-17Y Timeline
                            (10-12Y Historical + 5Y Projected P&L), zero circularity.
6. WACC & DCF             : CAPM WACC Build + Unlevered FCFF Schedule + Terminal Value +
                            Equity Bridge (with Diluted Shares) + 5x5 Sensitivity Matrix.
7. Comps & Football Field : Complete Peer Multiples (Price, MCap, P/E, EV/EBITDA, EBITDA %,
                            P/B, ROE %), Stats, Implied Target Price & Football Field Chart.
8. Ownership & Verdict    : Shareholding Pattern, Insider Transactions, Top Institutional
                            Holders, and Data-Backed Bull / Bear Thesis.

Standards:
- Navy (#0F172A) headers with bold white text
- Blue (#0000FF) for editable inputs / historical inputs
- Black (#000000) for same-sheet formulas
- Green (#008000) for cross-sheet links
- Accounting number formats (₹ #,##0.00;(₹ #,##0.00);"-" for INR)
- ZERO plain-text labels starting with "="
- Blank (None) instead of 0 for unavailable historical items so averages/ratios stay clean
"""

import io
import logging
import math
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
    """Defends against Excel formula injection or unintended leading '=' in plain text labels."""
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
                val_str = "12,345.67%"  # clean width budget for formula values
            if cell.number_format and ("0.00" in cell.number_format or "%" in cell.number_format):
                val_str += "    "
            if len(val_str) > max_len:
                max_len = len(val_str)
        ws.column_dimensions[col_letter].width = min(56, max(max_len + padding, 13))


def style_row_header(cell, text: str, is_bold: bool = False, is_indent: bool = False):
    clean = str(text or "")
    if clean.startswith("="):
        clean = clean.lstrip("= ")
    cell.value = clean
    cell.font = Font(name="Calibri", size=10, bold=is_bold, color="0F172A")
    cell.alignment = Alignment(horizontal="left", vertical="center", indent=1 if is_indent else 0)


def format_cell(cell, value: Any, num_fmt: str, font: Font, fill=None, border=DATA_BORDER, align="right"):
    cell.value = value
    cell.number_format = num_fmt
    cell.font = font
    if fill:
        cell.fill = fill
    if border:
        cell.border = border
    cell.alignment = Alignment(horizontal=align, vertical="center")


def _extract_periods(periods: List[FinancialPeriod]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Normalizes, deduplicates, repairs accounting identities, and separates annual (up to 12Y)
    and non-empty quarterly periods (last 8 quarters).
    """
    import re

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

        # Normalize key P&L + BS + CF fields consistently
        rev = _finite(m.get("revenue"))
        cogs = _finite(m.get("cost_of_revenue"))
        if cogs is not None and cogs <= 0:
            cogs = None
        gp = _finite(m.get("gross_profit"))
        if cogs is not None and rev is not None:
            gp = rev - cogs
        elif cogs is None:
            gp = None  # Never emit fake Gross Profit when COGS unavailable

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

        # Repair EBIT if raw DB field actually held EBITDA (common on legacy syncs)
        if pbt is not None and ebit is not None and da is not None and da > 0:
            diff_raw = (ebit + (other_inc or 0.0) - (interest or 0.0)) - pbt
            if abs(diff_raw - da) < 5.0 and abs(diff_raw) > 5.0:
                ebit = ebit - da
                if ebitda is None:
                    ebitda = ebit + da

        # Ensure EBITDA = EBIT + D&A consistently so EBITDA - D&A == EBIT to ₹0.00
        if ebit is not None and da is not None:
            ebitda = ebit + da
        elif ebitda is not None and ebit is None and da is not None:
            ebit = ebitda - da
        elif ebitda is None and ebit is not None:
            ebitda = ebit

        # Derive OpEx strictly EXCLUDING D&A so GP - OpEx = EBITDA (or Rev - OpEx = EBITDA)
        opex_excl_da: Optional[float] = None
        if ebitda is not None:
            if gp is not None:
                opex_excl_da = gp - ebitda
            elif rev is not None:
                opex_excl_da = rev - ebitda

        # Reconcile Other Income so EBIT + Other Income - Interest == PBT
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
            if abs(diff_pnl) > 1e5:  # > ₹0.01 Cr (1 paisa Cr scale)
                minority_pnl = diff_pnl

        # Balance Sheet repair & reconciliation
        ta = _finite(m.get("total_assets"))
        eq = _finite(m.get("total_equity"))
        sh_cap = _finite(m.get("share_capital"))
        reserves = _finite(m.get("retained_earnings"))
        if eq is None and (sh_cap is not None or reserves is not None):
            eq = (sh_cap or 0.0) + (reserves or 0.0)

        tl_raw = _finite(m.get("total_liabilities"))
        nci_bs = _finite(m.get("minority_interest"))

        # Fix Screener Total Liabilities == Total Assets bug
        tl = tl_raw
        if ta is not None and eq is not None:
            if tl is None or abs(tl - ta) < max(1e5, 0.01 * abs(ta)):
                tl = max(0.0, ta - eq - (nci_bs or 0.0))
            elif nci_bs is None:
                residual_nci = ta - tl - eq
                if residual_nci > 1e5:
                    nci_bs = residual_nci
            # Final safety guarantee: Assets = Liab + Equity + NCI
            expected_tl = ta - eq - (nci_bs or 0.0)
            if abs(tl - expected_tl) > 1e5 and expected_tl >= 0:
                tl = expected_tl

        debt = _finite(m.get("total_debt"))
        other_liab = _finite(m.get("other_liabilities"))
        if tl is not None:
            if debt is not None:
                other_liab = max(0.0, tl - debt)
            elif other_liab is None:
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

        # Balance Asset components cleanly to Total Assets if ta exists
        known_assets = [x for x in (net_ppe, cwip, inv, rec, invt, cash, other_assets) if x is not None]
        if ta is not None:
            known_excl_other = sum(x for x in (net_ppe, cwip, inv, rec, invt, cash) if x is not None)
            if other_assets is None or abs((known_excl_other + other_assets) - ta) > 1e5:
                rem = ta - known_excl_other
                if rem >= -1e5:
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
            "eps": _finite(m.get("eps")),
            "shares_outstanding": _finite(m.get("shares_outstanding")),
            "dividends_paid": abs(_finite(m.get("dividends_paid"))) if _finite(m.get("dividends_paid")) is not None else None,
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
            "inventory": invt,
            "cash_and_equivalents": cash,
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
            "raw_known_assets_count": len(known_assets),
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
    if len(annual_list) > 12:
        annual_list = annual_list[-12:]
    quarterly_list = [q_map[k][1] for k in sorted(q_map.keys())]
    if len(quarterly_list) > 8:
        quarterly_list = quarterly_list[-8:]

    return annual_list, quarterly_list


def _scaled(val: Optional[float], scale: float) -> Optional[float]:
    if val is None:
        return None
    return round(val / scale, 2)


# =============================================================================
# TAB BUILDERS
# =============================================================================

def _build_three_statement_financials(
    wb,
    company: Company,
    annual_list: List[Dict[str, Any]],
    quarterly_list: List[Dict[str, Any]],
    quote: Dict[str, Any],
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, str, str]:
    """
    Tab 2: 3-Statement Financials — Single Source of Truth (Meta Parameters + Annual 10-12Y
    Reconciled P&L, Balance Sheet with NCI + Balance Check, Cash Flow + Quarterly Results).
    Returns (ws, latest_hist_col, last_col_letter).
    """
    ws = wb.create_sheet(title="3-Statement Financials")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "C15"

    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    scale = 1e7 if is_inr else 1e6
    unit_lbl = "₹ Cr" if is_inr else "$ M"
    sh_unit_lbl = "Cr" if is_inr else "M"
    acct_fmt = _acct_fmt(currency)

    num_years = max(1, len(annual_list))
    max_col_ltr = get_column_letter(max(8, 2 + num_years))

    ws.merge_cells(f"A1:{max_col_ltr}1")
    ws["A1"].value = f"FINSIGHT AI — 3-STATEMENT FINANCIALS ({company.symbol or company.ticker})"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{max_col_ltr}2")
    ws["A2"].value = f"Unified {num_years}Y Historical Annual + Quarterly Financial Model ({unit_lbl}). Blue inputs (#0000FF); Black formulas (#000000)."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    # Resolve Market Meta Parameters cleanly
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

    price_val = round(raw_price, 2) if raw_price is not None else "N/A"
    shares_val = round(raw_shares / scale, 2) if raw_shares is not None else "N/A"
    mcap_val = round(raw_mcap / scale, 2) if raw_mcap is not None else "N/A"

    display_name = resolve_company_display_name(company.symbol or company.ticker, company.company_name)
    meta_rows = [
        ("Company Name", sanitize_text(display_name), "@"),
        ("Ticker Symbol", sanitize_text(company.symbol or company.ticker or "N/A"), "@"),
        ("Reporting Currency", currency, "@"),
        ("Current Share Price", price_val, acct_fmt if isinstance(price_val, (int, float)) else "@"),
        (f"Diluted Shares Outstanding ({sh_unit_lbl})", shares_val, NUM_FMT_ACCOUNTING if isinstance(shares_val, (int, float)) else "@"),
        (f"Market Capitalization ({unit_lbl})", mcap_val, acct_fmt if isinstance(mcap_val, (int, float)) else "@"),
        ("Primary Exchange", sanitize_text(company.exchange or "NSE"), "@"),
        ("Sector", sanitize_text(company.sector or "Equities"), "@"),
    ]
    ws.cell(row=4, column=1, value="MARKET & MODEL PARAMETERS").font = SECTION_LABEL_FONT
    for r_off, (lbl, val, fmt) in enumerate(meta_rows, start=5):
        style_row_header(ws.cell(row=r_off, column=1), lbl, is_bold=True)
        c = ws.cell(row=r_off, column=2, value=val)
        c.font = BLUE_INPUT_BOLD if isinstance(val, (int, float)) else Font(name="Calibri", size=10, bold=True, color="0F172A")
        c.number_format = fmt
        c.alignment = Alignment(horizontal="right" if isinstance(val, (int, float)) else "left", vertical="center")
        c.border = DATA_BORDER

    # Header Row (Row 14)
    ws.cell(row=14, column=1, value=f"Financial Line Item ({unit_lbl})").font = HEADER_FONT
    ws.cell(row=14, column=1).fill = NAVY_FILL
    ws.cell(row=14, column=2, value="Source / Unit").font = HEADER_FONT
    ws.cell(row=14, column=2).fill = NAVY_FILL

    hist_cols: List[str] = []
    for idx, ap in enumerate(annual_list):
        col_i = 3 + idx
        col_l = get_column_letter(col_i)
        hist_cols.append(col_l)
        c = ws.cell(row=14, column=col_i, value=ap.get("fiscal_period") or f"FY{ap.get('fiscal_year')}")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    def _section_banner(r_idx: int, title: str):
        ws.row_dimensions[r_idx].height = 20
        ws.cell(row=r_idx, column=1, value=title).font = HEADER_FONT
        ws.cell(row=r_idx, column=1).fill = SUBHEADER_FILL
        ws.cell(row=r_idx, column=2).fill = SUBHEADER_FILL
        for col_i in range(3, 3 + len(hist_cols)):
            ws.cell(row=r_idx, column=col_i).fill = SUBHEADER_FILL

    # 1. INCOME STATEMENT (Rows 15 to 37)
    _section_banner(15, f"1. ANNUAL INCOME STATEMENT ({unit_lbl})")

    def _write_input_row(r_idx: int, label: str, key: str, source_note: str, fmt: str = acct_fmt, bold: bool = False, indent: bool = False, div_scale: bool = True):
        style_row_header(ws.cell(row=r_idx, column=1), label, is_bold=bold, is_indent=indent)
        ws.cell(row=r_idx, column=2, value=source_note).font = MUTED_LABEL_FONT
        for i, ap in enumerate(annual_list):
            v = ap.get(key)
            val = _scaled(v, scale) if (v is not None and div_scale) else (round(float(v), 2) if v is not None else None)
            format_cell(ws.cell(row=r_idx, column=3 + i), val, fmt, BLUE_INPUT_BOLD if bold else BLUE_INPUT_FONT)

    def _write_formula_row(r_idx: int, label: str, fn, source_note: str, fmt: str = acct_fmt, bold: bool = False, indent: bool = False, highlight: bool = False, total_b: bool = False):
        style_row_header(ws.cell(row=r_idx, column=1), label, is_bold=bold, is_indent=indent)
        ws.cell(row=r_idx, column=2, value=source_note).font = MUTED_LABEL_FONT
        for i, col_l in enumerate(hist_cols):
            prev_l = hist_cols[i - 1] if i > 0 else None
            format_cell(
                ws.cell(row=r_idx, column=3 + i),
                fn(col_l, prev_l, i),
                fmt,
                BLACK_FORMULA_BOLD if bold else BLACK_FORMULA_FONT,
                fill=HIGHLIGHT_FILL if highlight else None,
                border=TOTAL_BORDER if total_b else DATA_BORDER,
            )

    _write_input_row(16, "Revenue / Sales", "revenue", "Reported", bold=True)
    _write_formula_row(17, "YoY Revenue Growth %", lambda c, p, i: "" if p is None else f'=IF(AND(ISNUMBER({p}16),{p}16>0,ISNUMBER({c}16)), ({c}16-{p}16)/{p}16, "")', "Formula: YoY %", NUM_FMT_PERCENTAGE, indent=True)
    _write_input_row(18, "Cost of Goods Sold (COGS)", "cost_of_revenue", "Reported", indent=True)
    _write_formula_row(19, "Gross Profit", lambda c, p, i: f'=IF(AND(ISNUMBER({c}16),ISNUMBER({c}18)), {c}16-{c}18, "")', "Formula: Rev - COGS", bold=True)
    _write_formula_row(20, "Gross Profit Margin %", lambda c, p, i: f'=IF(AND(ISNUMBER({c}19),ISNUMBER({c}16),{c}16>0), {c}19/{c}16, "")', "Formula: GP / Rev", NUM_FMT_PERCENTAGE, indent=True)
    _write_input_row(21, "Operating Expenses (excl. D&A)", "operating_expenses", "Excl. D&A", indent=True)
    _write_formula_row(22, "EBITDA", lambda c, p, i: f'=IF(AND(ISNUMBER({c}19),ISNUMBER({c}21)), {c}19-{c}21, IF(AND(ISNUMBER({c}16),ISNUMBER({c}21)), {c}16-{c}21, ""))', "Formula: GP/Rev - OpEx", bold=True, highlight=True)
    _write_formula_row(23, "EBITDA Margin %", lambda c, p, i: f'=IF(AND(ISNUMBER({c}22),ISNUMBER({c}16),{c}16>0), {c}22/{c}16, "")', "Formula: EBITDA / Rev", NUM_FMT_PERCENTAGE, indent=True)
    _write_input_row(24, "Depreciation & Amortization (D&A)", "depreciation_amortization", "Reported", indent=True)
    _write_formula_row(25, "Operating Profit (EBIT)", lambda c, p, i: f'=IF(AND(ISNUMBER({c}22),ISNUMBER({c}24)), {c}22-{c}24, IF(ISNUMBER({c}22), {c}22, ""))', "Formula: EBITDA - D&A", bold=True)
    _write_formula_row(26, "Operating Profit Margin (OPM %)", lambda c, p, i: f'=IF(AND(ISNUMBER({c}25),ISNUMBER({c}16),{c}16>0), {c}25/{c}16, "")', "Formula: EBIT / Rev", NUM_FMT_PERCENTAGE, indent=True)
    _write_input_row(27, "Other Income", "other_income", "Reported", indent=True)
    _write_input_row(28, "Interest Expense / Finance Costs", "interest_expense", "Reported", indent=True)
    _write_formula_row(29, "Profit Before Tax (EBT)", lambda c, p, i: f'=IF(ISNUMBER({c}25), {c}25+IF(ISNUMBER({c}27),{c}27,0)-IF(ISNUMBER({c}28),{c}28,0), "")', "Formula: EBIT+OI-Int", bold=True)
    _write_input_row(30, "Tax Expense", "tax_expense", "Reported", indent=True)
    _write_formula_row(31, "Effective Tax Rate %", lambda c, p, i: f'=IF(AND(ISNUMBER({c}29),{c}29>0,ISNUMBER({c}30)), {c}30/{c}29, "")', "Formula: Tax / EBT", NUM_FMT_PERCENTAGE, indent=True)
    _write_input_row(32, "(-) Minority Interest & Associates", "minority_pnl", "P&L Reconcile", indent=True)
    _write_formula_row(33, "Net Profit (PAT)", lambda c, p, i: f'=IF(AND(ISNUMBER({c}29),ISNUMBER({c}30)), {c}29-{c}30-IF(ISNUMBER({c}32),{c}32,0), IF(ISNUMBER({c}29), {c}29, ""))', "Formula: EBT-Tax-MI", bold=True, highlight=True, total_b=True)
    _write_formula_row(34, "Net Profit Margin %", lambda c, p, i: f'=IF(AND(ISNUMBER({c}33),ISNUMBER({c}16),{c}16>0), {c}33/{c}16, "")', "Formula: PAT / Rev", NUM_FMT_PERCENTAGE, indent=True)
    _write_input_row(35, f"Diluted EPS ({'₹' if is_inr else '$'})", "eps", "Per Share", div_scale=False)
    _write_input_row(36, f"Diluted Shares ({sh_unit_lbl})", "shares_outstanding", f"{sh_unit_lbl}", fmt=NUM_FMT_ACCOUNTING)
    _write_input_row(37, "Dividends Paid", "dividends_paid", "Cash Div.", indent=True)

    # Fallback: If an annual row has explicit Net Income without EBT (e.g. bank or minimal dataset), preserve PAT cleanly
    for i, ap in enumerate(annual_list):
        if ap.get("profit_before_tax") is None and ap.get("net_income") is not None:
            ws.cell(row=33, column=3 + i).value = _scaled(ap["net_income"], scale)
            ws.cell(row=33, column=3 + i).font = BLUE_INPUT_BOLD

    # 2. BALANCE SHEET (Rows 39 to 59)
    _section_banner(39, f"2. ANNUAL BALANCE SHEET ({unit_lbl})")

    _write_input_row(40, "Equity Share Capital", "share_capital", "Reported", indent=True)
    _write_input_row(41, "Reserves & Surplus", "retained_earnings", "Reported", indent=True)
    # Row 42: Total Stockholders' Equity (sum of share capital + reserves if split exists, else reported total_equity)
    style_row_header(ws.cell(row=42, column=1), "Total Stockholders' Equity", is_bold=True)
    ws.cell(row=42, column=2, value="Equity Base").font = MUTED_LABEL_FONT
    for i, ap in enumerate(annual_list):
        col_l = hist_cols[i]
        c = ws.cell(row=42, column=3 + i)
        if ap.get("share_capital") is not None or ap.get("retained_earnings") is not None:
            format_cell(c, f'=IF(ISNUMBER({col_l}40),{col_l}40,0)+IF(ISNUMBER({col_l}41),{col_l}41,0)', acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)
        else:
            format_cell(c, _scaled(ap.get("total_equity"), scale), acct_fmt, BLUE_INPUT_BOLD, fill=ACCENT_FILL)

    _write_input_row(43, "Non-Controlling Interest (NCI)", "minority_interest", "Minority Int.", indent=True)
    _write_input_row(44, "Total Borrowings (Debt)", "total_debt", "Reported", indent=True)
    _write_input_row(45, "Other Liabilities (Trade & Non-Debt)", "other_liabilities", "Excl. Debt/NCI", indent=True)
    _write_formula_row(46, "Total Liabilities", lambda c, p, i: f'=IF(ISNUMBER({c}44),{c}44+IF(ISNUMBER({c}45),{c}45,0), IF(ISNUMBER({c}45),{c}45,""))', "Formula: Debt+Other", bold=True)
    _write_formula_row(47, "Total Liabilities & Equity", lambda c, p, i: f'=IF(AND(ISNUMBER({c}42),ISNUMBER({c}46)), {c}42+IF(ISNUMBER({c}43),{c}43,0)+{c}46, "")', "Formula: Eq+NCI+Liab", bold=True, highlight=True, total_b=True)

    _write_input_row(49, "Net Block / Fixed Assets (PPE)", "net_ppe", "Reported", indent=True)
    _write_input_row(50, "Capital Work-in-Progress (CWIP)", "cwip", "Reported", indent=True)
    _write_input_row(51, "Investments", "investments", "Reported", indent=True)
    _write_input_row(52, "Trade Receivables", "receivables", "Reported", indent=True)
    _write_input_row(53, "Inventories", "inventory", "Reported", indent=True)
    _write_input_row(54, "Cash & Cash Equivalents", "cash_and_equivalents", "Reported", indent=True)
    _write_input_row(55, "Other Assets (Current & Non-Current)", "other_assets", "Reported", indent=True)
    _write_formula_row(56, "Total Assets", lambda c, p, i: f'=IF(SUM({c}49:{c}55)>0, SUM({c}49:{c}55), "")', "Formula: Sum Assets", bold=True, highlight=True, total_b=True)
    # Fallback when bank / partial Balance Sheet has total_assets directly without sub-components
    for i, ap in enumerate(annual_list):
        if ap.get("total_assets") is not None and ap.get("net_ppe") is None and ap.get("cash_and_equivalents") is None and ap.get("other_assets") is None:
            ws.cell(row=56, column=3 + i).value = _scaled(ap["total_assets"], scale)
            ws.cell(row=56, column=3 + i).font = BLUE_INPUT_BOLD

    _write_input_row(57, "Memo: Current Assets", "current_assets", "Reported CA", indent=True)
    _write_input_row(58, "Memo: Current Liabilities", "current_liabilities", "Reported CL", indent=True)

    style_row_header(ws.cell(row=59, column=1), "Balance Check (Assets vs. Liab + Equity + NCI)", is_bold=True)
    ws.cell(row=59, column=2, value="Reconciliation").font = MUTED_LABEL_FONT
    for i, col_l in enumerate(hist_cols):
        c = ws.cell(row=59, column=3 + i)
        c.value = f'=IF(AND(ISNUMBER({col_l}56),ISNUMBER({col_l}47)), IF(ABS({col_l}56-{col_l}47)<1, "OK", "CHECK"), "")'
        c.font = Font(name="Calibri", size=10, bold=True, color="008000")
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = DATA_BORDER

    # 3. CASH FLOW STATEMENT (Rows 61 to 67)
    _section_banner(61, f"3. ANNUAL CASH FLOW STATEMENT ({unit_lbl})")
    _write_input_row(62, "Cash from Operating Activities (CFO)", "operating_cash_flow", "Reported", bold=True)
    _write_input_row(63, "Capital Expenditures (CapEx)", "capital_expenditure", "Abs Outflow", indent=True)
    _write_input_row(64, "Cash from Investing Activities (CFI)", "investing_cash_flow", "Reported", indent=True)
    _write_input_row(65, "Cash from Financing Activities (CFF)", "financing_cash_flow", "Reported", indent=True)
    _write_formula_row(66, "Free Cash Flow (FCF = CFO - CapEx)", lambda c, p, i: f'=IF(AND(ISNUMBER({c}62),ISNUMBER({c}63)), {c}62-ABS({c}63), IF(ISNUMBER({c}62), {c}62, ""))', "Formula: CFO-CapEx", bold=True, highlight=True, total_b=True)
    _write_formula_row(67, "Cash Conversion (CFO / EBITDA %)", lambda c, p, i: f'=IF(AND(ISNUMBER({c}62),ISNUMBER({c}22),{c}22<>0), {c}62/{c}22, "")', "Formula: CFO/EBITDA", NUM_FMT_PERCENTAGE, indent=True)

    # 4. QUARTERLY FINANCIAL RESULTS (Rows 69 to 76)
    _section_banner(69, f"4. QUARTERLY FINANCIAL RESULTS (Last {len(quarterly_list) or 0} Non-Empty Quarters, {unit_lbl})")
    if quarterly_list:
        ws.cell(row=70, column=1, value="Quarterly Metric").font = HEADER_FONT
        ws.cell(row=70, column=1).fill = NAVY_FILL
        ws.cell(row=70, column=2, value="Basis").font = HEADER_FONT
        ws.cell(row=70, column=2).fill = NAVY_FILL
        q_cols = [get_column_letter(3 + i) for i in range(len(quarterly_list))]
        for i, q in enumerate(quarterly_list):
            c = ws.cell(row=70, column=3 + i, value=q.get("fiscal_period") or f"Q{i+1}")
            c.font = HEADER_FONT
            c.fill = NAVY_FILL
            c.alignment = Alignment(horizontal="center", vertical="center")

        q_specs = [
            (71, "Quarterly Revenue / Sales", "revenue", "Reported", True, acct_fmt, True),
            (72, "QoQ Revenue Growth %", None, "Formula: QoQ %", False, NUM_FMT_PERCENTAGE, False),
            (73, "Quarterly Operating Profit (EBIT)", "operating_income", "Reported", True, acct_fmt, False),
            (74, "Quarterly Operating Margin (OPM %)", None, "Formula: EBIT/Rev", False, NUM_FMT_PERCENTAGE, False),
            (75, "Quarterly Net Profit (PAT)", "net_income", "Reported", True, acct_fmt, True),
            (76, f"Quarterly Diluted EPS ({'₹' if is_inr else '$'})", "eps", "Per Share", False, acct_fmt, False),
        ]
        for r_idx, lbl, key, basis, div_s, fmt, is_b in q_specs:
            style_row_header(ws.cell(row=r_idx, column=1), lbl, is_bold=is_b, is_indent=(not is_b))
            ws.cell(row=r_idx, column=2, value=basis).font = MUTED_LABEL_FONT
            for i, col_l in enumerate(q_cols):
                if key is not None:
                    v = quarterly_list[i].get(key)
                    val = _scaled(v, scale) if (v is not None and div_s) else (round(float(v), 2) if v is not None else None)
                    format_cell(ws.cell(row=r_idx, column=3 + i), val, fmt, BLUE_INPUT_BOLD if is_b else BLUE_INPUT_FONT)
                elif r_idx == 72:
                    prev_l = q_cols[i - 1] if i > 0 else None
                    f_str = "" if prev_l is None else f'=IF(AND(ISNUMBER({prev_l}71),{prev_l}71>0,ISNUMBER({col_l}71)), ({col_l}71-{prev_l}71)/{prev_l}71, "")'
                    format_cell(ws.cell(row=r_idx, column=3 + i), f_str, fmt, BLACK_FORMULA_FONT)
                elif r_idx == 74:
                    f_str = f'=IF(AND(ISNUMBER({col_l}73),ISNUMBER({col_l}71),{col_l}71>0), {col_l}73/{col_l}71, "")'
                    format_cell(ws.cell(row=r_idx, column=3 + i), f_str, fmt, BLACK_FORMULA_FONT)
    else:
        ws.cell(row=70, column=1, value="Quarterly figures not reported for this period").font = MUTED_LABEL_FONT

    # Identify latest annual column with populated financials
    latest_hist_col = hist_cols[-1]
    for i in range(len(annual_list) - 1, -1, -1):
        ap = annual_list[i]
        if any(ap.get(k) is not None for k in ("revenue", "total_assets", "cash_and_equivalents", "total_debt")):
            latest_hist_col = hist_cols[i]
            break

    autofit_columns(ws, min_col=1, max_col=max(10, 3 + len(hist_cols)))
    return ws, latest_hist_col, hist_cols[-1]


def _build_common_size(wb, annual_list: List[Dict[str, Any]], currency: str) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab 3: Common Size — 10-12Y Common Size Income Statement & Balance Sheet with Averages."""
    ws = wb.create_sheet(title="Common Size")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "C5"

    num_years = max(1, len(annual_list))
    hist_cols = [get_column_letter(3 + i) for i in range(num_years)]
    start_c, end_c = hist_cols[0], hist_cols[-1]
    avg_col = get_column_letter(3 + num_years)
    chg_col = get_column_letter(4 + num_years)

    ws.merge_cells(f"A1:{chg_col}1")
    ws["A1"].value = "COMMON-SIZE FINANCIAL STATEMENTS (% OF REVENUE & TOTAL ASSETS)"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{chg_col}2")
    ws["A2"].value = "Evaluates historical cost structure & balance sheet mix. Blank years excluded from Historical Average."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value="Line Item (%)").font = HEADER_FONT
    ws.cell(row=4, column=1).fill = NAVY_FILL
    ws.cell(row=4, column=2, value="Base Denominator").font = HEADER_FONT
    ws.cell(row=4, column=2).fill = NAVY_FILL
    for i, col_l in enumerate(hist_cols):
        c = ws.cell(row=4, column=3 + i, value=f"='3-Statement Financials'!{col_l}14")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")
    for c_i, hdr in [(3 + num_years, f"{num_years}Y Average"), (4 + num_years, f"{num_years}Y Change (pp)")]:
        c = ws.cell(row=4, column=c_i, value=hdr)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    def _cs_section(r_idx: int, title: str):
        ws.cell(row=r_idx, column=1, value=title).font = HEADER_FONT
        ws.cell(row=r_idx, column=1).fill = SUBHEADER_FILL
        ws.cell(row=r_idx, column=2).fill = SUBHEADER_FILL
        for ci in range(3, 5 + num_years):
            ws.cell(row=r_idx, column=ci).fill = SUBHEADER_FILL

    _cs_section(5, "COMMON-SIZE INCOME STATEMENT (% OF REVENUE)")
    cs_is = [
        ("Revenue / Sales", 16, 6, True),
        ("Cost of Goods Sold (COGS)", 18, 7, False),
        ("Gross Profit Margin", 19, 8, True),
        ("Operating Expenses (excl. D&A)", 21, 9, False),
        ("EBITDA Margin", 22, 10, True),
        ("Depreciation & Amortization", 24, 11, False),
        ("Operating Profit (EBIT) Margin", 25, 12, True),
        ("Other Income % Sales", 27, 13, False),
        ("Interest Expense % Sales", 28, 14, False),
        ("Profit Before Tax (EBT) Margin", 29, 15, True),
        ("Tax Expense % Sales", 30, 16, False),
        ("Net Profit Margin", 33, 17, True),
    ]
    for lbl, src_row, t_row, is_b in cs_is:
        style_row_header(ws.cell(row=t_row, column=1), lbl, is_bold=is_b)
        ws.cell(row=t_row, column=2, value="% Revenue").font = MUTED_LABEL_FONT
        for i, col_l in enumerate(hist_cols):
            f_str = f'=IF(AND(ISNUMBER(\'3-Statement Financials\'!{col_l}{src_row}),ISNUMBER(\'3-Statement Financials\'!{col_l}$16),\'3-Statement Financials\'!{col_l}$16>0), \'3-Statement Financials\'!{col_l}{src_row}/\'3-Statement Financials\'!{col_l}$16, "")'
            format_cell(ws.cell(row=t_row, column=3 + i), f_str, NUM_FMT_PERCENTAGE, GREEN_LINK_BOLD if is_b else GREEN_LINK_FONT)
        format_cell(ws.cell(row=t_row, column=3 + num_years), f'=IFERROR(AVERAGEIF({start_c}{t_row}:{end_c}{t_row}, "<>0"), "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=t_row, column=4 + num_years), f'=IF(AND(ISNUMBER({end_c}{t_row}),ISNUMBER({start_c}{t_row})), {end_c}{t_row}-{start_c}{t_row}, "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_FONT)

    _cs_section(19, "COMMON-SIZE BALANCE SHEET (% OF TOTAL ASSETS)")
    cs_bs = [
        ("Net Block / Fixed Assets (PPE)", 49, 20, False),
        ("Capital Work-in-Progress (CWIP)", 50, 21, False),
        ("Investments", 51, 22, False),
        ("Trade Receivables", 52, 23, False),
        ("Inventories", 53, 24, False),
        ("Cash & Cash Equivalents", 54, 25, False),
        ("Other Assets", 55, 26, False),
    ]
    for lbl, src_row, t_row, is_b in cs_bs:
        style_row_header(ws.cell(row=t_row, column=1), lbl, is_bold=is_b)
        ws.cell(row=t_row, column=2, value="% Assets").font = MUTED_LABEL_FONT
        for i, col_l in enumerate(hist_cols):
            f_str = f'=IF(AND(ISNUMBER(\'3-Statement Financials\'!{col_l}{src_row}),ISNUMBER(\'3-Statement Financials\'!{col_l}$56),\'3-Statement Financials\'!{col_l}$56>0), \'3-Statement Financials\'!{col_l}{src_row}/\'3-Statement Financials\'!{col_l}$56, "")'
            format_cell(ws.cell(row=t_row, column=3 + i), f_str, NUM_FMT_PERCENTAGE, GREEN_LINK_FONT)
        format_cell(ws.cell(row=t_row, column=3 + num_years), f'=IFERROR(AVERAGEIF({start_c}{t_row}:{end_c}{t_row}, "<>0"), "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=t_row, column=4 + num_years), f'=IF(AND(ISNUMBER({end_c}{t_row}),ISNUMBER({start_c}{t_row})), {end_c}{t_row}-{start_c}{t_row}, "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_FONT)

    style_row_header(ws.cell(row=27, column=1), "Total Assets (% Check)", is_bold=True)
    ws.cell(row=27, column=2, value="Sum = 100%").font = MUTED_LABEL_FONT
    for i, col_l in enumerate(hist_cols):
        format_cell(ws.cell(row=27, column=3 + i), f'=IF(ISNUMBER(\'3-Statement Financials\'!{col_l}$56), SUM({col_l}20:{col_l}26), "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=ACCENT_FILL, border=TOTAL_BORDER)
    format_cell(ws.cell(row=27, column=3 + num_years), f'=IFERROR(AVERAGEIF({start_c}27:{end_c}27, "<>0"), "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=ACCENT_FILL, border=TOTAL_BORDER)

    # Funding Side (% Total Assets)
    cs_bs_liab = [
        ("Total Stockholders' Equity % Assets", 42, 29, True),
        ("Non-Controlling Interest % Assets", 43, 30, False),
        ("Total Borrowings (Debt) % Assets", 44, 31, False),
        ("Total Liabilities % Assets", 46, 32, True),
    ]
    for lbl, src_row, t_row, is_b in cs_bs_liab:
        style_row_header(ws.cell(row=t_row, column=1), lbl, is_bold=is_b)
        ws.cell(row=t_row, column=2, value="% Assets").font = MUTED_LABEL_FONT
        for i, col_l in enumerate(hist_cols):
            f_str = f'=IF(AND(ISNUMBER(\'3-Statement Financials\'!{col_l}{src_row}),ISNUMBER(\'3-Statement Financials\'!{col_l}$56),\'3-Statement Financials\'!{col_l}$56>0), \'3-Statement Financials\'!{col_l}{src_row}/\'3-Statement Financials\'!{col_l}$56, "")'
            format_cell(ws.cell(row=t_row, column=3 + i), f_str, NUM_FMT_PERCENTAGE, GREEN_LINK_BOLD if is_b else GREEN_LINK_FONT)
        format_cell(ws.cell(row=t_row, column=3 + num_years), f'=IFERROR(AVERAGEIF({start_c}{t_row}:{end_c}{t_row}, "<>0"), "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=t_row, column=4 + num_years), f'=IF(AND(ISNUMBER({end_c}{t_row}),ISNUMBER({start_c}{t_row})), {end_c}{t_row}-{start_c}{t_row}, "")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_FONT)

    autofit_columns(ws, min_col=1, max_col=5 + num_years)
    return ws


def _build_ratio_analysis(wb, annual_list: List[Dict[str, Any]], tax_ref: str) -> openpyxl.worksheet.worksheet.Worksheet:
    """Tab 4: Ratio Analysis — Linked to 3-Statement Financials, ignoring blank years cleanly."""
    ws = wb.create_sheet(title="Ratio Analysis")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "C5"

    num_years = max(1, len(annual_list))
    hist_cols = [get_column_letter(3 + i) for i in range(num_years)]
    start_c, end_c = hist_cols[0], hist_cols[-1]
    mean_col = get_column_letter(3 + num_years)
    med_col = get_column_letter(4 + num_years)

    ws.merge_cells(f"A1:{med_col}1")
    ws["A1"].value = "MULTI-YEAR INSTITUTIONAL RATIO ANALYSIS"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{med_col}2")
    ws["A2"].value = "Linked to '3-Statement Financials'. Unavailable years stay blank instead of polluting Averages & Medians."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value="Financial Ratio").font = HEADER_FONT
    ws.cell(row=4, column=1).fill = NAVY_FILL
    ws.cell(row=4, column=2, value="Category / Unit").font = HEADER_FONT
    ws.cell(row=4, column=2).fill = NAVY_FILL
    for i, col_l in enumerate(hist_cols):
        c = ws.cell(row=4, column=3 + i, value=f"='3-Statement Financials'!{col_l}14")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")
    for ci, hdr in [(3 + num_years, f"{num_years}Y Mean"), (4 + num_years, f"{num_years}Y Median")]:
        c = ws.cell(row=4, column=ci, value=hdr)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    fs = "'3-Statement Financials'"

    def _yoy(row_idx: int, col_l: str, prev_l: Optional[str]) -> str:
        if prev_l is None:
            return ""
        return f'=IF(AND(ISNUMBER({fs}!{prev_l}{row_idx}),ABS({fs}!{prev_l}{row_idx})>0,ISNUMBER({fs}!{col_l}{row_idx})), ({fs}!{col_l}{row_idx}-{fs}!{prev_l}{row_idx})/ABS({fs}!{prev_l}{row_idx}), "")'

    sections = [
        ("1. GROWTH RATIOS", [
            ("Revenue Growth %", "YoY %", lambda c, p: f"={fs}!{c}17" if p else "", NUM_FMT_PERCENTAGE),
            ("EBITDA Growth %", "YoY %", lambda c, p: _yoy(22, c, p), NUM_FMT_PERCENTAGE),
            ("EBIT Growth %", "YoY %", lambda c, p: _yoy(25, c, p), NUM_FMT_PERCENTAGE),
            ("Net Profit Growth %", "YoY %", lambda c, p: _yoy(33, c, p), NUM_FMT_PERCENTAGE),
        ]),
        ("2. PROFITABILITY & MARGINS", [
            ("Gross Profit Margin %", "% Sales", lambda c, p: f'=IF(ISNUMBER({fs}!{c}20), {fs}!{c}20, "")', NUM_FMT_PERCENTAGE),
            ("EBITDA Margin %", "% Sales", lambda c, p: f'=IF(ISNUMBER({fs}!{c}23), {fs}!{c}23, "")', NUM_FMT_PERCENTAGE),
            ("Operating Margin (OPM %)", "% Sales", lambda c, p: f'=IF(ISNUMBER({fs}!{c}26), {fs}!{c}26, "")', NUM_FMT_PERCENTAGE),
            ("Net Profit Margin %", "% Sales", lambda c, p: f'=IF(ISNUMBER({fs}!{c}34), {fs}!{c}34, "")', NUM_FMT_PERCENTAGE),
        ]),
        ("3. CAPITAL RETURNS (ROE / ROCE / ROIC)", [
            ("Return on Equity (ROE %)", "% Equity", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}33),ISNUMBER({fs}!{c}42),{fs}!{c}42>0), {fs}!{c}33/{fs}!{c}42, "")', NUM_FMT_PERCENTAGE),
            ("Return on Capital Employed (ROCE %)", "% Cap Emp", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}25),ISNUMBER({fs}!{c}42),ISNUMBER({fs}!{c}44)), IF(({fs}!{c}42+{fs}!{c}44)>0, {fs}!{c}25/({fs}!{c}42+{fs}!{c}44), ""), "")', NUM_FMT_PERCENTAGE),
            ("Return on Invested Capital (ROIC %)", "NOPAT / IC", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}25),ISNUMBER({fs}!{c}42),ISNUMBER({fs}!{c}44),ISNUMBER({fs}!{c}54)), IF(({fs}!{c}42+{fs}!{c}44-{fs}!{c}54)>0, ({fs}!{c}25*(1-{tax_ref}))/({fs}!{c}42+{fs}!{c}44-{fs}!{c}54), ""), "")', NUM_FMT_PERCENTAGE),
            ("Return on Assets (ROA %)", "% Assets", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}33),ISNUMBER({fs}!{c}56),{fs}!{c}56>0), {fs}!{c}33/{fs}!{c}56, "")', NUM_FMT_PERCENTAGE),
        ]),
        ("4. SOLVENCY & LIQUIDITY", [
            ("Debt-to-Equity Ratio", "Multiple (x)", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}44),ISNUMBER({fs}!{c}42),{fs}!{c}42>0), {fs}!{c}44/{fs}!{c}42, "")', NUM_FMT_MULTIPLE),
            ("Interest Coverage Ratio", "EBIT / Int", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}25),ISNUMBER({fs}!{c}28),{fs}!{c}28>0), {fs}!{c}25/{fs}!{c}28, "")', NUM_FMT_MULTIPLE),
            ("Current Ratio", "CA / CL", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}57),ISNUMBER({fs}!{c}58),{fs}!{c}58>0), {fs}!{c}57/{fs}!{c}58, "")', NUM_FMT_MULTIPLE),
            ("Net Debt / EBITDA", "Leverage (x)", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}44),ISNUMBER({fs}!{c}54),ISNUMBER({fs}!{c}22),{fs}!{c}22>0), ({fs}!{c}44-{fs}!{c}54)/{fs}!{c}22, "")', NUM_FMT_MULTIPLE),
        ]),
        ("5. WORKING CAPITAL & EFFICIENCY", [
            ("Debtor Turnover", "Sales / Rec", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}16),ISNUMBER({fs}!{c}52),{fs}!{c}52>0), {fs}!{c}16/{fs}!{c}52, "")', NUM_FMT_MULTIPLE),
            ("Debtor Days (DSO)", "Days", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}16),{fs}!{c}16>0,ISNUMBER({fs}!{c}52)), ({fs}!{c}52*365)/{fs}!{c}16, "")', NUM_FMT_INTEGER),
            ("Inventory Turnover", "Sales/COGS / Inv", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}18),ISNUMBER({fs}!{c}53),{fs}!{c}53>0), {fs}!{c}18/{fs}!{c}53, "")', NUM_FMT_MULTIPLE),
            ("Asset Turnover", "Sales / Assets", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}16),ISNUMBER({fs}!{c}56),{fs}!{c}56>0), {fs}!{c}16/{fs}!{c}56, "")', NUM_FMT_MULTIPLE),
        ]),
        ("6. CASH QUALITY & CONVERSION", [
            ("CFO / Sales %", "% Sales", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}62),ISNUMBER({fs}!{c}16),{fs}!{c}16>0), {fs}!{c}62/{fs}!{c}16, "")', NUM_FMT_PERCENTAGE),
            ("CFO / Net Profit", "Cash Conv. (x)", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}62),ISNUMBER({fs}!{c}33),{fs}!{c}33<>0), {fs}!{c}62/{fs}!{c}33, "")', NUM_FMT_MULTIPLE),
            ("FCF / Net Profit", "FCF Conv. (x)", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}66),ISNUMBER({fs}!{c}33),{fs}!{c}33<>0), {fs}!{c}66/{fs}!{c}33, "")', NUM_FMT_MULTIPLE),
            ("CapEx as % of Sales", "% Sales", lambda c, p: f'=IF(AND(ISNUMBER({fs}!{c}63),ISNUMBER({fs}!{c}16),{fs}!{c}16>0), ABS({fs}!{c}63)/{fs}!{c}16, "")', NUM_FMT_PERCENTAGE),
        ]),
    ]

    curr_row = 5
    for sec_title, items in sections:
        ws.cell(row=curr_row, column=1, value=sec_title).font = HEADER_FONT
        ws.cell(row=curr_row, column=1).fill = SUBHEADER_FILL
        ws.cell(row=curr_row, column=2).fill = SUBHEADER_FILL
        for ci in range(3, 5 + num_years):
            ws.cell(row=curr_row, column=ci).fill = SUBHEADER_FILL
        curr_row += 1

        for lbl, unit_note, fn, fmt in items:
            style_row_header(ws.cell(row=curr_row, column=1), lbl)
            ws.cell(row=curr_row, column=2, value=unit_note).font = MUTED_LABEL_FONT
            for i, col_l in enumerate(hist_cols):
                prev_l = hist_cols[i - 1] if i > 0 else None
                f_str = fn(col_l, prev_l)
                format_cell(ws.cell(row=curr_row, column=3 + i), f_str, fmt, BLACK_FORMULA_FONT)
            format_cell(ws.cell(row=curr_row, column=3 + num_years), f'=IFERROR(AVERAGEIF({start_c}{curr_row}:{end_c}{curr_row}, "<>0"), "")', fmt, BLACK_FORMULA_BOLD)
            format_cell(ws.cell(row=curr_row, column=4 + num_years), f'=IFERROR(MEDIAN({start_c}{curr_row}:{end_c}{curr_row}), "")', fmt, BLACK_FORMULA_BOLD)
            curr_row += 1
        curr_row += 1

    autofit_columns(ws, min_col=1, max_col=5 + num_years)
    return ws


def _build_assumptions_and_forecast(
    wb,
    company: Company,
    annual_list: List[Dict[str, Any]],
    latest_hist_col: str,
    fcf_growth_override: Optional[float] = None,
    projection_years: int = 5,
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, int, List[str]]:
    """
    Tab 5: Assumptions & Forecast — Editable 5Y-10Y Drivers with Rationale + 15-17Y P&L Timeline.
    Zero circular references across projected years! Returns (ws, horizon_count, proj_cols).
    """
    ws = wb.create_sheet(title="Assumptions & Forecast")
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "C17"

    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    unit_lbl = "₹ Cr" if is_inr else "$ M"
    acct_fmt = _acct_fmt(currency)

    horizon = max(5, min(10, int(projection_years or 5)))
    num_hist = max(1, len(annual_list))
    latest_fy = annual_list[-1].get("fiscal_year") or 2026 if annual_list else 2026
    proj_labels = [f"FY{str(latest_fy + 1 + i)[-2:]}E" for i in range(horizon)]

    total_cols = 2 + num_hist + horizon
    max_col_ltr = get_column_letter(max(8, total_cols))

    ws.merge_cells(f"A1:{max_col_ltr}1")
    ws["A1"].value = f"ASSUMPTIONS & {num_hist + horizon}-YEAR INTEGRATED FINANCIAL FORECAST ({proj_labels[0]} – {proj_labels[-1]})"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{max_col_ltr}2")
    ws["A2"].value = "Section 1: Editable Forecast Drivers in BLUE font (#0000FF). Section 2: Historical-to-Projected P&L Timeline."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    # Derive historical baseline averages safely
    rev_list = [ap["revenue"] for ap in annual_list if ap.get("revenue") and ap["revenue"] > 0]

    def _hist_ratio(key: str, default_v: float, lo: float = 0.0, hi: float = 0.75, take_abs: bool = False) -> float:
        ratios = []
        for ap in annual_list[-5:]:
            rv = ap.get("revenue")
            val = ap.get(key)
            if rv and rv > 0 and val is not None:
                v = abs(val) if take_abs else val
                ratios.append(v / rv)
        if not ratios:
            return default_v
        return round(max(lo, min(hi, sum(ratios) / len(ratios))), 4)

    if fcf_growth_override is not None:
        g = (fcf_growth_override / 100.0) if abs(fcf_growth_override) > 1.0 else float(fcf_growth_override)
    elif len(rev_list) >= 2 and rev_list[-min(len(rev_list), 6)] > 0:
        span = min(len(rev_list) - 1, 5)
        g_raw = (rev_list[-1] / rev_list[-1 - span]) ** (1.0 / span) - 1.0
        g = round(max(-0.10, min(0.30, g_raw)), 4)
    else:
        g = 0.10

    ebitda_m = _hist_ratio("ebitda", 0.18, lo=0.02, hi=0.75)
    da_pct = _hist_ratio("depreciation_amortization", 0.035, lo=0.0, hi=0.25, take_abs=True)
    oi_pct = _hist_ratio("other_income", 0.015, lo=0.0, hi=0.20)
    int_pct = _hist_ratio("interest_expense", 0.005, lo=0.0, hi=0.25, take_abs=True)
    capex_pct = _hist_ratio("capital_expenditure", 0.045, lo=0.0, hi=0.35, take_abs=True)

    tax_ratios = []
    for ap in annual_list[-5:]:
        pbt, tx = ap.get("profit_before_tax"), ap.get("tax_expense")
        if pbt and pbt > 0 and tx is not None and tx >= 0:
            tax_ratios.append(max(0.0, min(0.45, tx / pbt)))
    eff_tax = round(sum(tax_ratios) / len(tax_ratios), 4) if tax_ratios else (0.2517 if is_inr else 0.21)

    nwc_ratios = []
    for ap in annual_list[-5:]:
        rv, ca, cl = ap.get("revenue"), ap.get("current_assets"), ap.get("current_liabilities")
        if rv and rv > 0 and ca is not None and cl is not None:
            nwc_ratios.append(max(-0.20, min(0.45, (ca - cl) / rv)))
    nwc_pct = round(sum(nwc_ratios) / len(nwc_ratios), 4) if nwc_ratios else 0.08

    # Section 1: Editable Drivers Header (Row 5)
    ws.cell(row=4, column=1, value="1. 5-YEAR+ FORECAST DRIVERS & ANALYTICAL RATIONALE").font = SECTION_LABEL_FONT
    assump_headers = ["Forecast Driver", "Unit / Basis"] + proj_labels + ["Rationale / Why"]
    rationale_col = 3 + horizon
    for ci, h_txt in enumerate(assump_headers, start=1):
        c = ws.cell(row=5, column=ci, value=h_txt)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci in (1, rationale_col) else "center", vertical="center")

    growth_taper = [round(g * max(0.70, 1.0 - 0.05 * i), 4) for i in range(horizon)]
    drivers = [
        ("Revenue / Sales Growth Rate %", "% YoY", growth_taper, NUM_FMT_PERCENTAGE, 6, "Anchored to historical revenue CAGR (or user override) with steady fade toward GDP."),
        ("EBITDA Margin %", "% Sales", [ebitda_m] * horizon, NUM_FMT_PERCENTAGE, 7, "Trailing 5Y median/mean operating leverage baseline from 3-Statement Financials."),
        ("D&A as % of Sales", "% Sales", [da_pct] * horizon, NUM_FMT_PERCENTAGE, 8, "Historical fixed asset depreciation intensity as share of revenue."),
        ("Other Income as % of Sales", "% Sales", [oi_pct] * horizon, NUM_FMT_PERCENTAGE, 9, "Historical treasury & non-operating yield normalized to sales."),
        ("Interest Expense as % of Sales", "% Sales", [int_pct] * horizon, NUM_FMT_PERCENTAGE, 10, "Trailing debt-servicing burden relative to top-line scale."),
        ("Effective Corporate Tax Rate %", "% EBT", [eff_tax] * horizon, NUM_FMT_PERCENTAGE, 11, "Trailing historical effective tax rate converged toward statutory benchmark."),
        ("Capital Expenditures (CapEx) % Sales", "% Sales", [capex_pct] * horizon, NUM_FMT_PERCENTAGE, 12, "Reinvestment capex requirement sustaining capacity growth."),
        ("Net Working Capital (NWC) % Sales", "% Sales", [nwc_pct] * horizon, NUM_FMT_PERCENTAGE, 13, "Incremental receivables/inventory net of payables required per rupee of sales."),
    ]
    for lbl, unit, vals, fmt, r_idx, why in drivers:
        ws.row_dimensions[r_idx].height = 20
        style_row_header(ws.cell(row=r_idx, column=1), lbl, is_bold=True)
        ws.cell(row=r_idx, column=2, value=unit).font = MUTED_LABEL_FONT
        for i, v in enumerate(vals):
            format_cell(ws.cell(row=r_idx, column=3 + i), v, fmt, BLUE_INPUT_BOLD)
        ws.cell(row=r_idx, column=rationale_col, value=why).font = Font(name="Calibri", size=9, italic=True, color="334155")

    # Section 2: Historical + Projected P&L Timeline (Header Row 16)
    ws.cell(row=15, column=1, value=f"2. INTEGRATED P&L FORECAST ({unit_lbl})").font = SECTION_LABEL_FONT
    ws.cell(row=16, column=1, value=f"P&L Line Item ({unit_lbl})").font = HEADER_FONT
    ws.cell(row=16, column=1).fill = NAVY_FILL
    ws.cell(row=16, column=2, value="Driver Ref").font = HEADER_FONT
    ws.cell(row=16, column=2).fill = NAVY_FILL

    hist_cols = [get_column_letter(3 + i) for i in range(num_hist)]
    proj_cols = [get_column_letter(3 + num_hist + i) for i in range(horizon)]

    for i, hc in enumerate(hist_cols):
        c = ws.cell(row=16, column=3 + i, value=f"='3-Statement Financials'!{hc}14")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")
    for i, (pc, plbl) in enumerate(zip(proj_cols, proj_labels)):
        c = ws.cell(row=16, column=3 + num_hist + i, value=plbl)
        c.font = HEADER_FONT
        c.fill = DEEP_NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    fs = "'3-Statement Financials'"
    # Strict non-circular Revenue chain: Year 1 = latest_hist_col17*(1+C6), Year k = prev_proj17*(1+assump_col6)
    style_row_header(ws.cell(row=17, column=1), "Sales / Revenue", is_bold=True)
    ws.cell(row=17, column=2, value="Row 6 Growth").font = MUTED_LABEL_FONT
    for i, hc in enumerate(hist_cols):
        format_cell(ws.cell(row=17, column=3 + i), f"={fs}!{hc}16", acct_fmt, GREEN_LINK_BOLD)
    format_cell(ws.cell(row=17, column=3 + num_hist), f"={latest_hist_col}17*(1+C6)", acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)
    for i in range(1, horizon):
        prev_pc = proj_cols[i - 1]
        a_col = get_column_letter(3 + i)
        format_cell(ws.cell(row=17, column=3 + num_hist + i), f"={prev_pc}17*(1+{a_col}6)", acct_fmt, BLACK_FORMULA_BOLD, fill=ACCENT_FILL)

    timeline_specs = [
        (18, "YoY Sales Growth %", "Row 6", 17, lambda c, i: f"={fs}!{c}17", lambda c, ac: f"={ac}6", NUM_FMT_PERCENTAGE, False),
        (19, "EBITDA", "Row 7", 22, lambda c, i: f"={fs}!{c}22", lambda c, ac: f"={c}17*{ac}7", acct_fmt, True),
        (20, "EBITDA Margin %", "EBITDA/Sales", 23, lambda c, i: f"={fs}!{c}23", lambda c, ac: f"=IF({c}17>0,{c}19/{c}17,0)", NUM_FMT_PERCENTAGE, False),
        (21, "Depreciation & Amortization (D&A)", "Row 8", 24, lambda c, i: f"={fs}!{c}24", lambda c, ac: f"={c}17*{ac}8", acct_fmt, False),
        (22, "Operating Profit (EBIT)", "EBITDA-DA", 25, lambda c, i: f"={fs}!{c}25", lambda c, ac: f"={c}19-{c}21", acct_fmt, True),
        (23, "Other Income", "Row 9", 27, lambda c, i: f"={fs}!{c}27", lambda c, ac: f"={c}17*{ac}9", acct_fmt, False),
        (24, "Interest Expense", "Row 10", 28, lambda c, i: f"={fs}!{c}28", lambda c, ac: f"={c}17*{ac}10", acct_fmt, False),
        (25, "Profit Before Tax (EBT)", "EBIT+OI-Int", 29, lambda c, i: f"={fs}!{c}29", lambda c, ac: f"={c}22+{c}23-{c}24", acct_fmt, True),
        (26, "Tax Expense", "Row 11", 30, lambda c, i: f"={fs}!{c}30", lambda c, ac: f"=IF({c}25>0,{c}25*{ac}11,0)", acct_fmt, False),
        (27, "Net Profit (PAT)", "EBT-Tax", 33, lambda c, i: f"={fs}!{c}33", lambda c, ac: f"={c}25-{c}26", acct_fmt, True),
    ]

    for r_idx, lbl, ref_txt, _, hist_fn, proj_fn, fmt, is_b in timeline_specs:
        style_row_header(ws.cell(row=r_idx, column=1), lbl, is_bold=is_b, is_indent=(not is_b))
        ws.cell(row=r_idx, column=2, value=ref_txt).font = MUTED_LABEL_FONT
        for i, hc in enumerate(hist_cols):
            format_cell(ws.cell(row=r_idx, column=3 + i), hist_fn(hc, i), fmt, GREEN_LINK_BOLD if is_b else GREEN_LINK_FONT)
        for i, pc in enumerate(proj_cols):
            ac = get_column_letter(3 + i)
            format_cell(
                ws.cell(row=r_idx, column=3 + num_hist + i),
                proj_fn(pc, ac),
                fmt,
                BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT,
                fill=HIGHLIGHT_FILL if r_idx == 27 else (ACCENT_FILL if is_b else None),
                border=TOTAL_BORDER if r_idx == 27 else DATA_BORDER,
            )

    autofit_columns(ws, min_col=1, max_col=max(9, 3 + num_hist + horizon))
    return ws, horizon, proj_cols


def _build_wacc_and_dcf(
    wb,
    company: Company,
    peers: List[Dict[str, Any]],
    quote: Dict[str, Any],
    latest_hist_col: str,
    fc_proj_cols: List[str],
    horizon: int,
    wacc_override: Optional[float] = None,
    terminal_growth_override: Optional[float] = None,
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, Dict[str, str]]:
    """
    Tab 6: WACC & DCF — Integrated CAPM WACC Build, Unlevered FCFF Schedule, Terminal Value,
    Equity Bridge (with Diluted Shares), and Closed-Form 5x5 Sensitivity Matrix.
    Returns (ws, dcf_refs).
    """
    ws = wb.create_sheet(title="WACC & DCF")
    ws.views.sheetView[0].showGridLines = True

    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    scale = 1e7 if is_inr else 1e6
    unit_lbl = "₹ Cr" if is_inr else "$ M"
    px_lbl = "₹" if is_inr else "$"
    sh_unit_lbl = "Cr" if is_inr else "M"
    acct_fmt = _acct_fmt(currency)

    max_hdr_col = get_column_letter(max(8, 2 + horizon))
    ws.merge_cells(f"A1:{max_hdr_col}1")
    ws["A1"].value = "COST OF CAPITAL (CAPM WACC) & DISCOUNTED CASH FLOW (DCF) VALUATION"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{max_hdr_col}2")
    ws["A2"].value = f"Bottom-up CAPM WACC + {horizon}Y Unlevered FCFF + Mid-Year Discounting + Equity Bridge + 5x5 Sensitivity Matrix ({unit_lbl})."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    # 1. Peer Unlevered Beta Benchmark (Rows 4..)
    ws.cell(row=4, column=1, value="1. PEER GROUP UNLEVERED BETA BENCHMARK").font = SECTION_LABEL_FONT
    beta_headers = ["Peer Company", "Ticker", f"Debt ({unit_lbl})", f"Market Cap ({unit_lbl})", "Tax Rate %", "D/E Ratio", "Levered Beta", "Unlevered Beta"]
    for ci, h_txt in enumerate(beta_headers, start=1):
        c = ws.cell(row=5, column=ci, value=h_txt)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci <= 2 else "center", vertical="center")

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
            d_v = round(raw_d / scale, 2) if raw_d is not None else "N/A"
            mc_v = round(raw_mc / scale, 2) if raw_mc is not None else "N/A"
            b_v = round(raw_b, 3) if raw_b is not None else "N/A"
            format_cell(ws.cell(row=i, column=3), d_v, acct_fmt if isinstance(d_v, (int, float)) else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=4), mc_v, acct_fmt if isinstance(mc_v, (int, float)) else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=5), 0.2517 if is_inr else 0.21, NUM_FMT_PERCENTAGE, BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=6), f'=IF(AND(ISNUMBER(C{i}),ISNUMBER(D{i}),D{i}>0), C{i}/D{i}, "N/A")', NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
            format_cell(ws.cell(row=i, column=7), b_v, NUM_FMT_MULTIPLE if isinstance(b_v, (int, float)) else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=8), f'=IF(AND(ISNUMBER(G{i}),ISNUMBER(F{i})), G{i}/(1+(1-E{i})*F{i}), "N/A")', NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD)
        last_peer_row = 5 + len(top_peers)
    else:
        ws.cell(row=6, column=1, value="No sector peers cached; using target company beta").font = MUTED_LABEL_FONT
        for ci in range(2, 9):
            ws.cell(row=6, column=ci, value="N/A").alignment = Alignment(horizontal="center")
        last_peer_row = 6

    med_beta_row = last_peer_row + 1
    style_row_header(ws.cell(row=med_beta_row, column=1), "Peer Median Unlevered Beta", is_bold=True)
    format_cell(ws.cell(row=med_beta_row, column=8), f'=IFERROR(MEDIAN(H6:H{last_peer_row}), "N/A")', NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    company_beta = _finite(quote.get("beta"))
    fallback_beta = round(company_beta, 3) if company_beta is not None else 0.85

    # 2. CAPM WACC Build
    capm_hdr = med_beta_row + 2
    ws.cell(row=capm_hdr, column=1, value="2. CAPM COST OF EQUITY & WEIGHTED AVERAGE COST OF CAPITAL (WACC)").font = SECTION_LABEL_FONT
    rf = 0.0712 if is_inr else 0.0425
    erp = 0.0595 if is_inr else 0.0475
    stat_tax = 0.2517 if is_inr else 0.21
    kd_pre = 0.0825 if is_inr else 0.055

    r_rf = capm_hdr + 1
    r_erp = r_rf + 1
    r_ubeta = r_rf + 2
    r_de = r_rf + 3
    r_tax = r_rf + 4
    r_lbeta = r_rf + 5
    r_ke = r_rf + 6
    r_kd_pre = r_rf + 7
    r_kd_after = r_rf + 8
    r_we = r_rf + 9
    r_wd = r_rf + 10
    r_wacc = r_rf + 11

    capm_rows = [
        (r_rf, "10Y Sovereign Risk-Free Rate (Rf)", rf, NUM_FMT_PERCENTAGE, True, "10Y Govt Bond yield"),
        (r_erp, "Equity Risk Premium (ERP)", erp, NUM_FMT_PERCENTAGE, True, "Market risk premium above Rf"),
        (r_ubeta, "Unlevered Asset Beta", f"=IF(ISNUMBER(H{med_beta_row}), H{med_beta_row}, {fallback_beta})", NUM_FMT_MULTIPLE, False, "Peer median unlevered beta (or company beta fallback)"),
        (r_de, "Target Debt-to-Equity (D/E)", 0.15, NUM_FMT_MULTIPLE, True, "Target capital structure leverage"),
        (r_tax, "Marginal Corporate Tax Rate", stat_tax, NUM_FMT_PERCENTAGE, True, "Statutory corporate tax rate"),
        (r_lbeta, "Relevered Equity Beta", f"=C{r_ubeta}*(1+(1-C{r_tax})*C{r_de})", NUM_FMT_MULTIPLE, False, "Formula: Unlevered Beta * (1 + (1 - T) * D/E)"),
        (r_ke, "Cost of Equity (Ke)", f"=C{r_rf}+C{r_lbeta}*C{r_erp}", NUM_FMT_PERCENTAGE, False, "Formula: Rf + Relevered Beta * ERP"),
        (r_kd_pre, "Pre-Tax Cost of Debt (Kd)", kd_pre, NUM_FMT_PERCENTAGE, True, "Estimated institutional borrowing rate"),
        (r_kd_after, "After-Tax Cost of Debt", f"=C{r_kd_pre}*(1-C{r_tax})", NUM_FMT_PERCENTAGE, False, "Formula: Kd * (1 - T)"),
        (r_we, "Target Equity Weight (We)", 0.85, NUM_FMT_PERCENTAGE, True, "Target equity share of capital"),
        (r_wd, "Target Debt Weight (Wd)", f"=1-C{r_we}", NUM_FMT_PERCENTAGE, False, "Formula: 1 - We"),
    ]
    for r_i, lbl, val, fmt, is_inp, note in capm_rows:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=(r_i in (r_ke, r_kd_after)))
        ws.cell(row=r_i, column=2, value=note).font = MUTED_LABEL_FONT
        format_cell(ws.cell(row=r_i, column=3), val, fmt, BLUE_INPUT_BOLD if is_inp else (BLACK_FORMULA_BOLD if r_i in (r_ke, r_kd_after) else BLACK_FORMULA_FONT))

    style_row_header(ws.cell(row=r_wacc, column=1), "FINAL WEIGHTED AVERAGE COST OF CAPITAL (WACC)", is_bold=True)
    ws.cell(row=r_wacc, column=2, value="Formula: We*Ke + Wd*Kd*(1-T)").font = MUTED_LABEL_FONT
    if wacc_override is not None:
        w_ov = (wacc_override / 100.0) if wacc_override > 1.0 else float(wacc_override)
        format_cell(ws.cell(row=r_wacc, column=3), w_ov, NUM_FMT_PERCENTAGE, BLUE_INPUT_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    else:
        format_cell(ws.cell(row=r_wacc, column=3), f"=C{r_we}*C{r_ke}+C{r_wd}*C{r_kd_after}", NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    # 3. Unlevered FCFF Schedule
    fcff_sec_row = r_wacc + 2
    ws.cell(row=fcff_sec_row, column=1, value=f"3. {horizon}-YEAR UNLEVERED FREE CASH FLOW (FCFF) SCHEDULE ({unit_lbl})").font = SECTION_LABEL_FONT
    fcff_hdr = fcff_sec_row + 1
    proj_lbl_cols = [get_column_letter(3 + i) for i in range(horizon)]

    ws.cell(row=fcff_hdr, column=1, value="Cash Flow Line Item").font = HEADER_FONT
    ws.cell(row=fcff_hdr, column=1).fill = NAVY_FILL
    ws.cell(row=fcff_hdr, column=2, value="Formula / Source").font = HEADER_FONT
    ws.cell(row=fcff_hdr, column=2).fill = NAVY_FILL
    for i, fc in enumerate(fc_proj_cols):
        c = ws.cell(row=fcff_hdr, column=3 + i, value=f"='Assumptions & Forecast'!{fc}16")
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center")

    r_ebit = fcff_hdr + 1
    r_ctax = fcff_hdr + 2
    r_nopat = fcff_hdr + 3
    r_da = fcff_hdr + 4
    r_capex = fcff_hdr + 5
    r_dnwc = fcff_hdr + 6
    r_fcff = fcff_hdr + 7
    r_t = fcff_hdr + 8
    r_df = fcff_hdr + 9
    r_pv_fcff = fcff_hdr + 10
    r_cum_pv = fcff_hdr + 11

    af = "'Assumptions & Forecast'"
    fcff_defs = [
        (r_ebit, "Operating Profit (EBIT)", "Link: Forecast EBIT", [f"={af}!{fc}22" for fc in fc_proj_cols], acct_fmt, True, True),
        (r_ctax, "(-) Cash Taxes on EBIT", "Formula: EBIT * Tax", [f"={cp}{r_ebit}*$C${r_tax}" for cp in proj_lbl_cols], acct_fmt, False, False),
        (r_nopat, "NOPAT (EBIT * (1 - T))", "Formula: EBIT - Tax", [f"={cp}{r_ebit}-{cp}{r_ctax}" for cp in proj_lbl_cols], acct_fmt, True, False),
        (r_da, "(+) Depreciation & Amortization", "Link: Forecast D&A", [f"={af}!{fc}21" for fc in fc_proj_cols], acct_fmt, False, True),
        (r_capex, "(-) Capital Expenditures (CapEx)", "Link: CapEx % Sales", [f"={af}!{fc}17*{af}!{get_column_letter(3+i)}12" for i, fc in enumerate(fc_proj_cols)], acct_fmt, False, True),
        (r_dnwc, "(-) Change in Net Working Capital", "Formula: NWC % * dSales", [f"=({af}!{fc_proj_cols[i]}17-{af}!{latest_hist_col if i==0 else fc_proj_cols[i-1]}17)*{af}!{get_column_letter(3+i)}13" for i in range(horizon)], acct_fmt, False, False),
        (r_fcff, "FREE CASH FLOW TO FIRM (FCFF)", "Formula: NOPAT+DA-CapEx-dNWC", [f"={cp}{r_nopat}+{cp}{r_da}-{cp}{r_capex}-{cp}{r_dnwc}" for cp in proj_lbl_cols], acct_fmt, True, False),
        (r_t, "Mid-Year Discount Period (t)", "Mid-Year Convention", [0.5 + i for i in range(horizon)], NUM_FMT_FACTOR, False, False),
        (r_df, "Discount Factor", "Formula: 1/(1+WACC)^t", [f"=1/(1+$C${r_wacc})^{cp}{r_t}" for cp in proj_lbl_cols], NUM_FMT_FACTOR, False, False),
        (r_pv_fcff, f"Present Value of FCFF ({unit_lbl})", "Formula: FCFF * DF", [f"={cp}{r_fcff}*{cp}{r_df}" for cp in proj_lbl_cols], acct_fmt, True, False),
    ]
    for r_i, lbl, note, vals, fmt, is_b, is_link in fcff_defs:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b)
        ws.cell(row=r_i, column=2, value=note).font = MUTED_LABEL_FONT
        for i, val in enumerate(vals):
            fnt = BLUE_INPUT_BOLD if isinstance(val, (int, float)) else (GREEN_LINK_FONT if is_link else (BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT))
            format_cell(
                ws.cell(row=r_i, column=3 + i),
                val,
                fmt,
                fnt,
                fill=HIGHLIGHT_FILL if r_i in (r_fcff, r_pv_fcff) else None,
                border=TOTAL_BORDER if r_i in (r_fcff, r_pv_fcff) else DATA_BORDER,
            )

    style_row_header(ws.cell(row=r_cum_pv, column=1), f"Cumulative PV of {horizon}-Year Cash Flows", is_bold=True)
    ws.cell(row=r_cum_pv, column=2, value="Formula: Sum PV FCFFs").font = MUTED_LABEL_FONT
    format_cell(ws.cell(row=r_cum_pv, column=3), f"=SUM(C{r_pv_fcff}:{proj_lbl_cols[-1]}{r_pv_fcff})", acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    # 4. Terminal Value & Equity Bridge (using plain-text notes NEVER starting with "=")
    tv_hdr = r_cum_pv + 2
    ws.cell(row=tv_hdr, column=1, value="4. TERMINAL VALUE & EQUITY VALUE BRIDGE").font = SECTION_LABEL_FONT

    g_term = (terminal_growth_override / 100.0) if (terminal_growth_override and abs(terminal_growth_override) > 1.0) else (terminal_growth_override or 0.04)
    r_g = tv_hdr + 1
    r_fn = r_g + 1
    r_fnorm = r_g + 2
    r_tv = r_g + 3
    r_tv_df = r_g + 4
    r_pv_tv = r_g + 5

    r_b_pv = r_pv_tv + 2
    r_b_tv = r_b_pv + 1
    r_b_ev = r_b_pv + 2
    r_b_cash = r_b_pv + 3
    r_b_debt = r_b_pv + 4
    r_b_nd = r_b_pv + 5
    r_b_eq = r_b_pv + 6
    r_b_sh = r_b_pv + 7
    r_b_iv = r_b_pv + 8
    r_b_px = r_b_pv + 9
    r_b_up = r_b_pv + 10
    r_b_verdict = r_b_pv + 11

    last_fcff_col = proj_lbl_cols[-1]
    fs = "'3-Statement Financials'"
    bridge_defs = [
        (r_g, "Perpetual Terminal Growth Rate (g)", g_term, NUM_FMT_PERCENTAGE, True, "Long-run sustainable nominal GDP growth rate", False, False),
        (r_fn, f"Final Year FCFF (Year {horizon})", f"={last_fcff_col}{r_fcff}", acct_fmt, False, "Terminal explicit forecast year FCFF", False, False),
        (r_fnorm, "Terminal Normalized Cash Flow", f"=C{r_fn}*(1+C{r_g})", acct_fmt, False, "Formula: Final FCFF * (1 + g)", False, False),
        (r_tv, f"Terminal Value at t = {horizon}", f"=IF($C${r_wacc}>C{r_g}, C{r_fnorm}/($C${r_wacc}-C{r_g}), 0)", acct_fmt, True, "Formula: FCFF_norm / (WACC - g)", False, False),
        (r_tv_df, f"Terminal Discount Factor (1/(1+WACC)^{horizon})", f"=1/(1+$C${r_wacc})^{horizon}", NUM_FMT_FACTOR, False, "Discount factor at terminal year", False, False),
        (r_pv_tv, f"Present Value of Terminal Value ({unit_lbl})", f"=C{r_tv}*C{r_tv_df}", acct_fmt, True, "Formula: Terminal Value * DF", True, True),
        (r_b_pv, f"Cumulative PV of {horizon}Y Cash Flows", f"=C{r_cum_pv}", acct_fmt, False, "Sum of discounted FCFFs", False, False),
        (r_b_tv, "(+) Present Value of Terminal Value", f"=C{r_pv_tv}", acct_fmt, False, "Discounted Gordon Growth TV", False, False),
        (r_b_ev, f"ENTERPRISE VALUE (EV, {unit_lbl})", f"=C{r_b_pv}+C{r_b_tv}", acct_fmt, True, "Formula: PV(FCFF) + PV(Terminal Value)", True, True),
        (r_b_cash, "(+) Cash & Cash Equivalents", f"={fs}!{latest_hist_col}54", acct_fmt, False, "Link: Latest Cash Balance", False, False),
        (r_b_debt, "(-) Total Debt / Borrowings", f"={fs}!{latest_hist_col}44", acct_fmt, False, "Link: Latest Total Debt", False, False),
        (r_b_nd, "(-) Net Debt (Debt - Cash)", f"=IF(ISNUMBER(C{r_b_debt}),C{r_b_debt},0)-IF(ISNUMBER(C{r_b_cash}),C{r_b_cash},0)", acct_fmt, False, "Formula: Debt - Cash", False, False),
        (r_b_eq, f"IMPLIED EQUITY VALUE ({unit_lbl})", f"=C{r_b_ev}-C{r_b_nd}", acct_fmt, True, "Formula: EV - Net Debt", True, True),
        (r_b_sh, f"Diluted Shares Outstanding ({sh_unit_lbl})", f"={fs}!$B$9", NUM_FMT_ACCOUNTING, False, "Link: Diluted Shares from 3-Statement Financials", False, False),
        (r_b_iv, f"DCF INTRINSIC VALUE PER SHARE ({px_lbl})", f'=IF(AND(ISNUMBER(C{r_b_sh}),C{r_b_sh}>0), C{r_b_eq}/C{r_b_sh}, "N/A")', acct_fmt, True, "Formula: Equity Value / Diluted Shares", True, True),
        (r_b_px, f"Current Market Share Price ({px_lbl})", f"={fs}!$B$8", acct_fmt, False, "Link: Current Share Price", False, False),
        (r_b_up, "Implied Upside / (Downside) %", f'=IF(AND(ISNUMBER(C{r_b_iv}),ISNUMBER(C{r_b_px}),C{r_b_px}>0), (C{r_b_iv}-C{r_b_px})/C{r_b_px}, "N/A")', NUM_FMT_PERCENTAGE, True, "Formula: (Intrinsic / Price) - 1", True, False),
        (r_b_verdict, "Valuation Stance", f'=IF(ISNUMBER(C{r_b_up}), IF(C{r_b_up}>0.10, "Undervalued", IF(C{r_b_up}<-0.10, "Overvalued", "Fairly Valued")), "N/A")', "@", True, "Institutional +/-10% margin band", False, False),
    ]
    for r_i, lbl, val, fmt, is_b, note, hi, tb in bridge_defs:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b)
        ws.cell(row=r_i, column=2, value=note).font = MUTED_LABEL_FONT
        is_input = isinstance(val, (int, float))
        is_xref = isinstance(val, str) and "!" in val
        fnt = BLUE_INPUT_BOLD if is_input else (GREEN_LINK_FONT if is_xref else (BLACK_FORMULA_BOLD if is_b else BLACK_FORMULA_FONT))
        format_cell(ws.cell(row=r_i, column=3), val, fmt, fnt, fill=HIGHLIGHT_FILL if hi else None, border=TOTAL_BORDER if tb else DATA_BORDER)

    # 5. Dynamic 5x5 Sensitivity Matrix (Explicit Closed-Form Formulas — ZERO {=TABLE(...)} stubs)
    sens_hdr = r_b_verdict + 2
    ws.cell(row=sens_hdr, column=1, value="5. DYNAMIC 5x5 VALUATION SENSITIVITY MATRIX (WACC vs. TERMINAL GROWTH)").font = SECTION_LABEL_FONT

    sens_axis_row = sens_hdr + 1
    sens_wacc = [0.095, 0.105, 0.115, 0.125, 0.135]
    sens_g = [0.030, 0.035, 0.040, 0.045, 0.050]

    ws.cell(row=sens_axis_row, column=2, value="WACC \\ Term. g").font = HEADER_FONT
    ws.cell(row=sens_axis_row, column=2).fill = NAVY_FILL
    ws.cell(row=sens_axis_row, column=2).alignment = Alignment(horizontal="center", vertical="center")
    for gi, gv in enumerate(sens_g):
        c = ws.cell(row=sens_axis_row, column=3 + gi, value=gv)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.number_format = NUM_FMT_PERCENTAGE
        c.alignment = Alignment(horizontal="center", vertical="center")

    for wi, wv in enumerate(sens_wacc):
        rr = sens_axis_row + 1 + wi
        rh = ws.cell(row=rr, column=2, value=wv)
        rh.font = HEADER_FONT
        rh.fill = NAVY_FILL
        rh.number_format = NUM_FMT_PERCENTAGE
        rh.alignment = Alignment(horizontal="center", vertical="center")

        pv_row_terms = " + ".join([f"({proj_lbl_cols[k]}{r_fcff}/(1+$B{rr})^{0.5 + k})" for k in range(horizon)])
        for gi, gv in enumerate(sens_g):
            col_l = get_column_letter(3 + gi)
            f_sens = (
                f'=IF(AND(ISNUMBER($C${r_b_sh}),$C${r_b_sh}>0,$B{rr}>{col_l}${sens_axis_row}), '
                f'( ({pv_row_terms}) '
                f'+ ( ({last_fcff_col}{r_fcff}*(1+{col_l}${sens_axis_row})/($B{rr}-{col_l}${sens_axis_row})) / (1+$B{rr})^{horizon} ) '
                f'- C{r_b_nd} ) / $C${r_b_sh}, "N/A")'
            )
            c = ws.cell(row=rr, column=3 + gi)
            is_mid = (wi == 2 and gi == 2)
            format_cell(c, f_sens, acct_fmt, BLACK_FORMULA_BOLD if is_mid else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if is_mid else None)

    autofit_columns(ws, min_col=1, max_col=max(9, 2 + horizon))

    dcf_refs = {
        "tax_cell": f"'WACC & DCF'!$C${r_tax}",
        "wacc_cell": f"'WACC & DCF'!$C${r_wacc}",
        "ev_cell": f"='WACC & DCF'!C{r_b_ev}",
        "cash_cell": f"='WACC & DCF'!C{r_b_cash}",
        "debt_cell": f"='WACC & DCF'!C{r_b_debt}",
        "net_debt_cell": f"='WACC & DCF'!C{r_b_nd}",
        "eq_cell": f"='WACC & DCF'!C{r_b_eq}",
        "shares_cell": f"='WACC & DCF'!C{r_b_sh}",
        "iv_cell": f"='WACC & DCF'!C{r_b_iv}",
        "price_cell": f"='WACC & DCF'!C{r_b_px}",
        "upside_cell": f"='WACC & DCF'!C{r_b_up}",
        "verdict_cell": f"='WACC & DCF'!C{r_b_verdict}",
        "sens_bear_cell": f"='WACC & DCF'!C{sens_axis_row + 5}",
        "sens_bull_cell": f"='WACC & DCF'!G{sens_axis_row + 1}",
    }
    return ws, dcf_refs


def _build_comps_and_football_field(
    wb,
    company: Company,
    peers: List[Dict[str, Any]],
    latest_hist_col: str,
    dcf_refs: Dict[str, str],
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, str]:
    """
    Tab 7: Comps & Football Field — Complete Peer Multiples (Price, MCap, P/E, EV/EBITDA,
    EBITDA Margin %, P/B, ROE %), Stats, Implied Valuations, and Football Field Chart.
    Returns (ws, comps_median_px_ref).
    """
    ws = wb.create_sheet(title="Comps & Football Field")
    ws.views.sheetView[0].showGridLines = True

    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    scale = 1e7 if is_inr else 1e6
    unit_lbl = "₹ Cr" if is_inr else "$ M"
    px_lbl = "₹" if is_inr else "$"
    acct_fmt = _acct_fmt(currency)

    ws.merge_cells("A1:O1")
    ws["A1"].value = "SECTOR COMPARABLE MULTIPLES & VALUATION FOOTBALL FIELD"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:O2")
    ws["A2"].value = "Live peer valuation multiples, statistical benchmarks (no '=' text prefixes), implied price targets, and Football Field."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    ws.cell(row=4, column=1, value="1. SECTOR PEER TRADING MULTIPLES & PROFITABILITY").font = SECTION_LABEL_FONT
    headers = [
        "Company Name",        # A (1)
        "Ticker",              # B (2)
        f"Share Price ({px_lbl})", # C (3)
        f"Market Cap ({unit_lbl})", # D (4)
        f"Net Debt ({unit_lbl})",   # E (5)
        f"EV ({unit_lbl})",         # F (6)
        f"Revenue ({unit_lbl})",    # G (7)
        f"EBITDA ({unit_lbl})",     # H (8)
        "EBITDA Margin %",     # I (9)
        "EV/Revenue",          # J (10)
        "EV/EBITDA",           # K (11)
        "P/E Ratio",           # L (12)
        "P/B Ratio",           # M (13)
        "ROE %",               # N (14)
    ]
    for ci, h in enumerate(headers, start=1):
        c = ws.cell(row=5, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci <= 2 else "center", vertical="center")

    top_peers = peers[:6] if peers else []
    if top_peers:
        for i, p in enumerate(top_peers, start=6):
            p_sym = p.get("symbol") or "N/A"
            p_name = resolve_company_display_name(p_sym, p.get("name"))
            ws.cell(row=i, column=1, value=sanitize_text(p_name)).font = Font(name="Calibri", size=10, color="0F172A")
            ws.cell(row=i, column=2, value=sanitize_text(p_sym)).font = Font(name="Consolas", size=9, color="64748B")

            pr = _finite(p.get("price"))
            mc = _finite(p.get("market_cap"))
            nd = _finite(p.get("net_debt"))
            rev = _finite(p.get("revenue"))
            eb = _finite(p.get("ebitda"))
            eb_m = _finite(p.get("ebitda_margin_pct"))
            pe = _finite(p.get("pe_ratio") if p.get("pe_ratio") is not None else p.get("pe"))
            ev_eb = _finite(p.get("ev_to_ebitda"))
            pb = _finite(p.get("price_to_book"))
            roe = _finite(p.get("roe_pct"))

            if eb is None and eb_m is not None and rev is not None and rev > 0:
                eb = rev * (eb_m / 100.0)
            if eb_m is None and eb is not None and rev is not None and rev > 0:
                eb_m = (eb / rev) * 100.0

            pr_v = round(pr, 2) if pr is not None else "N/A"
            mc_v = round(mc / scale, 2) if mc is not None else "N/A"
            nd_v = round(nd / scale, 2) if nd is not None else "N/A"
            rev_v = round(rev / scale, 2) if rev is not None else "N/A"
            eb_v = round(eb / scale, 2) if eb is not None else "N/A"
            ebm_v = round(eb_m / 100.0, 4) if eb_m is not None else "N/A"
            pe_v = round(pe, 2) if pe is not None else "N/A"
            pb_v = round(pb, 2) if pb is not None else "N/A"
            roe_v = round(roe / 100.0, 4) if roe is not None else "N/A"

            format_cell(ws.cell(row=i, column=3), pr_v, acct_fmt if isinstance(pr_v, float) else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=4), mc_v, acct_fmt if isinstance(mc_v, float) else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=5), nd_v, acct_fmt if isinstance(nd_v, float) else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=6), f'=IF(AND(ISNUMBER(D{i}),ISNUMBER(E{i})), D{i}+E{i}, IF(ISNUMBER(D{i}), D{i}, "N/A"))', acct_fmt, BLACK_FORMULA_FONT)
            format_cell(ws.cell(row=i, column=7), rev_v, acct_fmt if isinstance(rev_v, float) else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=8), eb_v, acct_fmt if isinstance(eb_v, float) else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=9), ebm_v if isinstance(ebm_v, float) else f'=IF(AND(ISNUMBER(H{i}),ISNUMBER(G{i}),G{i}>0), H{i}/G{i}, "N/A")', NUM_FMT_PERCENTAGE if (isinstance(ebm_v, float) or True) else "@", BLUE_INPUT_FONT if isinstance(ebm_v, float) else BLACK_FORMULA_FONT)
            format_cell(ws.cell(row=i, column=10), f'=IF(AND(ISNUMBER(F{i}),ISNUMBER(G{i}),G{i}>0), F{i}/G{i}, "N/A")', NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
            if ev_eb is not None:
                format_cell(ws.cell(row=i, column=11), f'=IF(AND(ISNUMBER(F{i}),ISNUMBER(H{i}),H{i}>0), F{i}/H{i}, {round(ev_eb, 2)})', NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
            else:
                format_cell(ws.cell(row=i, column=11), f'=IF(AND(ISNUMBER(F{i}),ISNUMBER(H{i}),H{i}>0), F{i}/H{i}, "N/A")', NUM_FMT_MULTIPLE, BLACK_FORMULA_FONT)
            format_cell(ws.cell(row=i, column=12), pe_v, NUM_FMT_MULTIPLE if isinstance(pe_v, float) else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=13), pb_v, NUM_FMT_MULTIPLE if isinstance(pb_v, float) else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=i, column=14), roe_v, NUM_FMT_PERCENTAGE if isinstance(roe_v, float) else "@", BLUE_INPUT_FONT)
        end_peer_row = 5 + len(top_peers)
    else:
        ws.cell(row=6, column=1, value="No sector peers available in database").font = MUTED_LABEL_FONT
        for ci in range(2, 15):
            ws.cell(row=6, column=ci, value="N/A").alignment = Alignment(horizontal="center")
        end_peer_row = 6

    stat_rows = [
        ("High (Maximum)", "MAX", end_peer_row + 1),
        ("75th Percentile", "PERCENTILE.INC", end_peer_row + 2),
        ("Average Benchmark", "AVERAGE", end_peer_row + 3),
        ("Median Benchmark", "MEDIAN", end_peer_row + 4),
        ("25th Percentile", "PERCENTILE.INC", end_peer_row + 5),
        ("Low (Minimum)", "MIN", end_peer_row + 6),
    ]
    for lbl, fn_name, r_i in stat_rows:
        is_med = "Median" in lbl
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_med)
        for ci in (9, 10, 11, 12, 13, 14):
            cl = get_column_letter(ci)
            fmt = NUM_FMT_PERCENTAGE if ci in (9, 14) else NUM_FMT_MULTIPLE
            if fn_name == "PERCENTILE.INC":
                k_v = "0.75" if "75" in lbl else "0.25"
                f_str = f'=IFERROR(PERCENTILE.INC({cl}6:{cl}{end_peer_row}, {k_v}), "N/A")'
            else:
                f_str = f'=IFERROR({fn_name}({cl}6:{cl}{end_peer_row}), "N/A")'
            format_cell(ws.cell(row=r_i, column=ci), f_str, fmt, BLACK_FORMULA_BOLD if is_med else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if is_med else None)

    # 2. Implied Target Valuation
    med_row = end_peer_row + 4
    val_hdr = end_peer_row + 8
    ws.cell(row=val_hdr - 1, column=1, value="2. IMPLIED VALUATION FOR TARGET COMPANY").font = SECTION_LABEL_FONT
    imp_headers = ["Multiple Approach", "Peer Median", f"Target LTM ({unit_lbl})", f"Implied EV ({unit_lbl})", f"Less: Net Debt ({unit_lbl})", f"Implied Price ({px_lbl})", "Upside / (Downside) %"]
    for ci, h in enumerate(imp_headers, start=1):
        c = ws.cell(row=val_hdr, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci == 1 else "center", vertical="center")

    fs = "'3-Statement Financials'"
    sh_ref = f"{fs}!$B$9"
    px_ref = f"{fs}!$B$8"
    nd_ref = dcf_refs["net_debt_cell"]

    r_rev, r_eb, r_pe = val_hdr + 1, val_hdr + 2, val_hdr + 3
    imp_rows = [
        (r_rev, "EV / Revenue Approach", f"=J{med_row}", f"={fs}!{latest_hist_col}16", f'=IF(AND(ISNUMBER(B{r_rev}),ISNUMBER(C{r_rev})), B{r_rev}*C{r_rev}, "N/A")', nd_ref, f'=IF(AND(ISNUMBER(D{r_rev}),ISNUMBER(E{r_rev}),ISNUMBER({sh_ref}),{sh_ref}>0), (D{r_rev}-E{r_rev})/{sh_ref}, "N/A")', f'=IF(AND(ISNUMBER(F{r_rev}),ISNUMBER({px_ref}),{px_ref}>0), (F{r_rev}-{px_ref})/{px_ref}, "N/A")'),
        (r_eb, "EV / EBITDA Approach", f"=K{med_row}", f"={fs}!{latest_hist_col}22", f'=IF(AND(ISNUMBER(B{r_eb}),ISNUMBER(C{r_eb})), B{r_eb}*C{r_eb}, "N/A")', nd_ref, f'=IF(AND(ISNUMBER(D{r_eb}),ISNUMBER(E{r_eb}),ISNUMBER({sh_ref}),{sh_ref}>0), (D{r_eb}-E{r_eb})/{sh_ref}, "N/A")', f'=IF(AND(ISNUMBER(F{r_eb}),ISNUMBER({px_ref}),{px_ref}>0), (F{r_eb}-{px_ref})/{px_ref}, "N/A")'),
        (r_pe, "P/E Ratio Approach", f"=L{med_row}", f"={fs}!{latest_hist_col}33", "N/A", "N/A", f'=IF(AND(ISNUMBER(B{r_pe}),ISNUMBER(C{r_pe}),ISNUMBER({sh_ref}),{sh_ref}>0), (B{r_pe}*C{r_pe})/{sh_ref}, "N/A")', f'=IF(AND(ISNUMBER(F{r_pe}),ISNUMBER({px_ref}),{px_ref}>0), (F{r_pe}-{px_ref})/{px_ref}, "N/A")'),
    ]
    for r_i, lbl, m_mult, m_met, m_ev, m_nd, m_px, m_up in imp_rows:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=True)
        format_cell(ws.cell(row=r_i, column=2), m_mult, NUM_FMT_MULTIPLE, BLACK_FORMULA_BOLD)
        format_cell(ws.cell(row=r_i, column=3), m_met, acct_fmt, GREEN_LINK_FONT)
        format_cell(ws.cell(row=r_i, column=4), m_ev, acct_fmt if m_ev != "N/A" else "@", BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=r_i, column=5), m_nd, acct_fmt if m_nd != "N/A" else "@", GREEN_LINK_FONT if m_nd != "N/A" else BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=r_i, column=6), m_px, acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL)
        format_cell(ws.cell(row=r_i, column=7), m_up, NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD)

    comps_sum_row = val_hdr + 4
    style_row_header(ws.cell(row=comps_sum_row, column=1), "Comps Composite Median Implied Share Price", is_bold=True)
    format_cell(ws.cell(row=comps_sum_row, column=6), f'=IFERROR(MEDIAN(F{r_rev}:F{r_pe}), "N/A")', acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    format_cell(ws.cell(row=comps_sum_row, column=7), f'=IF(AND(ISNUMBER(F{comps_sum_row}),ISNUMBER({px_ref}),{px_ref}>0), (F{comps_sum_row}-{px_ref})/{px_ref}, "N/A")', NUM_FMT_PERCENTAGE, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)

    # 3. Football Field Summary + Native Horizontal Bar Chart
    ff_hdr = val_hdr + 6
    ws.cell(row=ff_hdr - 1, column=1, value=f"3. VALUATION FOOTBALL FIELD ({px_lbl} per Share)").font = SECTION_LABEL_FONT
    for ci, h in enumerate(["Valuation Methodology", "Low (Bear)", "Midpoint (Base)", "High (Bull)"], start=1):
        c = ws.cell(row=ff_hdr, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci == 1 else "center", vertical="center")

    ff_rows = [
        ("Current Market Price", f"={px_ref}", f"={px_ref}", f"={px_ref}"),
        ("Comps Multiples Range", f'=IFERROR(MIN(F{r_rev}:F{r_pe}), "N/A")', f"=F{comps_sum_row}", f'=IFERROR(MAX(F{r_rev}:F{r_pe}), "N/A")'),
        ("DCF Sensitivity Range", dcf_refs["sens_bear_cell"], dcf_refs["iv_cell"], dcf_refs["sens_bull_cell"]),
        ("Trading Band (+/- 20% Ref)", f'=IF(ISNUMBER({px_ref}), {px_ref}*0.80, "N/A")', f"={px_ref}", f'=IF(ISNUMBER({px_ref}), {px_ref}*1.20, "N/A")'),
    ]
    for idx, (lbl, lv, mv, hv) in enumerate(ff_rows, start=1):
        rr = ff_hdr + idx
        style_row_header(ws.cell(row=rr, column=1), lbl, is_bold=True)
        format_cell(ws.cell(row=rr, column=2), lv, acct_fmt, BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=rr, column=3), mv, acct_fmt, BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL)
        format_cell(ws.cell(row=rr, column=4), hv, acct_fmt, BLACK_FORMULA_FONT)

    try:
        chart = BarChart()
        chart.type = "bar"
        chart.style = 10
        chart.title = f"Valuation Football Field ({px_lbl} per Share)"
        chart.y_axis.title = "Methodology"
        chart.x_axis.title = f"Implied Price ({px_lbl})"
        chart.height = 10
        chart.width = 16
        data = Reference(ws, min_col=2, min_row=ff_hdr, max_col=4, max_row=ff_hdr + len(ff_rows))
        cats = Reference(ws, min_col=1, min_row=ff_hdr + 1, max_row=ff_hdr + len(ff_rows))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        ws.add_chart(chart, f"F{ff_hdr}")
    except Exception as e:
        logger.warning(f"Football field chart warning: {e}")

    autofit_columns(ws, min_col=1, max_col=15)
    return ws, f"='Comps & Football Field'!F{comps_sum_row}"


def _build_ownership_and_verdict(
    wb,
    company: Company,
    rec_data: Dict[str, Any],
    own_data: Dict[str, Any],
) -> Tuple[openpyxl.worksheet.worksheet.Worksheet, Dict[str, str]]:
    """
    Tab 8: Ownership & Verdict — Shareholding Pattern, Insider Transactions, Top Institutional Holders,
    Quant Verdict (0-100 + 5 Pillars), and Bull/Bear Thesis.
    Returns (ws, own_refs).
    """
    ws = wb.create_sheet(title="Ownership & Verdict")
    ws.views.sheetView[0].showGridLines = True

    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    val_unit = "₹ Cr" if is_inr else "$ M"

    ws.merge_cells("A1:G1")
    ws["A1"].value = f"SHAREHOLDING, SMART MONEY FLOW & QUANTITATIVE VERDICT ({company.symbol or company.ticker})"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:G2")
    ws["A2"].value = "5-Pillar Quantitative Rating, Data-Backed Bull/Bear Thesis, Shareholding Breakdown, Insider Activity & Institutional Holders."
    ws["A2"].font = MUTED_LABEL_FONT
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 18

    # 1. Quantitative Verdict & 5 Pillars
    ws.cell(row=4, column=1, value="1. QUANTITATIVE MODEL VERDICT & 5 PILLARS").font = SECTION_LABEL_FONT
    for ci, h in enumerate(["Quantitative Pillar", "Weight", "Score / 100", "Analytical Summary"], start=1):
        c = ws.cell(row=5, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci in (1, 4) else "center", vertical="center")

    verdict_lbl = rec_data.get("verdict") or "HOLD"
    comp_score = _finite(rec_data.get("composite_score") if rec_data.get("composite_score") is not None else rec_data.get("score"))
    pillars = rec_data.get("pillars") or []

    curr_r = 6
    for p in pillars:
        style_row_header(ws.cell(row=curr_r, column=1), sanitize_text(p.get("name") or p.get("id") or "Pillar"), is_bold=True)
        w_val = _finite(p.get("weight_pct"))
        sc_val = _finite(p.get("score"))
        format_cell(ws.cell(row=curr_r, column=2), (w_val / 100.0) if w_val is not None else "N/A", NUM_FMT_PERCENTAGE if w_val is not None else "@", BLACK_FORMULA_FONT)
        format_cell(ws.cell(row=curr_r, column=3), round(sc_val, 1) if sc_val is not None else "N/A", '0.0"/100"' if sc_val is not None else "@", BLACK_FORMULA_BOLD)
        ws.cell(row=curr_r, column=4, value=sanitize_text(p.get("summary") or "")).font = Font(name="Calibri", size=9, color="334155")
        curr_r += 1

    r_verdict_row = curr_r
    style_row_header(ws.cell(row=r_verdict_row, column=1), f"QUANTITATIVE VERDICT: {verdict_lbl}", is_bold=True)
    ws.cell(row=r_verdict_row, column=2, value=1.0).number_format = NUM_FMT_PERCENTAGE
    ws.cell(row=r_verdict_row, column=2).font = BLACK_FORMULA_BOLD
    ws.cell(row=r_verdict_row, column=2).border = TOTAL_BORDER
    format_cell(ws.cell(row=r_verdict_row, column=3), round(comp_score, 1) if comp_score is not None else "N/A", '0.0"/100"' if comp_score is not None else "@", BLACK_FORMULA_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    ws.cell(row=r_verdict_row, column=4, value=sanitize_text(rec_data.get("rating") or verdict_lbl)).font = SECTION_LABEL_FONT

    # 2. Bull & Bear Thesis Points
    thesis_hdr = r_verdict_row + 2
    ws.cell(row=thesis_hdr, column=1, value="2. DATA-BACKED BULL & BEAR THESIS").font = SECTION_LABEL_FONT
    ws.cell(row=thesis_hdr + 1, column=1, value="Bull Case Drivers").font = HEADER_FONT
    ws.cell(row=thesis_hdr + 1, column=1).fill = NAVY_FILL
    ws.cell(row=thesis_hdr + 1, column=4, value="Bear Case & Key Risks").font = HEADER_FONT
    ws.cell(row=thesis_hdr + 1, column=4).fill = NAVY_FILL

    bull_pts = rec_data.get("bull_points") or rec_data.get("bull_case") or []
    bear_pts = rec_data.get("bear_points") or rec_data.get("bear_case") or []
    max_pts = max(len(bull_pts), len(bear_pts), 1)
    for i in range(max_pts):
        rr = thesis_hdr + 2 + i
        b_txt = f"• {bull_pts[i]}" if i < len(bull_pts) else ""
        r_txt = f"• {bear_pts[i]}" if i < len(bear_pts) else ""
        ws.cell(row=rr, column=1, value=sanitize_text(b_txt)).font = Font(name="Calibri", size=9, color="065F46")
        ws.cell(row=rr, column=4, value=sanitize_text(r_txt)).font = Font(name="Calibri", size=9, color="991B1B")

    # 3. Shareholding Pattern
    sh_hdr = thesis_hdr + 2 + max_pts + 1
    ws.cell(row=sh_hdr, column=1, value="3. SHAREHOLDING PATTERN BREAKDOWN").font = SECTION_LABEL_FONT
    shp = own_data.get("shareholding_pattern") or {}
    has_sh = bool(shp.get("has_data"))
    prom_pct = _finite(shp.get("promoters_insiders_pct"))
    inst_pct = _finite(shp.get("institutions_pct"))
    fii_pct = _finite(shp.get("fii_pct"))
    dii_pct = _finite(shp.get("dii_pct"))
    pub_pct = _finite(shp.get("public_retail_pct"))

    r_prom = sh_hdr + 1
    r_inst = sh_hdr + 2
    r_pub = sh_hdr + 3
    r_fii = sh_hdr + 4
    r_dii = sh_hdr + 5

    shp_rows = [
        (r_prom, "Promoters / Insiders %", round(prom_pct / 100.0, 4) if (has_sh and prom_pct is not None) else "N/A", f"Source: {shp.get('source') or 'Exchange'} ({shp.get('as_of') or 'Latest'})"),
        (r_inst, "Institutional Investors (FII + DII) %", round(inst_pct / 100.0, 4) if (has_sh and inst_pct is not None) else "N/A", "Combined Foreign & Domestic Institutions"),
        (r_pub, "Public & Retail Float %", round(pub_pct / 100.0, 4) if (has_sh and pub_pct is not None) else "N/A", "Non-promoter / Non-institutional float"),
        (r_fii, "FII / FPI Shareholding %", round(fii_pct / 100.0, 4) if fii_pct is not None else "N/A", "Foreign Institutional Investors"),
        (r_dii, "DII / Mutual Funds Shareholding %", round(dii_pct / 100.0, 4) if dii_pct is not None else "N/A", "Domestic Institutional Investors"),
    ]
    for r_i, lbl, v, note in shp_rows:
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=(r_i in (r_prom, r_inst, r_pub)))
        format_cell(ws.cell(row=r_i, column=2), v, NUM_FMT_PERCENTAGE if isinstance(v, float) else "@", BLUE_INPUT_BOLD if isinstance(v, float) else BLACK_FORMULA_FONT)
        ws.cell(row=r_i, column=3, value=sanitize_text(note)).font = MUTED_LABEL_FONT

    # 4. Insider Transactions Table
    ins_hdr = r_dii + 2
    ins_sum = own_data.get("insider_summary") or {}
    ws.cell(row=ins_hdr, column=1, value=f"4. INSIDER BUYING / SELLING ACTIVITY (Net Signal: {ins_sum.get('net_signal', 'Neutral')})").font = SECTION_LABEL_FONT
    for ci, h in enumerate(["Date", "Insider / Promoter", "Role", "Transaction", "Shares", f"Value ({val_unit})", "Details"], start=1):
        c = ws.cell(row=ins_hdr + 1, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center" if ci in (1, 5, 6) else "left", vertical="center")

    ins_txs = (own_data.get("insider_transactions") or [])[:10]
    curr_r = ins_hdr + 2
    if ins_txs:
        for tx in ins_txs:
            ws.cell(row=curr_r, column=1, value=sanitize_text(tx.get("date") or "—")).font = BLACK_FORMULA_FONT
            ws.cell(row=curr_r, column=2, value=sanitize_text(tx.get("insider_name") or "Insider")).font = BLACK_FORMULA_FONT
            ws.cell(row=curr_r, column=3, value=sanitize_text(tx.get("role") or "")).font = MUTED_LABEL_FONT
            ws.cell(row=curr_r, column=4, value=sanitize_text(tx.get("transaction_type") or "Filing")).font = BLACK_FORMULA_BOLD
            sh_tx = tx.get("shares")
            v_tx = _finite(tx.get("value_cr"))
            format_cell(ws.cell(row=curr_r, column=5), int(sh_tx) if sh_tx is not None else "N/A", NUM_FMT_INTEGER if sh_tx is not None else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=curr_r, column=6), v_tx if v_tx is not None else "N/A", _acct_fmt(currency) if v_tx is not None else "@", BLUE_INPUT_FONT)
            ws.cell(row=curr_r, column=7, value=sanitize_text(tx.get("details") or "")).font = MUTED_LABEL_FONT
            curr_r += 1
    else:
        ws.cell(row=curr_r, column=1, value=sanitize_text(own_data.get("data_note") or "No recent insider filings returned by Yahoo Finance for this ticker")).font = MUTED_LABEL_FONT
        curr_r += 1

    # 5. Top Institutional Holders
    hold_hdr = curr_r + 1
    ws.cell(row=hold_hdr, column=1, value="5. TOP INSTITUTIONAL & MUTUAL FUND HOLDERS").font = SECTION_LABEL_FONT
    for ci, h in enumerate(["Holder Name", "Type", "% Held", "Shares", f"Value ({val_unit})", "Date Reported"], start=1):
        c = ws.cell(row=hold_hdr + 1, column=ci, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="left" if ci <= 2 else "center", vertical="center")

    top_holders = (own_data.get("top_institutional_holders") or [])[:10]
    curr_r = hold_hdr + 2
    if top_holders:
        for h in top_holders:
            ws.cell(row=curr_r, column=1, value=sanitize_text(h.get("holder_name") or "Institution")).font = BLACK_FORMULA_FONT
            ws.cell(row=curr_r, column=2, value=sanitize_text(h.get("holder_type") or "Institutional")).font = MUTED_LABEL_FONT
            pct_h = _finite(h.get("pct_out"))
            sh_h = h.get("shares")
            val_h = _finite(h.get("value_cr"))
            format_cell(ws.cell(row=curr_r, column=3), round(pct_h / 100.0, 4) if pct_h is not None else "N/A", NUM_FMT_PERCENTAGE if pct_h is not None else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=curr_r, column=4), int(sh_h) if sh_h is not None else "N/A", NUM_FMT_INTEGER if sh_h is not None else "@", BLUE_INPUT_FONT)
            format_cell(ws.cell(row=curr_r, column=5), val_h if val_h is not None else "N/A", _acct_fmt(currency) if val_h is not None else "@", BLUE_INPUT_FONT)
            ws.cell(row=curr_r, column=6, value=sanitize_text(h.get("date_reported") or "—")).font = MUTED_LABEL_FONT
            curr_r += 1
    else:
        ws.cell(row=curr_r, column=1, value="No top institutional holder filings available for this ticker").font = MUTED_LABEL_FONT

    autofit_columns(ws, min_col=1, max_col=7)
    own_refs = {
        "verdict_label": verdict_lbl,
        "verdict_score_cell": f"='Ownership & Verdict'!C{r_verdict_row}",
        "promoters_cell": f"='Ownership & Verdict'!B{r_prom}",
        "institutions_cell": f"='Ownership & Verdict'!B{r_inst}",
        "public_cell": f"='Ownership & Verdict'!B{r_pub}",
    }
    return ws, own_refs


def _build_executive_summary(
    wb,
    company: Company,
    periods: List[FinancialPeriod],
    dcf_refs: Dict[str, str],
    comps_px_ref: str,
    own_refs: Dict[str, str],
    rec_data: Dict[str, Any],
) -> openpyxl.worksheet.worksheet.Worksheet:
    """
    Tab 1: Executive Summary — Profile, Valuation Bridge, Quant Verdict (Score + 5 Pillars),
    4-Pillar Risk Scorecard, Shareholding Summary & Valuation Comparison Bar Chart.
    """
    ws = wb.create_sheet(title="Executive Summary", index=0)
    ws.views.sheetView[0].showGridLines = True

    currency = (company.currency or "INR").upper()
    is_inr = currency == "INR"
    unit_lbl = "₹ Cr" if is_inr else "$ M"
    px_lbl = "₹" if is_inr else "$"
    sh_lbl = "Cr" if is_inr else "M"
    acct_fmt = _acct_fmt(currency)

    display_name = resolve_company_display_name(company.symbol or company.ticker, company.company_name)
    ws.merge_cells("A1:I1")
    ws["A1"].value = "FINSIGHT AI — INSTITUTIONAL EQUITY RESEARCH VALUATION MODEL"
    ws["A1"].font = TITLE_FONT
    ws["A1"].fill = NAVY_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 30

    ws.merge_cells("A2:I2")
    ws["A2"].value = sanitize_text(f"{display_name} ({company.symbol or company.ticker}) | {company.sector or 'Equities'} | Generated {datetime.now(timezone.utc).strftime('%B %d, %Y')}")
    ws["A2"].font = Font(name="Calibri", size=10, bold=True, color="475569")
    ws["A2"].fill = ACCENT_FILL
    ws.row_dimensions[2].height = 20

    fs = "'3-Statement Financials'"

    # 1. Company Profile (Rows 4..10)
    ws.cell(row=4, column=1, value="1. COMPANY PROFILE & LIVE MARKET DATA").font = SECTION_LABEL_FONT
    profile = [
        (f"Current Share Price ({px_lbl})", f"={fs}!$B$8", acct_fmt),
        (f"Diluted Shares Outstanding ({sh_lbl})", f"={fs}!$B$9", NUM_FMT_ACCOUNTING),
        (f"Market Capitalization ({unit_lbl})", f"={fs}!$B$10", acct_fmt),
        ("Primary Exchange", f"={fs}!$B$11", "@"),
        ("Reporting Currency", f"={fs}!$B$7", "@"),
        ("Coverage Stance", "ACTIVE INSTITUTIONAL COVERAGE", "@"),
    ]
    for r_i, (lbl, val, fmt) in enumerate(profile, start=5):
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=True)
        is_f = isinstance(val, str) and val.startswith("=")
        format_cell(ws.cell(row=r_i, column=2), val, fmt, GREEN_LINK_BOLD if is_f else SECTION_LABEL_FONT, align="right" if is_f else "left")

    # 2. Valuation Summary & Equity Bridge (Rows 12..20)
    ws.cell(row=12, column=1, value="2. VALUATION SUMMARY & EQUITY BRIDGE").font = SECTION_LABEL_FONT
    val_rows = [
        (f"Implied Enterprise Value ({unit_lbl})", dcf_refs["ev_cell"], acct_fmt, True),
        (f"Less: Net Debt ({unit_lbl})", dcf_refs["net_debt_cell"], acct_fmt, False),
        (f"Implied Equity Value ({unit_lbl})", dcf_refs["eq_cell"], acct_fmt, True),
        (f"DCF Intrinsic Value / Share ({px_lbl})", dcf_refs["iv_cell"], acct_fmt, True),
        (f"Comps Median Implied Price ({px_lbl})", comps_px_ref, acct_fmt, True),
        (f"Current Market Price ({px_lbl})", f"={fs}!$B$8", acct_fmt, False),
        ("Implied Upside / (Downside) %", dcf_refs["upside_cell"], NUM_FMT_PERCENTAGE, True),
        ("Valuation Stance", dcf_refs["verdict_cell"], "@", True),
    ]
    for r_i, (lbl, val, fmt, is_b) in enumerate(val_rows, start=13):
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_b)
        format_cell(ws.cell(row=r_i, column=2), val, fmt, GREEN_LINK_BOLD if is_b else GREEN_LINK_FONT, fill=HIGHLIGHT_FILL if r_i in (16, 17, 19) else None)

    # 3. Quantitative Verdict + 5 Pillars (Rows 22..29)
    ws.cell(row=22, column=1, value="3. QUANTITATIVE VERDICT (RATING, SCORE & 5 PILLARS)").font = SECTION_LABEL_FONT
    style_row_header(ws.cell(row=23, column=1), f"Quant Rating: {own_refs['verdict_label']}", is_bold=True)
    format_cell(ws.cell(row=23, column=2), own_refs["verdict_score_cell"], '0.0"/100"', GREEN_LINK_BOLD, fill=HIGHLIGHT_FILL, border=TOTAL_BORDER)
    ws.cell(row=23, column=3, value=sanitize_text(rec_data.get("rating") or own_refs["verdict_label"])).font = MUTED_LABEL_FONT

    pillars = rec_data.get("pillars") or []
    for idx, p in enumerate(pillars[:5], start=24):
        style_row_header(ws.cell(row=idx, column=1), f"  {p.get('name') or 'Pillar'} ({p.get('weight_pct', '')}%)", is_indent=True)
        sc = _finite(p.get("score"))
        format_cell(ws.cell(row=idx, column=2), round(sc, 1) if sc is not None else "N/A", '0.0"/100"' if sc is not None else "@", BLACK_FORMULA_FONT)
        ws.cell(row=idx, column=3, value=sanitize_text(p.get("summary") or "")).font = MUTED_LABEL_FONT

    # 4. 4-Pillar Institutional Risk Scorecard (Rows 30..35)
    ws.cell(row=30, column=1, value="4. INSTITUTIONAL 4-PILLAR RISK SCORECARD").font = SECTION_LABEL_FONT
    risk_data: Dict[str, Any] = {}
    try:
        r_obj = calculate_risk_intelligence(company=company, periods=periods, skip_ai=True)
        risk_data = r_obj.model_dump() if hasattr(r_obj, "model_dump") else {}
    except Exception as e:
        logger.warning(f"Executive summary risk calc note: {e}")

    r_pillars = risk_data.get("pillars") or {}
    comp_r_score = _finite(risk_data.get("overall_score"))
    comp_r_tier = risk_data.get("risk_level")

    def _rp(k: str) -> Tuple[Any, str]:
        d = r_pillars.get(k) or {}
        sc = _finite(d.get("pillar_score"))
        tier = d.get("risk_level")
        return (round(sc, 1) if sc is not None else "N/A", f"{tier} Risk" if tier else "Score unavailable")

    risk_list = [
        ("1. Leverage & Liquidity Risk", *_rp("leverage_liquidity")),
        ("2. Profitability & Margin Stability", *_rp("profitability_stability")),
        ("3. Valuation Stretch Risk", *_rp("valuation_stretch")),
        ("4. Earnings Quality & Cash Conversion", *_rp("earnings_quality")),
        ("COMPOSITE RISK SCORE (0-100)", round(comp_r_score, 1) if comp_r_score is not None else "N/A", f"Overall Tier: {comp_r_tier}" if comp_r_tier else "Unavailable"),
    ]
    for r_i, (lbl, sc, desc) in enumerate(risk_list, start=31):
        is_tot = (r_i == 35)
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=is_tot)
        format_cell(ws.cell(row=r_i, column=2), sc, '0.0"/100"' if isinstance(sc, float) else "@", BLACK_FORMULA_BOLD if is_tot else BLACK_FORMULA_FONT, fill=HIGHLIGHT_FILL if is_tot else None, border=TOTAL_BORDER if is_tot else DATA_BORDER)
        ws.cell(row=r_i, column=3, value=sanitize_text(desc)).font = MUTED_LABEL_FONT

    # 5. Shareholding Summary (Rows 37..40)
    ws.cell(row=37, column=1, value="5. SHAREHOLDING PATTERN SUMMARY").font = SECTION_LABEL_FONT
    for r_i, (lbl, ref) in enumerate([
        ("Promoters / Insiders %", own_refs["promoters_cell"]),
        ("Institutions (FII + DII) %", own_refs["institutions_cell"]),
        ("Public & Retail %", own_refs["public_cell"]),
    ], start=38):
        style_row_header(ws.cell(row=r_i, column=1), lbl, is_bold=True)
        format_cell(ws.cell(row=r_i, column=2), ref, NUM_FMT_PERCENTAGE, GREEN_LINK_BOLD)

    # 6. Right-Side Valuation Benchmark Table & Native Bar Chart (Cols E:F)
    ws.cell(row=4, column=5, value="Valuation Benchmark").font = HEADER_FONT
    ws.cell(row=4, column=5).fill = NAVY_FILL
    ws.cell(row=4, column=6, value=f"Price ({px_lbl})").font = HEADER_FONT
    ws.cell(row=4, column=6).fill = NAVY_FILL

    chart_rows = [
        ("Current Price", f"={fs}!$B$8"),
        ("Comps Median", comps_px_ref),
        ("DCF Bear Case", dcf_refs["sens_bear_cell"]),
        ("DCF Base Fair Value", dcf_refs["iv_cell"]),
        ("DCF Bull Case", dcf_refs["sens_bull_cell"]),
    ]
    for idx, (m_lbl, m_ref) in enumerate(chart_rows, start=5):
        ws.cell(row=idx, column=5, value=m_lbl).font = Font(name="Calibri", size=9, bold=True, color="0F172A")
        format_cell(ws.cell(row=idx, column=6), m_ref, acct_fmt, GREEN_LINK_FONT)

    try:
        chart = BarChart()
        chart.type = "col"
        chart.style = 11
        chart.title = f"Valuation Summary: Current Price vs. Fair Value ({px_lbl})"
        chart.y_axis.title = f"Share Price ({px_lbl})"
        chart.x_axis.title = "Valuation Benchmark"
        chart.height = 11
        chart.width = 16
        data = Reference(ws, min_col=6, min_row=4, max_row=4 + len(chart_rows))
        cats = Reference(ws, min_col=5, min_row=5, max_row=4 + len(chart_rows))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.legend = None
        ws.add_chart(chart, "E11")
    except Exception as e:
        logger.warning(f"Executive summary chart warning: {e}")

    autofit_columns(ws, min_col=1, max_col=9)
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
    Builds the complete 8-Tab Institutional Wall Street Financial Model (.xlsx):
    1. Executive Summary
    2. 3-Statement Financials
    3. Common Size
    4. Ratio Analysis
    5. Assumptions & Forecast
    6. WACC & DCF
    7. Comps & Football Field
    8. Ownership & Verdict
    """
    wb = openpyxl.Workbook()
    default_sheet = wb.active

    meta = company.metadata_json or {}
    quote = meta.get("quote", {})
    clean_sym = company.symbol or company.ticker or "NSE"
    currency = (company.currency or "INR").upper()

    annual_list, quarterly_list = _extract_periods(periods)
    if not annual_list:
        annual_list = [{"fiscal_year": 2026, "fiscal_period": "FY2026"}]

    peers_payload: Dict[str, Any] = {}
    try:
        peers_payload = get_sector_peers(clean_sym, db) or {}
    except Exception as e:
        logger.warning(f"Peers fetch warning in Excel exporter ({clean_sym}): {e}")
    peers_list = peers_payload.get("peers") or []

    rec_data: Dict[str, Any] = {}
    try:
        rec_data = calculate_recommendation(company, periods, db=db, include_live_ownership=False) or {}
    except Exception as e:
        logger.warning(f"Recommendation calc warning in Excel exporter ({clean_sym}): {e}")

    own_data: Dict[str, Any] = {}
    try:
        own_data = get_company_ownership(clean_sym, db=db, company=company) or {}
    except Exception as e:
        logger.warning(f"Ownership fetch warning in Excel exporter ({clean_sym}): {e}")

    # Build sheets cleanly (WACC & DCF before Ratio Analysis so tax_ref resolves directly)
    _, latest_hist_col, _ = _build_three_statement_financials(wb, company, annual_list, quarterly_list, quote)
    _build_common_size(wb, annual_list, currency)
    _, horizon, fc_proj_cols = _build_assumptions_and_forecast(
        wb,
        company,
        annual_list,
        latest_hist_col=latest_hist_col,
        fcf_growth_override=fcf_growth,
        projection_years=projection_years,
    )
    _, dcf_refs = _build_wacc_and_dcf(
        wb,
        company,
        peers_list,
        quote=quote,
        latest_hist_col=latest_hist_col,
        fc_proj_cols=fc_proj_cols,
        horizon=horizon,
        wacc_override=wacc,
        terminal_growth_override=terminal_growth,
    )
    _build_ratio_analysis(wb, annual_list, tax_ref=dcf_refs["tax_cell"])
    _build_comps_and_football_field(wb, company, peers_list, latest_hist_col=latest_hist_col, dcf_refs=dcf_refs)
    _build_ownership_and_verdict(wb, company, rec_data=rec_data, own_data=own_data)

    # Resolve exact dynamic cross-sheet cells before building Executive Summary
    ws_comps = wb["Comps & Football Field"]
    comps_med_row = next(
        (r for r in range(1, ws_comps.max_row + 1) if ws_comps.cell(row=r, column=1).value == "Comps Composite Median Implied Share Price"),
        20,
    )
    comps_px_ref = f"='Comps & Football Field'!F{comps_med_row}"

    ws_own = wb["Ownership & Verdict"]
    v_row = next(
        (r for r in range(1, ws_own.max_row + 1) if str(ws_own.cell(row=r, column=1).value or "").startswith("QUANTITATIVE VERDICT:")),
        11,
    )
    prom_row = next((r for r in range(1, ws_own.max_row + 1) if ws_own.cell(row=r, column=1).value == "Promoters / Insiders %"), 16)
    inst_row = next((r for r in range(1, ws_own.max_row + 1) if str(ws_own.cell(row=r, column=1).value or "").startswith("Institutional Investors")), 17)
    pub_row = next((r for r in range(1, ws_own.max_row + 1) if ws_own.cell(row=r, column=1).value == "Public & Retail Float %"), 18)

    own_refs = {
        "verdict_label": rec_data.get("verdict") or "HOLD",
        "verdict_score_cell": f"='Ownership & Verdict'!C{v_row}",
        "promoters_cell": f"='Ownership & Verdict'!B{prom_row}",
        "institutions_cell": f"='Ownership & Verdict'!B{inst_row}",
        "public_cell": f"='Ownership & Verdict'!B{pub_row}",
    }

    _build_executive_summary(
        wb,
        company,
        periods,
        dcf_refs=dcf_refs,
        comps_px_ref=comps_px_ref,
        own_refs=own_refs,
        rec_data=rec_data,
    )

    # Reorder tabs into exact institutional sequence 1..8
    desired_order = [
        "Executive Summary",
        "3-Statement Financials",
        "Common Size",
        "Ratio Analysis",
        "Assumptions & Forecast",
        "WACC & DCF",
        "Comps & Football Field",
        "Ownership & Verdict",
    ]
    wb._sheets = [wb[name] for name in desired_order if name in wb.sheetnames]

    # Register workbook Named Ranges for Excel auditability
    named_defs = {
        "SharePrice": "'3-Statement Financials'!$B$8",
        "DilutedShares": "'3-Statement Financials'!$B$9",
        "MarketCap": "'3-Statement Financials'!$B$10",
        "LatestCash": f"'3-Statement Financials'!${latest_hist_col}$54",
        "LatestDebt": f"'3-Statement Financials'!${latest_hist_col}$44",
        "FinalWACC": dcf_refs["wacc_cell"].lstrip("="),
        "DCFIntrinsicValue": dcf_refs["iv_cell"].lstrip("="),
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

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
