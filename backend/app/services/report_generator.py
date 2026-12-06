"""
FinSight AI — Institutional PDF Research Report Generator & Preview Engine
========================================================================
Generates publication-quality 2-3 page institutional equity research reports:
- ReportLab SimpleDocTemplate with NumberedCanvas page numbering
- Header block with company, ticker, exchange, price, and DCF intrinsic value
- Executive Investment Thesis grounded in Neon PostgreSQL data and RAG chunks
- Pruned multi-year historical financials table formatted in ₹ Cr or $M/$B
- DCF Valuation & Valuation Scenarios (Worst / Base / Best)
- 4-Pillar Risk Intelligence Scorecard with grounded watchpoints
- Source attribution and institutional compliance disclaimers
"""

import io
import concurrent.futures
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any, Optional
import logging

from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether, HRFlowable
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from sqlalchemy.orm import Session
from google import genai
from google.genai import types

from app.core.config import settings
from app.models.company import Company
from app.models.dataset import FinancialPeriod, RagChunk
from app.services.dcf_engine import calculate_dcf, DCFResponse, _is_bank_or_nbfc
from app.services.risk_engine import calculate_risk_intelligence, RiskIntelligenceResponse
from app.services.recommendation_engine import (
    calculate_recommendation,
    _is_financial_sector,
    to_quantitative_signal,
    DISCLAIMER_TEXT,
)

logger = logging.getLogger(__name__)

_REC_COLOR_HEX = {
    "emerald": "#059669",
    "green": "#10B981",
    "amber": "#F59E0B",
    "orange": "#F97316",
    "red": "#EF4444",
}


# -------------------------------------------------------------
# Numbered Canvas for Institutional Header/Footer on Every Page
# -------------------------------------------------------------
class NumberedCanvas(canvas.Canvas):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.draw_header_footer(num_pages)
            canvas.Canvas.showPage(self)
        canvas.Canvas.save(self)

    def draw_header_footer(self, page_count: int):
        self.saveState()
        self.setFont("Helvetica-Bold", 7)
        self.setFillColor(colors.HexColor("#64748B"))
        
        # Top Running Header (Pages 2+)
        if self._pageNumber > 1:
            self.drawString(36, 762, "FinSight AI — Institutional Equity Research & Financial Intelligence")
            self.drawRightString(576, 762, datetime.now(timezone.utc).strftime("%B %Y"))
            self.setStrokeColor(colors.HexColor("#CBD5E1"))
            self.setLineWidth(0.5)
            self.line(36, 756, 576, 756)

        # Bottom Running Footer (All Pages)
        self.setStrokeColor(colors.HexColor("#CBD5E1"))
        self.setLineWidth(0.5)
        self.line(36, 42, 576, 42)

        self.setFont("Helvetica", 7)
        self.drawString(36, 30, "CONFIDENTIAL & PROPRIETARY — FOR INSTITUTIONAL RESEARCH USE ONLY")
        self.drawRightString(576, 30, f"Page {self._pageNumber} of {page_count}")
        self.restoreState()


# -------------------------------------------------------------
# Formatting Utilities
# -------------------------------------------------------------
def format_currency_amount(val: Optional[float], currency: str) -> str:
    """Formats large financial totals in ₹ Cr for INR or $M/$B for USD."""
    if val is None:
        return "—"
    curr = (currency or "INR").upper()
    is_inr = (curr == "INR")

    if is_inr:
        crores = val / 1e7
        return f"₹{crores:,.2f} Cr"
    else:
        abs_v = abs(val)
        prefix = "-" if val < 0 else ""
        if abs_v >= 1e9:
            return f"{prefix}${abs_v / 1e9:,.2f}B"
        elif abs_v >= 1e6:
            return f"{prefix}${abs_v / 1e6:,.2f}M"
        else:
            return f"{prefix}${abs_v:,.2f}"


def format_per_share(val: Optional[float], currency: str) -> str:
    """Formats per-share metrics like EPS or Share Price."""
    if val is None:
        return "—"
    curr = (currency or "INR").upper()
    sym = "₹" if curr == "INR" else "$"
    return f"{sym}{val:,.2f}"


def format_multiple_text(val: Any, suffix: str = "x", fallback: str = "N/A") -> str:
    """Strict null-safe formatter for multiples preventing Nonex or N/Ax bugs."""
    if val is None or val == "N/A" or str(val).strip().lower() in ("none", "null", "nan"):
        return fallback
    try:
        f = float(val)
        return f"{f:.2f}{suffix}"
    except (ValueError, TypeError):
        return fallback


def get_investment_rating(upside_pct: float) -> tuple[str, str]:
    """Legacy fallback rating mapper aligned to Buy/Hold/Sell taxonomy."""
    if upside_pct >= 25.0:
        return "STRONG BUY", "#059669"
    if upside_pct >= 15.0:
        return "BUY", "#10B981"
    if upside_pct <= -25.0:
        return "STRONG SELL", "#EF4444"
    if upside_pct <= -15.0:
        return "SELL", "#F97316"
    return "HOLD", "#F59E0B"


def _resolve_unified_rating(
    company: Company,
    periods: List[FinancialPeriod],
    db: Optional[Session],
    upside_pct: float
) -> tuple[str, str, Optional[Dict[str, Any]]]:
    """
    Single centralized recommendation resolver using FinSight's 5-pillar
    recommendation_engine so Website, Overview, Preview, Thesis, and PDF match 100%.
    """
    try:
        rec = calculate_recommendation(
            company=company,
            periods=periods,
            db=db,
            include_live_ownership=(db is not None),
        )
        verdict = rec.get("verdict") or rec.get("rating")
        color_key = str(rec.get("rating_color") or "").lower()
        hex_color = _REC_COLOR_HEX.get(color_key)
        if verdict:
            if not hex_color:
                if "BUY" in verdict:
                    hex_color = "#10B981"
                elif "SELL" in verdict:
                    hex_color = "#EF4444"
                else:
                    hex_color = "#F59E0B"
            return verdict, hex_color, rec
    except Exception as rec_err:
        logger.warning(f"Unified recommendation lookup note for {company.symbol or company.ticker}: {rec_err}")

    fallback_rating, fallback_color = get_investment_rating(upside_pct)
    return fallback_rating, fallback_color, None


def _compute_real_roe_pct(latest_m: Dict[str, Any], quote: Dict[str, Any]) -> Optional[float]:
    raw_roe = latest_m.get("roe_pct") if latest_m.get("roe_pct") is not None else latest_m.get("return_on_equity")
    if raw_roe is not None:
        try:
            f_roe = float(raw_roe)
            return round(f_roe * 100.0, 2) if (0 < abs(f_roe) < 1.0) else round(f_roe, 2)
        except Exception:
            pass
    ni = latest_m.get("net_income")
    eq = latest_m.get("total_equity")
    if ni is not None and eq is not None:
        try:
            eq_f = float(eq)
            if eq_f > 0:
                return round((float(ni) / eq_f) * 100.0, 2)
        except Exception:
            pass
    q_roe = quote.get("returnOnEquity")
    if q_roe is not None:
        try:
            f_q = float(q_roe)
            return round(f_q * 100.0, 2) if abs(f_q) < 1.5 else round(f_q, 2)
        except Exception:
            pass
    return None


