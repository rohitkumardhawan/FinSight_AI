"""
FinSight AI — Quantitative Buy / Hold / Sell Recommendation Engine
==================================================================
Transparent, deterministic 5-pillar quantitative scoring model (0-100):
  1. Valuation Pillar (Weight: 30%)
  2. Profitability & Capital Efficiency (Weight: 25%)
  3. Growth Momentum (Weight: 20%)
  4. Financial Health & Cash Quality (Weight: 15%)
  5. Ownership & Market Consensus (Weight: 10%)

Strictly driven by live DB financials, DCF intrinsic value, sector peers,
composite risk score, shareholding/insider filings, and analyst consensus.
"""

from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime, timezone
import logging
import math
import time
from sqlalchemy.orm import Session

from app.core.sanitizer import sanitize_floats
from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.services.dcf_engine import calculate_dcf
from app.services.risk_engine import calculate_risk_intelligence

logger = logging.getLogger(__name__)

DISCLAIMER_TEXT = (
    "FinSight AI is a quantitative research software platform for informational and analytical workflows only. "
    "It is not a SEBI-registered Research Analyst (RA) or Investment Adviser (IA), and nothing herein "
    "constitutes investment advice or a solicitation to buy or sell securities."
)

# Bounded in-memory TTL cache (15 minutes)
_RECOMMENDATION_CACHE: Dict[str, tuple[Dict[str, Any], float]] = {}
RECOMMENDATION_CACHE_TTL = 15 * 60.0
MAX_REC_CACHE = 120


