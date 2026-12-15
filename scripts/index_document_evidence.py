"""CLI tool to index a PDF original into Pydantic-validated clickable evidence anchors."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.domain import DocumentMeta  # noqa: E402
from viewpoint_archive.pdf_evidence_pipeline import build_document_evidence_bundle  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf_path", type=Path, help="Path to local PDF original")
    parser.add_argument("--company", required=True, help="Company name")
    parser.add_argument("--code", default="", help="6-digit stock code")
    parser.add_argument("--title", default="", help="Document title (defaults to filename stem)")
    parser.add_argument("--institution", default="", help="Publisher or broker name")
    parser.add_argument("--kind", choices=("disclosure", "report"), default="disclosure")
    parser.add_argument("--published-at", type=date.fromisoformat, default=None, help="Verifiable publish date YYYY-MM-DD")
    parser.add_argument("--source-url", default="", help="Official source URL")
    parser.add_argument("--query", default="", help="Optional keywords for locating management explanations")
    parser.add_argument("--reading-dir", type=Path, default=None, help="Optional directory to persist reading packet")
    parser.add_argument("--no-docling", action="store_true", help="Disable Docling fallback on difficult pages")
    parser.add_argument("--no-subagent", action="store_true", help="Disable automatic post-PDF review sub-agent")
    parser.add_argument("--no-review", action="store_true", help="Disable post-PDF review entirely")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output path")
    args = parser.parse_args()

    meta = DocumentMeta(
        company=args.company,
        institution=args.institution or args.company,
        title=args.title or args.pdf_path.stem,
        kind=args.kind,
        published_at=args.published_at,
        source_url=args.source_url,
        date_note="命令行已提供公开日期" if args.published_at else "未提供公开日期，待核验",
    )
    _, _, bundle = build_document_evidence_bundle(
        args.pdf_path,
        meta,
        reading_dir=args.reading_dir,
        stock_code=args.code,
        explanation_query=args.query,
        use_docling=not args.no_docling,
        auto_review=not args.no_review,
        use_review_subagent=not args.no_subagent,
    )
    encoded = json.dumps(bundle.model_dump(mode="json"), ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    else:
        print(encoded)


if __name__ == "__main__":
    main()