def _compute_real_opm_pct(latest_m: Dict[str, Any]) -> Optional[float]:
    raw_opm = latest_m.get("opm_pct") if latest_m.get("opm_pct") is not None else latest_m.get("operating_margin")
    if raw_opm is not None:
        try:
            f_opm = float(raw_opm)
            return round(f_opm * 100.0, 2) if (0 < abs(f_opm) < 1.0) else round(f_opm, 2)
        except Exception:
            pass
    rev = latest_m.get("revenue")
    op_inc = latest_m.get("operating_income") if latest_m.get("operating_income") is not None else latest_m.get("ebit")
    if rev is not None and op_inc is not None:
        try:
            rev_f = float(rev)
            if rev_f > 0:
                return round((float(op_inc) / rev_f) * 100.0, 2)
        except Exception:
            pass
    return None


# -------------------------------------------------------------
# Executive Thesis Generation (Gemini with 8s Timeout + Deterministic Fallback)
# -------------------------------------------------------------
def generate_executive_thesis(
    company: Company,
    periods: List[FinancialPeriod],
    dcf: DCFResponse,
    risk: RiskIntelligenceResponse,
    db: Session,
    timeout_seconds: float = 8.0,
    rating_override: Optional[str] = None,
) -> str:
    """
    Synthesizes a 2-3 paragraph institutional investment thesis.
    Uses Gemini with strict timeout and grounded context from DB, falling back
    to a transparent deterministic thesis using actual calculated metrics (or N/A).
    """
    symbol = company.symbol or company.ticker or ""
    currency = company.currency or "INR"
    upside_pct = dcf.upside_downside_pct
    if rating_override:
        rating = rating_override
    else:
        rating, _, _ = _resolve_unified_rating(company, periods, db, upside_pct)

    meta = company.metadata_json or {}
    quote = meta.get("quote") or {}
    is_bank = _is_financial_sector(company, quote, symbol)

    # 1. Extract verified historical & current metrics from DB
    annual_periods = [
        p for p in periods
        if p.fiscal_year is not None
        and getattr(p, "statement_type", "") != "quarterly"
        and (not getattr(p, "fiscal_period", "") or not getattr(p, "fiscal_period", "").startswith("Q"))
    ]
    sorted_annual = sorted(annual_periods, key=lambda p: p.fiscal_year or 0)
    latest_p = sorted_annual[-1] if sorted_annual else (periods[-1] if periods else None)
    latest_m = latest_p.metrics_json or {} if latest_p else {}

    # Revenue
    raw_rev = latest_m.get("revenue")
    rev_str = format_currency_amount(raw_rev, currency) if raw_rev is not None else "N/A"

    # OPM % (strictly computed from revenue & operating income, never opm_std_dev or 15%)
    real_opm = _compute_real_opm_pct(latest_m)
    opm_str = f"{real_opm:.2f}%" if real_opm is not None else "N/A"

    # ROE % (strictly computed from net income & total equity, never hardcoded 24.50%)
    real_roe = _compute_real_roe_pct(latest_m, quote)
    roe_str = f"{real_roe:.2f}%" if real_roe is not None else "N/A"

    # Bank-specific Net Margin & ROA
    net_margin_val = None
    roa_val = None
    if latest_m.get("net_income") is not None:
        ni_f = float(latest_m["net_income"])
        if raw_rev and float(raw_rev) > 0:
            net_margin_val = round((ni_f / float(raw_rev)) * 100.0, 2)
        if latest_m.get("total_assets") and float(latest_m["total_assets"]) > 0:
            roa_val = round((ni_f / float(latest_m["total_assets"])) * 100.0, 2)
    net_margin_str = f"{net_margin_val:.2f}%" if net_margin_val is not None else "N/A"
    roa_str = f"{roa_val:.2f}%" if roa_val is not None else "N/A"

    # Net Debt
    raw_net_debt = dcf.net_debt if getattr(dcf, "net_debt", None) is not None else latest_m.get("net_debt")
    net_debt_str = format_currency_amount(raw_net_debt, currency) if raw_net_debt is not None else "N/A"

    # DCF Intrinsic Value & Market Price
    intrinsic_str = format_per_share(dcf.intrinsic_value, currency)
    market_price_str = format_per_share(dcf.current_price, currency)

    # Risk Score & Tier
    risk_score = risk.overall_score
    risk_level = risk.risk_level

    # Helper: Build High-Quality Grounded Deterministic Thesis
    def _build_deterministic_thesis() -> str:
        p1 = risk.pillars.get("leverage_liquidity", {})
        p3 = risk.pillars.get("valuation_stretch", {})
        p4 = risk.pillars.get("earnings_quality", {})

        raw_de = p1.get("debt_to_equity")
        if raw_de is None and not is_bank and latest_m.get("total_debt") is not None and latest_m.get("total_equity") and float(latest_m["total_equity"]) > 0:
            raw_de = round(float(latest_m["total_debt"]) / float(latest_m["total_equity"]), 2)
        debt_to_equity = format_multiple_text(raw_de, "x", "N/A")

        raw_ic = p1.get("interest_coverage")
        if raw_ic is None and not is_bank:
            ebit_v = latest_m.get("operating_income") if latest_m.get("operating_income") is not None else latest_m.get("ebit")
            int_v = latest_m.get("interest_expense")
            if ebit_v is not None and int_v is not None and abs(float(int_v)) > 0:
                raw_ic = round(float(ebit_v) / abs(float(int_v)), 2)

        int_cov_str = format_multiple_text(raw_ic, "x", "N/A")
        if raw_ic is None:
            int_cov_phrase = "interest coverage ratio not separately reported"
        else:
            ic_f = float(raw_ic)
            if ic_f >= 5.0:
                int_cov_phrase = f"robust interest coverage of {int_cov_str}"
            elif ic_f >= 1.5:
                int_cov_phrase = f"adequate interest coverage of {int_cov_str}"
            elif ic_f > 0.0:
                int_cov_phrase = f"tight interest coverage of {int_cov_str}, requiring solvency monitoring"
            else:
                int_cov_phrase = f"minimal/zero reported interest coverage of {int_cov_str}"

        raw_fcf_conv = p4.get("fcf_to_net_income")
        if raw_fcf_conv is None and latest_m.get("free_cash_flow") is not None and latest_m.get("net_income") and float(latest_m["net_income"]) > 0:
            raw_fcf_conv = round(float(latest_m["free_cash_flow"]) / float(latest_m["net_income"]), 2)
        fcf_conv = format_multiple_text(raw_fcf_conv, "x", "N/A")

        pe_str = format_multiple_text(p3.get("current_pe") or quote.get("trailingPE") or quote.get("trailing_pe"), "x", "N/A")
        pb_str = format_multiple_text(quote.get("priceToBook"), "x", "N/A")
        stretch_val = p3.get("pe_stretch_multiple")
        cagr_display = f"{dcf.historical_cagr * 100:.1f}%" if dcf.historical_cagr is not None else "steady"

        if is_bank:
            para1 = (
                f"{company.company_name} ({symbol}) demonstrates institutional banking/financial execution within the {company.sector or 'Financial Services'} sector. "
                f"Generating latest verified annual total income/revenue of {rev_str} with a Net Profit Margin of {net_margin_str}, "
                f"Return on Equity (ROE) of {roe_str}, and Return on Assets (ROA) of {roa_str}, "
                f"the institution has compounded top-line scale at a {cagr_display} historical CAGR. "
                f"Valuation and balance sheet strength are evaluated on capital efficiency, ROE, and Price-to-Book ({pb_str}) rather than industrial leverage ratios."
            )
        else:
            para1 = (
                f"{company.company_name} ({symbol}) operates within the {company.sector or 'equity'} sector, "
                f"delivering latest verified annual revenue of {rev_str} with an operating profit margin (OPM) of {opm_str} and Return on Equity (ROE) of {roe_str}, "
                f"compounding top-line growth at a {cagr_display} historical CAGR. The balance sheet reflects Net Debt of {net_debt_str}, "
                f"a Debt-to-Equity ratio of {debt_to_equity}, and {int_cov_phrase}."
            )

        direction = "upside" if upside_pct >= 0 else "downside"
        conversion_status = "healthy" if not p4.get("is_conversion_warning") else "under scrutiny"
        if stretch_val is not None and stretch_val > 1.25:
            valuation_comment = "elevated relative to historical bands"
        elif stretch_val is not None:
            valuation_comment = "disciplined relative to historical bands"
        else:
            valuation_comment = "benchmarked against sector peers"

        quality_clause = (
            f"an earnings profile reflected in ROE of {roe_str} and Net Margin of {net_margin_str}."
            if is_bank
            else f"a {conversion_status} cash conversion profile of {fcf_conv} FCF/Net Income."
        )
        model_label = "BFSI Excess Return framework" if is_bank else "DCF framework"
        sig_label, _ = to_quantitative_signal(50.0)
        if rating in ("STRONG BUY", "BUY"):
            sig_label = "Constructive"
        elif rating in ("HOLD",):
            sig_label = "Neutral"
        elif rating in ("SELL", "STRONG SELL"):
            sig_label = "Cautious"
        para2 = (
            f"From an institutional valuation perspective, our intrinsic valuation model establishes a fair value reference of {intrinsic_str} "
            f"per share versus the current market price of {market_price_str}, indicating an implied {direction} of {upside_pct:.2f}% under the {model_label}, "
            f"while FinSight's unified 5-pillar quantitative scorecard registers a {sig_label} signal (informational only). "
            f"FinSight AI assigns a composite Risk Score of {risk_score:.0f}/100 ({risk_level} Risk), characterized by {quality_clause} "
            f"Multiples stand at {pe_str} trailing P/E ({valuation_comment}), framing the risk-reward balance on capital efficiency and execution."
        )

        return f"{para1}\n\n{para2}"

    # 2. Try Gemini with strict timeout + model fallback
    if settings.GEMINI_API_KEY:
        def _invoke_gemini() -> Optional[str]:
            # Retrieve RAG chunks if available (fast query, limit 4)
            rag_context = ""
            if db is not None:
                try:
                    retrieved_chunks = (
                        db.query(RagChunk)
                        .filter(RagChunk.company_id == company.id)
                        .limit(4)
                        .all()
                    )
                    if retrieved_chunks:
                        rag_context = "\n".join([f"- {c.source_ref}: {c.content[:200]}..." for c in retrieved_chunks])
                except Exception:
                    pass

            client = genai.Client(
                api_key=settings.GEMINI_API_KEY,
                http_options=types.HttpOptions(timeout=2500)
            )

            p1 = risk.pillars.get("leverage_liquidity", {})
            p4 = risk.pillars.get("earnings_quality", {})
            if is_bank:
                sector_facts = (
                    f"- Total Income/Revenue: {rev_str}, Net Margin: {net_margin_str}, ROE: {roe_str}, ROA: {roa_str}\n"
                    f"- Sector Type: Bank / Financial Institution (do NOT cite D/E, OPM, or Interest Coverage)\n"
                )
            else:
                de_txt = format_multiple_text(p1.get("debt_to_equity"), "x", "N/A")
                ic_txt = format_multiple_text(p1.get("interest_coverage"), "x", "N/A")
                fcf_txt = format_multiple_text(p4.get("fcf_to_net_income"), "x", "N/A")
                sector_facts = (
                    f"- Revenue: {rev_str}, OPM: {opm_str}, ROE: {roe_str}, Net Debt: {net_debt_str}\n"
                    f"- Leverage & Solvency: D/E={de_txt}, Interest Coverage={ic_txt} (if <=1.5x or 0.00x NEVER describe as robust)\n"
                    f"- Earnings Quality: FCF/Net Income={fcf_txt}\n"
                )

            prompt = (
                f"You are a Senior Equity Research Director at a tier-1 investment bank.\n"
                f"Draft a rigorous 2-paragraph Executive Investment Thesis for {company.company_name} ({symbol}).\n\n"
                f"KEY FINANCIAL FACTS:\n"
                f"{sector_facts}"
                f"- Valuation Model: {'BFSI Excess Return Model' if is_bank else '10-Year 2-Stage FCFF DCF'}\n"
                f"- Current Market Price: {currency} {dcf.current_price}\n"
                f"- Intrinsic Fair Value: {currency} {dcf.intrinsic_value} (Implied Upside/Downside: {dcf.upside_downside_pct}%)\n"
                f"- Quantitative Signal (Informational Only): {'Constructive' if rating in ('STRONG BUY', 'BUY') else ('Neutral' if rating == 'HOLD' else 'Cautious')} (Never give investment advice or BUY/SELL commands)\n"
                f"- Historical Growth: {dcf.historical_cagr * 100:.1f}%, {'Cost of Equity (Ke)' if is_bank else 'WACC'}: {(getattr(dcf, 'cost_of_equity', None) or dcf.wacc) * 100:.1f}%, Terminal Growth: {dcf.terminal_growth_rate * 100:.1f}%\n"
                f"- Overall Risk Score: {risk_score}/100 ({risk_level})\n\n"
                f"ADDITIONAL RAG CONTEXT:\n{rag_context}\n\n"
                f"Write in authoritative, institutional prose citing ONLY the provided verified figures (write N/A if unavailable; never invent metrics). Do NOT use markdown asterisks or bullet points. "
                f"Structure as 2 clean narrative paragraphs: Paragraph 1 on business performance and balance sheet/profitability; "
                f"Paragraph 2 on valuation verdict, DCF/quantitative rating alignment, and risk profile."
            )

            models_to_try = ["gemini-2.5-flash", "gemini-flash-latest", "gemini-2.0-flash"]
            for model_id in models_to_try:
                try:
                    resp = client.models.generate_content(
                        model=model_id,
                        contents=prompt
                    )
                    if resp.text and len(resp.text.strip()) > 150:
                        return resp.text.strip()
                except Exception as model_err:
                    logger.info(f"Gemini model {model_id} failed for thesis: {model_err}")
                    continue
            return None

        effective_timeout = min(timeout_seconds, 3.0)
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            future = executor.submit(_invoke_gemini)
            gemini_text = future.result(timeout=effective_timeout)
            if gemini_text:
                return gemini_text
        except concurrent.futures.TimeoutError:
            logger.warning(f"Gemini executive thesis call timed out after {effective_timeout}s for {symbol}. Falling back to deterministic thesis.")
        except Exception as e:
            logger.warning(f"Gemini thesis generation failed for {symbol}: {e}. Falling back to deterministic thesis.")
        finally:
            executor.shutdown(wait=False)

    # 3. Clean Deterministic Thesis Fallback
    return _build_deterministic_thesis()


