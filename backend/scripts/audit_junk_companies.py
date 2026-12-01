"""
FinSight AI — Non-Destructive Junk Company & Database Integrity Audit Script
==============================================================================
Inspects PostgreSQL `companies` and related `financial_periods` / `financial_statements`
WITHOUT performing ANY INSERT, UPDATE, or DELETE operations.

Identifies suspected junk/synthetic/unverified records (e.g., id=8483, bogus tickers with
0 financial periods and missing quote prices/market_cap, or invalid ticker syntax),
backs up full candidate rows + foreign-key child counts to JSON, and writes a review
Markdown report for manual admin sign-off.
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, text

VALID_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-&^=]{0,23}$")
SUSPICIOUS_PATTERNS = ("NONEXISTENT", "FAKE", "DUMMY", "TTEST", "TEST_", "INVALID", "XYZ")


def inspect_junk_companies(db_url: str, output_dir: Path) -> Dict[str, Any]:
    engine = create_engine(db_url)
    suspects: List[Dict[str, Any]] = []

    query = text(
        """
        SELECT
            c.id,
            c.symbol,
            c.ticker,
            c.company_name,
            c.exchange,
            c.sector,
            c.currency,
            c.data_source,
            c.created_at,
            c.last_synced_at,
            c.metadata_json,
            (SELECT COUNT(*) FROM financial_periods fp WHERE fp.company_id = c.id) AS period_count,
            (SELECT COUNT(*) FROM financial_statements fs WHERE fs.company_id = c.id) AS stmt_count,
            (SELECT COUNT(*) FROM financial_ratios fr WHERE fr.company_id = c.id) AS ratio_count
        FROM companies c
        ORDER BY c.id ASC
        """
    )

    total_companies = 0
    with engine.connect() as conn:
        rows = conn.execute(query).mappings().all()
        total_companies = len(rows)

        for r in rows:
            sym = (r["symbol"] or r["ticker"] or "").strip().upper()
            raw_meta = r["metadata_json"]
            if isinstance(raw_meta, str):
                try:
                    meta = json.loads(raw_meta) or {}
                except Exception:
                    meta = {}
            else:
                meta = raw_meta or {}
            quote = meta.get("quote") or {}
            price = quote.get("current_price") or quote.get("regularMarketPrice")
            mcap = quote.get("market_cap") or quote.get("marketCap") or meta.get("market_cap")

            ds_lower = (r["data_source"] or "").strip().lower()
            comp_name_clean = (r["company_name"] or "").strip()
            is_valid_nse_master_stub = (
                sym.endswith((".NS", ".BO"))
                and bool(VALID_SYMBOL_RE.match(sym))
                and comp_name_clean != ""
                and comp_name_clean.upper() != sym
                and not any(pat in sym for pat in SUSPICIOUS_PATTERNS)
                and ds_lower in ("nse_archive", "nse_index", "nse_eq_master", "nse_master", "seed", "screener_master", "manual_seed")
            )

            reasons: List[str] = []
            if r["id"] == 8483:
                reasons.append("Flagged audit ID 8483")
            if not sym or not VALID_SYMBOL_RE.match(sym):
                reasons.append(f"Invalid symbol format: '{sym}'")
            if any(pat in sym for pat in SUSPICIOUS_PATTERNS):
                reasons.append("Matches synthetic/nonexistent ticker pattern")
            if (
                not is_valid_nse_master_stub
                and int(r["period_count"] or 0) == 0
                and int(r["stmt_count"] or 0) == 0
                and price is None
                and mcap is None
            ):
                reasons.append("Zero periods, zero statements, and missing current_price & market_cap (non-master row)")
            if comp_name_clean.upper() == sym and int(r["period_count"] or 0) == 0:
                reasons.append("Company name identical to raw symbol with 0 periods")

            if reasons:
                suspects.append({
                    "id": r["id"],
                    "symbol": r["symbol"],
                    "ticker": r["ticker"],
                    "company_name": r["company_name"],
                    "exchange": r["exchange"],
                    "sector": r["sector"],
                    "currency": r["currency"],
                    "data_source": r["data_source"],
                    "created_at": str(r["created_at"]) if r["created_at"] else None,
                    "last_synced_at": str(r["last_synced_at"]) if r["last_synced_at"] else None,
                    "period_count": int(r["period_count"] or 0),
                    "stmt_count": int(r["stmt_count"] or 0),
                    "ratio_count": int(r["ratio_count"] or 0),
                    "has_quote_price": price is not None,
                    "has_market_cap": mcap is not None,
                    "reasons": reasons,
                    "metadata_json": meta,
                })

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir.mkdir(parents=True, exist_ok=True)
    backup_path = output_dir / f"junk_companies_backup_{ts}.json"
    report_path = output_dir / f"junk_companies_report_{ts}.md"

    payload = {
        "audited_at": datetime.now(timezone.utc).isoformat(),
        "mode": "READ_ONLY_NON_DESTRUCTIVE",
        "total_companies_scanned": total_companies,
        "suspect_count": len(suspects),
        "suspects": suspects,
    }
    backup_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

    lines = [
        "# FinSight AI — Suspected Junk Companies Audit Report (Read-Only)",
        "",
        f"- **Audited At:** {payload['audited_at']}",
        f"- **Total Companies Scanned:** {total_companies}",
        f"- **Suspected Junk Rows Found:** {len(suspects)}",
        f"- **Backup JSON:** `{backup_path.name}`",
        "",
        "Notice: No rows were deleted or modified. Review each candidate manually before taking action.",
        "",
        "| ID | Symbol | Name | Periods | Statements | Reasons |",
        "|---:|---|---|---:|---:|---|",
    ]
    for s in suspects:
        lines.append(
            f"| {s['id']} | `{s['symbol'] or s['ticker']}` | {s['company_name']} | "
            f"{s['period_count']} | {s['stmt_count']} | {'; '.join(s['reasons'])} |"
        )
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"backup_path": str(backup_path), "report_path": str(report_path), "suspect_count": len(suspects), "total": total_companies}


if __name__ == "__main__":
    from app.core.config import settings

    parser = argparse.ArgumentParser(description="Non-destructive audit and backup of suspected junk company rows.")
    parser.add_argument("--db-url", default=settings.get_sqlalchemy_database_url(), help="SQLAlchemy PostgreSQL/SQLite URL")
    parser.add_argument("--out-dir", default=str(Path(__file__).resolve().parent / "audit_backups"), help="Directory for JSON/MD output")
    args = parser.parse_args()

    if not args.db_url:
        print("ERROR: DATABASE_URL is not configured.", file=sys.stderr)
        sys.exit(1)

    summary = inspect_junk_companies(args.db_url, Path(args.out_dir))
    print(json.dumps(summary, indent=2))
