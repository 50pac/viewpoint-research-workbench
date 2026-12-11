"""CLI tool to build a reusable two-year material catalog and three checklists."""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.archive import ArchiveReader  # noqa: E402
from viewpoint_archive.two_year_catalog import TwoYearCatalogBuilder  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock_code", help="6-digit A-share stock code or company name")
    parser.add_argument("--cutoff", type=date.fromisoformat, default=date.today(), help="Analysis cutoff YYYY-MM-DD")
    parser.add_argument("--window-days", type=int, default=730, help="Lookback window in days (default: 730)")
    parser.add_argument("--archive", type=Path, default=ROOT / "data/archive")
    parser.add_argument("--wind", type=Path, action="append", default=[], help="Wind/local catalog CSV/XLSX/JSON")
    parser.add_argument("--resume", type=Path, default=None, help="Resume state JSON saved from an interrupted run")
    parser.add_argument("--save-resume", type=Path, default=None, help="Where to save resume state if paging fails")
    parser.add_argument("--no-announcements", action="store_true", help="Exclude non-periodic CNInfo announcements")
    parser.add_argument("--akshare", action="store_true", help="Also query AKShare announcements if installed")
    parser.add_argument("--tushare", action="store_true", help="Also query Tushare anns_d/report_rc if configured")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output path")
    args = parser.parse_args()

    local_docs = []
    if (args.archive / "archive.sqlite3").is_file():
        reader = ArchiveReader(args.archive)
        local_docs = reader.document_summaries()

    resume_states = None
    if args.resume and args.resume.is_file():
        resume_states = json.loads(args.resume.read_text(encoding="utf-8"))

    builder = TwoYearCatalogBuilder(args.archive / "online-cache")
    result = builder.build(
        args.stock_code,
        cutoff=args.cutoff,
        window_days=args.window_days,
        local_documents=local_docs,
        include_announcements=not args.no_announcements,
        wind_files=args.wind,
        use_akshare=args.akshare,
        use_tushare=args.tushare,
        resume_states=resume_states,
    )

    if args.save_resume and result.resume_states:
        args.save_resume.write_text(
            json.dumps(result.resume_states, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    payload = {
        "company": asdict(result.company),
        "start_date": result.start_date,
        "end_date": result.end_date,
        "expected_filings": result.expected_filings,
        "broker_reports": result.broker_reports,
        "missing_originals": result.missing_originals,
        "warnings": result.warnings,
        "has_resume_state": bool(result.resume_states),
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    else:
        print(encoded)


if __name__ == "__main__":
    main()