def _format_ist_timestamp(quote: Dict[str, Any], company: Company) -> str:
    """Formats quote/sync timestamp in IST (e.g. '06 Dec 2026, 15:30 IST')."""
    ist = timezone(timedelta(hours=5, minutes=30))
    dt: Optional[datetime] = None
    rmt = quote.get("regularMarketTime")
    if rmt is not None:
        try:
            dt = datetime.fromtimestamp(float(rmt), tz=timezone.utc).astimezone(ist)
        except Exception:
            dt = None
    if dt is None and getattr(company, "last_synced_at", None):
        try:
            synced = company.last_synced_at
            if synced.tzinfo is None:
                synced = synced.replace(tzinfo=timezone.utc)
            dt = synced.astimezone(ist)
        except Exception:
            dt = None
    if dt is None:
        dt = datetime.now(ist)
    return dt.strftime("%d %b %Y, %H:%M IST")


# -------------------------------------------------------------
# Report Preview Data Builder
# -------------------------------------------------------------
def get_report_preview_data(
    company: Company,
    periods: List[FinancialPeriod],
    db: Session
) -> Dict[str, Any]:
    """Generates the structured JSON payload for the report preview endpoint."""
    currency = company.currency or "INR"
    try:
        dcf = calculate_dcf(company, periods)
        risk = calculate_risk_intelligence(company, periods, skip_ai=True)
        rating, rating_color, rec_payload = _resolve_unified_rating(company, periods, db, dcf.upside_downside_pct)
        thesis = generate_executive_thesis(company, periods, dcf, risk, db, timeout_seconds=8.0, rating_override=rating)

        # Pruned historical financials: strictly keep Annual periods cleanly
        annual_periods = [
            p for p in periods
            if p.fiscal_year is not None
            and getattr(p, "statement_type", "") != "quarterly"
            and (not getattr(p, "fiscal_period", "") or not getattr(p, "fiscal_period", "").startswith("Q"))
        ]
        sorted_annual = sorted(annual_periods, key=lambda p: p.fiscal_year or 0)
        pruned_annual = [p for p in sorted_annual if (p.metrics_json or {}).get("revenue") is not None]

        if len(pruned_annual) >= 3:
            target_periods = pruned_annual[-5:]
        else:
            sorted_all = sorted([p for p in periods if p.fiscal_year is not None], key=lambda p: p.fiscal_year or 0)
            target_periods = [p for p in sorted_all if (p.metrics_json or {}).get("revenue") is not None][-5:]

        financials_preview = []
        for p in target_periods:
            m = p.metrics_json or {}
            if getattr(p, "statement_type", "") == "quarterly" or (p.fiscal_period and p.fiscal_period.startswith("Q")):
                p_label = p.fiscal_period
            else:
                p_label = f"FY{p.fiscal_year}"
            real_opm = _compute_real_opm_pct(m)
            financials_preview.append({
                "fiscal_year": p.fiscal_year,
                "period": p_label,
                "revenue": format_currency_amount(m.get("revenue"), currency),
                "operating_income": format_currency_amount(m.get("operating_income"), currency),
                "opm_pct": f"{real_opm:.2f}%" if real_opm is not None else "—",
                "net_income": format_currency_amount(m.get("net_income"), currency),
                "eps": format_per_share(m.get("eps"), currency),
                "free_cash_flow": format_currency_amount(m.get("free_cash_flow"), currency)
            })

        # Scenarios from metadata or calculated sensitivity matrix bounds
        meta = company.metadata_json or {}
        scenarios_meta = meta.get("scenarios") or {}
        quote = meta.get("quote") or {}

        canonical_pe = quote.get("trailing_pe") or quote.get("trailingPE") or risk.pillars.get("valuation_stretch", {}).get("current_pe")
        if canonical_pe is not None:
            try:
                canonical_pe = round(float(canonical_pe), 2)
            except Exception:
                canonical_pe = None

        # Sensitivity matrix bounds
        sens_matrix = getattr(dcf, "sensitivity_matrix", None)
        sens_vals = []
        if sens_matrix and getattr(sens_matrix, "matrix", None):
            for r in sens_matrix.matrix:
                sens_vals.extend([v for v in r if v is not None and isinstance(v, (int, float))])

        # Single Source of Truth: always anchor Base Case on live DCF / BFSI Excess Return engine
        base_price = round(float(dcf.intrinsic_value), 2)
        positive_sens = [float(v) for v in sens_vals if v and float(v) > 0]
        if positive_sens:
            worst_price = round(min(positive_sens), 2)
            best_price = round(max(positive_sens), 2)
        else:
            worst_price = round(base_price * 0.85, 2)
            best_price = round(base_price * 1.20, 2)

        if worst_price is None and sens_vals:
            worst_price = min(sens_vals)
        if best_price is None and sens_vals:
            best_price = max(sens_vals)

        worst_price = round(float(worst_price), 2) if worst_price is not None else None
        best_price = round(float(best_price), 2) if best_price is not None else None
        base_price = round(float(base_price), 2) if base_price is not None else None

        worst_delta = scenarios_meta.get("downside_worst_pct")
        if worst_delta is None and worst_price is not None and dcf.current_price and dcf.current_price > 0:
            worst_delta = round(((worst_price - dcf.current_price) / dcf.current_price) * 100.0, 2)

        best_delta = scenarios_meta.get("upside_best_pct")
        if best_delta is None and best_price is not None and dcf.current_price and dcf.current_price > 0:
            best_delta = round(((best_price - dcf.current_price) / dcf.current_price) * 100.0, 2)

        scenarios_payload = {
            **scenarios_meta,
            "worst_case": {
                "fair_value": worst_price,
                "cagr_pct": worst_delta
            },
            "base_case": {
                "fair_value": base_price,
                "cagr_pct": round(dcf.growth_rate * 100, 1) if dcf.growth_rate is not None else None
            },
            "best_case": {
                "fair_value": best_price,
                "cagr_pct": best_delta
            },
            "worst_case_price": worst_price,
            "base_case_price": base_price,
            "best_case_price": best_price,
            "trailing_pe": canonical_pe or scenarios_meta.get("trailing_pe"),
            "historical_avg_pe": scenarios_meta.get("historical_avg_pe") or risk.pillars.get("valuation_stretch", {}).get("historical_avg_pe"),
            "historical_median_pe": scenarios_meta.get("historical_median_pe") or risk.pillars.get("valuation_stretch", {}).get("historical_avg_pe"),
        }

        rec_score = rec_payload.get("score") if rec_payload else None
        q_signal = (rec_payload or {}).get("quantitative_signal")
        q_signal_color = (rec_payload or {}).get("signal_color")
        if not q_signal:
            q_signal, q_signal_color = to_quantitative_signal(float(rec_score) if rec_score is not None else 50.0)

        latest_annual_p = target_periods[-1] if target_periods else (sorted_annual[-1] if sorted_annual else None)
        fundamentals_through = (
            (latest_annual_p.fiscal_period or f"FY{latest_annual_p.fiscal_year}")
            if latest_annual_p else "Latest Filing"
        )
        price_as_of = _format_ist_timestamp(quote, company)

        return {
            "company_name": company.company_name,
            "symbol": company.symbol or company.ticker,
            "exchange": company.exchange or "NSE",
            "currency": currency,
            "sector": company.sector or "Equity",
            "current_price": dcf.current_price,
            "dcf_intrinsic_value": dcf.intrinsic_value,
            "upside_downside_pct": dcf.upside_downside_pct,
            "rating_stance": rating,
            "rating_color": rating_color,
            "quantitative_signal": q_signal,
            "signal_color": q_signal_color,
            "recommendation_score": rec_score,
            "price_as_of": price_as_of,
            "fundamentals_through": fundamentals_through,
            "disclaimer": DISCLAIMER_TEXT,
            "thesis": thesis,
            "dcf_summary": {
                "valuation_model": getattr(dcf, "valuation_model", "FCFF_DCF"),
                "is_bfsi": getattr(dcf, "valuation_model", "FCFF_DCF") == "BANK_EXCESS_RETURN" or _is_bank_or_nbfc(company),
                "wacc": dcf.wacc,
                "cost_of_equity": getattr(dcf, "cost_of_equity", None) or dcf.wacc,
                "terminal_growth_rate": dcf.terminal_growth_rate,
                "growth_rate": dcf.growth_rate,
                "enterprise_value": format_currency_amount(dcf.enterprise_value, currency),
                "equity_value": format_currency_amount(getattr(dcf, "equity_value", dcf.enterprise_value), currency),
                "book_equity_base": format_currency_amount(getattr(dcf, "book_equity_base", None), currency) if getattr(dcf, "book_equity_base", None) is not None else None,
                "pv_cash_flows": format_currency_amount(getattr(dcf, "pv_cash_flows", None), currency) if getattr(dcf, "pv_cash_flows", None) is not None else None,
                "pv_terminal_value": format_currency_amount(getattr(dcf, "pv_terminal_value", None), currency) if getattr(dcf, "pv_terminal_value", None) is not None else None,
                "terminal_value_raw": getattr(dcf, "terminal_value", None),
                "roe_assumed": getattr(dcf, "roe_assumed", None),
                "terminal_roe": getattr(dcf, "terminal_roe", None),
                "turnaround_mode": bool(getattr(dcf, "turnaround_mode", False)),
                "turnaround_note": getattr(dcf, "turnaround_note", None),
                "net_debt": format_currency_amount(dcf.net_debt, currency),
                "intrinsic_value": format_per_share(dcf.intrinsic_value, currency)
            },
            "scenarios": scenarios_payload,
            "risk_summary": {
                "overall_score": risk.overall_score,
                "risk_level": risk.risk_level,
                "is_bfsi": bool(getattr(risk, "is_bfsi", False)),
                "bfsi_metrics": getattr(risk, "bfsi_metrics", None),
                "pillars": risk.pillars,
                "watchpoints": [wp.model_dump() for wp in risk.watchpoints]
            },
            "financials_preview": financials_preview,
            "generated_at": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        logger.error(f"Error compiling report preview for {company.symbol or company.ticker}: {e}", exc_info=True)
        quote = (company.metadata_json or {}).get("quote") or {}
        cur_price = quote.get("current_price") or quote.get("regularMarketPrice") or getattr(company, "current_price", None)
        return {
            "company_name": company.company_name or company.symbol or company.ticker,
            "symbol": company.symbol or company.ticker,
            "exchange": company.exchange or "N/A",
            "currency": currency,
            "sector": company.sector or "Equity",
            "current_price": cur_price,
            "dcf_intrinsic_value": None,
            "upside_downside_pct": None,
            "rating_stance": "HOLD",
            "rating_color": "#F59E0B",
            "recommendation_score": None,
            "thesis": (
                f"Research report computation encountered an incomplete data state for {company.company_name or company.symbol}. "
                f"Please verify historical financial statements in the Financial Statements tab."
            ),
            "dcf_summary": {
                "wacc": None,
                "terminal_growth_rate": None,
                "growth_rate": None,
                "enterprise_value": "—",
                "net_debt": "—",
                "intrinsic_value": "—"
            },
            "scenarios": {
                "worst_case": {"fair_value": None, "cagr_pct": None},
                "base_case": {"fair_value": None, "cagr_pct": None},
                "best_case": {"fair_value": None, "cagr_pct": None},
                "worst_case_price": None,
                "base_case_price": None,
                "best_case_price": None,
            },
            "risk_summary": {
                "overall_score": None,
                "risk_level": "Unavailable",
                "pillars": {},
                "watchpoints": []
            },
            "financials_preview": [],
            "generated_at": datetime.now(timezone.utc).isoformat()
        }


# -------------------------------------------------------------
# PDF Report Generator
# -------------------------------------------------------------
def generate_pdf_report(
    company: Company,
    periods: List[FinancialPeriod],
    db: Session,
    dcf: Optional[DCFResponse] = None,
    risk: Optional[RiskIntelligenceResponse] = None
) -> bytes:
    """
    Builds a professional 2-3 page institutional equity research PDF in memory.
    """
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=36,
        rightMargin=36,
        topMargin=48,
        bottomMargin=52
    )

    # Styles
    base_styles = getSampleStyleSheet()
    
    style_brand = ParagraphStyle(
        "BrandTitle",
        parent=base_styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#0F172A")
    )
    style_ticker = ParagraphStyle(
        "TickerSub",
        parent=base_styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=10,
        leading=13,
        textColor=colors.HexColor("#2563EB")
    )
    style_section_heading = ParagraphStyle(
        "SectionHeading",
        parent=base_styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=15,
        textColor=colors.HexColor("#0F172A"),
        spaceBefore=10,
        spaceAfter=4
    )
    style_body = ParagraphStyle(
        "BodyDark",
        parent=base_styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#334155")
    )
    style_table_cell = ParagraphStyle(
        "TableCell",
        parent=base_styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#1E293B")
    )
    style_table_cell_bold = ParagraphStyle(
        "TableCellBold",
        parent=base_styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#0F172A")
    )
    style_table_header = ParagraphStyle(
        "TableHeader",
        parent=base_styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10,
        textColor=colors.white,
        alignment=1  # Centered
    )

    currency = company.currency or "INR"
    symbol = company.symbol or company.ticker or ""
    exchange = company.exchange or "NSE"

    # Compute Core Analytics if not passed
    if dcf is None:
        dcf = calculate_dcf(company, periods)
    if risk is None:
        risk = calculate_risk_intelligence(company, periods, skip_ai=True)
    rating, rating_color, rec_payload = _resolve_unified_rating(company, periods, db, dcf.upside_downside_pct)
    rec_score = (rec_payload or {}).get("score")
    q_signal = (rec_payload or {}).get("quantitative_signal")
    q_sig_color_key = (rec_payload or {}).get("signal_color")
    if not q_signal:
        q_signal, q_sig_color_key = to_quantitative_signal(float(rec_score) if rec_score is not None else 50.0)
    q_sig_hex = "#059669" if q_sig_color_key == "emerald" else ("#D97706" if q_sig_color_key == "amber" else "#DC2626")

    thesis_text = generate_executive_thesis(company, periods, dcf, risk, db, timeout_seconds=8.0, rating_override=rating)
    quote = (company.metadata_json or {}).get("quote") or {}
    is_bank = (
        getattr(dcf, "valuation_model", "FCFF_DCF") == "BANK_EXCESS_RETURN"
        or _is_bank_or_nbfc(company)
        or _is_financial_sector(company, quote, symbol)
    )
    annual_ps = sorted(
        [p for p in periods if p.fiscal_year is not None and getattr(p, "statement_type", "") != "quarterly"],
        key=lambda x: x.fiscal_year or 0,
    )
    latest_ann = annual_ps[-1] if annual_ps else None
    fundamentals_through = (latest_ann.fiscal_period or f"FY{latest_ann.fiscal_year}") if latest_ann else "Latest Filing"
    price_as_of = _format_ist_timestamp(quote, company)

    story = []

    # =========================================================
    # 1. Header Banner & Identity
    # =========================================================
    header_data = [
        [
            Paragraph(f"<b>{company.company_name}</b>", style_brand),
            Paragraph(
                f"<font color='{q_sig_hex}'><b>{q_signal.upper()}</b></font><br/>"
                f"<font size=8 color='#64748B'>Quantitative Signal (Informational)</font>",
                ParagraphStyle("RatingBox", fontName="Helvetica-Bold", fontSize=11, leading=14, alignment=2)
            )
        ],
        [
            Paragraph(
                f"<b>{symbol}</b> &bull; {exchange} &bull; Sector: {company.sector or 'Equities'} &bull; Currency: {currency}",
                style_ticker
            ),
            Paragraph(
                f"<font size=7.5 color='#64748B'>Price as of {price_as_of}<br/>Fundamentals through {fundamentals_through}</font>",
                ParagraphStyle("DateBox", fontName="Helvetica", fontSize=7.5, leading=10, alignment=2)
            )
        ]
    ]
    t_header = Table(header_data, colWidths=[360, 180])
    t_header.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
    ]))
    story.append(t_header)
    story.append(Spacer(1, 8))

    # =========================================================
    # 2. Key Investment Metrics Summary Strip
    # =========================================================
    price_str = format_per_share(dcf.current_price, currency)
    target_str = format_per_share(dcf.intrinsic_value, currency)
    upside_sign = "+" if dcf.upside_downside_pct >= 0 else ""
    upside_str = f"{upside_sign}{dcf.upside_downside_pct:.2f}%"

    ke_val = getattr(dcf, "cost_of_equity", None) or dcf.wacc
    is_turnaround = bool(getattr(dcf, "turnaround_mode", False))
    term_roe_val = getattr(dcf, "terminal_roe", None)
    metrics_strip = [
        [
            Paragraph("<b>MARKET PRICE</b>", ParagraphStyle("M1", fontSize=7, leading=9, textColor=colors.HexColor("#64748B"), alignment=1)),
            Paragraph("<b>EXCESS RETURN TARGET</b>" if is_bank else "<b>DCF TARGET</b>", ParagraphStyle("M2", fontSize=7, leading=9, textColor=colors.HexColor("#64748B"), alignment=1)),
            Paragraph("<b>IMPLIED UPSIDE</b>", ParagraphStyle("M3", fontSize=7, leading=9, textColor=colors.HexColor("#64748B"), alignment=1)),
            Paragraph("<b>Ke / TERM. ROE</b>" if is_bank else "<b>WACC / TG</b>", ParagraphStyle("M4", fontSize=7, leading=9, textColor=colors.HexColor("#64748B"), alignment=1)),
            Paragraph("<b>RISK SCORE</b>", ParagraphStyle("M5", fontSize=7, leading=9, textColor=colors.HexColor("#64748B"), alignment=1)),
        ],
        [
            Paragraph(f"<b>{price_str}</b>", ParagraphStyle("V1", fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=colors.HexColor("#0F172A"), alignment=1)),
            Paragraph(f"<b>{target_str}</b>", ParagraphStyle("V2", fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=colors.HexColor("#2563EB"), alignment=1)),
            Paragraph(f"<b><font color='{q_sig_hex}'>{upside_str}</font></b>", ParagraphStyle("V3", fontName="Helvetica-Bold", fontSize=11, leading=14, alignment=1)),
            Paragraph(
                f"<b>{ke_val*100:.1f}% / {'TV=0' if is_turnaround else (f'{term_roe_val*100:.1f}%' if term_roe_val else f'{dcf.terminal_growth_rate*100:.1f}%')}</b>"
                if is_bank
                else f"<b>{dcf.wacc*100:.1f}% / {dcf.terminal_growth_rate*100:.1f}%</b>",
                ParagraphStyle("V4", fontName="Helvetica-Bold", fontSize=10, leading=14, textColor=colors.HexColor("#0F172A"), alignment=1)
            ),
            Paragraph(f"<b>{risk.overall_score} ({risk.risk_level})</b>", ParagraphStyle("V5", fontName="Helvetica-Bold", fontSize=10, leading=14, textColor=colors.HexColor("#0F172A"), alignment=1)),
        ]
    ]
    t_metrics = Table(metrics_strip, colWidths=[108, 108, 108, 108, 108])
    t_metrics.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#E2E8F0")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(t_metrics)
    story.append(Spacer(1, 10))

    # =========================================================
    # 3. Executive Investment Thesis
    # =========================================================
    story.append(Paragraph("EXECUTIVE INVESTMENT THESIS", style_section_heading))
    story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#E2E8F0"), spaceBefore=2, spaceAfter=6))
    
    thesis_paragraphs = thesis_text.split("\n\n")
    for tp in thesis_paragraphs:
        if tp.strip():
            story.append(Paragraph(tp.strip(), style_body))
            story.append(Spacer(1, 4))
    story.append(Spacer(1, 6))

    # =========================================================
    # 4. Pruned Historical Financials Table
    # =========================================================
    annual_periods = [
        p for p in periods 
        if p.fiscal_year is not None 
        and getattr(p, "statement_type", "") != "quarterly" 
        and (not getattr(p, "fiscal_period", "") or not getattr(p, "fiscal_period", "").startswith("Q"))
    ]
    sorted_annual = sorted(annual_periods, key=lambda p: p.fiscal_year or 0)
    pruned_annual = [p for p in sorted_annual if (p.metrics_json or {}).get("revenue") is not None]

    if len(pruned_annual) >= 3:
        pruned_periods = pruned_annual[-5:]
    else:
        sorted_periods = sorted([p for p in periods if p.fiscal_year is not None], key=lambda p: p.fiscal_year or 0)
        pruned_periods = [p for p in sorted_periods if (p.metrics_json or {}).get("revenue") is not None][-5:]

    if pruned_periods:
        story.append(Paragraph(f"HISTORICAL FINANCIAL STATEMENT PERFORMANCE ({'₹ Cr' if currency == 'INR' else '$M'})", style_section_heading))
        story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#E2E8F0"), spaceBefore=2, spaceAfter=6))

        col_labels = []
        for p in pruned_periods:
            if getattr(p, "statement_type", "") == "quarterly" or (p.fiscal_period and p.fiscal_period.startswith("Q")):
                col_labels.append(p.fiscal_period)
            else:
                col_labels.append(f"FY{p.fiscal_year}")
        table_hdr = [Paragraph("<b>Financial Metric</b>", style_table_header)] + [Paragraph(f"<b>{cl}</b>", style_table_header) for cl in col_labels]
        
        # Build Rows (bank-specific metrics for Banks/Financials vs corporate lines)
        if is_bank:
            row_rev = [Paragraph("<b>Total Income / Revenue</b>", style_table_cell_bold)]
            row_mid1 = [Paragraph("Pre-Tax Profit (PBT)", style_table_cell)]
            row_mid2 = [Paragraph("Net Profit Margin %", style_table_cell)]
            row_ni = [Paragraph("<b>Net Profit</b>", style_table_cell_bold)]
            row_eps = [Paragraph("Diluted EPS", style_table_cell)]
            row_tail = [Paragraph("Return on Equity (ROE %)", style_table_cell)]

            for p in pruned_periods:
                m = p.metrics_json or {}
                rev_v = m.get("revenue")
                ni_v = m.get("net_income")
                row_rev.append(Paragraph(format_currency_amount(rev_v, currency), style_table_cell_bold))
                pbt_v = m.get("profit_before_tax") if m.get("profit_before_tax") is not None else m.get("operating_income")
                row_mid1.append(Paragraph(format_currency_amount(pbt_v, currency), style_table_cell))
                nm_v = round((float(ni_v) / float(rev_v)) * 100.0, 2) if (ni_v is not None and rev_v and float(rev_v) > 0) else None
                row_mid2.append(Paragraph(f"{nm_v:.2f}%" if nm_v is not None else "N/A", style_table_cell))
                row_ni.append(Paragraph(format_currency_amount(ni_v, currency), style_table_cell_bold))
                eps_val = m.get("eps")
                row_eps.append(Paragraph(format_per_share(eps_val, currency) if eps_val is not None else "N/A", style_table_cell))
                roe_v = _compute_real_roe_pct(m, quote)
                row_tail.append(Paragraph(f"{roe_v:.2f}%" if roe_v is not None else "N/A", style_table_cell))
            fin_table_data = [table_hdr, row_rev, row_mid1, row_mid2, row_ni, row_eps, row_tail]
        else:
            row_rev = [Paragraph("<b>Sales / Revenue</b>", style_table_cell_bold)]
            row_ebit = [Paragraph("Operating Profit (EBIT)", style_table_cell)]
            row_opm = [Paragraph("Operating Margin (OPM %)", style_table_cell)]
            row_ni = [Paragraph("<b>Net Profit</b>", style_table_cell_bold)]
            row_eps = [Paragraph("Diluted EPS", style_table_cell)]
            row_fcf = [Paragraph("Free Cash Flow", style_table_cell)]

            for p in pruned_periods:
                m = p.metrics_json or {}
                row_rev.append(Paragraph(format_currency_amount(m.get("revenue"), currency), style_table_cell_bold))
                row_ebit.append(Paragraph(format_currency_amount(m.get("operating_income"), currency), style_table_cell))
                opm_val = _compute_real_opm_pct(m)
                row_opm.append(Paragraph(f"{opm_val:.2f}%" if opm_val is not None else "N/A", style_table_cell))
                row_ni.append(Paragraph(format_currency_amount(m.get("net_income"), currency), style_table_cell_bold))
                eps_val = m.get("eps")
                row_eps.append(Paragraph(format_per_share(eps_val, currency) if eps_val is not None else "N/A", style_table_cell))
                row_fcf.append(Paragraph(format_currency_amount(m.get("free_cash_flow"), currency), style_table_cell))
            fin_table_data = [table_hdr, row_rev, row_ebit, row_opm, row_ni, row_eps, row_fcf]
        
        # Calculate proportional col widths (total 540 pt)
        metric_col_w = 160
        period_col_w = (540 - metric_col_w) / max(1, len(col_labels))
        col_widths = [metric_col_w] + [period_col_w] * len(col_labels)

        t_fin = Table(fin_table_data, colWidths=col_widths)
        t_fin.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        story.append(t_fin)
        story.append(Spacer(1, 10))

    # =========================================================
    # 5. DCF Valuation & Scenario Analysis
    # =========================================================
    story.append(Paragraph("DCF VALUATION & SCENARIO ANALYSIS", style_section_heading))
    story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#E2E8F0"), spaceBefore=2, spaceAfter=6))

    # Valuation Parameters breakdown (BFSI Excess Return vs Non-BFSI FCFF DCF)
    if is_bank:
        bv0 = getattr(dcf, "book_equity_base", None)
        eq_val = getattr(dcf, "equity_value", dcf.enterprise_value)
        roe_a = getattr(dcf, "roe_assumed", None)
        pv_tv_str = (
            "₹0 (Turnaround Guardrail)" if (is_turnaround and dcf.pv_terminal_value == 0)
            else format_currency_amount(dcf.pv_terminal_value, currency)
        )
        dcf_grid = [
            [
                Paragraph("<b>Parameter</b>", style_table_header),
                Paragraph("<b>Model Input</b>", style_table_header),
                Paragraph("<b>Valuation Output</b>", style_table_header),
                Paragraph("<b>Figure</b>", style_table_header),
            ],
            [
                Paragraph("Valuation Architecture", style_table_cell),
                Paragraph("BFSI Excess Return Model", style_table_cell),
                Paragraph("Common Book Equity (BV0)", style_table_cell),
                Paragraph(format_currency_amount(bv0, currency) if bv0 is not None else "N/A", style_table_cell_bold),
            ],
            [
                Paragraph("Cost of Equity (Ke)", style_table_cell),
                Paragraph(f"{ke_val * 100:.1f}%", style_table_cell),
                Paragraph("PV of 5Y Excess Returns", style_table_cell),
                Paragraph(format_currency_amount(dcf.pv_cash_flows, currency), style_table_cell_bold),
            ],
            [
                Paragraph("Assumed Starting ROE", style_table_cell),
                Paragraph(f"{roe_a * 100:.1f}%" if roe_a is not None else "N/A", style_table_cell),
                Paragraph("PV of Terminal Excess Value", style_table_cell),
                Paragraph(pv_tv_str, style_table_cell_bold),
            ],
            [
                Paragraph("Terminal Guardrail / ROE", style_table_cell),
                Paragraph("TV = 0 (Turnaround)" if is_turnaround else (f"{term_roe_val * 100:.1f}%" if term_roe_val else f"{dcf.terminal_growth_rate * 100:.1f}%"), style_table_cell),
                Paragraph("Total Equity Value", style_table_cell),
                Paragraph(format_currency_amount(eq_val, currency), style_table_cell_bold),
            ],
            [
                Paragraph("Diluted Equity Horizon", style_table_cell),
                Paragraph(f"{getattr(dcf, 'projection_years', 5)} Years", style_table_cell),
                Paragraph("<b>Excess Return Fair Value</b>", style_table_cell_bold),
                Paragraph(f"<b>{format_per_share(dcf.intrinsic_value, currency)}</b>", style_table_cell_bold),
            ],
        ]
    else:
        dcf_grid = [
            [
                Paragraph("<b>Parameter</b>", style_table_header),
                Paragraph("<b>Model Input</b>", style_table_header),
                Paragraph("<b>Valuation Output</b>", style_table_header),
                Paragraph("<b>Figure</b>", style_table_header),
            ],
            [
                Paragraph("Projected FCF Growth (5Y)", style_table_cell),
                Paragraph(f"{dcf.growth_rate * 100:.2f}%", style_table_cell),
                Paragraph("PV of 5Y Cash Flows", style_table_cell),
                Paragraph(format_currency_amount(dcf.pv_cash_flows, currency), style_table_cell_bold),
            ],
            [
                Paragraph("WACC (Cost of Capital)", style_table_cell),
                Paragraph(f"{dcf.wacc * 100:.2f}%", style_table_cell),
                Paragraph("PV of Terminal Value", style_table_cell),
                Paragraph(format_currency_amount(dcf.pv_terminal_value, currency), style_table_cell_bold),
            ],
            [
                Paragraph("Terminal Growth Rate", style_table_cell),
                Paragraph(f"{dcf.terminal_growth_rate * 100:.2f}%", style_table_cell),
                Paragraph("Enterprise Value (EV)", style_table_cell),
                Paragraph(format_currency_amount(dcf.enterprise_value, currency), style_table_cell_bold),
            ],
            [
                Paragraph("Base Free Cash Flow", style_table_cell),
                Paragraph(format_currency_amount(dcf.fcf_base, currency), style_table_cell),
                Paragraph("Net Debt (Debt - Cash)", style_table_cell),
                Paragraph(format_currency_amount(dcf.net_debt, currency), style_table_cell),
            ],
            [
                Paragraph("Historical Growth Benchmark", style_table_cell),
                Paragraph(f"{dcf.historical_cagr * 100:.2f}% CAGR", style_table_cell),
                Paragraph("<b>DCF Intrinsic Fair Value</b>", style_table_cell_bold),
                Paragraph(f"<b>{format_per_share(dcf.intrinsic_value, currency)}</b>", style_table_cell_bold),
            ],
        ]
    t_dcf = Table(dcf_grid, colWidths=[140, 100, 160, 140])
    t_dcf.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
        ("ALIGN", (1, 0), (1, -1), "CENTER"),
        ("ALIGN", (3, 0), (3, -1), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(t_dcf)
    story.append(Spacer(1, 10))

    # =========================================================
    # 6. Risk Intelligence Scorecard
    # =========================================================
    story.append(Paragraph("INSTITUTIONAL RISK INTELLIGENCE SCORECARD", style_section_heading))
    story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#E2E8F0"), spaceBefore=2, spaceAfter=6))

    p1 = risk.pillars.get("leverage_liquidity", {})
    p2 = risk.pillars.get("profitability_stability", {})
    p3 = risk.pillars.get("valuation_stretch", {})
    p4 = risk.pillars.get("earnings_quality", {})

    bfsi_m = getattr(risk, "bfsi_metrics", None) or {}
    use_bfsi_risk = bool(is_bank and (getattr(risk, "is_bfsi", False) or bfsi_m))
    p1_ic = p1.get("interest_coverage")
    p1_ic_str = format_multiple_text(p1_ic, "x", "N/A")
    p1_detail = (
        f"Common Equity Growth: {bfsi_m.get('common_equity_growth_pct', 'N/A')}% YoY &bull; P/B: {format_multiple_text(bfsi_m.get('price_to_book') or quote.get('priceToBook'), 'x', 'N/A')}"
        if use_bfsi_risk
        else (
            f"Banking Balance Sheet Structure &bull; Current P/B: {format_multiple_text(quote.get('priceToBook'), 'x', 'N/A')} &bull; Leverage Metrics: N/A for Banks"
            if is_bank
            else f"D/E: {format_multiple_text(p1.get('debt_to_equity'), 'x')} &bull; Interest Coverage: {p1_ic_str} &bull; Current Ratio: {format_multiple_text(p1.get('current_ratio'), '')}"
        )
    )

    risk_table_data = [
        [
            Paragraph("<b>Pillar</b>", style_table_header),
            Paragraph("<b>Score</b>", style_table_header),
            Paragraph("<b>Risk Tier</b>", style_table_header),
            Paragraph("<b>Key Quantitative Metric / Assessment</b>", style_table_header),
        ],
        [
            Paragraph("<b>1. Common Equity Growth</b>" if use_bfsi_risk else ("<b>1. Capital & Balance Sheet</b>" if is_bank else "<b>1. Leverage & Liquidity</b>"), style_table_cell_bold),
            Paragraph(f"{p1.get('pillar_score', 'N/A')}/100", style_table_cell),
            Paragraph(f"<b>{p1.get('risk_level', 'N/A')}</b>", style_table_cell),
            Paragraph(p1_detail, style_table_cell),
        ],
        [
            Paragraph("<b>2. ROE vs. Ke Spread</b>" if use_bfsi_risk else "<b>2. Margin Stability</b>", style_table_cell_bold),
            Paragraph(f"{p2.get('pillar_score', 'N/A')}/100", style_table_cell),
            Paragraph(f"<b>{p2.get('risk_level', 'N/A')}</b>", style_table_cell),
            Paragraph(
                f"ROE: {bfsi_m.get('roe_pct', 'N/A')}% vs Ke: {bfsi_m.get('ke_pct', 'N/A')}% &bull; Spread: {bfsi_m.get('roe_ke_spread_pp', 'N/A')} pp"
                if use_bfsi_risk
                else f"OPM Std Dev: {p2.get('opm_std_dev', 'N/A')}% &bull; Latest Revenue Growth: {p2.get('latest_revenue_growth_pct', 'N/A')}%",
                style_table_cell
            ),
        ],
        [
            Paragraph("<b>3. P/B Valuation Multiple</b>" if use_bfsi_risk else "<b>3. Valuation Stretch</b>", style_table_cell_bold),
            Paragraph(f"{p3.get('pillar_score', 'N/A')}/100", style_table_cell),
            Paragraph(f"<b>{p3.get('risk_level', 'N/A')}</b>", style_table_cell),
            Paragraph(
                f"P/B: {format_multiple_text(bfsi_m.get('price_to_book'), 'x')} vs Justified {format_multiple_text(bfsi_m.get('justified_pb'), 'x')} &bull; Downside: {p3.get('dcf_downside_pct', 'N/A')}%"
                if use_bfsi_risk
                else f"P/E Stretch: {format_multiple_text(p3.get('pe_stretch_multiple'), 'x')} historical avg &bull; DCF Downside: {p3.get('dcf_downside_pct', 'N/A')}%",
                style_table_cell
            ),
        ],
        [
            Paragraph("<b>4. Earnings Stability</b>" if use_bfsi_risk else "<b>4. Earnings Quality</b>", style_table_cell_bold),
            Paragraph(f"{p4.get('pillar_score', 'N/A')}/100", style_table_cell),
            Paragraph(f"<b>{p4.get('risk_level', 'N/A')}</b>", style_table_cell),
            Paragraph(
                f"Net Income Variability (CV): {bfsi_m.get('earnings_cv_pct', 'N/A')}% &bull; Loss Periods: {bfsi_m.get('loss_years', 0)}"
                if use_bfsi_risk
                else f"FCF / Net Income: {format_multiple_text(p4.get('fcf_to_net_income'), 'x')} ({'Conversion Warning' if p4.get('is_conversion_warning') else 'Healthy Cash Conversion'})",
                style_table_cell
            ),
        ],
    ]
    t_risk = Table(risk_table_data, colWidths=[130, 60, 70, 280])
    t_risk.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
        ("ALIGN", (1, 0), (2, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(t_risk)
    story.append(Spacer(1, 8))

    # Grounded Watchpoints
    story.append(Paragraph("<b>Key Institutional Risk Watchpoints:</b>", style_body))
    for wp in risk.watchpoints:
        wp_item = f"&bull; <b>{wp.title} ({wp.severity}):</b> {wp.description}"
        story.append(Paragraph(wp_item, ParagraphStyle("WPItem", parent=style_body, leftIndent=8, spaceBefore=2)))
    story.append(Spacer(1, 10))

    # =========================================================
    # 7. Compliance Disclaimer & Attribution
    # =========================================================
    disclaimer_text = (
        f"<b>SEBI &amp; INSTITUTIONAL COMPLIANCE DISCLAIMER:</b> {DISCLAIMER_TEXT} "
        "All historical financial statements and valuation model outputs are derived from verified exchange filings and Neon PostgreSQL canonical stores."
    )
    story.append(Paragraph(disclaimer_text, ParagraphStyle("Disclaimer", parent=style_body, fontSize=6.5, leading=8.5, textColor=colors.HexColor("#64748B"))))

    # Build Document with NumberedCanvas
    doc.build(story, canvasmaker=NumberedCanvas)
    return buffer.getvalue()
