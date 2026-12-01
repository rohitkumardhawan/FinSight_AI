"""
FinSight AI — Institutional Discounted Cash Flow (DCF) Engine
============================================================
Performs deterministic institutional DCF valuation modeling:
- Auto-seeds defaults from Neon Postgres financial_periods and metadata_json
- 5–10 year Free Cash Flow projection with historical CAGR clamping (4%–22%)
- Gordon Growth Terminal Value & Enterprise/Equity Value calculation
- 5x5 Sensitivity Matrix (WACC vs Terminal Growth)
- Strict validation: wacc > terminal_growth + 0.01 (HTTP 422 on violation)
"""

from typing import List, Dict, Any, Optional
import math
import statistics
import logging
from pydantic import BaseModel, Field
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.financial.metrics import calculate_net_debt
from app.services.sector_taxonomy import resolve_sector_and_industry, strip_exchange_suffix

logger = logging.getLogger(__name__)


class DCFRequest(BaseModel):
    """User-provided parameter overrides for DCF valuation."""
    growth_rate: Optional[float] = Field(None, description="Projected annual FCF growth rate (e.g. 0.10 or 10.0)")
    wacc: Optional[float] = Field(None, description="Weighted Average Cost of Capital (e.g. 0.115 or 11.5)")
    terminal_growth_rate: Optional[float] = Field(None, description="Terminal growth rate (e.g. 0.04 or 4.0)")
    projection_years: Optional[int] = Field(5, ge=5, le=10, description="Projection horizon in years (5 to 10)")
    free_cash_flow: Optional[float] = Field(None, description="Base year Free Cash Flow override")
    net_debt: Optional[float] = Field(None, description="Net debt override (Total Debt - Cash)")
    shares_outstanding: Optional[float] = Field(None, description="Total diluted shares outstanding override")
    current_price: Optional[float] = Field(None, description="Current market share price override")


class ProjectedPeriod(BaseModel):
    year: int
    fiscal_year_label: str
    projected_fcf: float
    discount_factor: float
    pv_fcf: float


class SensitivityMatrix(BaseModel):
    wacc_rates: List[float]
    terminal_growth_rates: List[float]
    matrix: List[List[Optional[float]]]


class DCFResponse(BaseModel):
    symbol: str
    company_name: str
    currency: str
    current_price: float
    intrinsic_value: float
    upside_downside_pct: float
    enterprise_value: float
    equity_value: float
    pv_cash_flows: float
    pv_terminal_value: float
    terminal_value: float
    net_debt: float
    shares_outstanding: float
    fcf_base: float
    fcf_estimated: bool
    growth_rate: float
    historical_cagr: float
    wacc: float
    terminal_growth_rate: float
    projection_years: int
    projected_periods: List[ProjectedPeriod]
    sensitivity_matrix: SensitivityMatrix
    valuation_model: str = "FCFF_DCF"
    cost_of_equity: Optional[float] = None
    cost_of_debt: Optional[float] = None
    beta_used: Optional[float] = None
    book_equity_base: Optional[float] = None
    roe_assumed: Optional[float] = None


def _is_bank_or_nbfc(company: Company) -> bool:
    """Identifies banks, NBFC lenders, and insurers where deposit/debt spreads replace industrial FCFF."""
    sym = (company.symbol or company.ticker or "").upper()
    root = strip_exchange_suffix(sym)
    bank_roots = {
        "HDFCBANK", "ICICIBANK", "SBIN", "KOTAKBANK", "AXISBANK", "INDUSINDBK",
        "BANKBARODA", "PNB", "FEDERALBNK", "IDFCFIRSTB", "AUBANK", "BANDHANBNK",
        "CANBK", "UNIONBANK", "YESBANK", "RBLBANK", "BAJFINANCE", "BAJAJFINSV",
        "JIOFIN", "CHOLAFIN", "SHRIRAMFIN", "MUTHOOTFIN", "PFC", "RECLTD",
        "SBILIFE", "HDFCLIFE", "ICICIPRULI", "ICICIGI", "JPM", "BAC", "WFC", "C",
    }
    if root in bank_roots:
        return True
    sec, ind = resolve_sector_and_industry(sym, company.company_name, company.sector, company.industry)
    ind_l = ind.lower()
    if any(k in ind_l for k in ("bank", "credit services", "insurance", "mortgage", "consumer finance")):
        return True
    name_l = (company.company_name or "").lower()
    if sec.lower() == "financial services" and any(k in name_l for k in ("bank", "finserv", "finance", "insurance")):
        return True
    return False


