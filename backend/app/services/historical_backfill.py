"""
FinSight AI — Screener.in 10-Year Historical Data Backfill Engine
=================================================================
Fetches consolidated (fallback standalone) 10-year financial statement tables
(FY2017–FY2026) for Indian NSE/BSE equities from Screener.in public pages.
Converts ₹ Crores to raw INR (* 1e7) and returns normalized FinancialPeriodRecord objects.
Strict 10-second timeout with deterministic try/except error shielding.
"""

import re
import logging
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional
import httpx
from bs4 import BeautifulSoup
from app.schemas.dataset import FinancialPeriodRecord

logger = logging.getLogger("finsight.historical_backfill")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def _parse_val(raw_text: str) -> Optional[float]:
    """Parses a table cell string into a float, handling commas, %, and accounting parentheses."""
    if not raw_text:
        return None
    s = raw_text.strip().replace(",", "").replace("%", "")
    if not s or s in ("-", "—", "N/A", "nan"):
        return None
    # Wall Street / accounting parentheses e.g. (1,234)
    if s.startswith("(") and s.endswith(")"):
        s = f"-{s[1:-1]}"
    try:
        return float(s)
    except ValueError:
        return None


def _fetch_screener_html(clean_sym: str, marker: str = "profit-loss") -> str:
    """Fetches consolidated (fallback standalone) HTML from Screener.in for an Indian symbol."""
    if not clean_sym:
        return ""
    urls = [
        f"https://www.screener.in/company/{clean_sym}/consolidated/",
        f"https://www.screener.in/company/{clean_sym}/",
    ]
    with httpx.Client(timeout=4.5, headers=HEADERS, follow_redirects=True) as client:
        for url in urls:
            try:
                resp = client.get(url)
                if resp.status_code == 200 and marker in resp.text:
                    return resp.text
            except Exception as ex:
                logger.debug(f"Screener fetch attempt for {url} encountered: {ex}")
    return ""


def fetch_screener_shareholding(symbol: str) -> Optional[Dict[str, Any]]:
    """
    Fetches the latest NSE quarterly Shareholding Pattern (Promoters, FIIs, DIIs, Govt, Public)
    from Screener.in when Yahoo Finance returns 0% on cloud IPs for Indian stocks.
    """
    clean_sym = symbol.replace(".NS", "").replace(".BO", "").strip().upper()
    html_text = _fetch_screener_html(clean_sym, marker='id="shareholding"')
    if not html_text:
        return None

    try:
        soup = BeautifulSoup(html_text, "html.parser")
        sec = soup.find("section", id="shareholding")
        if not sec:
            return None
        table = sec.find("table")
        if not table:
            return None

        thead = table.find("thead")
        headers = [th.get_text(" ", strip=True) for th in (thead.find_all("th") if thead else [])]
        as_of_label = headers[-1] if len(headers) > 1 else None

        promoters: Optional[float] = None
        fiis: Optional[float] = None
        diis: Optional[float] = None
        govt: Optional[float] = None
        public_pct: Optional[float] = None

        tbody = table.find("tbody") or table
        for tr in tbody.find_all("tr"):
            cells = tr.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            label = cells[0].get_text(" ", strip=True).replace("+", "").strip().lower()
            # Take latest non-empty value from right to left
            latest_val: Optional[float] = None
            for cell in reversed(cells[1:]):
                parsed = _parse_val(cell.get_text(strip=True))
                if parsed is not None:
                    latest_val = parsed
                    break
            if latest_val is None:
                continue

            if "promoter" in label and promoters is None:
                promoters = latest_val
            elif "fii" in label and fiis is None:
                fiis = latest_val
            elif "dii" in label and diis is None:
                diis = latest_val
            elif ("government" in label or "govt" in label) and govt is None:
                govt = latest_val
            elif "public" in label and public_pct is None:
                public_pct = latest_val

        if promoters is None and fiis is None and diis is None and public_pct is None:
            return None

        inst_parts = [v for v in (fiis, diis, govt) if v is not None]
        institutions = round(sum(inst_parts), 2) if inst_parts else None
        promoters_val = round(promoters, 2) if promoters is not None else 0.0
        inst_val = max(0.0, min(100.0, institutions or 0.0))
        if promoters_val + inst_val > 100.0:
            inst_val = round(max(0.0, 100.0 - promoters_val), 2)
        pub_val = round(public_pct, 2) if public_pct is not None else round(max(0.0, 100.0 - promoters_val - inst_val), 2)

        return {
            "promoters_insiders_pct": promoters_val,
            "institutions_pct": inst_val,
            "fii_pct": round(fiis, 2) if fiis is not None else None,
            "dii_pct": round(diis, 2) if diis is not None else None,
            "public_retail_pct": max(0.0, min(100.0, pub_val)),
            "as_of": as_of_label,
            "source": "Screener.in (NSE SHP)",
            "has_data": True,
        }
    except Exception as exc:
        logger.debug(f"Screener shareholding parse error for {clean_sym}: {exc}")
        return None


