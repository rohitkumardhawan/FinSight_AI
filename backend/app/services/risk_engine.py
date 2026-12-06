"""
FinSight AI — Institutional Risk Intelligence Engine
===================================================
Computes 4 deterministic institutional risk pillars from Neon Postgres data:
1. Leverage & Liquidity (Debt-to-Equity, Interest Coverage, Current Ratio)
2. Profitability & Margin Stability (OPM % standard deviation, YoY revenue & margin contraction)
3. Valuation Stretch (Current P/E vs Historical Avg P/E, DCF downside)
4. Earnings Quality (Cash conversion ratio: FCF / Net Income < 0.70 warning)

Returns overall_score (0-100), risk_level (Low, Moderate, Elevated, High),
detailed pillar figures, and 3 grounded Gemini 3.8 Flash watchpoints (with deterministic fallback).
"""

from typing import List, Dict, Any, Optional
import math
import statistics
import logging
import concurrent.futures
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from google import genai
from google.genai import types

from app.core.config import settings
from app.core.sanitizer import sanitize_floats
from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.services.dcf_engine import calculate_dcf, _is_bank_or_nbfc

logger = logging.getLogger(__name__)


def _finite_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    """Converts value to a finite float or returns default (never NaN or Inf)."""
    if val is None or isinstance(val, bool):
        return default
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return default
        return f
    except (ValueError, TypeError):
        return default


class LeverageLiquidityPillar(BaseModel):
    pillar_score: float
    risk_level: str
    debt_to_equity: Optional[float]
    interest_coverage: Optional[float]
    current_ratio: Optional[float]
    total_debt: Optional[float]
    cash_and_equivalents: Optional[float]
    net_debt: Optional[float]
    assessment: str


class ProfitabilityStabilityPillar(BaseModel):
    pillar_score: float
    risk_level: str
    opm_std_dev: float
    historical_opms: List[float]
    latest_revenue_growth_pct: Optional[float]
    revenue_contracting: bool
    latest_opm_change_pp: Optional[float]
    margin_contracting: bool
    assessment: str


class ValuationStretchPillar(BaseModel):
    pillar_score: float
    risk_level: str
    current_pe: Optional[float]
    historical_avg_pe: Optional[float]
    pe_stretch_multiple: Optional[float]
    dcf_intrinsic_value: float
    dcf_downside_pct: float
    assessment: str


class EarningsQualityPillar(BaseModel):
    pillar_score: float
    risk_level: str
    fcf_to_net_income: Optional[float]
    is_conversion_warning: bool
    free_cash_flow: Optional[float]
    net_income: Optional[float]
    assessment: str


class RiskWatchpoint(BaseModel):
    category: str
    title: str
    description: str
    severity: str  # "Low", "Moderate", "Elevated", "High"


class RiskIntelligenceResponse(BaseModel):
    symbol: str
    company_name: str
    currency: str
    overall_score: float = Field(..., ge=0, le=100, description="Overall Risk Score (0 = lowest risk, 100 = extreme risk)")
    risk_level: str = Field(..., description="Risk Level: Low, Moderate, Elevated, High")
    pillars: Dict[str, Any]
    watchpoints: List[RiskWatchpoint]
    generated_at: str
    is_bfsi: bool = False
    bfsi_metrics: Optional[Dict[str, Any]] = None


def _get_genai_client() -> Optional[genai.Client]:
    """Returns an authenticated Google GenAI Client with 2.5s timeout if API key is present."""
    if not settings.GEMINI_API_KEY:
        return None
    try:
        return genai.Client(
            api_key=settings.GEMINI_API_KEY,
            http_options=types.HttpOptions(timeout=2500)
        )
    except Exception as e:
        logger.error(f"Failed to initialize Google GenAI Client in risk engine: {e}")
        return None


def get_risk_tier(score: float) -> str:
    """Translates 0-100 score into standard institutional risk tier."""
    if score <= 25:
        return "Low"
    elif score <= 50:
        return "Moderate"
    elif score <= 75:
        return "Elevated"
    else:
        return "High"


def format_mult(val: Any, suffix: str = "x") -> str:
    """Strict null-safe formatter for multiples preventing Nonex or N/Ax bugs."""
    if val is None or isinstance(val, bool) or val == "N/A" or str(val).strip().lower() in ("none", "null", "nan", "inf", "-inf"):
        return "N/A"
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return "N/A"
        return f"{f:.2f}{suffix}"
    except (ValueError, TypeError):
        return "N/A"