def _dedupe_annual_periods(periods: List[FinancialPeriod]) -> List[FinancialPeriod]:
    """Filters and deduplicates annual periods ascending by fiscal_year for cross-endpoint parity."""
    raw_annual = [
        p for p in periods
        if p.fiscal_year is not None
        and getattr(p, "statement_type", "") != "quarterly"
        and (not getattr(p, "fiscal_period", "") or str(p.fiscal_period).upper().startswith("FY"))
    ]
    if not raw_annual:
        raw_annual = [p for p in periods if p.fiscal_year is not None]

    by_yr: Dict[int, FinancialPeriod] = {}
    for p in raw_annual:
        yr = int(p.fiscal_year)
        mj = p.metrics_json or {}
        score = sum(
            1 for k in ("revenue", "net_income", "operating_income", "total_equity", "free_cash_flow", "operating_cash_flow")
            if mj.get(k) is not None
        )
        prev = by_yr.get(yr)
        if prev is None:
            by_yr[yr] = p
        else:
            prev_mj = prev.metrics_json or {}
            prev_score = sum(
                1 for k in ("revenue", "net_income", "operating_income", "total_equity", "free_cash_flow", "operating_cash_flow")
                if prev_mj.get(k) is not None
            )
            if score > prev_score:
                by_yr[yr] = p
    return [by_yr[y] for y in sorted(by_yr.keys())]


def calculate_dynamic_wacc_and_capm(
    company: Company,
    latest_metrics: Dict[str, Any],
    market_cap: float,
    is_inr: bool,
    is_bank: bool,
) -> tuple[float, float, Optional[float], float]:
    """
    Computes company-specific CAPM Cost of Equity and after-tax WACC instead of
    applying a flat 11.5% rate across all Indian equities.
    Returns: (wacc_or_ke, cost_of_equity, after_tax_cost_of_debt, beta_used)
    """
    meta = company.metadata_json or {}
    quote = meta.get("quote") or {}
    peer_m = meta.get("peer_metrics") or {}

    rf = 0.070 if is_inr else 0.0425
    erp = 0.055 if is_inr else 0.050

    raw_beta = quote.get("beta") or peer_m.get("beta") or meta.get("beta")
    try:
        beta_val = float(raw_beta) if raw_beta is not None else 1.0
        if not math.isfinite(beta_val) or beta_val <= 0:
            beta_val = 1.0
    except Exception:
        beta_val = 1.0
    beta_clamped = max(0.55, min(1.85, round(beta_val, 3)))

    ke = rf + beta_clamped * erp
    ke = max(0.085 if is_inr else 0.065, min(0.165 if is_inr else 0.145, ke))

    if is_bank:
        # Banks discount Excess Return / Residual Income directly at Cost of Equity (Ke)
        ke_round = round(ke, 3)
        return ke_round, round(ke, 4), None, beta_clamped

    debt = max(0.0, float(latest_metrics.get("total_debt") or 0.0))
    interest = abs(float(latest_metrics.get("interest_expense") or 0.0))
    pbt = latest_metrics.get("profit_before_tax")
    tax_exp = latest_metrics.get("tax_expense")

    eff_tax = 0.25 if is_inr else 0.21
    if pbt and float(pbt) > 0 and tax_exp is not None:
        ratio = float(tax_exp) / float(pbt)
        if 0.05 <= ratio <= 0.40:
            eff_tax = ratio

    if debt > 0 and interest > 0:
        kd_pre = interest / debt
        kd_pre = max(0.055 if is_inr else 0.035, min(0.130 if is_inr else 0.095, kd_pre))
    else:
        kd_pre = 0.085 if is_inr else 0.055

    kd_after = kd_pre * (1.0 - eff_tax)

    eq_weight_val = market_cap if market_cap and market_cap > 0 else float(latest_metrics.get("total_equity") or 0.0)
    total_cap = eq_weight_val + debt
    if total_cap > 0 and eq_weight_val > 0:
        wacc = (eq_weight_val / total_cap) * ke + (debt / total_cap) * kd_after
    else:
        wacc = ke

    wacc_round = round(max(0.080 if is_inr else 0.065, min(0.165 if is_inr else 0.145, wacc)), 3)
    return wacc_round, round(ke, 4), round(kd_after, 4), beta_clamped


