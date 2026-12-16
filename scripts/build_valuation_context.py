"""CLI tool to generate a Step-7 two-year point-in-time valuation context report."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.model_optimization import ModelCallCacheStore  # noqa: E402
from viewpoint_archive.provider import CodexProvider  # noqa: E402
from viewpoint_archive.two_year_financial_review import (  # noqa: E402
    period_snapshots_from_financial_result,
)
from viewpoint_archive.valuation_context import (  # noqa: E402
    PeerValuationSnapshot,
    ValuationContextGenerator,
    fetch_eastmoney_market_history,
    fetch_eastmoney_peer_snapshots,
    parse_market_history_csv,
    pit_financials_from_periods,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--company", required=True, help="Target company name")
    parser.add_argument("--code", default="", help="6-digit A-share stock code")
    parser.add_argument("--snapshot", type=Path, default=None, help="Existing RunArchive snapshot JSON")
    parser.add_argument("--market-csv", type=Path, default=None, help="Local daily market CSV (unadjusted close)")
    parser.add_argument("--peers-json", type=Path, default=None, help="Optional JSON list of PeerValuationSnapshot dicts")
    parser.add_argument("--peer-code", action="append", default=[], help="Comparable peer 6-digit stock code(s)")
    parser.add_argument("--fetch-online", action="store_true", help="Fetch daily unadjusted K-line & peer snapshots from Eastmoney")
    parser.add_argument("--start", default="", help="Window start YYYY-MM-DD (default: 2 years before end)")
    parser.add_argument("--end", default="", help="Window end YYYY-MM-DD (default: today)")
    parser.add_argument("--use-ai", action="store_true", help="Polish headline & attribution via CodexProvider + SQLite cache")
    parser.add_argument("--cache-dir", type=Path, default=ROOT / "data/archive/online-cache/valuation")
    parser.add_argument("--cache-db", type=Path, default=ROOT / "data/archive/model-cache.sqlite3")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output path")
    args = parser.parse_args()

    end_d = date.fromisoformat(args.end) if args.end else date.today()
    start_d = (
        date.fromisoformat(args.start)
        if args.start
        else end_d.replace(year=end_d.year - 2, day=28 if (end_d.month, end_d.day) == (2, 29) else end_d.day) + timedelta(days=1)
    )

    snapshot_data: dict = {}
    if args.snapshot and args.snapshot.is_file():
        snapshot_data = json.loads(args.snapshot.read_text(encoding="utf-8"))
    periods = period_snapshots_from_financial_result(snapshot_data) if snapshot_data else []
    pit_fin = pit_financials_from_periods(periods, snapshot=snapshot_data)

    warnings: list[str] = []
    market_points = []
    if args.market_csv and args.market_csv.is_file():
        market_points = parse_market_history_csv(args.market_csv.read_bytes(), source=args.market_csv.name)
    elif args.fetch_online and args.code:
        market_points, w = fetch_eastmoney_market_history(
            args.code, start_d, end_d, cache_dir=args.cache_dir
        )
        warnings.extend(w)

    peers: list[PeerValuationSnapshot] = []
    if args.peers_json and args.peers_json.is_file():
        raw_peers = json.loads(args.peers_json.read_text(encoding="utf-8"))
        for row in raw_peers if isinstance(raw_peers, list) else []:
            peers.append(PeerValuationSnapshot.model_validate(row))
    if args.fetch_online and args.peer_code:
        fetched_peers, pw = fetch_eastmoney_peer_snapshots(args.peer_code, cache_dir=args.cache_dir)
        peers.extend(fetched_peers)
        warnings.extend(pw)

    cache = ModelCallCacheStore(args.cache_db) if args.use_ai else None
    provider = CodexProvider() if args.use_ai else None
    gen = ValuationContextGenerator(cache=cache, provider=provider)
    report = gen.generate(
        args.company,
        pit_fin,
        market_points,
        stock_code=args.code,
        peers=peers,
        window_start=start_d.isoformat(),
        window_end=end_d.isoformat(),
        extra_limitations=warnings,
        use_ai=args.use_ai,
    )
    encoded = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    else:
        print(encoded)


if __name__ == "__main__":
    main()
