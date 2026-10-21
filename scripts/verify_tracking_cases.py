"""Verify frozen tracking results, duplicate submission and read-only replay without a model."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.archive import ArchiveReader  # noqa: E402
from viewpoint_archive.domain import VerifiedQuote, verify_quote  # noqa: E402
from viewpoint_archive.longitudinal_tracking import (  # noqa: E402
    _document,
    compile_case,
    digest,
    execute_case,
    save_version,
)


def database_digest(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        return hashlib.sha256("\n".join(connection.iterdump()).encode("utf-8")).hexdigest()


def verify(project, plans):
    database = project / "data/tracking-pilot/archive.sqlite3"
    reader = ArchiveReader(database.parent, financial_config=project / "financial-workspace.json")
    before = database_digest(database)
    selected = {}
    for plan in plans:
        for case in plan["cases"]:
            if reader.run_for_request(case["request_id"]):
                if case["id"] in selected:
                    raise ValueError("同一案例有多个实际运行；请明确选择一份计划，不自动覆盖")
                selected[case["id"]] = (plan, case)
    if len(selected) != 2:
        raise ValueError("两个真实案例尚未齐全；本检查不创建模型任务")
    documents = {d.id: d for d in reader.documents()}
    results = []
    for plan, case in selected.values():
        result = compile_case(project, reader, plan, case["id"])
        if result["status"] not in {"completed", "partial"}:
            raise ValueError("分析仍在执行或失败，请保留缺口后再验收")
        if digest(result) != digest(compile_case(project, reader, plan, case["id"])):
            raise ValueError("重复只读汇编结果不一致")
        # The reader has no provider or submission methods. Existing requests must
        # return before either is accessed, even with a zero-new-attempt budget.
        reused = execute_case(project, reader, plan, case["id"], max_attempts=0)
        if reused != result["run_id"]:
            raise ValueError("重复请求产生不同的运行身份")
        if result["model_new_attempts"] > case["max_model_attempts"]:
            raise ValueError("模型尝试超过冻结预算")
        observations = [r for branch in result["branches"] for r in branch["observations"]]
        for row in observations:
            verify_quote(VerifiedQuote.model_validate(row["quote"]), documents)
            if row["human_review"] != "pending":
                raise ValueError("未回填人工审核却已升级观点状态")
        by_id = {row["observation_id"]: row for row in observations}
        materials = {row["id"]: row for row in case["materials"]}
        for row in result["followup"]:
            doc = _document(project, materials[row["material_id"]])
            quote = VerifiedQuote.model_validate({**row["quote"], "source_sha256": doc.sha256})
            verify_quote(quote, {doc.id: doc})
            if any(by_id[key]["published_at"] >= row["published_at"] for key in row["earlier_observation_ids"]):
                raise ValueError("后续披露日期倒灌到历史观察")
        results.append({"case_id": case["id"], "run_id": reused, "status": result["status"],
            "plan_sha256": result["plan_sha256"], "result_sha256": digest(result),
            "model_new_attempts": result["model_new_attempts"], "errors": result["errors"],
            "stages": result["stages"], "topic_observations": len(observations),
            "institution_days": {branch["institution"]: branch["days"] for branch in result["branches"]},
            "comparison_candidates": sum(len(branch["comparisons"]) for branch in result["branches"]),
            "followup_candidates": len(result["followup"]), "repeated_request_same_run": True,
            "new_model_calls_for_verification": 0, "human_review": "pending"})
    after = database_digest(database)
    if after != before:
        raise ValueError("验证修改了分析数据库")
    return {"technical_checks_passed": True, "database_unchanged": True, "database_logical_sha256": before,
            "all_analysis_stages_completed": all(r["status"] == "completed" for r in results),
            "human_financial_accuracy_verified": False, "cases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, action="append", required=True)
    args = parser.parse_args()
    result = verify(ROOT, [json.loads(path.read_bytes()) for path in args.plan])
    output = save_version(ROOT / "outputs/two-year-tracking", result, "verification")
    print(json.dumps({"verification": str(output), **result}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