def normalize_rate(val: Optional[float]) -> Optional[float]:
    """Converts percentage figures like 11.5 or 4.0 into decimal 0.115 or 0.04."""
    if val is None:
        return None
    if abs(val) > 1.0:
        return round(val / 100.0, 6)
    return round(val, 6)


def calculate_historical_cagr(annual_periods: List[FinancialPeriod]) -> float:
    """
    Computes 3Y-5Y revenue/operating CAGR from available annual periods.
    Clamps the result to 4.0% - 22.0% (0.04 - 0.22), with default fallback of 10.0% (0.10).
    """
    if len(annual_periods) < 2:
        return 0.10

    # Sort ascending by fiscal year
    sorted_periods = sorted(annual_periods, key=lambda p: p.fiscal_year or 0)
    # Pick oldest usable and newest
    first_p = sorted_periods[0]
    last_p = sorted_periods[-1]

    years = (last_p.fiscal_year or 0) - (first_p.fiscal_year or 0)
    if years <= 0:
        return 0.10

    # Try revenue CAGR first
    start_rev = (first_p.metrics_json or {}).get("revenue")
    end_rev = (last_p.metrics_json or {}).get("revenue")

    if start_rev and end_rev and start_rev > 0 and end_rev > 0:
        try:
            cagr = (end_rev / start_rev) ** (1.0 / years) - 1.0
            return max(0.04, min(0.22, round(cagr, 4)))
        except (ValueError, ZeroDivisionError, OverflowError):
            pass

    # Try net income if revenue not available
    start_ni = (first_p.metrics_json or {}).get("net_income")
    end_ni = (last_p.metrics_json or {}).get("net_income")
    if start_ni and end_ni and start_ni > 0 and end_ni > 0:
        try:
            cagr = (end_ni / start_ni) ** (1.0 / years) - 1.0
            return max(0.04, min(0.22, round(cagr, 4)))
        except (ValueError, ZeroDivisionError, OverflowError):
            pass

    return 0.10


def extract_fcf_and_debt(
    annual_periods: List[FinancialPeriod]
) -> tuple[float, bool, float, float, float]:
    """
    Extracts latest FCF, estimation flag, total debt, cash, and net debt.
    Returns: (fcf_base, fcf_estimated, total_debt, cash_and_equiv, net_debt)
    """
    if not annual_periods:
        return 1_000_000.0, True, 0.0, 0.0, 0.0

    sorted_periods = sorted(annual_periods, key=lambda p: p.fiscal_year or 0)
    latest_metrics = (sorted_periods[-1].metrics_json or {})

    # 1. Total Debt & Cash
    total_debt = float(latest_metrics.get("total_debt") or 0.0)
    cash_equiv = float(latest_metrics.get("cash_and_equivalents") or 0.0)
    net_debt = calculate_net_debt(total_debt, cash_equiv)

    # 2. Free Cash Flow resolution
    fcf = latest_metrics.get("free_cash_flow")
    net_income = latest_metrics.get("net_income")

    # Institutional normalization guard:
    # If a company is highly profitable (net_income > 0), but the single-year raw FCF is
    # anomalously depressed (FCF < 25% of Net Income) while Net Debt is significant
    # (such that EV under depressed FCF would be wiped out by debt),
    # normalize FCF to Owner Earnings (Net Income * 0.75).
    is_fcf_anomalous = False
    if net_income and float(net_income) > 0 and fcf is not None:
        fcf_val = float(fcf)
        ni_val = float(net_income)
        if fcf_val <= 0 or (fcf_val < ni_val * 0.25 and net_debt > 0 and fcf_val * 15 < net_debt):
            is_fcf_anomalous = True

    if fcf is not None and float(fcf) > 0 and not is_fcf_anomalous:
        return float(fcf), False, total_debt, cash_equiv, net_debt

    # Try OCF - abs(capex)
    ocf = latest_metrics.get("operating_cash_flow")
    capex = latest_metrics.get("capital_expenditure")
    if ocf is not None and capex is not None:
        calc_fcf = float(ocf) - abs(float(capex))
        if calc_fcf > 0 and (not net_income or calc_fcf >= float(net_income) * 0.25 or net_debt <= 0 or calc_fcf * 15 >= net_debt):
            return calc_fcf, False, total_debt, cash_equiv, net_debt

    # Fallback to net_income * 0.75 (normalized owner earnings)
    if net_income is not None and float(net_income) > 0:
        return float(net_income) * 0.75, True, total_debt, cash_equiv, net_debt

    # Search previous periods for positive FCF
    for p in reversed(sorted_periods[:-1]):
        m = p.metrics_json or {}
        if m.get("free_cash_flow") and float(m["free_cash_flow"]) > 0:
            return float(m["free_cash_flow"]), False, total_debt, cash_equiv, net_debt
        if m.get("net_income") and float(m["net_income"]) > 0:
            return float(m["net_income"]) * 0.8, True, total_debt, cash_equiv, net_debt

    # Fallback to revenue * 0.08
    rev = latest_metrics.get("revenue")
    if rev and float(rev) > 0:
        return float(rev) * 0.08, True, total_debt, cash_equiv, net_debt

    return 100_000_000.0, True, total_debt, cash_equiv, net_debt


