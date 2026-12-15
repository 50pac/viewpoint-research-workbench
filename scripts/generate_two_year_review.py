"""CLI tool to generate a Step-5 two-year financial operating review from PDFs or snapshot JSON."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.domain import DocumentMeta  # noqa: E402
from viewpoint_archive.model_optimization import ModelCallCacheStore  # noqa: E402
from viewpoint_archive.pdf_evidence_pipeline import build_document_evidence_bundle  # noqa: E402
from viewpoint_archive.provider import CodexProvider  # noqa: E402
from viewpoint_archive.two_year_financial_review import (  # noqa: E402
    TwoYearFinancialReviewGenerator,
    period_snapshot_from_evidence_bundle,
    period_snapshots_from_financial_result,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--company", required=True, help="Company name")
    parser.add_argument("--code", default="", help="6-digit stock code")
    parser.add_argument("--pdf", type=Path, action="append", default=[], help="Local filing PDF(s) to index and review")
    parser.add_argument("--snapshot", type=Path, default=None, help="Existing financial_result snapshot JSON")
    parser.add_argument("--use-ai", action="store_true", help="Run grounded AI synthesis via CodexProvider + SQLite cache")
    parser.add_argument("--high-intensity", action="store_true", help="Use high reasoning effort for synthesis")
    parser.add_argument("--cache-db", type=Path, default=ROOT / "data/archive/model-cache.sqlite3")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output path")
    args = parser.parse_args()

    snapshots = []
    if args.snapshot and args.snapshot.is_file():
        data = json.loads(args.snapshot.read_text(encoding="utf-8"))
        snapshots.extend(period_snapshots_from_financial_result(data))

    for pdf_path in args.pdf:
        meta = DocumentMeta(
            company=args.company,
            institution=args.company,
            title=pdf_path.stem,
            kind="disclosure",
            published_at=date.today(),
            date_note="命令行传入本地原件",
        )
        _, _, bundle = build_document_evidence_bundle(
            pdf_path, meta, stock_code=args.code, use_docling=False, use_review_subagent=False
        )
        snapshots.append(period_snapshot_from_evidence_bundle(bundle))

    cache = ModelCallCacheStore(args.cache_db) if args.use_ai else None
    provider = CodexProvider() if args.use_ai else None
    generator = TwoYearFinancialReviewGenerator(cache=cache, provider=provider)
    review = generator.generate(
        args.company,
        snapshots,
        stock_code=args.code,
        use_ai=args.use_ai,
        high_intensity=args.high_intensity,
    )
    encoded = json.dumps(review.model_dump(mode="json"), ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    else:
        print(encoded)


if __name__ == "__main__":
    main()
