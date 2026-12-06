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

from typing import List, Dict, Any, Optional, Tuple
import math
import time
import statistics
import logging
import numpy as np
import pandas as pd
import yfinance as yf
from pydantic import BaseModel, Field
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.financial.metrics import calculate_net_debt
from app.services.sector_taxonomy import resolve_sector_and_industry, strip_exchange_suffix

logger = logging.getLogger(__name__)

# Cached benchmark index monthly returns (e.g. ^NSEI, ^GSPC) so CAPM regressions don't hammer Yahoo
_INDEX_RETURNS_CACHE: Dict[str, Tuple[pd.Series, float]] = {}
_INDEX_RETURNS_TTL = 43200.0  # 12 hours

# Granular institutional Sector Median Betas (used for Empirical Bayes shrinkage & sector_fallback)
_PSU_OR_MID_BANK_ROOTS = {
    "YESBANK", "PNB", "BANKBARODA", "CANBK", "UNIONBANK", "BANKINDIA",
    "INDIANB", "CENTRALBK", "IOB", "UCOBANK", "MAHABANK", "IDFCFIRSTB",
    "RBLBANK", "BANDHANBNK", "INDUSINDBK", "FEDERALBNK", "AUBANK", "DCBBANK",
    "KARURVYSYA", "SOUTHBANK", "CUB",
}
_LARGE_PRIVATE_BANK_ROOTS = {
    "HDFCBANK", "ICICIBANK", "KOTAKBANK", "AXISBANK", "SBIN",
    "JPM", "BAC", "WFC", "C",
}
_PAINTS_CONSUMER_ROOTS = {
    "ASIANPAINT", "BERGEPAINT", "KANSAINER", "INDIGOPNTS", "AKZOINDIA",
    "PIDILITIND", "HINDUNILVR", "ITC", "NESTLEIND", "BRITANNIA",
    "DABUR", "MARICO", "GODREJCP", "COLPAL", "TATACONSUM",
}


class DCFRequest(BaseModel):
    """User-provided parameter overrides for DCF valuation."""
    growth_rate: Optional[float] = Field(None, description="Stage-1 projected annual FCF growth / book growth rate (e.g. 0.10 or 10.0)")
    wacc: Optional[float] = Field(None, description="Discount rate: WACC or Cost of Equity Ke (e.g. 0.115 or 11.5)")
    terminal_growth_rate: Optional[float] = Field(None, description="Terminal growth rate (e.g. 0.055 or 5.5)")
    projection_years: Optional[int] = Field(None, ge=5, le=10, description="Projection horizon in years (5 to 10; default 10 Non-BFSI, 5 BFSI)")
    free_cash_flow: Optional[float] = Field(None, description="Base year Free Cash Flow override")
    net_debt: Optional[float] = Field(None, description="Net debt override (Total Debt - Cash & Investments)")
    shares_outstanding: Optional[float] = Field(None, description="Total diluted shares outstanding override")
    current_price: Optional[float] = Field(None, description="Current market share price override")
    terminal_roe: Optional[float] = Field(None, description="Terminal ROE override for BFSI Excess Return model (e.g. 0.145 or 14.5)")
    payout_ratio: Optional[float] = Field(None, description="Dividend payout ratio override for BFSI BV roll-forward (e.g. 0.24 or 24.0)")


class ProjectedPeriod(BaseModel):
    year: int
    fiscal_year_label: str
    projected_fcf: float
    discount_factor: float
    pv_fcf: float
    growth_rate: Optional[float] = None
    book_equity_open: Optional[float] = None
    book_equity_close: Optional[float] = None
    roe_pct: Optional[float] = None
    net_income: Optional[float] = None


class SensitivityMatrix(BaseModel):
    wacc_rates: List[float]
    terminal_growth_rates: List[float]
    matrix: List[List[Optional[float]]]
    col_axis_type: str = "terminal_growth"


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
    # Additive institutional fields (Fixes 1-5)
    total_debt: Optional[float] = None
    cash_and_investments: Optional[float] = None
    short_term_investments: Optional[float] = None
    lease_liabilities: Optional[float] = None
    beta_source: Optional[str] = None
    rf_rate: Optional[float] = None
    erp: Optional[float] = None
    terminal_roe: Optional[float] = None
    payout_ratio: Optional[float] = None
    turnaround_mode: bool = False
    turnaround_note: Optional[str] = None
    stage1_years: Optional[int] = None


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


def _get_sector_median_beta(company: Company, is_bank: bool) -> float:
    """Returns granular institutional sector median Beta (never a blanket 1.0 fallback)."""
    sym = (company.symbol or company.ticker or "").upper()
    root = strip_exchange_suffix(sym)
    sec, ind = resolve_sector_and_industry(sym, company.company_name, company.sector, company.industry)
    sec_l = (sec or "").lower()
    ind_l = (ind or "").lower()
    name_l = (company.company_name or "").lower()

    if is_bank:
        if root in _PSU_OR_MID_BANK_ROOTS:
            return 1.10
        if root in _LARGE_PRIVATE_BANK_ROOTS:
            return 0.90
        if any(k in ind_l for k in ("credit services", "insurance")):
            return 1.00
        return 1.05

    if root in _PAINTS_CONSUMER_ROOTS or "paints" in name_l or "consumer defensive" in sec_l or "staples" in sec_l or "household" in ind_l:
        return 0.65
    if "healthcare" in sec_l or "pharma" in ind_l or "drug" in ind_l or "medical" in ind_l:
        return 0.65
    if "technology" in sec_l or "information technology" in ind_l or "software" in ind_l:
        return 0.80
    if any(k in sec_l for k in ("utilities", "communication")) or "telecom" in ind_l:
        return 0.75
    if any(k in sec_l for k in ("industrials", "consumer cyclical")) or any(k in ind_l for k in ("auto", "steel", "metal", "mining", "engineering", "capital")):
        return 1.05
    if "energy" in sec_l or "oil" in ind_l:
        return 0.95
    if "basic materials" in sec_l:
        return 0.95
    return 0.90


