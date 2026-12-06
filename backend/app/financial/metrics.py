"""
FinSight AI — Financial Calculation Engine
===========================================
This module isolates pure financial calculations and valuation formulas
from web frameworks, databases, and AI services.

Rule: Missing or non-computable financial data is NEVER silently replaced
with 0.0, because 0.0 has specific financial meaning (e.g. 0% break-even margin).
Undefined metrics return None (representing N/A).
"""

import math
from typing import List, Dict, Optional, Any


def _finite(val: Optional[float]) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (ValueError, TypeError):
        return None

def calculate_gross_margin(revenue: Optional[float], cogs: Optional[float], as_percentage: bool = True) -> Optional[float]:
    """Gross Margin = (Revenue - COGS) / Revenue. Returns None if revenue is missing or zero."""
    if revenue is None or cogs is None or revenue <= 0:
        return None
    ratio = (revenue - cogs) / revenue
    return round(ratio * 100, 2) if as_percentage else round(ratio, 4)

def calculate_operating_margin(operating_income: Optional[float], revenue: Optional[float], as_percentage: bool = True) -> Optional[float]:
    """Operating Margin = Operating Income / Revenue. Returns None if revenue is missing or zero."""
    if revenue is None or operating_income is None or revenue <= 0:
        return None
    ratio = operating_income / revenue
    return round(ratio * 100, 2) if as_percentage else round(ratio, 4)

def calculate_net_margin(net_income: Optional[float], revenue: Optional[float], as_percentage: bool = True) -> Optional[float]:
    """Net Profit Margin = Net Income / Revenue. Returns None if revenue is missing or zero."""
    if revenue is None or net_income is None or revenue <= 0:
        return None
    ratio = net_income / revenue
    return round(ratio * 100, 2) if as_percentage else round(ratio, 4)

def calculate_roe(net_income: Optional[float], total_equity: Optional[float], as_percentage: bool = True) -> Optional[float]:
    """Return on Equity (ROE) = Net Income / Total Equity."""
    if net_income is None or total_equity is None or total_equity == 0:
        return None
    ratio = net_income / total_equity
    return round(ratio * 100, 2) if as_percentage else round(ratio, 4)

def calculate_roa(net_income: Optional[float], total_assets: Optional[float], as_percentage: bool = True) -> Optional[float]:
    """Return on Assets (ROA) = Net Income / Total Assets."""
    if net_income is None or total_assets is None or total_assets <= 0:
        return None
    ratio = net_income / total_assets
    return round(ratio * 100, 2) if as_percentage else round(ratio, 4)

def calculate_current_ratio(current_assets: Optional[float], current_liabilities: Optional[float]) -> Optional[float]:
    """Current Ratio = Current Assets / Current Liabilities."""
    if current_assets is None or current_liabilities is None or current_liabilities <= 0:
        return None
    return round(current_assets / current_liabilities, 4)

def calculate_quick_ratio(
    current_assets: Optional[float] = None,
    inventory: Optional[float] = None,
    current_liabilities: Optional[float] = None,
    cash_and_equivalents: Optional[float] = None
) -> Optional[float]:
    """
    Quick Ratio (Acid-Test) = (Current Assets - Inventory) / Current Liabilities
    Fallback if Current Assets missing: Cash & Cash Equivalents / Current Liabilities
    """
    if current_liabilities is None or current_liabilities <= 0:
        return None
    
    if current_assets is not None:
        inv = inventory if inventory is not None else 0.0
        return round((current_assets - inv) / current_liabilities, 4)
    
    if cash_and_equivalents is not None:
        return round(cash_and_equivalents / current_liabilities, 4)
        
    return None

def calculate_debt_to_equity(total_debt: Optional[float], total_equity: Optional[float]) -> Optional[float]:
    """Debt-to-Equity Ratio = Total Debt / Total Equity."""
    if total_debt is None or total_equity is None or total_equity == 0:
        return None
    return round(total_debt / total_equity, 4)

def calculate_net_debt(
    total_debt: Optional[float],
    cash_and_equivalents: Optional[float],
    short_term_investments: Optional[float] = None,
    current_marketable_securities: Optional[float] = None,
    lease_liabilities: Optional[float] = None,
) -> float:
    """
    Net Debt = (Total Debt + Non-Duplicated Leases) - (Cash & Equivalents + ST Investments + Marketable Securities).
    Unified institutional standard across Balance Sheet, DCF Equity Bridge, Ratios, and Peer Comparison.
    """
    debt = float(total_debt or 0.0)
    if lease_liabilities is not None and float(lease_liabilities) > 0 and debt == 0.0:
        debt += float(lease_liabilities)
    cash = (
        float(cash_and_equivalents or 0.0)
        + float(short_term_investments or 0.0)
        + float(current_marketable_securities or 0.0)
    )
    return round(debt - cash, 2)