def extract_shares_and_price(
    company: Company,
    latest_metrics: Dict[str, Any]
) -> tuple[float, float]:
    """
    Resolves current market price and total diluted shares outstanding.
    Returns: (current_price, shares_outstanding)
    """
    metadata = company.metadata_json or {}
    quote = metadata.get("quote") or {}

    # Current Price
    price = quote.get("current_price") or metadata.get("current_price") or latest_metrics.get("share_price")
    current_price = float(price) if price and float(price) > 0 else 100.0

    # Market Cap (in trading currency)
    market_cap = float(quote.get("market_cap") or metadata.get("market_cap") or 0.0)

    # Direct Shares Outstanding
    raw_shares = quote.get("shares_outstanding") or metadata.get("shares_outstanding") or quote.get("sharesOutstanding")
    shares = float(raw_shares) if raw_shares and float(raw_shares) > 0 else 0.0

    # Sanity check: if shares is available, verify (shares * current_price) matches market_cap within 5%
    if shares > 0 and market_cap > 0 and current_price > 0:
        implied_ratio = (shares * current_price) / market_cap
        if abs(implied_ratio - 1.0) < 0.05:
            return current_price, shares

    if market_cap > 0 and current_price > 0:
        shares = market_cap / current_price
        if shares > 0:
            return current_price, shares

    # Try net_income / eps
    net_inc = latest_metrics.get("net_income")
    eps = latest_metrics.get("eps")
    if net_inc and eps and float(eps) > 0:
        shares = float(net_inc) / float(eps)
        if shares > 0:
            return current_price, shares

    return current_price, 1_000_000.0