def _get_index_monthly_returns(index_sym: str) -> Optional[pd.Series]:
    """Fetches and caches up to 60 monthly returns for the market benchmark index."""
    now = time.monotonic()
    cached = _INDEX_RETURNS_CACHE.get(index_sym)
    if cached and (now - cached[1]) < _INDEX_RETURNS_TTL:
        return cached[0]
    try:
        hist = yf.Ticker(index_sym).history(period="max", interval="1mo")
        if hist is not None and not hist.empty and "Close" in hist.columns:
            closes = hist["Close"].dropna().iloc[-61:]
            ret = closes.pct_change().dropna()
            ret.index = [idx.strftime("%Y-%m") if hasattr(idx, "strftime") else str(idx)[:7] for idx in ret.index]
            ret = ret.groupby(level=0).last().sort_index()
            if len(ret) >= 24:
                _INDEX_RETURNS_CACHE[index_sym] = (ret, now)
                return ret
    except Exception as ex:
        logger.debug(f"Index monthly return fetch skipped for {index_sym}: {ex}")
    return None


def _compute_regression_beta(
    company: Company,
    is_inr: bool,
    sector_beta: float,
) -> Optional[float]:
    """
    Computes 3Y/5Y monthly return OLS regression beta vs ^NSEI (INR) or ^GSPC (USD),
    applies Blume adjustment (0.67 * raw + 0.33), and Vasicek R2 shrinkage toward
    the sector median when idiosyncratic R2 < 0.75, clamped to [0.45, 1.80].
    """
    meta = company.metadata_json or {}
    quote = meta.get("quote") or {}
    price_hist = meta.get("price_history") or quote.get("price_history") or []
    if not isinstance(price_hist, list) or len(price_hist) < 24:
        return None

    px_map: Dict[str, float] = {}
    for pt in price_hist:
        if isinstance(pt, dict) and pt.get("date") and pt.get("price"):
            try:
                p_val = float(pt["price"])
                if math.isfinite(p_val) and p_val > 0:
                    px_map[str(pt["date"])[:7]] = p_val
            except Exception:
                continue
    if len(px_map) < 24:
        return None

    stock_ret = pd.Series(px_map).sort_index().pct_change().dropna()
    index_sym = "^NSEI" if is_inr else "^GSPC"
    mkt_ret = _get_index_monthly_returns(index_sym)
    if mkt_ret is None or len(mkt_ret) < 24:
        return None

    aligned = pd.concat([stock_ret, mkt_ret], axis=1, join="inner").dropna()
    if len(aligned) < 24:
        return None
    aligned = aligned.iloc[-60:]
    s_vals = aligned.iloc[:, 0].to_numpy(dtype=float)
    m_vals = aligned.iloc[:, 1].to_numpy(dtype=float)
    var_m = float(np.var(m_vals, ddof=1))
    if not math.isfinite(var_m) or var_m <= 1e-10:
        return None

    cov_sm = float(np.cov(s_vals, m_vals)[0, 1])
    beta_raw = cov_sm / var_m
    if not math.isfinite(beta_raw) or not (0.15 <= beta_raw <= 2.50):
        return None

    std_s = float(np.std(s_vals, ddof=1))
    std_m = float(np.std(m_vals, ddof=1))
    r2 = 0.0
    if std_s > 1e-9 and std_m > 1e-9:
        corr = cov_sm / (std_s * std_m)
        r2 = max(0.0, min(1.0, corr * corr))

    beta_blume = max(0.45, min(1.80, 0.67 * beta_raw + 0.33))
    w_reg = 1.0 if r2 >= 0.75 else max(0.10, min(0.75, r2 * 0.60))
    beta_est = w_reg * beta_blume + (1.0 - w_reg) * sector_beta
    return max(0.45, min(1.80, round(beta_est, 3)))