def calculate_risk_intelligence(
    company: Company,
    periods: List[FinancialPeriod],
    skip_ai: bool = False
) -> RiskIntelligenceResponse:
    """
    Computes deterministic risk pillars and grounded watchpoints for a company.
    """
    annual_periods = [
        p for p in periods
        if p.fiscal_year is not None
        and getattr(p, "statement_type", "") != "quarterly"
        and (not getattr(p, "fiscal_period", "") or getattr(p, "fiscal_period", "").startswith("FY"))
    ]
    if not annual_periods:
        annual_periods = periods
    sorted_periods = sorted(annual_periods, key=lambda p: p.fiscal_year or 0)

    latest_p = sorted_periods[-1] if sorted_periods else None
    prev_p = sorted_periods[-2] if len(sorted_periods) >= 2 else None

    latest_m = latest_p.metrics_json or {} if latest_p else {}
    prev_m = prev_p.metrics_json or {} if prev_p else {}

    meta = company.metadata_json or {}
    quote = meta.get("quote") or {}
    currency = company.currency or "INR"
    is_bfsi = _is_bank_or_nbfc(company)
    dcf_res = calculate_dcf(company, periods)

    if is_bfsi:
        # BFSI-specific institutional risk model (excludes manufacturing Coverage, Current Ratio, OPM, FCF/NI)
        eq_history: List[float] = []
        ni_history: List[float] = []
        for p in sorted_periods:
            pm = p.metrics_json or {}
            ev = _finite_float(pm.get("common_stock_equity") or pm.get("total_equity"))
            niv = _finite_float(pm.get("net_income"))
            if ev is not None and ev > 0:
                eq_history.append(ev)
            if niv is not None:
                ni_history.append(niv)

        latest_eq = eq_history[-1] if eq_history else _finite_float(dcf_res.book_equity_base, 0.0)
        prev_eq = eq_history[-2] if len(eq_history) >= 2 else None
        eq_growth_pct: Optional[float] = None
        if latest_eq and prev_eq and prev_eq > 0:
            eq_growth_pct = round(((latest_eq - prev_eq) / prev_eq) * 100.0, 2)
        elif len(eq_history) >= 2 and eq_history[0] > 0:
            span = max(1, len(eq_history) - 1)
            eq_growth_pct = round(((eq_history[-1] / eq_history[0]) ** (1.0 / span) - 1.0) * 100.0, 2)

        if eq_growth_pct is None:
            leverage_score = 45.0
        elif eq_growth_pct >= 12.0:
            leverage_score = 15.0
        elif eq_growth_pct >= 6.0:
            leverage_score = 30.0
        elif eq_growth_pct >= 0.0:
            leverage_score = 55.0
        else:
            leverage_score = 85.0
        leverage_tier = get_risk_tier(leverage_score)
        leverage_assessment = (
            f"Common Equity YoY growth stands at {eq_growth_pct if eq_growth_pct is not None else 'N/A'}%. "
            f"Industrial debt/interest coverage metrics are excluded for BFSI balance sheets."
        )
        pillar_leverage = LeverageLiquidityPillar(
            pillar_score=leverage_score,
            risk_level=leverage_tier,
            debt_to_equity=None,
            interest_coverage=None,
            current_ratio=None,
            total_debt=None,
            cash_and_equivalents=_finite_float(latest_m.get("cash_and_equivalents")),
            net_debt=None,
            assessment=leverage_assessment,
        )

        # Pillar 2 (BFSI): ROE vs Cost of Equity (Ke) Spread
        roe_pct = round(float(dcf_res.roe_assumed) * 100.0, 2) if dcf_res.roe_assumed is not None else _finite_float(latest_m.get("roe_pct"))
        ke_pct = round(float(dcf_res.cost_of_equity or dcf_res.wacc) * 100.0, 1)
        roe_ke_spread = round(roe_pct - ke_pct, 2) if roe_pct is not None else None
        if roe_ke_spread is None:
            stability_score = 50.0
        elif roe_ke_spread >= 3.0:
            stability_score = 15.0
        elif roe_ke_spread >= 0.0:
            stability_score = 35.0
        elif roe_ke_spread >= -3.0:
            stability_score = 60.0
        else:
            stability_score = 85.0

        curr_rev = _finite_float(latest_m.get("revenue"))
        prev_rev = _finite_float(prev_m.get("revenue"))
        rev_g_pct = round(((curr_rev - prev_rev) / prev_rev) * 100.0, 2) if (curr_rev and prev_rev and prev_rev > 0) else None
        stability_tier = get_risk_tier(stability_score)
        stability_assessment = (
            f"Trailing Common ROE is {roe_pct if roe_pct is not None else 'N/A'}% vs CAPM Cost of Equity (Ke) "
            f"{ke_pct:.1f}% (spread: {f'{roe_ke_spread:+.2f} pp' if roe_ke_spread is not None else 'N/A'})."
        )
        pillar_stability = ProfitabilityStabilityPillar(
            pillar_score=stability_score,
            risk_level=stability_tier,
            opm_std_dev=0.0,
            historical_opms=[],
            latest_revenue_growth_pct=rev_g_pct,
            revenue_contracting=bool(rev_g_pct is not None and rev_g_pct < 0),
            latest_opm_change_pp=None,
            margin_contracting=bool(roe_ke_spread is not None and roe_ke_spread < 0),
            assessment=stability_assessment,
        )

        # Pillar 3 (BFSI): P/B Valuation Multiple & Excess Return Downside
        dcf_intrinsic = _finite_float(dcf_res.intrinsic_value, 0.0) or 0.0
        current_price = _finite_float(dcf_res.current_price, 0.0) or 0.0
        pb_val = _finite_float(quote.get("priceToBook"))
        if (pb_val is None or pb_val <= 0) and current_price > 0 and dcf_res.book_equity_base and dcf_res.shares_outstanding:
            bvps = dcf_res.book_equity_base / dcf_res.shares_outstanding
            if bvps > 0:
                pb_val = round(current_price / bvps, 2)
        elif pb_val is not None:
            pb_val = round(pb_val, 2)

        justified_pb = max(0.5, roe_pct / ke_pct) if (roe_pct and ke_pct > 0) else 1.5
        pb_stretch = round(pb_val / justified_pb, 2) if (pb_val and justified_pb > 0) else 1.0
        if pb_stretch <= 0.90:
            stretch_score = 15.0
        elif pb_stretch <= 1.15:
            stretch_score = 35.0
        elif pb_stretch <= 1.45:
            stretch_score = 60.0
        else:
            stretch_score = 85.0

        if current_price > 0 and current_price > dcf_intrinsic:
            dcf_downside_pct = round(((current_price - dcf_intrinsic) / current_price) * 100.0, 2)
            dcf_score = 35.0 if dcf_downside_pct <= 10.0 else (60.0 if dcf_downside_pct <= 25.0 else 85.0)
        else:
            dcf_downside_pct = 0.0
            dcf_score = 15.0

        valuation_score = round((stretch_score + dcf_score) / 2.0, 1)
        valuation_tier = get_risk_tier(valuation_score)
        current_pe = _finite_float(quote.get("trailing_pe") or quote.get("trailingPE") or latest_m.get("pe_ratio"))
        current_pe = round(current_pe, 2) if current_pe and current_pe > 0 else None
        valuation_assessment = (
            f"Price-to-Book stands at {format_mult(pb_val, 'x')} vs ROE/Ke implied {justified_pb:.2f}x "
            f"(Excess Return implied downside: {dcf_downside_pct}% relative to {currency} {dcf_intrinsic:.2f})."
        )
        pillar_valuation = ValuationStretchPillar(
            pillar_score=valuation_score,
            risk_level=valuation_tier,
            current_pe=current_pe,
            historical_avg_pe=None,
            pe_stretch_multiple=pb_stretch,
            dcf_intrinsic_value=dcf_intrinsic,
            dcf_downside_pct=dcf_downside_pct,
            assessment=valuation_assessment,
        )

        # Pillar 4 (BFSI): Earnings Stability (Net Income Consistency)
        net_income = _finite_float(latest_m.get("net_income"), 0.0) or 0.0
        neg_years = sum(1 for v in ni_history if v <= 0)
        pos_ni = [v for v in ni_history if v > 0]
        ni_cv_pct: Optional[float] = None
        if len(pos_ni) >= 2 and statistics.mean(pos_ni) > 0:
            ni_cv_pct = round((statistics.stdev(pos_ni) / statistics.mean(pos_ni)) * 100.0, 1)
        if neg_years > 0:
            eq_score = 80.0
        elif ni_cv_pct is None:
            eq_score = 45.0
        elif ni_cv_pct <= 20.0:
            eq_score = 15.0
        elif ni_cv_pct <= 35.0:
            eq_score = 35.0
        elif ni_cv_pct <= 55.0:
            eq_score = 60.0
        else:
            eq_score = 80.0

        eq_tier = get_risk_tier(eq_score)
        eq_assessment = (
            f"Multi-year net income variability (CV) is {ni_cv_pct if ni_cv_pct is not None else 'N/A'}% "
            f"with {neg_years} loss-making fiscal period(s) in window."
        )
        pillar_quality = EarningsQualityPillar(
            pillar_score=eq_score,
            risk_level=eq_tier,
            fcf_to_net_income=None,
            is_conversion_warning=bool(neg_years > 0),
            free_cash_flow=None,
            net_income=net_income,
            assessment=eq_assessment,
        )

        overall_score = round(
            0.25 * leverage_score +
            0.25 * stability_score +
            0.25 * valuation_score +
            0.25 * eq_score,
            1,
        )
        overall_tier = get_risk_tier(overall_score)
        bfsi_metrics_payload = sanitize_floats({
            "roe_pct": roe_pct,
            "ke_pct": ke_pct,
            "roe_ke_spread_pp": roe_ke_spread,
            "common_equity_growth_pct": eq_growth_pct,
            "price_to_book": pb_val,
            "justified_pb": round(justified_pb, 2),
            "earnings_cv_pct": ni_cv_pct,
            "loss_years": neg_years,
            "turnaround_mode": bool(getattr(dcf_res, "turnaround_mode", False)),
        })
        watchpoints = _generate_watchpoints(
            company=company,
            p1=pillar_leverage,
            p2=pillar_stability,
            p3=pillar_valuation,
            p4=pillar_quality,
            overall_score=overall_score,
            overall_tier=overall_tier,
            skip_ai=skip_ai,
            is_bfsi=True,
            bfsi_metrics=bfsi_metrics_payload,
        )
        from datetime import datetime, timezone
        return RiskIntelligenceResponse(
            symbol=company.symbol or company.ticker or "UNKNOWN",
            company_name=company.company_name,
            currency=currency,
            overall_score=_finite_float(overall_score, 50.0) or 50.0,
            risk_level=overall_tier,
            pillars=sanitize_floats({
                "leverage_liquidity": pillar_leverage.model_dump(),
                "profitability_stability": pillar_stability.model_dump(),
                "valuation_stretch": pillar_valuation.model_dump(),
                "earnings_quality": pillar_quality.model_dump(),
            }),
            watchpoints=watchpoints,
            generated_at=datetime.now(timezone.utc).isoformat(),
            is_bfsi=True,
            bfsi_metrics=bfsi_metrics_payload,
        )

    # =========================================================
    # Pillar 1: Leverage & Liquidity
    # =========================================================
    total_debt = _finite_float(latest_m.get("total_debt"), 0.0) or 0.0
    total_equity = _finite_float(latest_m.get("total_equity"), 0.0) or 0.0
    cash_equiv = _finite_float(latest_m.get("cash_and_equivalents"), 0.0) or 0.0
    net_debt = total_debt - cash_equiv
    curr_assets = _finite_float(latest_m.get("current_assets"), 0.0) or 0.0
    curr_liab = _finite_float(latest_m.get("current_liabilities"), 0.0) or 0.0
    ebit = _finite_float(latest_m.get("ebit") or latest_m.get("operating_income"), 0.0) or 0.0
    interest_exp = _finite_float(latest_m.get("interest_expense"), 0.0) or 0.0

    # Debt to Equity
    de_ratio = round(total_debt / total_equity, 2) if total_equity > 0 else None
    if de_ratio is None:
        de_score = 50.0
    elif de_ratio <= 0.3:
        de_score = 10.0
    elif de_ratio <= 0.8:
        de_score = 25.0
    elif de_ratio <= 1.5:
        de_score = 50.0
    elif de_ratio <= 2.5:
        de_score = 75.0
    else:
        de_score = 95.0

    # Interest Coverage
    if interest_exp <= 0:
        int_coverage = 99.9 if ebit > 0 else 1.0
        coverage_score = 10.0 if ebit > 0 else 75.0
    else:
        int_coverage = round(ebit / interest_exp, 2)
        if int_coverage >= 10.0:
            coverage_score = 10.0
        elif int_coverage >= 5.0:
            coverage_score = 25.0
        elif int_coverage >= 2.5:
            coverage_score = 50.0
        elif int_coverage >= 1.5:
            coverage_score = 75.0
        else:
            coverage_score = 95.0

    # Current Ratio
    if curr_liab > 0 and curr_assets > 0:
        curr_ratio = round(curr_assets / curr_liab, 2)
        if curr_ratio >= 1.6:
            cr_score = 10.0
        elif curr_ratio >= 1.2:
            cr_score = 30.0
        elif curr_ratio >= 1.0:
            cr_score = 50.0
        elif curr_ratio >= 0.8:
            cr_score = 75.0
        else:
            cr_score = 95.0
    else:
        curr_ratio = None
        cr_score = 50.0

    leverage_score = round((de_score + coverage_score + cr_score) / 3.0, 1)
    leverage_tier = get_risk_tier(leverage_score)
    leverage_assessment = (
        f"Debt-to-Equity is {format_mult(de_ratio, 'x')}, "
        f"Interest Coverage is {format_mult(int_coverage, 'x')}, and Current Ratio stands at {format_mult(curr_ratio, '')}."
    )

    pillar_leverage = LeverageLiquidityPillar(
        pillar_score=leverage_score,
        risk_level=leverage_tier,
        debt_to_equity=de_ratio,
        interest_coverage=int_coverage,
        current_ratio=curr_ratio,
        total_debt=total_debt,
        cash_and_equivalents=cash_equiv,
        net_debt=net_debt,
        assessment=leverage_assessment
    )

    # =========================================================
    # Pillar 2: Profitability & Margin Stability
    # =========================================================
    opm_history: List[float] = []
    for p in sorted_periods:
        m = p.metrics_json or {}
        opm = _finite_float(m.get("opm_pct"))
        rev_val = _finite_float(m.get("revenue"))
        op_inc_val = _finite_float(m.get("operating_income"))
        if opm is None and rev_val and op_inc_val is not None and rev_val > 0:
            opm = (op_inc_val / rev_val) * 100.0
        if opm is not None:
            opm_history.append(round(opm, 2))

    if len(opm_history) >= 2:
        opm_std_dev = _finite_float(round(statistics.stdev(opm_history), 2), 0.0) or 0.0
    elif len(opm_history) == 1:
        opm_std_dev = 0.0
    else:
        opm_std_dev = 2.5

    # OPM volatility score
    if opm_std_dev <= 1.5:
        opm_score = 15.0
    elif opm_std_dev <= 3.0:
        opm_score = 30.0
    elif opm_std_dev <= 5.0:
        opm_score = 55.0
    elif opm_std_dev <= 8.0:
        opm_score = 75.0
    else:
        opm_score = 90.0

    # YoY revenue contraction
    curr_rev = _finite_float(latest_m.get("revenue"))
    prev_rev = _finite_float(prev_m.get("revenue"))
    revenue_growth_pct: Optional[float] = None
    rev_contracting = False
    if curr_rev is not None and prev_rev is not None and prev_rev > 0:
        revenue_growth_pct = _finite_float(round(((curr_rev - prev_rev) / prev_rev) * 100.0, 2))
        if revenue_growth_pct is not None and revenue_growth_pct < 0:
            rev_contracting = True

    # YoY margin contraction
    curr_opm = _finite_float(latest_m.get("opm_pct"))
    prev_opm = _finite_float(prev_m.get("opm_pct"))
    opm_change_pp: Optional[float] = None
    margin_contracting = False
    if curr_opm is not None and prev_opm is not None:
        opm_change_pp = _finite_float(round(curr_opm - prev_opm, 2))
        if opm_change_pp is not None and opm_change_pp < -0.5:
            margin_contracting = True

    # Adjust score with penalties
    rev_penalty = 25.0 if rev_contracting else 0.0
    margin_penalty = 20.0 if margin_contracting else 0.0
    stability_score = round(min(100.0, opm_score + rev_penalty + margin_penalty), 1)
    stability_tier = get_risk_tier(stability_score)
    stability_assessment = (
        f"Operating margin standard deviation is {opm_std_dev}%. "
        f"Latest revenue growth is {revenue_growth_pct if revenue_growth_pct is not None else 'N/A'}% "
        f"({'contracting' if rev_contracting else 'expanding'}). "
        f"Latest OPM delta is {opm_change_pp if opm_change_pp is not None else 'N/A'} pp."
    )

    pillar_stability = ProfitabilityStabilityPillar(
        pillar_score=stability_score,
        risk_level=stability_tier,
        opm_std_dev=opm_std_dev,
        historical_opms=opm_history,
        latest_revenue_growth_pct=revenue_growth_pct,
        revenue_contracting=rev_contracting,
        latest_opm_change_pp=opm_change_pp,
        margin_contracting=margin_contracting,
        assessment=stability_assessment
    )

    # =========================================================
    # Pillar 3: Valuation Stretch
    # =========================================================
    # Current P/E (canonical: quote trailing_pe, then share_price / eps, then latest_m pe_ratio)
    current_pe = _finite_float(quote.get("trailing_pe") or quote.get("trailingPE"))
    if (current_pe is None or current_pe <= 0) and latest_p:
        lp_share = _finite_float(latest_m.get("share_price"))
        lp_eps = _finite_float(latest_m.get("eps"))
        if lp_share and lp_eps and lp_eps > 0:
            current_pe = round(lp_share / lp_eps, 2)
    if current_pe is None or current_pe <= 0:
        current_pe = _finite_float(latest_m.get("pe_ratio"))
    current_pe = round(current_pe, 2) if current_pe is not None and current_pe > 0 else None

    # Historical average P/E
    pe_history: List[float] = []
    for p in sorted_periods:
        pe = _finite_float((p.metrics_json or {}).get("pe_ratio"))
        if pe is not None and pe > 0:
            pe_history.append(pe)

    if pe_history:
        avg_pe = _finite_float(round(statistics.mean(pe_history), 2))
    elif current_pe:
        avg_pe = _finite_float(round(current_pe * 0.9, 2))
    else:
        avg_pe = None

    # Stretch multiple
    if current_pe and avg_pe and avg_pe > 0:
        stretch_multiple = round(current_pe / avg_pe, 2)
        if stretch_multiple <= 0.95:
            stretch_score = 15.0
        elif stretch_multiple <= 1.15:
            stretch_score = 30.0
        elif stretch_multiple <= 1.35:
            stretch_score = 55.0
        elif stretch_multiple <= 1.60:
            stretch_score = 75.0
        else:
            stretch_score = 95.0
    else:
        stretch_multiple = 1.0
        stretch_score = 45.0

    # DCF valuation comparison (reuse precomputed dcf_res)
    dcf_intrinsic = _finite_float(dcf_res.intrinsic_value, 0.0) or 0.0
    current_price = _finite_float(dcf_res.current_price, 0.0) or 0.0

    if current_price > 0 and current_price > dcf_intrinsic:
        dcf_downside_pct = round(((current_price - dcf_intrinsic) / current_price) * 100.0, 2)
        if dcf_downside_pct <= 10.0:
            dcf_score = 35.0
        elif dcf_downside_pct <= 25.0:
            dcf_score = 60.0
        else:
            dcf_score = 85.0
    else:
        dcf_downside_pct = 0.0
        dcf_score = 15.0

    valuation_score = round((stretch_score + dcf_score) / 2.0, 1)
    valuation_tier = get_risk_tier(valuation_score)
    valuation_assessment = (
        f"Current P/E of {format_mult(current_pe, 'x')} compares to {format_mult(avg_pe, 'x')} historical avg "
        f"(stretch: {format_mult(stretch_multiple, 'x')}). DCF downside risk is {dcf_downside_pct}% relative to intrinsic target of {currency} {dcf_intrinsic}."
    )

    pillar_valuation = ValuationStretchPillar(
        pillar_score=valuation_score,
        risk_level=valuation_tier,
        current_pe=current_pe,
        historical_avg_pe=avg_pe,
        pe_stretch_multiple=stretch_multiple,
        dcf_intrinsic_value=dcf_intrinsic,
        dcf_downside_pct=dcf_downside_pct,
        assessment=valuation_assessment
    )

    # =========================================================
    # Pillar 4: Earnings Quality
    # =========================================================
    fcf = float(latest_m.get("free_cash_flow") or 0.0)
    net_income = float(latest_m.get("net_income") or 0.0)

    if net_income > 0:
        fcf_to_ni = round(fcf / net_income, 2)
        is_warning = bool(fcf_to_ni < 0.70)
        if fcf_to_ni >= 1.0:
            eq_score = 10.0
        elif fcf_to_ni >= 0.85:
            eq_score = 25.0
        elif fcf_to_ni >= 0.70:
            eq_score = 45.0
        elif fcf_to_ni >= 0.50:
            eq_score = 75.0
        else:
            eq_score = 95.0
    else:
        fcf_to_ni = None
        is_warning = True
        eq_score = 80.0

    eq_tier = get_risk_tier(eq_score)
    eq_assessment = (
        f"Free cash flow to net income conversion ratio is {fcf_to_ni if fcf_to_ni is not None else 'N/A'} "
        f"({'WARNING: Cash conversion under 0.70' if is_warning else 'Healthy conversion above 0.70 threshold'})."
    )

    pillar_quality = EarningsQualityPillar(
        pillar_score=eq_score,
        risk_level=eq_tier,
        fcf_to_net_income=fcf_to_ni,
        is_conversion_warning=is_warning,
        free_cash_flow=fcf,
        net_income=net_income,
        assessment=eq_assessment
    )

    # =========================================================
    # Overall Score & Risk Level
    # =========================================================
    overall_score = round(
        0.25 * leverage_score +
        0.25 * stability_score +
        0.25 * valuation_score +
        0.25 * eq_score,
        1
    )
    overall_tier = get_risk_tier(overall_score)

    # =========================================================
    # 3 Grounded Gemini Watchpoints
    # =========================================================
    watchpoints = _generate_watchpoints(
        company=company,
        p1=pillar_leverage,
        p2=pillar_stability,
        p3=pillar_valuation,
        p4=pillar_quality,
        overall_score=overall_score,
        overall_tier=overall_tier,
        skip_ai=skip_ai
    )

    from datetime import datetime, timezone
    return RiskIntelligenceResponse(
        symbol=company.symbol or company.ticker or "UNKNOWN",
        company_name=company.company_name,
        currency=currency,
        overall_score=_finite_float(overall_score, 50.0) or 50.0,
        risk_level=overall_tier,
        pillars=sanitize_floats({
            "leverage_liquidity": pillar_leverage.model_dump(),
            "profitability_stability": pillar_stability.model_dump(),
            "valuation_stretch": pillar_valuation.model_dump(),
            "earnings_quality": pillar_quality.model_dump()
        }),
        watchpoints=watchpoints,
        generated_at=datetime.now(timezone.utc).isoformat()
    )