def _clean_num(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (ValueError, TypeError):
        return None


def _is_financial_sector(company: Company, quote: Dict[str, Any], symbol: str) -> bool:
    sec = (company.sector or quote.get("sector") or "").lower()
    ind = (company.industry or quote.get("industry") or "").lower()
    sym_u = symbol.upper()
    if any(k in sec or k in ind for k in ("financial", "bank", "insurance", "credit", "nbfc", "capital markets")):
        return True
    bank_prefixes = ("HDFCBANK", "ICICIBANK", "SBIN", "AXISBANK", "KOTAKBANK", "INDUSINDBK", "BANKBARODA", "PNB", "IDFCFIRSTB", "FEDERALBNK", "AUBANK", "BANDHANBNK", "BAJFINANCE", "BAJAJFINSV", "CHOLAFIN", "SHRIRAMFIN", "MUTHOOTFIN")
    return any(sym_u.startswith(p) for p in bank_prefixes)


def _score_by_bands(val: Optional[float], bands: List[Tuple[float, float]], default_score: float = 50.0) -> float:
    """
    Scores a numeric value against descending (threshold, score) bands.
    Returns default_score if val is None.
    """
    if val is None:
        return default_score
    for thresh, pts in bands:
        if val >= thresh:
            return pts
    return bands[-1][1] - 12.0 if bands else default_score


def _calc_cagr_pct(periods: List[FinancialPeriod], field: str, max_years: int = 5) -> Optional[float]:
    valid = []
    for p in periods:
        m = p.metrics_json or {}
        v = _clean_num(m.get(field))
        if p.fiscal_year and v is not None and v > 0:
            valid.append((p.fiscal_year, v))
    if len(valid) < 2:
        return None
    valid.sort(key=lambda x: x[0])
    window = valid[-min(len(valid), max_years + 1):]
    yr0, v0 = window[0]
    yr1, v1 = window[-1]
    span = yr1 - yr0
    if span <= 0 or v0 <= 0 or v1 <= 0:
        return None
    try:
        cagr = ((v1 / v0) ** (1.0 / span) - 1.0) * 100.0
        return round(max(-50.0, min(100.0, cagr)), 2)
    except Exception:
        return None


def _rating_from_score(score: float) -> Tuple[str, str]:
    if score >= 80.0:
        return "STRONG BUY", "emerald"
    if score >= 65.0:
        return "BUY", "green"
    if score >= 45.0:
        return "HOLD", "amber"
    if score >= 30.0:
        return "SELL", "orange"
    return "STRONG SELL", "red"


def to_quantitative_signal(score: float) -> Tuple[str, str]:
    """Maps 0-100 composite quantitative score to SEBI-compliant non-advisory stance."""
    if score >= 70.0:
        return "Constructive", "emerald"
    if score >= 45.0:
        return "Neutral", "amber"
    return "Cautious", "rose"


def calculate_recommendation(
    company: Company,
    periods: List[FinancialPeriod],
    db: Optional[Session] = None,
    include_live_ownership: bool = True,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Computes the full 5-pillar quantitative Buy / Hold / Sell recommendation payload.
    """
    clean_sym = (company.symbol or company.ticker or "UNKNOWN").strip().upper()
    now_mono = time.monotonic()

    if include_live_ownership and not force_refresh and clean_sym in _RECOMMENDATION_CACHE:
        cached_payload, cached_ts = _RECOMMENDATION_CACHE[clean_sym]
        if (now_mono - cached_ts) < RECOMMENDATION_CACHE_TTL:
            return cached_payload

    currency = (company.currency or ("INR" if clean_sym.endswith((".NS", ".BO")) else "USD")).upper()
    meta = company.metadata_json or {}
    quote = meta.get("quote") or {}
    is_bank = _is_financial_sector(company, quote, clean_sym)

    # Filter annual periods sorted ascending
    annual_periods = [
        p for p in periods
        if p.fiscal_year is not None
        and getattr(p, "statement_type", "") != "quarterly"
        and (not getattr(p, "fiscal_period", "") or str(p.fiscal_period).upper().startswith("FY"))
    ]
    if not annual_periods:
        annual_periods = [p for p in periods if p.fiscal_year is not None]
    annual_periods.sort(key=lambda p: p.fiscal_year or 0)

    latest_p = annual_periods[-1] if annual_periods else None
    prev_p = annual_periods[-2] if len(annual_periods) >= 2 else None
    p_3y_ago = annual_periods[-4] if len(annual_periods) >= 4 else (annual_periods[0] if len(annual_periods) >= 2 else None)

    latest_m = latest_p.metrics_json or {} if latest_p else {}
    prev_m = prev_p.metrics_json or {} if prev_p else {}
    m_3y = p_3y_ago.metrics_json or {} if p_3y_ago else {}

    # Core engines (fast deterministic)
    dcf = calculate_dcf(company, periods, None)
    risk = calculate_risk_intelligence(company, periods, skip_ai=True)

    current_price = _clean_num(dcf.current_price) or _clean_num(quote.get("current_price")) or _clean_num(latest_m.get("share_price"))
    dcf_iv = _clean_num(dcf.intrinsic_value)
    dcf_upside_pct = _clean_num(dcf.upside_downside_pct) or 0.0
    market_cap = _clean_num(quote.get("market_cap") or quote.get("marketCap"))

    # Sector Peer Median (read fast cache / peer engine)
    peer_median: Dict[str, Any] = {}
    if db is not None and include_live_ownership:
        try:
            from app.services.peer_engine import get_sector_peers
            peer_res = get_sector_peers(clean_sym, db)
            peer_median = peer_res.get("sector_median") or {}
        except Exception as pe_err:
            logger.debug(f"Peer lookup warning in recommendation engine ({clean_sym}): {pe_err}")
    elif isinstance(meta.get("peer_metrics"), dict):
        peer_median = meta.get("peer_metrics") or {}

    # Ownership & Analyst Consensus
    ownership_data: Dict[str, Any] = {}
    if include_live_ownership:
        try:
            from app.services.ownership_engine import get_company_ownership
            ownership_data = get_company_ownership(clean_sym, db=db, company=company, force_refresh=force_refresh) or {}
        except Exception as own_err:
            logger.debug(f"Ownership lookup warning in recommendation engine ({clean_sym}): {own_err}")
    else:
        from app.services.ownership_engine import _OWNERSHIP_CACHE
        if clean_sym in _OWNERSHIP_CACHE:
            ownership_data = _OWNERSHIP_CACHE[clean_sym][0] or {}

    # =========================================================
    # Extract Key Fundamental Metrics
    # =========================================================
    rev_latest = _clean_num(latest_m.get("revenue"))
    rev_prev = _clean_num(prev_m.get("revenue"))
    net_inc_latest = _clean_num(latest_m.get("net_income"))
    net_inc_prev = _clean_num(prev_m.get("net_income"))
    ebit_latest = _clean_num(latest_m.get("operating_income")) if latest_m.get("operating_income") is not None else _clean_num(latest_m.get("ebit"))
    ebitda_latest = _clean_num(latest_m.get("ebitda"))
    if ebitda_latest is None and ebit_latest is not None:
        ebitda_latest = ebit_latest + abs(_clean_num(latest_m.get("depreciation_amortization")) or 0.0)
    cfo_latest = _clean_num(latest_m.get("operating_cash_flow"))
    equity_latest = _clean_num(latest_m.get("total_equity"))
    assets_latest = _clean_num(latest_m.get("total_assets"))
    curr_liab_latest = _clean_num(latest_m.get("current_liabilities"))
    debt_latest = _clean_num(latest_m.get("total_debt"))
    cash_latest = _clean_num(latest_m.get("cash_and_equivalents"))
    eps_latest = _clean_num(latest_m.get("eps"))
    eps_prev = _clean_num(prev_m.get("eps"))
    interest_latest = abs(_clean_num(latest_m.get("interest_expense")) or 0.0)
    pbt_latest = _clean_num(latest_m.get("profit_before_tax"))
    tax_latest = _clean_num(latest_m.get("tax_expense"))

    # Ratios
    pe_ratio = _clean_num(quote.get("trailing_pe") or quote.get("trailingPE") or latest_m.get("pe_ratio"))
    if pe_ratio is None and current_price and eps_latest and eps_latest > 0:
        pe_ratio = round(current_price / eps_latest, 2)

    pb_ratio = _clean_num(quote.get("priceToBook") or latest_m.get("price_to_book"))
    if pb_ratio is None and market_cap and equity_latest and equity_latest > 0:
        pb_ratio = round(market_cap / equity_latest, 2)

    ev_to_ebitda = None
    if not is_bank:
        ev_to_ebitda = _clean_num(latest_m.get("ev_to_ebitda") or quote.get("enterpriseToEbitda"))
        if ev_to_ebitda is None and market_cap and ebitda_latest and ebitda_latest > 0:
            net_d = (debt_latest or 0.0) - (cash_latest or 0.0)
            ev_to_ebitda = round((market_cap + net_d) / ebitda_latest, 2)

    roe_pct = None
    if net_inc_latest is not None and equity_latest and equity_latest > 0:
        roe_pct = round((net_inc_latest / equity_latest) * 100.0, 2)
    elif _clean_num(quote.get("returnOnEquity")) is not None:
        raw_roe = float(quote["returnOnEquity"])
        roe_pct = round(raw_roe * 100.0 if abs(raw_roe) <= 2.0 else raw_roe, 2)

    roce_pct = None
    if not is_bank and ebit_latest is not None:
        inv_cap = _clean_num(latest_m.get("invested_capital"))
        if inv_cap is None and equity_latest is not None:
            inv_cap = (debt_latest or 0.0) - (cash_latest or 0.0) + equity_latest
        cap_emp = None
        if assets_latest and curr_liab_latest is not None and assets_latest > curr_liab_latest:
            cap_emp = assets_latest - curr_liab_latest
        denom = inv_cap if (inv_cap and inv_cap > 0) else cap_emp
        if denom and denom > 0:
            tax_rate = 0.25
            if pbt_latest and pbt_latest > 0 and tax_latest is not None and 0 <= tax_latest / pbt_latest <= 0.45:
                tax_rate = tax_latest / pbt_latest
            nopat = ebit_latest * (1.0 - tax_rate)
            roce_pct = round((nopat / denom) * 100.0, 2)

    opm_pct = _clean_num(latest_m.get("opm_pct"))
    if opm_pct is None and ebit_latest is not None and rev_latest and rev_latest > 0:
        opm_pct = round((ebit_latest / rev_latest) * 100.0, 2)

    ebitda_margin_pct = _clean_num(latest_m.get("ebitda_margin_pct"))
    if ebitda_margin_pct is None and ebitda_latest is not None and rev_latest and rev_latest > 0:
        ebitda_margin_pct = round((ebitda_latest / rev_latest) * 100.0, 2)

    net_margin_pct = None
    if net_inc_latest is not None and rev_latest and rev_latest > 0:
        net_margin_pct = round((net_inc_latest / rev_latest) * 100.0, 2)

    opm_3y_ago = _clean_num(m_3y.get("opm_pct"))
    if opm_3y_ago is None and _clean_num(m_3y.get("operating_income")) is not None and _clean_num(m_3y.get("revenue")):
        r3 = _clean_num(m_3y.get("revenue"))
        if r3 and r3 > 0:
            opm_3y_ago = round((float(m_3y["operating_income"]) / r3) * 100.0, 2)

    margin_3y_delta_pp = None
    if is_bank:
        nm_3y = None
        if _clean_num(m_3y.get("net_income")) is not None and _clean_num(m_3y.get("revenue")):
            r3 = float(m_3y["revenue"])
            if r3 > 0:
                nm_3y = (float(m_3y["net_income"]) / r3) * 100.0
        if net_margin_pct is not None and nm_3y is not None:
            margin_3y_delta_pp = round(net_margin_pct - nm_3y, 2)
    elif opm_pct is not None and opm_3y_ago is not None:
        margin_3y_delta_pp = round(opm_pct - opm_3y_ago, 2)

    rev_cagr_pct = _calc_cagr_pct(annual_periods, "revenue", max_years=5)
    pat_cagr_pct = _calc_cagr_pct(annual_periods, "net_income", max_years=5)

    yoy_rev_growth_pct = None
    if rev_latest is not None and rev_prev and rev_prev > 0:
        yoy_rev_growth_pct = round(((rev_latest - rev_prev) / abs(rev_prev)) * 100.0, 2)

    yoy_eps_growth_pct = None
    if eps_latest is not None and eps_prev and eps_prev > 0:
        yoy_eps_growth_pct = round(((eps_latest - eps_prev) / abs(eps_prev)) * 100.0, 2)
    elif net_inc_latest is not None and net_inc_prev and net_inc_prev > 0:
        yoy_eps_growth_pct = round(((net_inc_latest - net_inc_prev) / abs(net_inc_prev)) * 100.0, 2)

    debt_to_equity = None
    interest_coverage = None
    cfo_to_ebitda_pct = None
    if not is_bank:
        if debt_latest is not None and equity_latest and equity_latest > 0:
            debt_to_equity = round(debt_latest / equity_latest, 2)
        if ebit_latest is not None:
            if interest_latest > 0:
                interest_coverage = round(ebit_latest / interest_latest, 2)
            elif ebit_latest > 0:
                interest_coverage = 99.0
        if cfo_latest is not None and ebitda_latest and ebitda_latest > 0:
            cfo_to_ebitda_pct = round((cfo_latest / ebitda_latest) * 100.0, 1)

    fcf_to_ni_pct = None
    p4_eq = risk.pillars.get("earnings_quality", {})
    if _clean_num(p4_eq.get("fcf_to_net_income")) is not None:
        fcf_to_ni_pct = round(float(p4_eq["fcf_to_net_income"]) * 100.0, 1)

    # =========================================================
    # PILLAR 1: Valuation Pillar (Weight: 30%)
    # =========================================================
    dcf_val_score = _score_by_bands(
        dcf_upside_pct,
        [
            (35.0, 96.0),
            (20.0, 84.0),
            (10.0, 74.0),
            (0.0, 62.0),
            (-15.0, 46.0),
            (-30.0, 30.0),
            (-40.0, 18.0),
        ],
        default_score=50.0,
    )
    if dcf_upside_pct < -40.0:
        dcf_val_score = 8.0

    peer_med_pe = _clean_num(peer_median.get("pe_ratio"))
    peer_med_ev = _clean_num(peer_median.get("ev_to_ebitda"))
    peer_med_pb = _clean_num(peer_median.get("price_to_book"))

    def _rel_multiple_score(val: Optional[float], med: Optional[float], abs_bands: List[Tuple[float, float]]) -> float:
        if val is None or val <= 0:
            return 50.0
        if med and med > 0:
            rel_diff = (val - med) / med
            if rel_diff <= -0.20:
                return 92.0
            if rel_diff <= -0.05:
                return 78.0
            if rel_diff <= 0.10:
                return 62.0
            if rel_diff <= 0.30:
                return 42.0
            if rel_diff <= 0.50:
                return 26.0
            return 14.0
        # Absolute fallback bands (ascending: lower is better)
        for thresh, pts in abs_bands:
            if val <= thresh:
                return pts
        return 22.0

    pe_score = _rel_multiple_score(pe_ratio, peer_med_pe, [(15.0, 86.0), (25.0, 70.0), (38.0, 52.0), (55.0, 32.0)])
    if is_bank:
        sec_mult_score = _rel_multiple_score(pb_ratio, peer_med_pb, [(1.5, 86.0), (2.5, 72.0), (3.5, 54.0), (5.0, 34.0)])
        mult_label = f"P/E {pe_ratio:.1f}x & P/B {pb_ratio:.2f}x" if (pe_ratio and pb_ratio) else "Bank Multiples"
    else:
        sec_mult_score = _rel_multiple_score(ev_to_ebitda, peer_med_ev, [(10.0, 86.0), (18.0, 70.0), (28.0, 50.0), (40.0, 30.0)])
        mult_label = f"P/E {pe_ratio:.1f}x & EV/EBITDA {ev_to_ebitda:.1f}x" if (pe_ratio and ev_to_ebitda) else "Valuation Multiples"

    rel_score = 0.5 * pe_score + 0.5 * sec_mult_score
    valuation_score = round(0.55 * dcf_val_score + 0.45 * rel_score, 1)
    if dcf_upside_pct < -40.0:
        valuation_score = min(valuation_score, 24.0)

    # =========================================================
    # PILLAR 2: Profitability & Capital Efficiency (Weight: 25%)
    # =========================================================
    roe_score = _score_by_bands(roe_pct, [(25.0, 95.0), (18.0, 82.0), (14.0, 70.0), (10.0, 55.0), (5.0, 35.0)], 50.0)
    if is_bank:
        eff_score = _score_by_bands(net_margin_pct, [(22.0, 92.0), (16.0, 80.0), (11.0, 64.0), (6.0, 44.0)], 52.0)
        margin_score = _score_by_bands(net_margin_pct, [(20.0, 88.0), (14.0, 74.0), (8.0, 56.0)], 50.0)
    else:
        eff_score = _score_by_bands(roce_pct, [(24.0, 95.0), (17.0, 82.0), (12.0, 66.0), (7.0, 46.0)], 52.0)
        active_margin = ebitda_margin_pct if ebitda_margin_pct is not None else opm_pct
        margin_score = _score_by_bands(active_margin, [(26.0, 92.0), (18.0, 78.0), (12.0, 62.0), (6.0, 42.0)], 50.0)

    trend_adj = 0.0
    if margin_3y_delta_pp is not None:
        if margin_3y_delta_pp >= 1.5:
            trend_adj = 7.0
        elif margin_3y_delta_pp <= -2.0:
            trend_adj = -8.0

    profitability_score = round(max(0.0, min(100.0, (0.40 * roe_score + 0.35 * eff_score + 0.25 * margin_score) + trend_adj)), 1)

    # =========================================================
    # PILLAR 3: Growth Momentum (Weight: 20%)
    # =========================================================
    rev_cagr_score = _score_by_bands(rev_cagr_pct, [(20.0, 95.0), (14.0, 82.0), (9.0, 66.0), (4.0, 48.0), (0.0, 32.0)], 50.0)
    pat_cagr_score = _score_by_bands(pat_cagr_pct, [(22.0, 95.0), (15.0, 82.0), (8.0, 65.0), (2.0, 46.0), (0.0, 30.0)], 50.0)
    yoy_rev_score = _score_by_bands(yoy_rev_growth_pct, [(18.0, 92.0), (10.0, 76.0), (4.0, 58.0), (0.0, 40.0)], 50.0)
    yoy_eps_score = _score_by_bands(yoy_eps_growth_pct, [(20.0, 92.0), (10.0, 76.0), (3.0, 58.0), (0.0, 38.0)], 50.0)

    growth_score = round(0.30 * rev_cagr_score + 0.30 * pat_cagr_score + 0.20 * yoy_rev_score + 0.20 * yoy_eps_score, 1)

    # =========================================================
    # PILLAR 4: Financial Health & Cash Quality (Weight: 15%)
    # =========================================================
    risk_health_score = max(12.0, min(95.0, 100.0 - float(risk.overall_score)))
    if is_bank:
        eq_asset_pct = round((equity_latest / assets_latest) * 100.0, 2) if (equity_latest and assets_latest and assets_latest > 0) else None
        cap_score = _score_by_bands(eq_asset_pct, [(11.0, 90.0), (8.5, 78.0), (6.5, 62.0), (4.0, 40.0)], 68.0)
        health_score = round(0.55 * risk_health_score + 0.45 * cap_score, 1)
    else:
        de_score = 90.0 if (debt_to_equity is not None and debt_to_equity <= 0.2) else (
            78.0 if (debt_to_equity is not None and debt_to_equity <= 0.5) else (
                60.0 if (debt_to_equity is not None and debt_to_equity <= 1.0) else (
                    38.0 if (debt_to_equity is not None and debt_to_equity <= 1.8) else (
                        20.0 if debt_to_equity is not None else 60.0
                    )
                )
            )
        )
        cov_score = _score_by_bands(interest_coverage, [(10.0, 94.0), (5.0, 80.0), (2.5, 60.0), (1.2, 36.0)], 65.0)
        cash_conv_score = _score_by_bands(cfo_to_ebitda_pct, [(95.0, 94.0), (75.0, 80.0), (55.0, 60.0), (35.0, 38.0)], 60.0)
        health_score = round(0.25 * de_score + 0.20 * cov_score + 0.30 * cash_conv_score + 0.25 * risk_health_score, 1)

    # =========================================================
    # PILLAR 5: Ownership & Market Consensus (Weight: 10%)
    # =========================================================
    sh_pat = ownership_data.get("shareholding_pattern") or {}
    insiders_pct = _clean_num(sh_pat.get("promoters_insiders_pct"))
    institutions_pct = _clean_num(sh_pat.get("institutions_pct"))
    has_sh_data = sh_pat.get("has_data") if "has_data" in sh_pat else (
        (insiders_pct or 0.0) > 0 or (institutions_pct or 0.0) > 0
    )
    combined_strong_hands = (
        (insiders_pct or 0.0) + (institutions_pct or 0.0)
        if has_sh_data and (insiders_pct is not None or institutions_pct is not None)
        else None
    )
    holding_score = _score_by_bands(combined_strong_hands, [(65.0, 88.0), (50.0, 76.0), (35.0, 62.0), (20.0, 48.0)], 56.0)

    insider_sig = (ownership_data.get("insider_summary") or {}).get("net_signal") or "Neutral"
    insider_score = 84.0 if insider_sig == "Net Buying" else (32.0 if insider_sig == "Net Selling" else 58.0)

    consensus = ownership_data.get("analyst_consensus") or {}
    rec_key = (consensus.get("recommendation_key") or quote.get("recommendationKey") or "").lower()
    target_mean = _clean_num(consensus.get("target_mean") or quote.get("targetMeanPrice"))
    street_upside = round(((target_mean - current_price) / current_price) * 100.0, 2) if (target_mean and current_price and current_price > 0) else None

    rec_key_map = {"strong_buy": 94.0, "buy": 78.0, "hold": 52.0, "underperform": 28.0, "sell": 22.0, "strong_sell": 10.0}
    if rec_key in rec_key_map or street_upside is not None:
        rk_score = rec_key_map.get(rec_key, 55.0)
        tgt_score = _score_by_bands(street_upside, [(22.0, 90.0), (10.0, 76.0), (0.0, 60.0), (-10.0, 42.0)], rk_score)
        consensus_score = 0.55 * rk_score + 0.45 * tgt_score
        ownership_score = round(0.35 * holding_score + 0.25 * insider_score + 0.40 * consensus_score, 1)
    else:
        # Small-cap without Street coverage: rely on promoter/institutional stake + insider signal
        ownership_score = round(0.65 * holding_score + 0.35 * insider_score, 1)

    # =========================================================
    # Composite Score & Rating
    # =========================================================
    composite_score = round(
        max(
            0.0,
            min(
                100.0,
                0.30 * valuation_score
                + 0.25 * profitability_score
                + 0.20 * growth_score
                + 0.15 * health_score
                + 0.10 * ownership_score,
            ),
        ),
        1,
    )
    rating, rating_color = _rating_from_score(composite_score)
    quant_signal, signal_color = to_quantitative_signal(composite_score)

    # =========================================================
    # Data-Cited Bull Case (Pros) & Bear Case (Cons)
    # =========================================================
    bull_candidates: List[Tuple[int, str]] = []
    bear_candidates: List[Tuple[int, str]] = []

    if dcf_upside_pct >= 10.0:
        bull_candidates.append((95, f"Implies +{dcf_upside_pct:.1f}% upside to DCF intrinsic fair value ({currency} {dcf_iv:,.2f} vs. CMP {currency} {current_price:,.2f})."))
    elif dcf_upside_pct <= -10.0:
        bear_candidates.append((95, f"Trades {abs(dcf_upside_pct):.1f}% above base DCF intrinsic value ({currency} {dcf_iv:,.2f} vs. CMP {currency} {current_price:,.2f}), leaving limited margin of safety."))

    if pe_ratio is not None and peer_med_pe is not None and peer_med_pe > 0:
        if pe_ratio <= peer_med_pe * 0.95:
            bull_candidates.append((82, f"Attractive relative multiple at {pe_ratio:.1f}x trailing P/E vs. sector peer median of {peer_med_pe:.1f}x."))
        elif pe_ratio >= peer_med_pe * 1.12:
            bear_candidates.append((86, f"Elevated valuation at {pe_ratio:.1f}x trailing P/E compared to sector peer median of {peer_med_pe:.1f}x."))

    if not is_bank and ev_to_ebitda is not None and peer_med_ev is not None and peer_med_ev > 0:
        if ev_to_ebitda <= peer_med_ev * 0.95:
            bull_candidates.append((74, f"Reasonable EV/EBITDA of {ev_to_ebitda:.1f}x vs. peer median of {peer_med_ev:.1f}x."))
        elif ev_to_ebitda >= peer_med_ev * 1.15:
            bear_candidates.append((78, f"Rich EV/EBITDA multiple of {ev_to_ebitda:.1f}x vs. sector median of {peer_med_ev:.1f}x."))

    if roe_pct is not None:
        if roe_pct >= 16.0:
            roce_note = f" and {roce_pct:.1f}% ROCE" if roce_pct is not None else ""
            bull_candidates.append((90, f"Strong capital efficiency with ROE of {roe_pct:.1f}%{roce_note}."))
        elif roe_pct < 12.0:
            bear_candidates.append((76, f"Sub-par Return on Equity (ROE) at {roe_pct:.1f}%, trailing top-quartile compounding benchmarks."))

    if not is_bank and cfo_to_ebitda_pct is not None:
        if cfo_to_ebitda_pct >= 75.0:
            bull_candidates.append((86, f"High earnings quality with {cfo_to_ebitda_pct:.1f}% CFO/EBITDA cash conversion."))
        elif cfo_to_ebitda_pct < 60.0:
            bear_candidates.append((80, f"Weak cash conversion of {cfo_to_ebitda_pct:.1f}% CFO/EBITDA indicates working capital drag."))

    if rev_cagr_pct is not None or pat_cagr_pct is not None:
        r_str = f"{rev_cagr_pct:.1f}% revenue CAGR" if rev_cagr_pct is not None else ""
        p_str = f"{pat_cagr_pct:.1f}% net profit CAGR" if pat_cagr_pct is not None else ""
        joined = " and ".join([x for x in (r_str, p_str) if x])
        if (rev_cagr_pct or 0.0) >= 10.0 or (pat_cagr_pct or 0.0) >= 12.0:
            bull_candidates.append((84, f"Healthy multi-year compounding delivering {joined}."))
        elif (rev_cagr_pct is not None and rev_cagr_pct < 5.0) or (pat_cagr_pct is not None and pat_cagr_pct < 5.0):
            bear_candidates.append((82, f"Moderating top/bottom-line trajectory ({joined})."))

    if margin_3y_delta_pp is not None:
        if margin_3y_delta_pp >= 1.0:
            bull_candidates.append((75, f"Operating profitability expanding (+{margin_3y_delta_pp:.1f} pp over 3 years)."))
        elif margin_3y_delta_pp <= -1.5:
            bear_candidates.append((79, f"Margin compression of {abs(margin_3y_delta_pp):.1f} pp over the past 3 years."))

    if not is_bank and debt_to_equity is not None:
        if debt_to_equity <= 0.35:
            bull_candidates.append((78, f"Fortress balance sheet with conservative Debt-to-Equity of {debt_to_equity:.2f}x."))
        elif debt_to_equity >= 1.1:
            bear_candidates.append((84, f"Elevated leverage with Debt-to-Equity at {debt_to_equity:.2f}x."))

    if combined_strong_hands is not None:
        if combined_strong_hands >= 55.0:
            bull_candidates.append((72, f"Strong promoter & institutional backing ({insiders_pct or 0.0:.1f}% insiders, {institutions_pct or 0.0:.1f}% institutions)."))
        elif combined_strong_hands < 30.0:
            bear_candidates.append((65, f"Low promoter & institutional sponsorship ({combined_strong_hands:.1f}% combined)."))

    if insider_sig == "Net Buying":
        bull_candidates.append((70, "Recent insider activity shows net accumulation (Net Buying signal)."))
    elif insider_sig == "Net Selling":
        bear_candidates.append((68, "Recent insider disclosures indicate Net Selling activity."))

    if street_upside is not None and target_mean is not None:
        if street_upside >= 12.0:
            bull_candidates.append((76, f"Street consensus target of {currency} {target_mean:,.2f} implies +{street_upside:.1f}% upside."))
        elif street_upside <= -5.0:
            bear_candidates.append((72, f"Trading above Street mean target of {currency} {target_mean:,.2f} ({street_upside:.1f}% implied)."))

    # Guarantee 3–4 concrete bullets on both sides without fabricating numbers
    if len(bull_candidates) < 3:
        if opm_pct is not None and not is_bank:
            bull_candidates.append((50, f"Current operating margin stands at {opm_pct:.1f}% on verified latest annual financials."))
        if is_bank and roe_pct is not None:
            bull_candidates.append((50, f"Trailing Return on Equity (ROE) stands at {roe_pct:.1f}% on verified latest annual financials."))
        if risk.overall_score <= 50:
            bull_candidates.append((48, f"Balanced composite risk profile scored at {risk.overall_score:.0f}/100 ({risk.risk_level} Risk)."))
        if yoy_rev_growth_pct is not None:
            bull_candidates.append((45, f"Latest annual revenue growth recorded at {yoy_rev_growth_pct:+.1f}% YoY."))
        if market_cap:
            bull_candidates.append((40, f"Established listed scale with market capitalization of {currency} {market_cap / (1e7 if currency == 'INR' else 1e6):,.0f} {'Cr' if currency == 'INR' else 'M'}."))

    ke_rate_pct = (getattr(dcf, "cost_of_equity", None) or dcf.wacc) * 100.0
    if len(bear_candidates) < 3:
        if risk.overall_score > 30:
            bear_candidates.append((52, f"Composite institutional Risk Score sits at {risk.overall_score:.0f}/100 ({risk.risk_level} Risk), requiring ongoing monitoring."))
        if dcf_upside_pct < 15.0:
            if is_bank:
                bear_candidates.append((48, f"BFSI Excess Return valuation sensitivity remains exposed to Cost of Equity (Ke) ({ke_rate_pct:.1f}%) and normalized ROE shifts."))
            else:
                bear_candidates.append((48, f"DCF fair value sensitivity remains exposed to WACC ({dcf.wacc*100:.1f}%) and terminal growth ({dcf.terminal_growth_rate*100:.1f}%) shifts."))
        if margin_3y_delta_pp is not None and margin_3y_delta_pp < 1.0 and not is_bank:
            bear_candidates.append((45, f"Limited 3-year operating margin expansion ({margin_3y_delta_pp:+.1f} pp) amidst sector competition."))
        elif yoy_eps_growth_pct is not None:
            bear_candidates.append((42, f"Latest YoY earnings growth at {yoy_eps_growth_pct:+.1f}% warrants tracking next-quarter execution."))
        if len(bear_candidates) < 3:
            if is_bank:
                bear_candidates.append((38, f"Excess Return model depends on sustaining long-term ROE spread above Cost of Equity (Ke) ({ke_rate_pct:.1f}%)."))
            else:
                bear_candidates.append((38, f"DCF terminal value relies on long-term WACC ({dcf.wacc*100:.1f}%) and perpetual growth ({dcf.terminal_growth_rate*100:.1f}%) discipline."))

    bull_candidates.sort(key=lambda x: x[0], reverse=True)
    bear_candidates.sort(key=lambda x: x[0], reverse=True)
    bull_points = [text for _, text in bull_candidates[:4]]
    bear_points = [text for _, text in bear_candidates[:4]]

    pillars = [
        {
            "id": "valuation",
            "name": "Valuation",
            "weight_pct": 30,
            "score": valuation_score,
            "summary": f"{'Excess Return' if is_bank else 'DCF'} implied {dcf_upside_pct:+.1f}% upside | {mult_label}",
        },
        {
            "id": "profitability",
            "name": "Profitability & Capital Efficiency",
            "weight_pct": 25,
            "score": profitability_score,
            "summary": (
                f"ROE {roe_pct:.1f}% | Net Margin {net_margin_pct:.1f}%"
                if is_bank and roe_pct is not None and net_margin_pct is not None
                else f"ROE {roe_pct if roe_pct is not None else 'N/A'}% | ROCE {roce_pct if roce_pct is not None else 'N/A'}% | OPM {opm_pct if opm_pct is not None else 'N/A'}%"
            ),
        },
        {
            "id": "growth",
            "name": "Growth Momentum",
            "weight_pct": 20,
            "score": growth_score,
            "summary": f"Rev CAGR {rev_cagr_pct if rev_cagr_pct is not None else 'N/A'}% | PAT CAGR {pat_cagr_pct if pat_cagr_pct is not None else 'N/A'}%",
        },
        {
            "id": "health",
            "name": "Financial Health & Cash Quality",
            "weight_pct": 15,
            "score": health_score,
            "summary": (
                f"Risk Score {risk.overall_score:.0f}/100 ({risk.risk_level})"
                if is_bank
                else f"D/E {debt_to_equity if debt_to_equity is not None else 'N/A'}x | CFO/EBITDA {cfo_to_ebitda_pct if cfo_to_ebitda_pct is not None else 'N/A'}%"
            ),
        },
        {
            "id": "ownership",
            "name": "Ownership & Market Consensus",
            "weight_pct": 10,
            "score": ownership_score,
            "summary": f"Insiders {insiders_pct if insiders_pct is not None else 'N/A'}% | Signal: {insider_sig}",
        },
    ]

    key_metrics_used = {
        "is_financial_sector": is_bank,
        "current_price": current_price,
        "dcf_intrinsic_value": dcf_iv,
        "dcf_upside_pct": dcf_upside_pct,
        "trailing_pe": pe_ratio,
        "peer_median_pe": peer_med_pe,
        "ev_to_ebitda": ev_to_ebitda,
        "peer_median_ev_to_ebitda": peer_med_ev,
        "price_to_book": pb_ratio,
        "peer_median_pb": peer_med_pb,
        "roe_pct": roe_pct,
        "roce_pct": roce_pct,
        "opm_pct": opm_pct,
        "ebitda_margin_pct": ebitda_margin_pct,
        "net_margin_pct": net_margin_pct,
        "margin_3y_delta_pp": margin_3y_delta_pp,
        "revenue_cagr_pct": rev_cagr_pct,
        "pat_cagr_pct": pat_cagr_pct,
        "yoy_revenue_growth_pct": yoy_rev_growth_pct,
        "yoy_eps_growth_pct": yoy_eps_growth_pct,
        "debt_to_equity": debt_to_equity,
        "interest_coverage": interest_coverage,
        "cfo_to_ebitda_pct": cfo_to_ebitda_pct,
        "fcf_to_net_income_pct": fcf_to_ni_pct,
        "composite_risk_score": risk.overall_score,
        "risk_level": risk.risk_level,
        "promoters_insiders_pct": insiders_pct,
        "institutions_pct": institutions_pct,
        "insider_net_signal": insider_sig,
        "street_recommendation_key": consensus.get("recommendation_key"),
        "street_target_mean": target_mean,
        "street_target_high": _clean_num(consensus.get("target_high") or quote.get("targetHighPrice")),
        "street_target_low": _clean_num(consensus.get("target_low") or quote.get("targetLowPrice")),
        "analyst_count": consensus.get("analyst_count"),
    }

    result = sanitize_floats({
        "symbol": clean_sym,
        "company_name": company.company_name or clean_sym,
        "currency": currency,
        "sector": company.sector or quote.get("sector") or "General",
        "is_financial_sector": is_bank,
        "verdict": rating,
        "rating": rating,
        "rating_color": rating_color,
        "quantitative_signal": quant_signal,
        "signal_color": signal_color,
        "score": composite_score,
        "composite_score": composite_score,
        "current_price": current_price,
        "dcf_intrinsic_value": dcf_iv,
        "dcf_upside_pct": dcf_upside_pct,
        "analyst_consensus": ownership_data.get("analyst_consensus") or {
            "recommendation_key": consensus.get("recommendation_key") or quote.get("recommendationKey"),
            "analyst_count": consensus.get("analyst_count") or _clean_num(quote.get("numberOfAnalystOpinions")),
            "target_mean": target_mean,
            "target_high": _clean_num(quote.get("targetHighPrice")),
            "target_low": _clean_num(quote.get("targetLowPrice")),
            "current_price": current_price,
            "breakdown": {"strong_buy": 0, "buy": 0, "hold": 0, "sell": 0, "strong_sell": 0},
        },
        "pillars": pillars,
        "bull_points": bull_points,
        "bear_points": bear_points,
        "key_metrics_used": key_metrics_used,
        "disclaimer": DISCLAIMER_TEXT,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    })

    if include_live_ownership:
        if len(_RECOMMENDATION_CACHE) >= MAX_REC_CACHE:
            _RECOMMENDATION_CACHE.clear()
        _RECOMMENDATION_CACHE[clean_sym] = (result, now_mono)

    return result