def calculate_dynamic_wacc_and_capm_detailed(
    company: Company,
    latest_metrics: Dict[str, Any],
    market_cap: float,
    is_inr: bool,
    is_bank: bool,
) -> tuple[float, float, Optional[float], float, str, float, float]:
    """
    Computes CAPM Cost of Equity and after-tax WACC using India benchmark parameters
    (Rf = 6.8%, ERP = 5.5%) and regression/sector Beta resolution.
    Returns: (wacc_or_ke, cost_of_equity, after_tax_cost_of_debt, beta_used, beta_source, rf, erp)
    """
    meta = company.metadata_json or {}
    quote = meta.get("quote") or {}
    peer_m = meta.get("peer_metrics") or {}

    rf = 0.068 if is_inr else 0.0425
    erp = 0.055 if is_inr else 0.050

    sector_beta = _get_sector_median_beta(company, is_bank)
    reg_beta = _compute_regression_beta(company, is_inr, sector_beta)

    beta_clamped: float
    beta_source: str
    if reg_beta is not None:
        beta_clamped = reg_beta
        beta_source = "regression"
    else:
        raw_beta = quote.get("beta") or peer_m.get("beta") or meta.get("beta")
        beta_val = None
        if raw_beta is not None:
            try:
                parsed = float(raw_beta)
                if math.isfinite(parsed) and parsed >= 0.35:
                    beta_val = parsed
            except Exception:
                beta_val = None
        if beta_val is not None:
            beta_clamped = max(0.45, min(1.80, round(beta_val, 3)))
            beta_source = "quote"
        else:
            beta_clamped = sector_beta
            beta_source = "sector_fallback"

    ke = rf + beta_clamped * erp
    ke = max(0.085 if is_inr else 0.065, min(0.165 if is_inr else 0.145, ke))

    if is_bank:
        # Banks discount Excess Return / Residual Income directly at Cost of Equity (Ke)
        ke_round = round(ke, 4)
        return ke_round, round(ke, 4), None, beta_clamped, beta_source, rf, erp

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

    wacc_round = round(max(0.080 if is_inr else 0.065, min(0.165 if is_inr else 0.145, wacc)), 4)
    return wacc_round, round(ke, 4), round(kd_after, 4), beta_clamped, beta_source, rf, erp


def calculate_dynamic_wacc_and_capm(
    company: Company,
    latest_metrics: Dict[str, Any],
    market_cap: float,
    is_inr: bool,
    is_bank: bool,
) -> tuple[float, float, Optional[float], float]:
    """
    Backward-compatible 4-tuple wrapper around calculate_dynamic_wacc_and_capm_detailed.
    Returns: (wacc_or_ke, cost_of_equity, after_tax_cost_of_debt, beta_used)
    """
    wacc_or_ke, ke, kd_after, beta_clamped, _, _, _ = calculate_dynamic_wacc_and_capm_detailed(
        company, latest_metrics, market_cap, is_inr, is_bank
    )
    return wacc_or_ke, ke, kd_after, beta_clamped


def normalize_rate(val: Optional[float]) -> Optional[float]:
    """Converts percentage figures like 11.5 or 4.0 into decimal 0.115 or 0.04."""
    if val is None:
        return None
    if abs(val) > 1.0:
        return round(val / 100.0, 6)
    return round(val, 6)