def fetch_screener_10y_periods(symbol: str) -> List[FinancialPeriodRecord]:
    """
    Scrapes 10-year consolidated (fallback standalone) P&L, Balance Sheet, and Cash Flow
    tables for an Indian equity from Screener.in.
    Returns normalized FinancialPeriodRecord instances for FY2017–FY2026.
    """
    clean_sym = symbol.replace(".NS", "").replace(".BO", "").strip().upper()
    html_text = _fetch_screener_html(clean_sym, marker="profit-loss")

    if not html_text:
        logger.warning(f"Could not retrieve Screener 10Y data for {clean_sym}")
        return []

    try:
        soup = BeautifulSoup(html_text, "html.parser")
        yearly_data: Dict[int, Dict[str, Any]] = {}

        # 1. Parse table sections
        section_configs = [
            ("profit-loss", "pl"),
            ("balance-sheet", "bs"),
            ("cash-flow", "cf"),
        ]

        for sec_id, _ in section_configs:
            sec = soup.find("section", id=sec_id)
            if not sec:
                continue
            table = sec.find("table")
            if not table:
                continue

            thead = table.find("thead")
            if not thead:
                continue

            # Parse header columns -> years
            header_th = [th.get_text(strip=True) for th in thead.find_all("th")]
            col_to_year: Dict[int, int] = {}
            for col_idx, h_text in enumerate(header_th):
                m = re.search(r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[ -]?(\d{2,4})", h_text, re.IGNORECASE)
                if m:
                    raw_yr = m.group(1)
                    yr = 2000 + int(raw_yr) if len(raw_yr) == 2 else int(raw_yr)
                    if 2015 <= yr <= 2027:
                        col_to_year[col_idx] = yr
                        if yr not in yearly_data:
                            yearly_data[yr] = {}

            tbody = table.find("tbody")
            if not tbody:
                continue

            for tr in tbody.find_all("tr"):
                cells = [c.get_text(strip=True) for c in tr.find_all(["td", "th"])]
                if not cells:
                    continue
                row_label = cells[0].replace("+", "").strip().lower()

                for col_idx, yr in col_to_year.items():
                    if col_idx < len(cells):
                        val = _parse_val(cells[col_idx])
                        if val is not None:
                            yearly_data[yr][row_label] = val

        if not yearly_data:
            return []

        # 2. Build canonical FinancialPeriodRecord instances
        cur_yr = datetime.now(timezone.utc).year
        min_yr, max_yr = cur_yr - 12, cur_yr + 1
        records: List[FinancialPeriodRecord] = []
        for yr in sorted(yearly_data.keys()):
            if yr < min_yr or yr > max_yr:
                continue

            d = yearly_data[yr]
            # Detect Screener Bank/Finance P&L structure ("financing profit" instead of "operating profit")
            is_bank_table = ("financing profit" in d) or ("sales" not in d and "revenue" in d and "interest" in d and "operating profit" not in d)

            sales_cr = d.get("sales") if d.get("sales") is not None else d.get("revenue")
            oth_inc_cr = d.get("other income")
            interest_cr = d.get("interest")
            exp_cr = d.get("expenses")
            op_prof_cr = d.get("operating profit")
            depr_cr = d.get("depreciation")

            if is_bank_table and sales_cr is not None:
                # Match Yahoo/IFRS Total Revenue for Banks = Net Interest Income + Non-Interest Income
                net_banking_cr = sales_cr - (interest_cr or 0.0) + (oth_inc_cr or 0.0)
                rev = round(net_banking_cr * 1e7, 2)
                op_exp = round(exp_cr * 1e7, 2) if exp_cr is not None else None
                depr = round(depr_cr * 1e7, 2) if depr_cr is not None else None
                op_inc = None
                ebit = None
                ebitda = None
                opm_pct = None
            else:
                rev = round(sales_cr * 1e7, 2) if sales_cr is not None else None
                op_exp = round(exp_cr * 1e7, 2) if exp_cr is not None else None
                depr = round(depr_cr * 1e7, 2) if depr_cr is not None else None
                # Screener's "Operating Profit" is EBITDA (before D&A); subtracting Depreciation gives EBIT
                ebitda = round(op_prof_cr * 1e7, 2) if op_prof_cr is not None else None
                op_inc = round((op_prof_cr - (depr_cr or 0.0)) * 1e7, 2) if op_prof_cr is not None else None
                ebit = op_inc
                opm_pct = d.get("opm %")
                if opm_pct is None and op_inc is not None and rev and rev > 0:
                    opm_pct = round((op_inc / rev) * 100.0, 2)

            oth_inc = round(oth_inc_cr * 1e7, 2) if oth_inc_cr is not None else None
            interest = round(interest_cr * 1e7, 2) if interest_cr is not None else None

            pbt_cr = d.get("profit before tax")
            pbt = round(pbt_cr * 1e7, 2) if pbt_cr is not None else None

            net_inc_cr = d.get("net profit")
            net_inc = round(net_inc_cr * 1e7, 2) if net_inc_cr is not None else None

            tax_exp = round(pbt - net_inc, 2) if (pbt is not None and net_inc is not None) else None

            # EPS is already in ₹ per share (do not multiply by 1e7)
            eps = d.get("eps in rs") or d.get("eps")

            # Balance sheet (reconciling A = L + E + MI without Screener's "Total Liabilities == Total Assets" bug)
            fixed_assets_cr = d.get("fixed assets")
            net_ppe = round(fixed_assets_cr * 1e7, 2) if fixed_assets_cr is not None else None

            investments_cr = d.get("investments")
            investments = round(investments_cr * 1e7, 2) if investments_cr is not None else None

            other_assets_cr = d.get("other assets")
            other_assets = round(other_assets_cr * 1e7, 2) if other_assets_cr is not None else None
            receivables = round(d["receivables"] * 1e7, 2) if d.get("receivables") is not None else None
            inventory = round(d["inventories"] * 1e7, 2) if d.get("inventories") is not None else None
            cash = round(d["cash equivalents"] * 1e7, 2) if d.get("cash equivalents") is not None else None

            tot_assets_cr = d.get("total assets")
            tot_assets = round(tot_assets_cr * 1e7, 2) if tot_assets_cr is not None else None

            borrowings_cr = d.get("borrowings")
            tot_debt = round(borrowings_cr * 1e7, 2) if borrowings_cr is not None else None

            other_liab_cr = d.get("other liabilities")
            other_liab = round(other_liab_cr * 1e7, 2) if other_liab_cr is not None else None

            min_int_cr = d.get("minority interest")
            min_int = round(min_int_cr * 1e7, 2) if min_int_cr is not None else None

            equity_cap_cr = d.get("equity capital")
            reserves_cr = d.get("reserves")
            share_capital = round(equity_cap_cr * 1e7, 2) if equity_cap_cr is not None else None
            retained_earnings = round(reserves_cr * 1e7, 2) if reserves_cr is not None else None
            tot_equity = None
            if equity_cap_cr is not None or reserves_cr is not None:
                tot_equity = round(((equity_cap_cr or 0.0) + (reserves_cr or 0.0)) * 1e7, 2)
            div_payout_pct = d.get("dividend payout %")

            # Screener's "Total Liabilities" row includes Equity Capital + Reserves (= Total Assets).
            # True Total Liabilities (excluding Equity) = Borrowings + Other Liabilities (or Assets - Equity - MI).
            raw_screener_tl_cr = d.get("total liabilities")
            if tot_debt is not None or other_liab is not None:
                tot_liab = round((tot_debt or 0.0) + (other_liab or 0.0), 2)
                if tot_assets is not None and tot_equity is not None:
                    expected_tl = round(max(0.0, tot_assets - tot_equity - (min_int or 0.0)), 2)
                    if abs(tot_liab - expected_tl) > max(1e5, 0.02 * tot_assets):
                        tot_liab = expected_tl
            elif tot_assets is not None and tot_equity is not None:
                tot_liab = round(max(0.0, tot_assets - tot_equity - (min_int or 0.0)), 2)
            elif raw_screener_tl_cr is not None and tot_assets_cr is not None and abs(raw_screener_tl_cr - tot_assets_cr) > 0.02 * max(1.0, tot_assets_cr):
                tot_liab = round(raw_screener_tl_cr * 1e7, 2)
            else:
                tot_liab = None

            # Cash flow (strictly from reported rows, NEVER fabricate CapEx from depr * 0.85)
            cfo_cr = d.get("cash from operating activity") if d.get("cash from operating activity") is not None else d.get("cfo")
            cfo = round(cfo_cr * 1e7, 2) if cfo_cr is not None else None

            cfi_cr = d.get("cash from investing activity")
            cfi = round(cfi_cr * 1e7, 2) if cfi_cr is not None else None

            cff_cr = d.get("cash from financing activity")
            cff = round(cff_cr * 1e7, 2) if cff_cr is not None else None

            net_cf_cr = d.get("net cash flow")
            net_change_cash = round(net_cf_cr * 1e7, 2) if net_cf_cr is not None else None

            fcf_cr = d.get("free cash flow")
            capex_cr = d.get("fixed assets purchased") or d.get("purchase of fixed assets")
            if capex_cr is not None:
                capex = round(abs(capex_cr) * 1e7, 2)
                fcf = round(cfo - capex, 2) if cfo is not None else (round(fcf_cr * 1e7, 2) if fcf_cr is not None else None)
            elif fcf_cr is not None:
                fcf = round(fcf_cr * 1e7, 2)
                capex = round(max(0.0, cfo - fcf), 2) if cfo is not None else None
            else:
                capex = None
                fcf = None

            rec = FinancialPeriodRecord(
                fiscal_year=yr,
                fiscal_period=f"FY{yr}",
                statement_type="annual_combined",
                revenue=rev,
                operating_expenses=op_exp,
                operating_income=op_inc,
                opm_pct=opm_pct,
                ebit=ebit,
                ebitda=ebitda,
                other_income=oth_inc,
                interest_expense=interest,
                depreciation_amortization=depr,
                profit_before_tax=pbt,
                tax_expense=tax_exp,
                net_income=net_inc,
                eps=eps,
                total_assets=tot_assets,
                cash_and_equivalents=cash,
                receivables=receivables,
                inventory=inventory,
                other_non_current_assets=other_assets,
                total_liabilities=tot_liab,
                total_debt=tot_debt,
                other_liabilities=other_liab,
                minority_interest=min_int,
                common_stock_equity=tot_equity,
                share_capital=share_capital,
                retained_earnings=retained_earnings,
                total_equity=tot_equity,
                dividend_payout_pct=div_payout_pct,
                net_ppe=net_ppe,
                investments=investments,
                operating_cash_flow=cfo,
                capital_expenditure=capex,
                investing_cash_flow=cfi,
                financing_cash_flow=cff,
                net_change_in_cash=net_change_cash,
                free_cash_flow=fcf,
                source=f"Screener.in 10Y ({clean_sym})"
            )
            records.append(rec)

        logger.info(f"Successfully scraped {len(records)} Screener 10Y periods for {clean_sym}")
        return records

    except Exception as parse_err:
        logger.warning(f"Error parsing Screener 10Y for {clean_sym}: {parse_err}")
        return []
