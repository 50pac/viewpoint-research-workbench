"""Reproducible before/after numbers for the evidence-gap fill step.

FIXTURE, NOT A MODEL RUN: the 18 cross-validation rows below mirror the shape
and the 4 consistent / 14 insufficient split of the 2026-10-21 Tongling
comprehensive run (docs/online-recovery_20261021.json); that record keeps only
counts, so the individual claims are illustrative.  The program then applies
the real evidence_gap rules.  Run:  python scripts/demo_evidence_gap.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from viewpoint_archive.evidence_gap import decompose_claims, filing_versions, summarize  # noqa: E402

COMPANY = {"name": "铜陵有色", "code": "000630", "exchange": "SZSE"}
# Report A: 2025Q3 点评 (2025-11-05).  Report B: 2025 年报点评 (2026-04-30).
REPORTS = {"report-a": ("某证券｜铜陵有色2025年三季报点评：铜价上行，盈利改善", "2025-11-05"),
           "report-b": ("某证券｜铜陵有色2025年年报及2026年一季报点评", "2026-04-30")}
FILINGS = [
    {"id": "filing-2025h1", "kind": "disclosure", "title": "铜陵有色2025年半年度报告", "published_at": "2025-08-20"},
    {"id": "filing-2025q3", "kind": "disclosure", "title": "铜陵有色2025年第三季度报告", "published_at": "2025-10-28"},
    {"id": "filing-2025fy", "kind": "disclosure", "title": "铜陵有色2025年年度报告", "published_at": "2026-03-28"},
    # A corrected full text published before report B: preferred over the original.
    {"id": "filing-2025fy-rev", "kind": "disclosure", "title": "铜陵有色2025年年度报告（更新后）", "published_at": "2026-04-10"},
    {"id": "filing-2026q1", "kind": "disclosure", "title": "铜陵有色2026年第一季度报告", "published_at": "2026-04-28"},
    # Announced after both reports: must never be suggested.
    {"id": "filing-2026h1", "kind": "disclosure", "title": "铜陵有色2026年半年度报告", "published_at": "2026-08-25"},
]
SELECTED = ["filing-2025h1"]
_ROWS = [
    # (report, status, metric, period, kind)
    ("report-a", "consistent", "营业收入", "2025H1", "fact"), ("report-a", "consistent", "归母净利润", "2025H1", "fact"),
    ("report-a", "consistent", "毛利率", "2025H1", "fact"), ("report-b", "consistent", "经营现金流", "2025H1", "fact"),
    ("report-a", "insufficient", "营业收入", "20259M", "fact"), ("report-a", "insufficient", "归母净利润", "20259M", "fact"),
    ("report-a", "insufficient", "毛利率", "2025Q3", "fact"), ("report-a", "insufficient", "铜产品产量", "20259M", "fact"),
    ("report-a", "insufficient", "扣非净利润", "2025Q3", "fact"),
    ("report-b", "insufficient", "营业收入", "2025", "fact"), ("report-b", "insufficient", "归母净利润", "2025", "fact"),
    ("report-b", "insufficient", "资产负债率", "2025", "fact"), ("report-b", "insufficient", "营业收入", "2026Q1", "fact"),
    ("report-b", "insufficient", "归母净利润", "2026", "forecast"), ("report-b", "insufficient", "营业收入", "2027", "forecast"),
    ("report-a", "insufficient", "冶炼加工费", "2025H1", "fact"),
    ("report-a", "insufficient", "", "", "business_judgment"), ("report-b", "insufficient", "", "近期", "business_judgment"),
]
CROSS_VALIDATION = {"rows": [
    {"finding_id": f"f{index:02d}", "side": "new", "status": status, "report_document_id": report,
     "claim_metric": metric, "claim_period": period, "claim_measure": "amount" if metric else "qualitative",
     "claim_kind": kind, "statement": f"{metric or '行业景气'}{period}", "report_cutoff": REPORTS[report][1],
     "report_title": REPORTS[report][0]}
    for index, (report, status, metric, period, kind) in enumerate(_ROWS, 1)]}


def demo_summary(accepted=None):
    claims = decompose_claims(CROSS_VALIDATION, company=COMPANY["name"])
    return summarize(claims, filing_versions(FILINGS, selected_ids=SELECTED), accepted)


if __name__ == "__main__":
    result = demo_summary()
    before, after = result["before"], result["after_projection"]
    print(json.dumps({"label": "FIXTURE（形状对齐铜陵 4/18 一致、14/18 依据不足；非真实模型运行）",
                      "before": {k: before[k] for k in ("supported", "contradicted", "insufficient", "total", "insufficient_ratio", "reasons")},
                      "after_projection": {k: after[k] for k in ("insufficient", "pending", "insufficient_ratio")},
                      "gaps": [{k: g[k] for k in ("title", "first_announced_at", "available_at", "earliest_report_published_at", "unlock_count", "note")}
                               for g in result["gaps"]]}, ensure_ascii=False, indent=2))