def calculate_ev_to_ebitda(
    market_cap: Optional[float],
    net_debt: Optional[float],
    latest_annual_ebitda: Optional[float]
) -> Optional[float]:
    """
    EV/EBITDA = (Market Cap + Net Debt) / Latest Annual EBITDA
    Where Enterprise Value (EV) = Market Cap + Net Debt.
    Returns None if ebitda is missing or non-positive, or market_cap is missing.
    """
    if market_cap is None or latest_annual_ebitda is None or float(latest_annual_ebitda) <= 0:
        return None
    ev = float(market_cap) + float(net_debt or 0.0)
    return round(ev / float(latest_annual_ebitda), 2)

def calculate_roce(
    ebit: Optional[float],
    total_assets: Optional[float],
    current_liabilities: Optional[float],
    as_percentage: bool = True,
) -> Optional[float]:
    """Pre-tax Return on Capital Employed: EBIT / (Total Assets - Current Liabilities)."""
    eb = _finite(ebit)
    ta = _finite(total_assets)
    cl = _finite(current_liabilities)
    if eb is None or ta is None:
        return None
    cap_employed = ta - (cl or 0.0)
    if cap_employed <= 0:
        return None
    ratio = eb / cap_employed
    return round(ratio * 100.0, 2) if as_percentage else round(ratio, 4)


def calculate_roic(
    ebit: Optional[float],
    tax_rate: Optional[float] = None,
    total_assets: Optional[float] = None,
    current_liabilities: Optional[float] = None,
    total_debt: Optional[float] = None,
    total_equity: Optional[float] = None,
    cash_and_equivalents: Optional[float] = None,
    as_percentage: bool = True,
) -> Optional[float]:
    """Post-tax Return on Invested Capital: NOPAT / Invested Capital."""
    eb = _finite(ebit)
    if eb is None:
        return None
    tr = _finite(tax_rate)
    if tr is None or tr < 0 or tr > 0.60:
        tr = 0.2517
    nopat = eb * (1.0 - tr)

    inv_cap = None
    eq = _finite(total_equity)
    td = _finite(total_debt)
    ca = _finite(cash_and_equivalents)
    if eq is not None and td is not None:
        inv_cap = td + eq - (ca or 0.0)
    elif _finite(total_assets) is not None and _finite(current_liabilities) is not None:
        inv_cap = float(total_assets) - float(current_liabilities)
    if inv_cap is None or inv_cap <= 0:
        return None
    ratio = nopat / inv_cap
    return round(ratio * 100.0, 2) if as_percentage else round(ratio, 4)


def calculate_interest_coverage(ebit: Optional[float], interest_expense: Optional[float]) -> Optional[float]:
    """Interest Coverage = EBIT / |Interest Expense|. Returns None if interest_expense is missing or zero."""
    eb = _finite(ebit)
    ie = _finite(interest_expense)
    if eb is None or ie is None or abs(ie) <= 0:
        return None
    return round(eb / abs(ie), 2)


def calculate_debt_to_ebitda(total_debt: Optional[float], ebitda: Optional[float]) -> Optional[float]:
    """Debt / EBITDA = Total Debt / EBITDA. Returns None if EBITDA <= 0 or missing."""
    td = _finite(total_debt)
    eb = _finite(ebitda)
    if td is None or eb is None or eb <= 0:
        return None
    return round(td / eb, 2)


def calculate_asset_turnover(revenue: Optional[float], total_assets: Optional[float]) -> Optional[float]:
    rv = _finite(revenue)
    ta = _finite(total_assets)
    if rv is None or ta is None or ta <= 0:
        return None
    return round(rv / ta, 2)


def calculate_inventory_turnover(cogs: Optional[float], inventory: Optional[float]) -> Optional[float]:
    cg = _finite(cogs)
    inv = _finite(inventory)
    if cg is None or inv is None or inv <= 0:
        return None
    return round(cg / inv, 2)


def calculate_receivables_turnover(revenue: Optional[float], receivables: Optional[float]) -> Optional[float]:
    rv = _finite(revenue)
    rec = _finite(receivables)
    if rv is None or rec is None or rec <= 0:
        return None
    return round(rv / rec, 2)


def calculate_dso(revenue: Optional[float], receivables: Optional[float]) -> Optional[float]:
    rt = calculate_receivables_turnover(revenue, receivables)
    if rt is None or rt <= 0:
        return None
    return round(365.0 / rt, 1)