def _generate_watchpoints(
    company: Company,
    p1: LeverageLiquidityPillar,
    p2: ProfitabilityStabilityPillar,
    p3: ValuationStretchPillar,
    p4: EarningsQualityPillar,
    overall_score: float,
    overall_tier: str,
    skip_ai: bool = False,
    is_bfsi: bool = False,
    bfsi_metrics: Optional[Dict[str, Any]] = None,
) -> List[RiskWatchpoint]:
    """
    Calls Gemini Flash to synthesize 3 institutional watchpoints.
    Falls back gracefully to deterministic rule-based watchpoints if Gemini is unavailable or skip_ai=True.
    """
    symbol = company.symbol or company.ticker or ""
    client = _get_genai_client() if not skip_ai else None

    if client:
        try:
            if is_bfsi and bfsi_metrics:
                bm = bfsi_metrics
                prompt = (
                    f"You are a Senior BFSI Risk Analyst at an institutional equity research fund.\n"
                    f"Analyze these BFSI-specific deterministic risk metrics for {company.company_name} ({symbol}):\n\n"
                    f"1. Common Equity Growth: YoY={bm.get('common_equity_growth_pct')}% (Pillar Score: {p1.pillar_score}/100, Tier: {p1.risk_level})\n"
                    f"2. ROE vs Cost of Equity Spread: ROE={bm.get('roe_pct')}%, Ke={bm.get('ke_pct')}%, Spread={bm.get('roe_ke_spread_pp')} pp (Pillar Score: {p2.pillar_score}/100, Tier: {p2.risk_level})\n"
                    f"3. P/B Valuation Multiple: P/B={bm.get('price_to_book')}x, Justified P/B={bm.get('justified_pb')}x, Excess Return Downside={p3.dcf_downside_pct}% (Pillar Score: {p3.pillar_score}/100, Tier: {p3.risk_level})\n"
                    f"4. Earnings Stability: Net Income CV={bm.get('earnings_cv_pct')}%, Loss Periods={bm.get('loss_years')} (Pillar Score: {p4.pillar_score}/100, Tier: {p4.risk_level})\n"
                    f"Overall Risk Score: {overall_score}/100 ({overall_tier})\n\n"
                    f"Generate exactly 3 concise, grounded BFSI risk watchpoints (NEVER cite industrial Debt/EBITDA, Interest Coverage, Current Ratio, or OPM).\n"
                    f"Output each watchpoint on a separate line in the format:\n"
                    f"CATEGORY | TITLE | DESCRIPTION | SEVERITY\n"
                    f"Where SEVERITY must be one of: Low, Moderate, Elevated, High."
                )
            else:
                prompt = (
                    f"You are a Senior Risk Analyst at an institutional equity research fund.\n"
                    f"Analyze the following deterministic risk metrics for {company.company_name} ({symbol}):\n\n"
                    f"1. Leverage & Liquidity: Debt-to-Equity={p1.debt_to_equity}, Interest Coverage={p1.interest_coverage}x, Current Ratio={p1.current_ratio} (Pillar Score: {p1.pillar_score}/100, Tier: {p1.risk_level})\n"
                    f"2. Profitability & Stability: OPM Std Dev={p2.opm_std_dev}%, YoY Revenue Growth={p2.latest_revenue_growth_pct}%, OPM Delta={p2.latest_opm_change_pp} pp (Pillar Score: {p2.pillar_score}/100, Tier: {p2.risk_level})\n"
                    f"3. Valuation Stretch: Current P/E={p3.current_pe}x, Historical Avg P/E={p3.historical_avg_pe}x, Stretch={p3.pe_stretch_multiple}x, DCF Downside={p3.dcf_downside_pct}% (Pillar Score: {p3.pillar_score}/100, Tier: {p3.risk_level})\n"
                    f"4. Earnings Quality: FCF/Net Income Conversion={p4.fcf_to_net_income}, Conversion Warning={p4.is_conversion_warning} (Pillar Score: {p4.pillar_score}/100, Tier: {p4.risk_level})\n"
                    f"Overall Risk Score: {overall_score}/100 ({overall_tier})\n\n"
                    f"Generate exactly 3 concise, grounded risk watchpoints for institutional investors.\n"
                    f"Output each watchpoint on a separate line in the format:\n"
                    f"CATEGORY | TITLE | DESCRIPTION | SEVERITY\n"
                    f"Where SEVERITY must be one of: Low, Moderate, Elevated, High."
                )

            executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            try:
                def _call_risk_gemini():
                    for mid in ["gemini-2.5-flash", "gemini-flash-latest", "gemini-2.0-flash"]:
                        try:
                            r = client.models.generate_content(model=mid, contents=prompt)
                            if r and getattr(r, "text", None):
                                return r
                        except Exception:
                            continue
                    return None
                fut = executor.submit(_call_risk_gemini)
                resp = fut.result(timeout=2.5)
            finally:
                executor.shutdown(wait=False, cancel_futures=True)

            if resp and resp.text:
                lines = [ln.strip() for ln in (resp.text or "").split("\n") if "|" in ln]
                parsed_wps: List[RiskWatchpoint] = []
                for ln in lines:
                    parts = [p.strip() for p in ln.split("|")]
                    if len(parts) >= 4:
                        cat, tit, desc, sev = parts[0], parts[1], parts[2], parts[3]
                        sev_clean = sev if sev in ["Low", "Moderate", "Elevated", "High"] else overall_tier
                        parsed_wps.append(RiskWatchpoint(
                            category=cat,
                            title=tit,
                            description=desc,
                            severity=sev_clean
                        ))
                if len(parsed_wps) == 3:
                    return parsed_wps
        except Exception as e:
            logger.warning(f"Gemini risk watchpoints generation failed: {e}. Using deterministic fallback.")

    # Deterministic fallback watchpoints
    if is_bfsi and bfsi_metrics:
        bm = bfsi_metrics
        roe_v = bm.get("roe_pct")
        ke_v = bm.get("ke_pct")
        ke_txt = f"{ke_v:.1f}%" if ke_v is not None else "N/A"
        spread_v = bm.get("roe_ke_spread_pp")
        pb_v = bm.get("price_to_book")
        jpb_v = bm.get("justified_pb")
        eq_g_v = bm.get("common_equity_growth_pct")
        cv_v = bm.get("earnings_cv_pct")

        pb_desc = (
            f"Price-to-Book sits at {format_mult(pb_v, 'x')} versus ROE/Ke justified {format_mult(jpb_v, 'x')}, "
            f"with Excess Return downside sensitivity of {p3.dcf_downside_pct}%."
        )
        spread_desc = (
            f"Trailing Common ROE ({roe_v if roe_v is not None else 'N/A'}%) vs CAPM Ke ({ke_txt}) yields a "
            f"{f'{spread_v:+.2f} pp' if spread_v is not None else 'N/A'} spread{' (below cost of equity)' if spread_v is not None and spread_v < 0 else ''}."
        )
        cap_desc = (
            f"Common equity compounded {eq_g_v if eq_g_v is not None else 'N/A'}% YoY while net income variability "
            f"measured {cv_v if cv_v is not None else 'N/A'}% across analyzed fiscal years."
        )
        return [
            RiskWatchpoint(
                category="P/B Valuation Multiple",
                title="Price-to-Book vs Excess Return Fair Value",
                description=pb_desc,
                severity=p3.risk_level,
            ),
            RiskWatchpoint(
                category="ROE vs. Ke Spread",
                title="Excess Equity Return Spread Trajectory",
                description=spread_desc,
                severity=p2.risk_level,
            ),
            RiskWatchpoint(
                category="Capital & Earnings Stability",
                title="Common Book Accretion & Profit Consistency",
                description=cap_desc,
                severity=p1.risk_level if p1.pillar_score >= p4.pillar_score else p4.risk_level,
            ),
        ]

    # 1. Valuation / DCF Watchpoint
    val_sev = p3.risk_level
    if p3.pe_stretch_multiple and p3.pe_stretch_multiple > 1.25:
        val_desc = f"Valuation is elevated at {p3.current_pe}x trailing P/E ({p3.pe_stretch_multiple}x historical average). DCF model indicates {p3.dcf_downside_pct}% downside to base fair value."
    elif p3.dcf_downside_pct > 15.0:
        val_desc = f"Trading at a premium to DCF intrinsic fair value with {p3.dcf_downside_pct}% downside sensitivity to terminal growth and WACC adjustments."
    else:
        val_desc = f"Trading at {p3.current_pe}x P/E with balanced valuation multiples relative to historical averages and DCF projections."

    # 2. Operating & Margin Watchpoint
    op_sev = p2.risk_level
    if p2.margin_contracting:
        op_desc = f"Operating profit margin compressed by {abs(p2.latest_opm_change_pp or 0.0)} pp in the latest period with an historical volatility (std dev) of {p2.opm_std_dev}%."
    elif p2.opm_std_dev > 4.0:
        op_desc = f"High margin variance observed across historical cycles (OPM std dev: {p2.opm_std_dev}%), requiring active tracking of raw material input inflation."
    else:
        op_desc = f"Operating margins demonstrate resilient stability with a tight standard deviation of {p2.opm_std_dev}% across the analyzed multi-year periods."

    # 3. Solvency & Earnings Quality Watchpoint
    eq_sev = "Elevated" if p4.is_conversion_warning else p1.risk_level
    if p4.is_conversion_warning:
        eq_desc = f"FCF conversion ratio of {p4.fcf_to_net_income or 0.0} trails the 0.70 institutional benchmark, signaling potential working capital drag or heightened capital intensity."
    elif p1.debt_to_equity and p1.debt_to_equity > 1.0:
        eq_desc = f"Debt-to-equity ratio of {p1.debt_to_equity} indicates significant financial leverage; monitor interest coverage ({p1.interest_coverage}x) against rate cycles."
    else:
        eq_desc = f"Robust balance sheet profile with Debt-to-Equity at {p1.debt_to_equity or 0.0} and cash conversion meeting institutional standards ({p4.fcf_to_net_income or 1.0}x FCF/NI)."

    return [
        RiskWatchpoint(
            category="Valuation & DCF",
            title="Multiple Stretch & Fair Value Premium",
            description=val_desc,
            severity=val_sev
        ),
        RiskWatchpoint(
            category="Profitability & Margins",
            title="Operating Margin Trajectory & Volatility",
            description=op_desc,
            severity=op_sev
        ),
        RiskWatchpoint(
            category="Solvency & Earnings Quality",
            title="Cash Flow Conversion & Capital Structure",
            description=eq_desc,
            severity=eq_sev
        )
    ]