def calculate_historical_cagr(annual_periods: List[FinancialPeriod]) -> float:
    """
    Computes multi-year revenue/operating CAGR from available annual periods.
    Clamps Stage-1 baseline growth to 4.0% - 15.0% (0.04 - 0.15), fallback 10.0% (0.10).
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
            return max(0.04, min(0.15, round(cagr, 4)))
        except (ValueError, ZeroDivisionError, OverflowError):
            pass

    # Try net income if revenue not available
    start_ni = (first_p.metrics_json or {}).get("net_income")
    end_ni = (last_p.metrics_json or {}).get("net_income")
    if start_ni and end_ni and start_ni > 0 and end_ni > 0:
        try:
            cagr = (end_ni / start_ni) ** (1.0 / years) - 1.0
            return max(0.04, min(0.15, round(cagr, 4)))
        except (ValueError, ZeroDivisionError, OverflowError):
            pass

    return 0.10


def extract_fcf_and_balance_bridge(annual_periods: List[FinancialPeriod]) -> Dict[str, Any]:
    """
    Extracts normalized FCF and full institutional debt/cash bridge:
    cash_and_investments = cash_and_equivalents + short_term_investments + current_marketable_securities
    total_debt = reported total_debt (or short_term_debt + long_term_debt + lease_liabilities without double-counting)
    net_debt = total_debt - cash_and_investments
    """
    if not annual_periods:
        return {
            "fcf_base": 1_000_000.0,
            "fcf_estimated": True,
            "total_debt": 0.0,
            "lease_liabilities": 0.0,
            "cash_equiv": 0.0,
            "short_term_investments": 0.0,
            "cash_and_investments": 0.0,
            "net_debt": 0.0,
        }

    sorted_periods = sorted(annual_periods, key=lambda p: p.fiscal_year or 0)
    latest_metrics = (sorted_periods[-1].metrics_json or {})

    total_debt_raw = latest_metrics.get("total_debt")
    st_debt = float(latest_metrics.get("short_term_debt") or 0.0)
    lt_debt = float(latest_metrics.get("long_term_debt") or 0.0)
    lease_liab = float(latest_metrics.get("lease_liabilities") or 0.0)
    if total_debt_raw is not None:
        total_debt = float(total_debt_raw)
    else:
        total_debt = round(st_debt + lt_debt + lease_liab, 2)

    cash_equiv = float(latest_metrics.get("cash_and_equivalents") or 0.0)
    short_term_inv = float(latest_metrics.get("short_term_investments") or 0.0)
    mkt_sec = float(latest_metrics.get("current_marketable_securities") or 0.0)
    cash_and_investments = round(cash_equiv + short_term_inv + mkt_sec, 2)
    net_debt = calculate_net_debt(
        total_debt,
        cash_equiv,
        short_term_investments=short_term_inv,
        current_marketable_securities=mkt_sec,
    )

    def _pack(fcf_val: float, estimated: bool) -> Dict[str, Any]:
        return {
            "fcf_base": float(fcf_val),
            "fcf_estimated": estimated,
            "total_debt": round(total_debt, 2),
            "lease_liabilities": round(lease_liab, 2),
            "cash_equiv": round(cash_equiv, 2),
            "short_term_investments": round(short_term_inv, 2),
            "cash_and_investments": cash_and_investments,
            "net_debt": net_debt,
        }

    fcf = latest_metrics.get("free_cash_flow")
    net_income = latest_metrics.get("net_income")

    is_fcf_anomalous = False
    if net_income and float(net_income) > 0 and fcf is not None:
        fcf_val = float(fcf)
        ni_val = float(net_income)
        if fcf_val <= 0 or (fcf_val < ni_val * 0.25 and net_debt > 0 and fcf_val * 15 < net_debt):
            is_fcf_anomalous = True

    if fcf is not None and float(fcf) > 0 and not is_fcf_anomalous:
        return _pack(float(fcf), False)

    ocf = latest_metrics.get("operating_cash_flow")
    capex = latest_metrics.get("capital_expenditure")
    if ocf is not None and capex is not None:
        calc_fcf = float(ocf) - abs(float(capex))
        if calc_fcf > 0 and (not net_income or calc_fcf >= float(net_income) * 0.25 or net_debt <= 0 or calc_fcf * 15 >= net_debt):
            return _pack(calc_fcf, False)

    if net_income is not None and float(net_income) > 0:
        return _pack(float(net_income) * 0.75, True)

    for p in reversed(sorted_periods[:-1]):
        m = p.metrics_json or {}
        if m.get("free_cash_flow") and float(m["free_cash_flow"]) > 0:
            return _pack(float(m["free_cash_flow"]), False)
        if m.get("net_income") and float(m["net_income"]) > 0:
            return _pack(float(m["net_income"]) * 0.8, True)

    rev = latest_metrics.get("revenue")
    if rev and float(rev) > 0:
        return _pack(float(rev) * 0.08, True)

    return _pack(100_000_000.0, True)


def extract_fcf_and_debt(
    annual_periods: List[FinancialPeriod]
) -> tuple[float, bool, float, float, float]:
    """
    Backward-compatible tuple extractor returning:
    (fcf_base, fcf_estimated, total_debt, cash_and_investments, net_debt)
    """
    bridge = extract_fcf_and_balance_bridge(annual_periods)
    return (
        bridge["fcf_base"],
        bridge["fcf_estimated"],
        bridge["total_debt"],
        bridge["cash_and_investments"],
        bridge["net_debt"],
    )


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


def _extract_bfsi_common_equity_and_roe(
    company: Company,
    annual_periods: List[FinancialPeriod],
    latest_metrics: Dict[str, Any],
    quote_meta: Dict[str, Any],
    is_inr: bool,
    market_cap: float,
    latest_rev: float,
    fx_conv: Any,
    shares_outstanding: float,
    current_price: float,
) -> Tuple[float, float]:
    """
    Fix 1: Extracts Common Shareholders' Equity for Banks/NBFCs (excluding Minority Interest
    and hybrid AT1 debt) and cross-validates implied BVPS against reported P/B (>25% divergence guard).
    Computes trailing Common ROE matched to the resolved Common Equity basis.
    Returns: (book_equity_0, roe_start)
    """
    src_latest = str(latest_metrics.get("source") or "")
    sc = latest_metrics.get("share_capital")
    re = latest_metrics.get("retained_earnings")
    cse = latest_metrics.get("common_stock_equity")
    te = latest_metrics.get("total_equity")
    mi = latest_metrics.get("minority_interest")
    ta = latest_metrics.get("total_assets")
    tl = latest_metrics.get("total_liabilities")

    if src_latest.startswith("Screener") and sc is not None and re is not None and (float(sc) + float(re)) > 0:
        raw_common_eq = float(sc) + float(re)
    elif cse is not None and float(cse) > 0:
        raw_common_eq = float(cse)
    else:
        raw_common_eq = float(te or 0.0)
        # Deduct Minority Interest only if total_equity still bundles MI (Assets - Liab == total_equity)
        if mi is not None and float(mi) > 0 and ta is not None and tl is not None and raw_common_eq > 0:
            if abs((float(ta) - float(tl)) - raw_common_eq) < 0.02 * abs(raw_common_eq) and raw_common_eq > float(mi):
                raw_common_eq = max(0.0, raw_common_eq - float(mi))

    if is_inr and market_cap > 0 and latest_rev > 0 and (market_cap / latest_rev) > 100 and not fx_conv:
        raw_common_eq = raw_common_eq * 84.5

    safe_shares = shares_outstanding if shares_outstanding > 0 else 1.0
    reported_pb = quote_meta.get("priceToBook")
    reported_bvps = quote_meta.get("bookValue")
    expected_bvps: Optional[float] = None
    if reported_bvps is not None:
        try:
            if float(reported_bvps) > 0:
                expected_bvps = float(reported_bvps)
        except Exception:
            expected_bvps = None
    if expected_bvps is None and reported_pb is not None and current_price > 0:
        try:
            if float(reported_pb) > 0:
                expected_bvps = current_price / float(reported_pb)
        except Exception:
            expected_bvps = None

    book_equity_0 = raw_common_eq
    pb_adjusted = False
    pb_adj_ratio = 1.0
    if expected_bvps and expected_bvps > 0 and raw_common_eq > 0:
        stmt_bvps = raw_common_eq / safe_shares
        divergence = abs(stmt_bvps - expected_bvps) / expected_bvps
        if divergence > 0.25:
            logger.warning(
                f"BFSI Book Equity sanity check triggered for {company.symbol}: "
                f"stmt BVPS={stmt_bvps:.2f} vs reported BVPS={expected_bvps:.2f} (divergence={divergence:.1%}). "
                f"Adjusting Common Equity base to implied standalone/reported Book Value."
            )
            book_equity_0 = round(expected_bvps * safe_shares, 2)
            pb_adj_ratio = book_equity_0 / raw_common_eq
            pb_adjusted = True

    # Build period Common ROE samples over up to last 4 annual periods
    # (plus older pre-distortion periods if Consolidated mismatch reduced sample size)
    roe_samples: List[float] = []
    latest_roe_sample: Optional[float] = None
    window = annual_periods[-4:]
    prev_adj_eq: Optional[float] = None
    q_ni_common = quote_meta.get("netIncomeToCommon")

    for idx, p in enumerate(window):
        pm = p.metrics_json or {}
        ni_v = pm.get("net_income")
        eq_v = pm.get("common_stock_equity") or pm.get("total_equity")
        if eq_v is None or float(eq_v) <= 0:
            continue
        eq_f = float(eq_v)
        if pb_adjusted and eq_f > book_equity_0 * 0.90:
            eq_f = eq_f * pb_adj_ratio

        ni_f = float(ni_v) if ni_v is not None else None
        if idx == len(window) - 1 and pb_adjusted and q_ni_common is not None:
            try:
                if float(q_ni_common) > (ni_f or 0.0):
                    ni_f = float(q_ni_common)
            except Exception:
                pass

        if ni_f is not None and eq_f > 0:
            # Prefer Average Common Equity when prior year is comparable; else closing Common Equity
            denom = eq_f
            if prev_adj_eq and 0.45 * eq_f <= prev_adj_eq <= 1.65 * eq_f:
                denom = 0.5 * (prev_adj_eq + eq_f)
            r = ni_f / denom
            if pb_adjusted:
                # Also allow opening equity ROE on the post-adjustment latest period if M&A jumped
                r = max(r, ni_f / eq_f)
            if 0.02 <= r <= 0.35:
                roe_samples.append(r)
                latest_roe_sample = r
        prev_adj_eq = eq_f

    # If pb_adjusted triggered on consolidated post-merger years, include pre-merger organic bank years if available
    if pb_adjusted and len(annual_periods) > 4:
        for p in annual_periods[-7:-4]:
            pm = p.metrics_json or {}
            ni_v = pm.get("net_income")
            eq_v = pm.get("common_stock_equity") or pm.get("total_equity")
            if ni_v is not None and eq_v and float(eq_v) > 0:
                r = float(ni_v) / float(eq_v)
                if 0.08 <= r <= 0.25:
                    roe_samples.append(r)

    if roe_samples:
        med_roe = float(statistics.median(roe_samples))
        # For turnaround recoveries where latest ROE is climbing above multi-year depressed median, anchor on latest
        if latest_roe_sample is not None and latest_roe_sample > med_roe and latest_roe_sample < 0.12:
            roe_start = latest_roe_sample
        elif pb_adjusted and med_roe < 0.14:
            # Post-merger standalone common ROE reflects organic banking return
            roe_start = max(med_roe, float(quote_meta.get("returnOnEquity") or 0.0) if (quote_meta.get("returnOnEquity") or 0) > 0.12 else med_roe)
        else:
            roe_start = med_roe
    else:
        raw_q_roe = quote_meta.get("returnOnEquity")
        if raw_q_roe is not None:
            roe_start = float(raw_q_roe) if abs(float(raw_q_roe)) <= 2.0 else float(raw_q_roe) / 100.0
        else:
            roe_start = 0.135

    roe_start = max(0.01, min(0.30, round(roe_start, 4)))
    return round(book_equity_0, 2), roe_start


def _resolve_bank_payout_ratio(
    latest_metrics: Dict[str, Any],
    quote_meta: Dict[str, Any],
    roe_start: float,
    request: Optional[DCFRequest],
) -> float:
    """Resolves trailing payout ratio clamped to [0.0, 0.50] for auto-seeding."""
    if request and request.payout_ratio is not None:
        pr = normalize_rate(request.payout_ratio) or 0.0
        return max(0.0, min(0.90, round(pr, 4)))

    q_pay = quote_meta.get("payoutRatio")
    if q_pay is not None:
        try:
            pf = float(q_pay)
            if math.isfinite(pf) and 0.0 <= pf <= 1.0:
                return max(0.0, min(0.50, round(pf, 4)))
        except Exception:
            pass

    div_paid = latest_metrics.get("dividends_paid")
    ni = latest_metrics.get("net_income")
    if div_paid is not None and ni and float(ni) > 0:
        pf = abs(float(div_paid)) / float(ni)
        return max(0.0, min(0.50, round(pf, 4)))

    div_pct = latest_metrics.get("dividend_payout_pct")
    if div_pct is not None:
        try:
            pf = float(div_pct) / 100.0 if float(div_pct) > 1.0 else float(div_pct)
            if math.isfinite(pf) and pf >= 0:
                return max(0.0, min(0.50, round(pf, 4)))
        except Exception:
            pass

    return 0.20 if roe_start >= 0.09 else 0.0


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
    beta_source: str,
    rf_rate: float,
    erp: float,
    request: Optional[DCFRequest] = None,
) -> DCFResponse:
    """
    Fix 2: Damodaran 2-Stage BFSI Excess Return / Residual Income model:
    - Common Book Equity base with P/B >25% sanity guard
    - Organic retained-earnings BV roll-forward: BV_t = BV_{t-1} + NI_t * (1 - payout_ratio)
    - Linear 5Y ROE fade: roe_start -> terminal_roe
    - Turnaround guardrail: if roe_start < Ke, linear fade toward min(Ke, max(roe_start + 4%, 11.5%))
      and zero terminal value when terminal_roe <= Ke (never capitalizes negative spread into perpetuity).
    """
    book_equity_0, roe_start = _extract_bfsi_common_equity_and_roe(
        company=company,
        annual_periods=annual_periods,
        latest_metrics=latest_metrics,
        quote_meta=quote_meta,
        is_inr=is_inr,
        market_cap=market_cap,
        latest_rev=latest_rev,
        fx_conv=fx_conv,
        shares_outstanding=shares_outstanding,
        current_price=current_price,
    )
    payout_ratio = _resolve_bank_payout_ratio(latest_metrics, quote_meta, roe_start, request)
    latest_year = (annual_periods[-1].fiscal_year or 2026) if annual_periods else 2026
    safe_shares = shares_outstanding if shares_outstanding > 0 else 1.0

    def _resolve_term_roe(disc_rate: float) -> Tuple[float, bool]:
        if request and request.terminal_roe is not None:
            tr = max(0.01, min(0.30, normalize_rate(request.terminal_roe) or roe_start))
            return round(tr, 4), (roe_start < disc_rate)
        # Preserve exact zero-excess-return mathematical identity when caller sets Ke == roe_start
        if abs(disc_rate - roe_start) < 1e-4:
            return roe_start, False
        if roe_start < disc_rate:
            tr = min(disc_rate, max(roe_start + 0.04, 0.115))
            return round(tr, 4), True
        tr = min(roe_start, 0.160)
        return round(tr, 4), False

    base_term_roe, is_turnaround = _resolve_term_roe(wacc)
    turnaround_note: Optional[str] = None
    if is_turnaround:
        turnaround_note = (
            f"Turnaround recovery fade: ROE recovers linearly from {roe_start * 100:.2f}% to "
            f"{base_term_roe * 100:.2f}% over {projection_years}Y with zero terminal excess return "
            f"(ROE_term <= Ke={wacc * 100:.2f}%)."
        )

    def _eval_bank(
        disc_rate: float,
        tg_rate: float,
        term_roe_override: Optional[float] = None,
    ) -> tuple[List[ProjectedPeriod], float, float, float, float]:
        if term_roe_override is not None:
            t_roe = round(max(0.02, min(0.30, term_roe_override)), 4)
        else:
            t_roe, _ = _resolve_term_roe(disc_rate)
        periods_out: List[ProjectedPeriod] = []
        pv_er = 0.0
        bv_t = book_equity_0
        for t in range(1, projection_years + 1):
            alpha = t / float(projection_years)
            roe_t = roe_start + (t_roe - roe_start) * alpha
            ni_t = bv_t * roe_t
            er_t = bv_t * (roe_t - disc_rate)
            df = 1.0 / ((1.0 + disc_rate) ** t)
            pv_t = er_t * df
            pv_er += pv_t
            bv_close = bv_t + ni_t * (1.0 - payout_ratio)
            g_org = roe_t * (1.0 - payout_ratio)
            periods_out.append(ProjectedPeriod(
                year=t,
                fiscal_year_label=f"FY{latest_year + t}",
                projected_fcf=round(er_t, 2),
                discount_factor=round(df, 4),
                pv_fcf=round(pv_t, 2),
                growth_rate=round(g_org, 4),
                book_equity_open=round(bv_t, 2),
                book_equity_close=round(bv_close, 2),
                roe_pct=round(roe_t * 100.0, 2),
                net_income=round(ni_t, 2),
            ))
            bv_t = bv_close

        # Turnaround guardrail: never apply positive terminal growth g to negative/zero excess return
        if t_roe <= disc_rate + 1e-6:
            tv_val = 0.0
        else:
            tv_val = (bv_t * (t_roe - disc_rate) * (1.0 + tg_rate)) / (disc_rate - tg_rate)
        pv_tv_val = tv_val / ((1.0 + disc_rate) ** projection_years)
        eq_val = max(0.01, book_equity_0 + pv_er + pv_tv_val)
        return periods_out, pv_er, tv_val, pv_tv_val, eq_val

    projected_periods, pv_excess_returns, terminal_value, pv_terminal_value, equity_value = _eval_bank(
        wacc, terminal_growth
    )
    intrinsic_value = max(0.01, round(equity_value / safe_shares, 2))
    upside_downside_pct = round(((intrinsic_value - current_price) / current_price) * 100.0, 2) if current_price > 0 else 0.0

    wacc_rates = [round(wacc + delta, 4) for delta in [-0.02, -0.01, 0.0, 0.01, 0.02]]
    if is_turnaround:
        # In turnaround mode TV=0 when ROE_term <= Ke, so sensitivity varies Terminal ROE vs Ke
        col_rates = [round(max(0.02, min(0.30, base_term_roe + delta)), 4) for delta in [-0.02, -0.01, 0.0, 0.01, 0.02]]
        col_axis_type = "terminal_roe"
        matrix_rows: List[List[Optional[float]]] = []
        for w in wacc_rates:
            row: List[Optional[float]] = []
            for tr_col in col_rates:
                if w < terminal_growth + 0.015 - 1e-6:
                    row.append(None)
                    continue
                _, _, _, _, eq_s = _eval_bank(w, terminal_growth, term_roe_override=tr_col)
                row.append(max(0.01, round(eq_s / safe_shares, 2)))
            matrix_rows.append(row)
        tg_rates = col_rates
    else:
        tg_rates = [round(terminal_growth + delta, 4) for delta in [-0.01, -0.005, 0.0, 0.005, 0.01]]
        col_axis_type = "terminal_growth"
        matrix_rows = []
        for w in wacc_rates:
            row = []
            for tg in tg_rates:
                if w < tg + 0.015 - 1e-6:
                    row.append(None)
                    continue
                _, _, _, _, eq_s = _eval_bank(w, tg)
                row.append(max(0.01, round(eq_s / safe_shares, 2)))
            matrix_rows.append(row)

    implied_bv_growth = round(roe_start * (1.0 - payout_ratio), 4)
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
        fcf_base=round(book_equity_0 * (roe_start - wacc), 2),
        fcf_estimated=False,
        growth_rate=implied_bv_growth,
        historical_cagr=round(historical_cagr, 4),
        wacc=round(wacc, 4),
        terminal_growth_rate=round(terminal_growth, 4),
        projection_years=projection_years,
        projected_periods=projected_periods,
        sensitivity_matrix=SensitivityMatrix(
            wacc_rates=wacc_rates,
            terminal_growth_rates=tg_rates,
            matrix=matrix_rows,
            col_axis_type=col_axis_type,
        ),
        valuation_model="EXCESS_RETURN_BANK",
        cost_of_equity=round(wacc, 4),
        cost_of_debt=None,
        beta_used=beta_used,
        book_equity_base=round(book_equity_0, 2),
        roe_assumed=roe_start,
        total_debt=0.0,
        cash_and_investments=0.0,
        short_term_investments=0.0,
        lease_liabilities=0.0,
        beta_source=beta_source,
        rf_rate=rf_rate,
        erp=erp,
        terminal_roe=base_term_roe,
        payout_ratio=payout_ratio,
        turnaround_mode=is_turnaround,
        turnaround_note=turnaround_note,
        stage1_years=projection_years,
    )


def calculate_dcf(
    company: Company,
    periods: List[FinancialPeriod],
    request: Optional[DCFRequest] = None
) -> DCFResponse:
    """
    Computes an institutional valuation model:
    - Non-financial companies: CAPM-based dynamic WACC + 10Y 2-stage FCFF DCF
    - Banks / NBFCs / Insurers: Damodaran 2-stage Excess Return over Common Book Equity at Ke
    Enforces strict validation: discount_rate >= terminal_growth + 0.015 (HTTP 422 on violation).
    """
    annual_periods = _dedupe_annual_periods(periods)

    currency = (company.currency or "USD").upper()
    is_inr = (currency == "INR") or (company.symbol or "").endswith((".NS", ".BO"))
    is_bank = _is_bank_or_nbfc(company)

    latest_metrics = (annual_periods[-1].metrics_json or {}) if annual_periods else {}
    quote_meta = (company.metadata_json or {}).get("quote", {})
    market_cap = float(quote_meta.get("market_cap") or quote_meta.get("marketCap") or 0.0)

    default_wacc, ke_val, kd_after_val, beta_used, beta_source, rf_rate, erp = calculate_dynamic_wacc_and_capm_detailed(
        company,
        latest_metrics,
        market_cap,
        is_inr=is_inr,
        is_bank=is_bank,
    )
    if is_bank:
        default_terminal_growth = 0.060 if is_inr else 0.030
    else:
        default_terminal_growth = 0.055 if is_inr else 0.040
    historical_cagr = calculate_historical_cagr(annual_periods)

    bridge = extract_fcf_and_balance_bridge(annual_periods)
    fcf_base_auto = bridge["fcf_base"]
    fcf_est_auto = bridge["fcf_estimated"]
    total_debt_auto = bridge["total_debt"]
    lease_liab_auto = bridge["lease_liabilities"]
    short_term_inv_auto = bridge["short_term_investments"]
    cash_and_inv_auto = bridge["cash_and_investments"]
    net_debt_auto = bridge["net_debt"]

    current_price_auto, shares_auto = extract_shares_and_price(company, latest_metrics)

    # Safety guard: if company is INR, but market_cap / latest_revenue > 100, scale USD figures
    latest_rev = float(latest_metrics.get("revenue") or 0.0)
    fx_conv = quote_meta.get("fx_converted_from") or (company.metadata_json or {}).get("fx_converted_from")
    if is_inr and market_cap > 0 and latest_rev > 0 and (market_cap / latest_rev) > 100 and not fx_conv:
        emergency_fx = 84.5
        logger.warning(
            f"DCF safety guard: applying emergency FX rate {emergency_fx} for {company.symbol} "
            f"(P/S ratio {market_cap/latest_rev:.1f} > 100)"
        )
        fcf_base_auto *= emergency_fx
        net_debt_auto *= emergency_fx
        total_debt_auto *= emergency_fx
        lease_liab_auto *= emergency_fx
        short_term_inv_auto *= emergency_fx
        cash_and_inv_auto *= emergency_fx

    # 2. Merge overrides from request
    growth_rate = normalize_rate(request.growth_rate) if (request and request.growth_rate is not None) else historical_cagr
    wacc = normalize_rate(request.wacc) if (request and request.wacc is not None) else default_wacc
    terminal_growth = normalize_rate(request.terminal_growth_rate) if (request and request.terminal_growth_rate is not None) else default_terminal_growth
    default_years = 5 if is_bank else 10
    projection_years = request.projection_years if (request and request.projection_years is not None) else default_years
    projection_years = max(5, min(10, projection_years))

    fcf_base = float(request.free_cash_flow) if (request and request.free_cash_flow is not None) else fcf_base_auto
    fcf_estimated = False if (request and request.free_cash_flow is not None) else fcf_est_auto

    net_debt = float(request.net_debt) if (request and request.net_debt is not None) else net_debt_auto
    shares_outstanding = float(request.shares_outstanding) if (request and request.shares_outstanding is not None) else shares_auto
    current_price = float(request.current_price) if (request and request.current_price is not None) else current_price_auto

    # 3. CRITICAL VALIDATION: wacc >= terminal_growth + 0.015 (minimum 1.5% terminal spread)
    spread = round(wacc - terminal_growth, 6)
    if spread < 0.015 - 1e-6:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"WACC must be at least 1% greater than terminal growth rate (institutional minimum spread >= 1.50%). "
                f"Supplied WACC: {wacc * 100:.2f}%, Terminal Growth: {terminal_growth * 100:.2f}%, Spread: {spread * 100:.2f}%."
            )
        )

    book_equity_raw = float(latest_metrics.get("common_stock_equity") or latest_metrics.get("total_equity") or 0.0)
    if (
        is_bank
        and book_equity_raw > 0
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
            beta_source=beta_source,
            rf_rate=rf_rate,
            erp=erp,
            request=request,
        )

    # 4. Shared 2-Stage FCFF projection helper (Stage 1 Y1-5 steady, Stage 2 Y6-10 linear fade -> tg)
    latest_year = (annual_periods[-1].fiscal_year or 2026) if annual_periods else 2026
    stage1_years = min(5, projection_years)
    safe_shares = shares_outstanding if shares_outstanding > 0 else 1.0

    def _project_fcff_ev(disc_w: float, tg: float) -> Tuple[List[ProjectedPeriod], float, float, float, float]:
        periods_out: List[ProjectedPeriod] = []
        pv_cf_sum = 0.0
        cur_fcf = fcf_base
        stage2_span = projection_years - stage1_years
        for t in range(1, projection_years + 1):
            if t <= stage1_years or stage2_span <= 0:
                g_t = growth_rate
            else:
                alpha = (t - stage1_years) / float(stage2_span)
                g_t = growth_rate + (tg - growth_rate) * alpha
            cur_fcf = cur_fcf * (1.0 + g_t)
            df = 1.0 / ((1.0 + disc_w) ** t)
            pv_t = cur_fcf * df
            pv_cf_sum += pv_t
            periods_out.append(ProjectedPeriod(
                year=t,
                fiscal_year_label=f"FY{latest_year + t}",
                projected_fcf=round(cur_fcf, 2),
                discount_factor=round(df, 4),
                pv_fcf=round(pv_t, 2),
                growth_rate=round(g_t, 4),
            ))
        fcf_term = cur_fcf * (1.0 + tg)
        tv_val = fcf_term / (disc_w - tg)
        pv_tv_val = tv_val / ((1.0 + disc_w) ** projection_years)
        ev_val = pv_cf_sum + pv_tv_val
        return periods_out, pv_cf_sum, tv_val, pv_tv_val, ev_val

    projected_periods, pv_cash_flows, terminal_value, pv_terminal_value, enterprise_value = _project_fcff_ev(
        wacc, terminal_growth
    )
    equity_value = enterprise_value - net_debt
    intrinsic_value = max(0.01, round(equity_value / safe_shares, 2))

    upside_downside_pct = 0.0
    if current_price > 0:
        upside_downside_pct = round(((intrinsic_value - current_price) / current_price) * 100.0, 2)

    # 5x5 Sensitivity Matrix (WACC vs Terminal Growth)
    wacc_rates = [round(wacc + delta, 4) for delta in [-0.02, -0.01, 0.0, 0.01, 0.02]]
    tg_rates = [round(terminal_growth + delta, 4) for delta in [-0.01, -0.005, 0.0, 0.005, 0.01]]

    matrix_rows: List[List[Optional[float]]] = []
    for w in wacc_rates:
        row: List[Optional[float]] = []
        for tg in tg_rates:
            if w < tg + 0.015 - 1e-6:
                row.append(None)
                continue
            _, _, _, _, cell_ev = _project_fcff_ev(w, tg)
            cell_eq = cell_ev - net_debt
            if cell_eq <= 0:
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
        total_debt=round(total_debt_auto, 2),
        cash_and_investments=round(cash_and_inv_auto, 2),
        short_term_investments=round(short_term_inv_auto, 2),
        lease_liabilities=round(lease_liab_auto, 2),
        beta_source=beta_source,
        rf_rate=rf_rate,
        erp=erp,
        stage1_years=stage1_years,
    )
