"""Prepare, execute and export the two pilots using this project's fixed sample directories."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.archive import ArchiveReader, RunArchive  # noqa: E402
from viewpoint_archive.longitudinal_tracking import (  # noqa: E402
    audit_filings,
    audit_reports,
    compile_cases,
    encoded,
    execute_case,
    freeze_execution_materials,
    make_plan,
    render_review,
    save_version,
    source_view,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run", "compile"))
    parser.add_argument("--plan", type=Path, action="append")
    parser.add_argument("--case", choices=("haier-overseas", "midea-overseas"),
                        help="run 必填；compile 可指定单个案例以明确所选计划")
    parser.add_argument("--max-attempts", type=int, default=16)
    args = parser.parse_args()
    output = ROOT / "outputs/two-year-tracking"
    output.mkdir(parents=True, exist_ok=True)
    if args.command == "prepare":
        audit = audit_reports(ROOT, ROOT / "data/longitudinal-20261015", progress=lambda s: print(s, flush=True))
        filings = audit_filings(ROOT, ROOT / "financial-workspace.json", "2026-10-15")
        draft = make_plan(audit, filings)
        archive_path = ROOT / "data/tracking-pilot"
        reader = ArchiveReader(archive_path, financial_config=ROOT / "financial-workspace.json") if (archive_path / "archive.sqlite3").is_file() else None
        freeze_execution_materials(ROOT, audit["materials"] + filings, draft, reader=reader)
        plan = make_plan(audit, filings)
        path = save_version(output, plan, "plan")
        view = source_view(ROOT, plan)
        view_path = save_version(output, view, "sources")
        context = render_review(ROOT, output / "材料与主题复核.html", view)
        save_version(output, context, "review-context")
        print(json.dumps({"plan": str(path), "sources": str(view_path),
            "cases": [{"id": c["id"], "ready": c["ready"], "missing": c["missing_pilot_materials"],
                       "budget": c["max_model_attempts"]} for c in plan["cases"]]}, ensure_ascii=False), flush=True)
        return
    if args.plan is None:
        parser.error("run/compile 需要 --plan 指定不可变计划")
    plans = [json.loads(path.read_bytes()) for path in args.plan]
    plan = plans[-1]
    archive_root = ROOT / "data/tracking-pilot"
    if args.command == "run":
        if not args.case:
            parser.error("run 需要 --case；每次只提交一家公司的一个批次")
        if len(plans) != 1:
            parser.error("run 每次只接受一个计划；compile 可汇总多个冻结计划")
        archive = RunArchive(archive_root, timeout=600, financial_config=ROOT / "financial-workspace.json")
        try:
            identifier = execute_case(ROOT, archive, plan, args.case, max_attempts=args.max_attempts)
            print("分析任务 " + identifier, flush=True)
            while True:
                state = archive.read(identifier)
                if state["status"] not in {"queued", "running"}:
                    print(json.dumps({"run_id": identifier, "status": state["status"], "errors": state["errors"],
                        "new_attempts": state.get("model_new_attempts", 0)}, ensure_ascii=False), flush=True)
                    break
                time.sleep(1)
        finally:
            archive.close()
    else:
        reader = ArchiveReader(archive_root, financial_config=ROOT / "financial-workspace.json")
        try:
            view, analyses = compile_cases(ROOT, reader, plans, case_id=args.case)
        except ValueError as error:
            parser.error(str(error))
        for analysis in analyses:
            path = save_version(output, analysis, analysis["case_id"])
            print(path, flush=True)
        save_version(output, view, "sources")
        context = render_review(ROOT, output / "材料与主题复核.html", view, analyses)
        save_version(output, context, "review-context")
        (output / "current-result.json").write_bytes(encoded({"plans": [str(path) for path in args.plan],
            "case_plans": view["case_plans"], "selection_sha256": view["selection_sha256"], "analyses": analyses}))


if __name__ == "__main__":
    main()
