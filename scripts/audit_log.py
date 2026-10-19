"""Append a timestamped, spreadsheet-safe decision record."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    for name in ("phase", "decision", "why", "evidence", "result"):
        parser.add_argument(name)
    args = parser.parse_args()
    target = Path(__file__).resolve().parents[1] / ".audit" / "viewpoint-mvp.tsv"
    values = [datetime.now(timezone.utc).isoformat()]
    for name in ("phase", "decision", "why", "evidence", "result"):
        value = " ".join(getattr(args, name).split())
        if value.startswith(("=", "+", "-", "@", '"')):
            value = "'" + value
        values.append(value)
    with target.open("a", encoding="utf-8", newline="") as handle:
        csv.writer(handle, delimiter="\t", lineterminator="\n").writerow(values)


if __name__ == "__main__":
    main()
