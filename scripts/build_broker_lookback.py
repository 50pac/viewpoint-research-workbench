"""CLI tool for Step 6: Institutional judgment lookback & revision alerting."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.broker_thesis_tracker import (  # noqa: E402
    BrokerThesisTracker,
    broker_claims_from_evidence_bundle,
    broker_claims_from_snapshot,
    extract_broker_risks_from_document,
    flag_judgments_for_new_disclosure,
)
from viewpoint_archive.domain import DocumentMeta  # noqa: E402
from viewpoint_archive.model_optimization import ModelCallCacheStore  # noqa: E402
from viewpoint_archive.pdf_evidence_pipeline import build_document_evidence_bundle  # noqa: E402
from viewpoint_archive.provider import CodexProvider  # noqa: E402
from viewpoint_archive.two_year_financial_review import (  # noqa: E402
    period_snapshot_from_evidence_bundle,
    period_snapshots_from_financial_result,
)


def _parse_pdf_arg(raw: str) -> tuple[Path, str, date | None]:
    """Parse ``path`` or ``path|institution|YYYY-MM-DD`` CLI shorthand."""
    parts = raw.split("|")
    path = Path(parts[0])
    inst = parts[1].strip() if len(parts) > 1 else ""
    pub = date.fromisoformat(parts[2].strip()) if len(parts) > 2 and parts[2].strip() else None
    return path, inst, pub


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--company", required=True, help="Company name")
    parser.add_argument("--code", default="", help="6-digit stock code")
    parser.add_argument("--cutoff", default="", help="Optional ISO cutoff date YYYY-MM-DD")
    parser.add_argument("--snapshot", type=Path, default=None, help="Existing archived snapshot JSON")
    parser.add_argument(
        "--broker-pdf",
        action="append",
        default=[],
        help="Broker report PDF (format: path OR path|institution|YYYY-MM-DD)",
    )
    parser.add_argument(
        "--filing-pdf",
        action="append",
        default=[],
        help="Official filing PDF (format: path OR path||YYYY-MM-DD)",
    )
    parser.add_argument(
        "--new-filing-pdf",
        action="append",
        default=[],
        help="Newly published filing PDF to test automatic revision alerts",
    )
    parser.add_argument("--use-ai", action="store_true", help="Run grounded AI synthesis via Step-4 SQLite cache")
    parser.add_argument("--cache-db", type=Path, default=ROOT / "data/archive/model-cache.sqlite3")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output path")
    args = parser.parse_args()

    claims = []
    disclosures = []
    broker_risks: list[tuple[str, str]] = []
    if args.snapshot and args.snapshot.is_file():
        snap = json.loads(args.snapshot.read_text(encoding="utf-8"))
        claims.extend(broker_claims_from_snapshot(snap))
        disclosures.extend(period_snapshots_from_financial_result(snap))

    for spec in args.broker_pdf:
        pdf_path, inst, pub = _parse_pdf_arg(spec)
        stem = pdf_path.stem
        clean_title = f"{inst}研报" if (inst and len(stem) >= 32 and all(c in "0123456789abcdefABCDEF" for c in stem)) else stem
        meta = DocumentMeta(
            company=args.company,
            institution=inst or "券商研报",
            title=clean_title,
            kind="report",
            published_at=pub,
            date_note="命令行传入研报原件",
        )
        doc, _, bundle = build_document_evidence_bundle(
            pdf_path, meta, stock_code=args.code, use_docling=False, use_review_subagent=False
        )
        claims.extend(broker_claims_from_evidence_bundle(bundle, institution=inst))
        broker_risks.extend(extract_broker_risks_from_document(doc, institution=inst))

    for spec in args.filing_pdf:
        pdf_path, _, pub = _parse_pdf_arg(spec)
        meta = DocumentMeta(
            company=args.company,
            institution=args.company,
            title=pdf_path.stem,
            kind="disclosure",
            published_at=pub,
            date_note="命令行传入财报原件",
        )
        _, _, bundle = build_document_evidence_bundle(
            pdf_path, meta, stock_code=args.code, use_docling=False, use_review_subagent=False
        )
        disclosures.append(period_snapshot_from_evidence_bundle(bundle))

    cache = ModelCallCacheStore(args.cache_db) if args.use_ai else None
    provider = CodexProvider() if args.use_ai else None
    tracker = BrokerThesisTracker(cache=cache, provider=provider)
    report = tracker.generate(
        args.company,
        claims,
        disclosures,
        stock_code=args.code,
        cutoff=args.cutoff,
        broker_risks=broker_risks,
        use_ai=args.use_ai,
    )

    if args.new_filing_pdf:
        new_discs = []
        for spec in args.new_filing_pdf:
            pdf_path, _, pub = _parse_pdf_arg(spec)
            meta = DocumentMeta(
                company=args.company,
                institution=args.company,
                title=pdf_path.stem,
                kind="disclosure",
                published_at=pub,
                date_note="命令行传入新增财报原件",
            )
            _, _, bundle = build_document_evidence_bundle(
                pdf_path, meta, stock_code=args.code, use_docling=False, use_review_subagent=False
            )
            new_discs.append(period_snapshot_from_evidence_bundle(bundle))
        alerts = flag_judgments_for_new_disclosure(
            report, new_disclosures=new_discs, all_disclosures=[*disclosures, *new_discs]
        )
        report = report.model_copy(update={"revision_alerts": alerts})

    encoded = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    else:
        print(encoded)


if __name__ == "__main__":
    main()