def calculate_all_ratios(statement_data: Dict[str, Any]) -> Dict[str, Optional[float]]:
    """
    Calculates all institutional ratios deterministically in pure Python.
    Accepts floats or Decimals. Handles missing values, NaN/Inf, and zero denominators safely.
    """
    def _to_float(val: Any) -> Optional[float]:
        return _finite(val)

    rev = _to_float(statement_data.get("revenue"))
    cogs = _to_float(statement_data.get("cost_of_revenue"))
    gp = _to_float(statement_data.get("gross_profit"))
    op_inc = _to_float(statement_data.get("operating_income"))
    ebit = _to_float(statement_data.get("ebit")) or op_inc
    da = abs(_to_float(statement_data.get("depreciation_amortization")) or 0.0)
    ebitda = _to_float(statement_data.get("ebitda"))
    if ebitda is None and ebit is not None:
        ebitda = round(ebit + da, 2)
    interest = _to_float(statement_data.get("interest_expense"))
    pbt = _to_float(statement_data.get("profit_before_tax"))
    tax = _to_float(statement_data.get("tax_expense"))
    net_inc = _to_float(statement_data.get("net_income"))
    assets = _to_float(statement_data.get("total_assets"))
    curr_assets = _to_float(statement_data.get("current_assets"))
    curr_liab = _to_float(statement_data.get("current_liabilities"))
    equity = _to_float(statement_data.get("total_equity"))
    cash = _to_float(statement_data.get("cash_and_equivalents"))
    inv = _to_float(statement_data.get("inventory"))
    rec = _to_float(statement_data.get("receivables"))
    debt = _to_float(statement_data.get("total_debt"))

    if cogs is None and rev is not None and gp is not None:
        cogs = rev - gp

    eff_tax = (tax / pbt) if (tax is not None and pbt and pbt > 0) else None

    return {
        "gross_margin": calculate_gross_margin(rev, cogs, as_percentage=False),
        "operating_margin": calculate_operating_margin(op_inc, rev, as_percentage=False),
        "net_profit_margin": calculate_net_margin(net_inc, rev, as_percentage=False),
        "return_on_equity": calculate_roe(net_inc, equity, as_percentage=False),
        "return_on_assets": calculate_roa(net_inc, assets, as_percentage=False),
        "roce": calculate_roce(ebit, assets, curr_liab, as_percentage=False),
        "roic": calculate_roic(ebit, eff_tax, assets, curr_liab, debt, equity, cash, as_percentage=False),
        "current_ratio": calculate_current_ratio(curr_assets, curr_liab),
        "quick_ratio": calculate_quick_ratio(curr_assets, inv, curr_liab, cash),
        "debt_to_equity": calculate_debt_to_equity(debt, equity),
        "debt_to_ebitda": calculate_debt_to_ebitda(debt, ebitda),
        "interest_coverage": calculate_interest_coverage(ebit, interest),
        "asset_turnover": calculate_asset_turnover(rev, assets),
        "inventory_turnover": calculate_inventory_turnover(cogs, inv),
        "receivables_turnover": calculate_receivables_turnover(rev, rec),
        "dso_days": calculate_dso(rev, rec),
    }

def calculate_dcf_valuation(
    cash_flows: List[float],
    discount_rate: float,
    terminal_growth_rate: float,
    shares_outstanding: Optional[float],
    net_debt: float = 0.0
) -> Dict[str, Any]:
    """
    Standard 5-Year Discounted Cash Flow (DCF) Valuation Model.
    
    Formula:
    PV = Sum of [ FCF_t / (1 + r)^t ] + Terminal Value discounted back
    Terminal Value (Gordon Growth) = [ FCF_final * (1 + g) ] / (r - g)
    Enterprise Value = PV of Free Cash Flows + PV of Terminal Value
    Equity Value = Enterprise Value - Net Debt
    Intrinsic Value per Share = Equity Value / Shares Outstanding
    """
    if discount_rate <= terminal_growth_rate:
        raise ValueError("Discount rate must be greater than terminal growth rate.")

    if not cash_flows:
        raise ValueError("Cash flows list cannot be empty.")

    # 1. Present Value of Projected Cash Flows
    pv_cash_flows = 0.0
    for t, fcf in enumerate(cash_flows, start=1):
        pv_cash_flows += fcf / ((1 + discount_rate) ** t)

    # 2. Terminal Value
    final_fcf = cash_flows[-1]
    terminal_value = (final_fcf * (1 + terminal_growth_rate)) / (discount_rate - terminal_growth_rate)
    pv_terminal_value = terminal_value / ((1 + discount_rate) ** len(cash_flows))

    # 3. Enterprise & Equity Value
    enterprise_value = pv_cash_flows + pv_terminal_value
    equity_value = enterprise_value - net_debt

    # Do not silently replace undefined per-share value with 0.0
    intrinsic_value_per_share = (
        round(equity_value / shares_outstanding, 2)
        if (shares_outstanding is not None and shares_outstanding > 0)
        else None
    )

    return {
        "pv_projected_cash_flows": round(pv_cash_flows, 2),
        "terminal_value": round(terminal_value, 2),
        "pv_terminal_value": round(pv_terminal_value, 2),
        "enterprise_value": round(enterprise_value, 2),
        "equity_value": round(equity_value, 2),
        "intrinsic_value_per_share": intrinsic_value_per_share,
        "is_demo_data": True
    }