def _compute_bank_excess_return_dcf(
    company: Company,
    annual_periods: List[FinancialPeriod],
    latest_metrics: Dict[str, Any],
    quote_meta: Dict[str, Any],
    currency: str,
    is_inr: bool,
    market_cap: float,
    latest_rev: float,
    fx_conv: Any,
    growth_rate: float,
    historical_cagr: float,
    wacc: float,
    terminal_growth: float,
    projection_years: int,
    shares_outstanding: float,
    current_price: float,
    beta_used: float,
) -> DCFResponse:
    """Computes Residual Income / Excess Return valuation for Banks, NBFCs & Insurers."""
    roe_samples: List[float] = []
    for p in annual_periods[-4:]:
        pm = p.metrics_json or {}
        ni_v = pm.get("net_income")
        eq_v = pm.get("total_equity")
        if ni_v is not None and eq_v and float(eq_v) > 0:
            r = float(ni_v) / float(eq_v)
            if 0.02 <= r <= 0.35:
                roe_samples.append(r)

    if roe_samples:
        roe_assumed = float(statistics.median(roe_samples))
    else:
        raw_q_roe = quote_meta.get("returnOnEquity")
        if raw_q_roe is not None:
            roe_assumed = float(raw_q_roe) if abs(float(raw_q_roe)) <= 2.0 else float(raw_q_roe) / 100.0
        else:
            roe_assumed = 0.135
    roe_assumed = max(0.06, min(0.24, round(roe_assumed, 4)))

    book_equity_0 = float(latest_metrics.get("total_equity") or 0.0)
    if is_inr and market_cap > 0 and latest_rev > 0 and (market_cap / latest_rev) > 100 and not fx_conv:
        book_equity_0 = book_equity_0 * 84.5

    latest_year = (annual_periods[-1].fiscal_year or 2026) if annual_periods else 2026
    safe_shares = shares_outstanding if shares_outstanding > 0 else 1.0

    def _eval_bank(disc_rate: float, tg_rate: float) -> tuple[List[ProjectedPeriod], float, float, float, float]:
        periods_out: List[ProjectedPeriod] = []
        pv_er = 0.0
        bv_t = book_equity_0
        for t in range(1, projection_years + 1):
            er_t = bv_t * (roe_assumed - disc_rate)
            df = 1.0 / ((1.0 + disc_rate) ** t)
            pv_t = er_t * df
            pv_er += pv_t
            periods_out.append(ProjectedPeriod(
                year=t,
                fiscal_year_label=f"FY{latest_year + t}",
                projected_fcf=round(er_t, 2),
                discount_factor=round(df, 4),
                pv_fcf=round(pv_t, 2),
            ))
            bv_t = bv_t * (1.0 + growth_rate)

        tv_val = (bv_t * (roe_assumed - disc_rate) * (1.0 + tg_rate)) / (disc_rate - tg_rate)
        pv_tv_val = tv_val / ((1.0 + disc_rate) ** projection_years)
        eq_val = book_equity_0 + pv_er + pv_tv_val
        return periods_out, pv_er, tv_val, pv_tv_val, eq_val

    projected_periods, pv_excess_returns, terminal_value, pv_terminal_value, equity_value = _eval_bank(
        wacc, terminal_growth
    )
    intrinsic_value = max(0.01, round(equity_value / safe_shares, 2))
    upside_downside_pct = round(((intrinsic_value - current_price) / current_price) * 100.0, 2) if current_price > 0 else 0.0

    wacc_rates = [round(wacc + delta, 4) for delta in [-0.02, -0.01, 0.0, 0.01, 0.02]]
    tg_rates = [round(terminal_growth + delta, 4) for delta in [-0.01, -0.005, 0.0, 0.005, 0.01]]
    matrix_rows: List[List[Optional[float]]] = []
    for w in wacc_rates:
        row: List[Optional[float]] = []
        for tg in tg_rates:
            if w <= tg + 0.005:
                row.append(None)
                continue
            _, _, _, _, eq_s = _eval_bank(w, tg)
            row.append(max(0.01, round(eq_s / safe_shares, 2)))
        matrix_rows.append(row)

    return DCFResponse(
        symbol=company.symbol or company.ticker or "UNKNOWN",
        company_name=company.company_name,
        currency=currency,
        current_price=round(current_price, 2),
        intrinsic_value=intrinsic_value,
        upside_downside_pct=upside_downside_pct,
        enterprise_value=round(equity_value, 2),
        equity_value=round(equity_value, 2),
        pv_cash_flows=round(pv_excess_returns, 2),
        pv_terminal_value=round(pv_terminal_value, 2),
        terminal_value=round(terminal_value, 2),
        net_debt=0.0,
        shares_outstanding=round(shares_outstanding, 2),
        fcf_base=round(book_equity_0 * (roe_assumed - wacc), 2),
        fcf_estimated=False,
        growth_rate=round(growth_rate, 4),
        historical_cagr=round(historical_cagr, 4),
        wacc=round(wacc, 4),
        terminal_growth_rate=round(terminal_growth, 4),
        projection_years=projection_years,
        projected_periods=projected_periods,
        sensitivity_matrix=SensitivityMatrix(
            wacc_rates=wacc_rates,
            terminal_growth_rates=tg_rates,
            matrix=matrix_rows,
        ),
        valuation_model="EXCESS_RETURN_BANK",
        cost_of_equity=round(wacc, 4),
        cost_of_debt=None,
        beta_used=beta_used,
        book_equity_base=round(book_equity_0, 2),
        roe_assumed=roe_assumed,
    )


