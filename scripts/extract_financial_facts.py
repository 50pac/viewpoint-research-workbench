"""Extract versioned source-located financial observations without model calls."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.financial_facts import extract_financial_facts, save_fact_bundle  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT / "data/longitudinal-20261015/financial")
    parser.add_argument("--filing", action="append", help="Stable filing ID; repeat to select several")
    parser.add_argument("--rules", choices=("v1", "v2", "v3", "v4", "v5"), default="v1")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    batch = extract_financial_facts(args.root, filing_ids=tuple(args.filing) if args.filing else None,
                                     rules=args.rules)
    folder = {"v1": "financial-facts-20261015", "v2": "financial-context-20261015",
              "v3": "financial-periods-20261015", "v4": "financial-tables-20261015",
              "v5": "financial-continuations-20261016"}[args.rules]
    path = save_fact_bundle(batch, args.output or ROOT / "outputs" / folder)
    receipt = {"bundle": str(path), "filings": len(batch.filings),
                      "failures": [f.filing_id for f in batch.filings if f.failure],
                      "observations": sum(len(f.observations) for f in batch.filings),
                      "cny_observations": sum(getattr(o, "base", o).amount_cny is not None
                                              for f in batch.filings for o in f.observations),
                      "rules": args.rules,
                      "mechanically_bound": sum(getattr(getattr(o, "meaning", None), "state", None)
                                                 == "mechanically_bound"
                                                 for f in batch.filings for o in f.observations),
                      "human_confirmed": 0, "project_model_calls": 0}
    if args.rules == "v4":
        receipt.update({"recovered_observations": sum(len(f.recovered_observations) for f in batch.filings),
                        "absent_recovery_slots": sum(
                            slot is None for f in batch.filings if f.recovery is not None
                            for statement in f.recovery.statements for row in statement.rows
                            for slot in row.value_word_ids)})
    if args.rules == "v5":
        from viewpoint_archive._financial_continuations import ContinuationView

        receipt.update({
            "baseline_observations": sum(len(f.baseline.observations) for f in batch.filings),
            "baseline_mechanically_bound": sum(o.meaning.state == "mechanically_bound"
                for f in batch.filings for o in f.baseline.observations),
            "continuation_bound": sum(isinstance(o, ContinuationView)
                for f in batch.filings for o in f.observations),
            "continuation_refused": sum(len(f.refusals) for f in batch.filings),
        })
    print(json.dumps(receipt, ensure_ascii=False))
    if any(f.failure for f in batch.filings):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
