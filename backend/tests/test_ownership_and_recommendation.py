"""
Unit & Integration Tests for Shareholding/Ownership & Quantitative Recommendation Engines
"""

import json
import pytest
from datetime import datetime, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.models.company import Company
from app.models.dataset import FinancialPeriod
from app.services.ownership_engine import get_company_ownership, _OWNERSHIP_CACHE
from app.services.recommendation_engine import (
    calculate_recommendation,
    DISCLAIMER_TEXT,
    _RECOMMENDATION_CACHE,
    _rating_from_score,
)


def _make_sqlite_session():
    eng = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(eng, tables=[Company.__table__, FinancialPeriod.__table__])
    Session = sessionmaker(bind=eng)
    return Session()


def test_rating_thresholds():
    assert _rating_from_score(85.0)[0] == "STRONG BUY"
    assert _rating_from_score(79.9)[0] == "BUY"
    assert _rating_from_score(65.0)[0] == "BUY"
    assert _rating_from_score(55.0)[0] == "HOLD"
    assert _rating_from_score(38.0)[0] == "SELL"
    assert _rating_from_score(25.0)[0] == "STRONG SELL"


def test_recommendation_banking_vs_corporate_and_json_safety():
    db = _make_sqlite_session()
    _RECOMMENDATION_CACHE.clear()
    _OWNERSHIP_CACHE.clear()

    # Pre-seed ownership cache so test is fast & deterministic
    _OWNERSHIP_CACHE["HDFCBANK.NS"] = (
        {
            "symbol": "HDFCBANK.NS",
            "shareholding_pattern": {"promoters_insiders_pct": 0.31, "institutions_pct": 59.76, "public_retail_pct": 39.93},
            "insider_summary": {"net_signal": "Neutral"},
            "analyst_consensus": {
                "recommendation_key": "strong_buy",
                "analyst_count": 40,
                "target_mean": 1150.0,
                "target_high": 1300.0,
                "target_low": 900.0,
                "breakdown": {"strong_buy": 8, "buy": 30, "hold": 2, "sell": 0, "strong_sell": 0},
            },
        },
        9999999999.0,
    )

    bank = Company(
        symbol="HDFCBANK.NS",
        ticker="HDFCBANK.NS",
        company_name="HDFC Bank Limited",
        exchange="NSE",
        sector="Financial Services",
        industry="Banks - Regional",
        currency="INR",
        last_synced_at=datetime.now(timezone.utc),
        metadata_json={"quote": {"current_price": 868.0, "market_cap": 1320000e7, "trailing_pe": 18.5, "priceToBook": 2.2}},
    )
    db.add(bank)
    db.commit()
    db.refresh(bank)

    periods = []
    for yr in range(2021, 2027):
        fp = FinancialPeriod(
            company_id=bank.id,
            fiscal_year=yr,
            fiscal_period=f"FY{yr}",
            statement_type="annual_combined",
            metrics_json={
                "fiscal_year": yr,
                "fiscal_period": f"FY{yr}",
                "statement_type": "annual_combined",
                "revenue": 150000e7 * (1.14 ** (yr - 2021)),
                "net_income": 32000e7 * (1.15 ** (yr - 2021)),
                "eps": 45.0,
                "total_assets": 3600000e7,
                "total_equity": 460000e7,
                "operating_cash_flow": 50000e7,
                "free_cash_flow": 45000e7,
            },
        )
        periods.append(fp)
    db.add_all(periods)
    db.commit()

    rec = calculate_recommendation(bank, periods, db=None, include_live_ownership=False)
    json.dumps(rec, allow_nan=False)

    assert rec["is_financial_sector"] is True
    assert rec["key_metrics_used"]["ev_to_ebitda"] is None
    assert rec["key_metrics_used"]["debt_to_equity"] is None
    assert sum(p["weight_pct"] for p in rec["pillars"]) == 100
    assert 0 <= rec["score"] <= 100
    assert len(rec["bull_points"]) >= 3
    assert len(rec["bear_points"]) >= 3
    assert rec["disclaimer"] == DISCLAIMER_TEXT
    db.close()


def test_live_ownership_edge_cases():
    """Verify real Yahoo Finance ownership retrieval & strict RFC-8259 JSON compliance."""
    for sym in ["ASIANPAINT.NS", "INFY.NS", "HDFCBANK.NS", "M&M.NS", "20MICRONS.NS"]:
        own = get_company_ownership(sym, db=None, force_refresh=True)
        json.dumps(own, allow_nan=False)
        assert own["symbol"] == sym
        sp = own["shareholding_pattern"]
        total_pct = sp["promoters_insiders_pct"] + sp["institutions_pct"] + sp["public_retail_pct"]
        assert abs(total_pct - 100.0) <= 0.1
        assert own["insider_summary"]["net_signal"] in ("Net Buying", "Net Selling", "Neutral")
        if not own["insider_transactions"]:
            assert own["data_note"] is not None