def calculate_dcf(
    company: Company,
    periods: List[FinancialPeriod],
    request: Optional[DCFRequest] = None
) -> DCFResponse:
    """
    Computes an institutional valuation model:
    - Non-financial companies: CAPM-based dynamic WACC + Gordon Growth FCFF DCF
    - Banks / NBFCs / Insurers: Excess Return (Residual Income) over Book Equity at Cost of Equity (Ke)
    Enforces strict validation: discount_rate > terminal_growth + 0.01 (HTTP 422 on violation)
    """
    annual_periods = _dedupe_annual_periods(periods)

    currency = (company.currency or "USD").upper()
    is_inr = (currency == "INR") or (company.symbol or "").endswith((".NS", ".BO"))
    is_bank = _is_bank_or_nbfc(company)

    latest_metrics = (annual_periods[-1].metrics_json or {}) if annual_periods else {}
    quote_meta = (company.metadata_json or {}).get("quote", {})
    market_cap = float(quote_meta.get("market_cap") or quote_meta.get("marketCap") or 0.0)

    default_wacc, ke_val, kd_after_val, beta_used = calculate_dynamic_wacc_and_capm(
        company,
        latest_metrics,
        market_cap,
        is_inr=is_inr,
        is_bank=is_bank,
    )
    default_terminal_growth = 0.040 if is_inr else 0.025
    historical_cagr = calculate_historical_cagr(annual_periods)

    fcf_base_auto, fcf_est_auto, _, _, net_debt_auto = extract_fcf_and_debt(annual_periods)
    current_price_auto, shares_auto = extract_shares_and_price(company, latest_metrics)

    # Safety guard: if company is INR, but market_cap / latest_revenue > 100, ensure FCF & net debt are scaled
    latest_rev = float(latest_metrics.get("revenue") or 0.0)
    fx_conv = quote_meta.get("fx_converted_from") or (company.metadata_json or {}).get("fx_converted_from")
    if is_inr and market_cap > 0 and latest_rev > 0 and (market_cap / latest_rev) > 100 and not fx_conv:
        emergency_fx = 84.5
        logger.warning(
            f"DCF safety guard: applying emergency FX rate {emergency_fx} for {company.symbol} "
            f"(P/S ratio {market_cap/latest_rev:.1f} > 100)"
        )
        fcf_base_auto = fcf_base_auto * emergency_fx
        net_debt_auto = net_debt_auto * emergency_fx

    # 2. Merge overrides from request
    growth_rate = normalize_rate(request.growth_rate) if (request and request.growth_rate is not None) else historical_cagr
    wacc = normalize_rate(request.wacc) if (request and request.wacc is not None) else default_wacc
    terminal_growth = normalize_rate(request.terminal_growth_rate) if (request and request.terminal_growth_rate is not None) else default_terminal_growth
    projection_years = request.projection_years if (request and request.projection_years is not None) else 5
    projection_years = max(5, min(10, projection_years))

    fcf_base = float(request.free_cash_flow) if (request and request.free_cash_flow is not None) else fcf_base_auto
    fcf_estimated = False if (request and request.free_cash_flow is not None) else fcf_est_auto

    net_debt = float(request.net_debt) if (request and request.net_debt is not None) else net_debt_auto
    shares_outstanding = float(request.shares_outstanding) if (request and request.shares_outstanding is not None) else shares_auto
    current_price = float(request.current_price) if (request and request.current_price is not None) else current_price_auto

    # 3. CRITICAL VALIDATION: wacc > terminal_growth + 0.01
    spread = round(wacc - terminal_growth, 6)
    if spread <= 0.01:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"WACC must be at least 1% greater than terminal growth rate (wacc > terminal_growth + 0.01). "
                f"Supplied WACC: {wacc * 100:.2f}%, Terminal Growth: {terminal_growth * 100:.2f}%, Spread: {spread * 100:.2f}%."
            )
        )

    book_equity_0 = float(latest_metrics.get("total_equity") or 0.0)
    if (
        is_bank
        and book_equity_0 > 0
        and not (request and (request.free_cash_flow is not None or request.net_debt is not None))
    ):
        return _compute_bank_excess_return_dcf(
            company=company,
            annual_periods=annual_periods,
            latest_metrics=latest_metrics,
            quote_meta=quote_meta,
            currency=currency,
            is_inr=is_inr,
            market_cap=market_cap,
            latest_rev=latest_rev,
            fx_conv=fx_conv,
            growth_rate=growth_rate,
            historical_cagr=historical_cagr,
            wacc=wacc,
            terminal_growth=terminal_growth,
            projection_years=projection_years,
            shares_outstanding=shares_outstanding,
            current_price=current_price,
            beta_used=beta_used,
        )

    # 4. Project FCFs across projection horizon
    projected_periods: List[ProjectedPeriod] = []
    pv_cash_flows = 0.0
    latest_year = (annual_periods[-1].fiscal_year or 2026) if annual_periods else 2026

    current_fcf = fcf_base
    for t in range(1, projection_years + 1):
        current_fcf = current_fcf * (1.0 + growth_rate)
        discount_factor = 1.0 / ((1.0 + wacc) ** t)
        pv_fcf = current_fcf * discount_factor
        pv_cash_flows += pv_fcf

        projected_periods.append(ProjectedPeriod(
            year=t,
            fiscal_year_label=f"FY{latest_year + t}",
            projected_fcf=round(current_fcf, 2),
            discount_factor=round(discount_factor, 4),
            pv_fcf=round(pv_fcf, 2)
        ))

    # 5. Terminal Value Calculation (Gordon Growth Model)
    # TV_n = [FCF_n * (1 + g)] / (WACC - g)
    fcf_terminal = current_fcf * (1.0 + terminal_growth)
    terminal_value = fcf_terminal / (wacc - terminal_growth)
    pv_terminal_value = terminal_value / ((1.0 + wacc) ** projection_years)

    # 6. Enterprise Value, Equity Value & Per-Share Value
    enterprise_value = pv_cash_flows + pv_terminal_value
    equity_value = enterprise_value - net_debt

    # Guard shares
    safe_shares = shares_outstanding if shares_outstanding > 0 else 1.0
    intrinsic_value = equity_value / safe_shares
    intrinsic_value = max(0.01, round(intrinsic_value, 2))

    # Upside / Downside %
    upside_downside_pct = 0.0
    if current_price > 0:
        upside_downside_pct = round(((intrinsic_value - current_price) / current_price) * 100.0, 2)

    # 7. Compute 5x5 Sensitivity Matrix
    # WACC steps: -2%, -1%, base, +1%, +2%
    # Terminal Growth steps: -1%, -0.5%, base, +0.5%, +1%
    wacc_rates = [round(wacc + delta, 4) for delta in [-0.02, -0.01, 0.0, 0.01, 0.02]]
    tg_rates = [round(terminal_growth + delta, 4) for delta in [-0.01, -0.005, 0.0, 0.005, 0.01]]

    matrix_rows: List[List[Optional[float]]] = []
    for w in wacc_rates:
        row: List[Optional[float]] = []
        for tg in tg_rates:
            # Check feasibility
            if w <= tg + 0.005:
                row.append(None)
                continue

            # Calculate discounted CF for this w
            cf_sum = 0.0
            temp_fcf = fcf_base
            for t in range(1, projection_years + 1):
                temp_fcf = temp_fcf * (1.0 + growth_rate)
                cf_sum += temp_fcf / ((1.0 + w) ** t)

            # Terminal Value for this w and tg
            cell_tv = (temp_fcf * (1.0 + tg)) / (w - tg)
            cell_pv_tv = cell_tv / ((1.0 + w) ** projection_years)
            cell_ev = cf_sum + cell_pv_tv
            cell_eq = cell_ev - net_debt
            if cell_eq <= 0:
                # Option value floor: when debt exceeds EV, equity has positive option value on EV
                cell_price = max(0.01, round((cell_ev * 0.05) / safe_shares, 2))
            else:
                cell_price = max(0.01, round(cell_eq / safe_shares, 2))
            row.append(cell_price)
        matrix_rows.append(row)

    return DCFResponse(
        symbol=company.symbol or company.ticker or "UNKNOWN",
        company_name=company.company_name,
        currency=currency,
        current_price=round(current_price, 2),
        intrinsic_value=intrinsic_value,
        upside_downside_pct=upside_downside_pct,
        enterprise_value=round(enterprise_value, 2),
        equity_value=round(equity_value, 2),
        pv_cash_flows=round(pv_cash_flows, 2),
        pv_terminal_value=round(pv_terminal_value, 2),
        terminal_value=round(terminal_value, 2),
        net_debt=round(net_debt, 2),
        shares_outstanding=round(shares_outstanding, 2),
        fcf_base=round(fcf_base, 2),
        fcf_estimated=fcf_estimated,
        growth_rate=round(growth_rate, 4),
        historical_cagr=round(historical_cagr, 4),
        wacc=round(wacc, 4),
        terminal_growth_rate=round(terminal_growth, 4),
        projection_years=projection_years,
        projected_periods=projected_periods,
        sensitivity_matrix=SensitivityMatrix(
            wacc_rates=wacc_rates,
            terminal_growth_rates=tg_rates,
            matrix=matrix_rows
        ),
        valuation_model="FCFF_DCF",
        cost_of_equity=ke_val,
        cost_of_debt=kd_after_val,
        beta_used=beta_used,
    )
