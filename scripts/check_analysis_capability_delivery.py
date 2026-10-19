"""Read-only, real-source method checks; not a new model or visual-reading run."""
from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
OUTPUT = ROOT / ".audit/capability-v2-20261019"


def main():
    from viewpoint_archive.comprehensive_interpretation import build_comprehensive_interpretation
    from viewpoint_archive.corpus import parse_pdf
    from viewpoint_archive.domain import DocumentMeta
    from viewpoint_archive.financial_interpretation import build_financial_interpretation
    from viewpoint_archive.report_exports import export_report, report_rows
    from viewpoint_archive.research_synthesis import build_research_synthesis
    from viewpoint_archive.results_catalog import ReadOnlyResultArchive, load_trial_catalog

    database = ROOT / "data/archive/archive.sqlite3"
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
        identifier = db.execute("SELECT id FROM runs WHERE id LIKE '738d49f2%'").fetchone()[0]
        counts = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                  for table in ("documents", "runs", "snapshots", "attempts")}
    owner = ReadOnlyResultArchive(database.parent, {identifier})
    prior = owner.export_snapshot(identifier)
    documents = {doc.id: doc for doc in owner.documents()}
    latest = documents[prior["new_document_id"]]
    # The public original's cover says 4 April; the intermediary posted it 12 April.
    path = OUTPUT / "southwest-20260404.pdf"
    new = parse_pdf(path, DocumentMeta(company=latest.meta.company, institution="西南证券",
        title="海尔智家：2025年年报点评：数字化变革持续推进，提升分红加大回购",
        kind="report", published_at=date(2026, 4, 4),
        date_note="原PDF封面2026年04月04日；东方财富转载条目2026-04-12，不将转载日作为原始发表日。",
        source_url="https://pdf.dfcfw.com/pdf/H3_AP202604121821140181_1.pdf"))
    assert "西南证券" in new.pages[0].text and "600690" in new.pages[0].text
    assert latest.meta.institution != new.meta.institution
    documents[new.id] = new
    snapshot = {"id": "readonly-real-cross-institution-v9", "mode": "comprehensive", "research_submode": "synthesis",
        "status": "partial", "company": {"name": latest.meta.company}, "result_version": 1,
        "analysis_spec": {"cutoff": "2026-04-12", "report_document_ids": [latest.id, new.id]},
        "findings": [], "extractions": {}, "source_ids": [latest.id, new.id], "sources": {
            d.id: {**d.meta.model_dump(mode="json"), "sha256": d.sha256, "format": d.format}
            for d in (latest, new)},
        "errors": [], "limitations": ["本次是只读确定性方法检验；未对新西南原件执行模型抽取、视觉读图或全文证据核验。"]}
    for finding in prior.get("findings", []):
        point = finding.get("new") or {}
        quote = point.get("verified_quote") or point.get("quote") or {}
        if quote.get("document_id") != latest.id:
            continue
        value = copy.deepcopy(finding)
        value.update(old=None, kind="single", quotes=[quote])
        value["evidence"] = [r for r in value.get("evidence", []) if r.get("side") == "new"]
        snapshot["findings"].append(value)
    snapshot["research_synthesis"] = build_research_synthesis(snapshot, documents)
    synthesis = snapshot["research_synthesis"]
    assert synthesis["mode"] == "cross_institution"
    assert len({r["institution"] for r in synthesis["reports"]}) == 2
    assert any(row.get("metric") == "归母净利润" and row.get("period") == "2026FY"
               and (row.get("numeric_range") or {}).get("gap") == "1.747"
               for row in synthesis["disagreements"]), "真实原文2026年度归母预测应正确归一并比较，不能只输出待核"
    snapshot["research_collection_result"] = {"findings": snapshot["findings"], "reports": synthesis["reports"]}
    snapshot["comprehensive_interpretation"] = build_comprehensive_interpretation(snapshot, documents)
    financial_checks = []
    for adapter, summary in load_trial_catalog(ROOT):
        sample = adapter.export_snapshot(summary["id"])
        if sample.get("financial_result"):
            derived = build_financial_interpretation(sample["financial_result"])
            financial_checks.append({"id": summary["id"], "scenario": summary["scenario"],
                "conclusions": len(derived["conclusions"]), "gaps": len(derived["gaps"]),
                "titles": [row["title"] for row in derived["conclusions"]]})
    rows = report_rows(snapshot)
    assert any(row["模块"] == "机构观点综合" for row in rows)
    for extension in ("pdf", "docx", "html", "json"):
        (OUTPUT / ("真实两机构_只读方法验证." + extension)).write_bytes(export_report(snapshot, extension, profile="reading"))
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
        after_counts = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in counts}
    assert counts == after_counts and hashlib.sha256(database.read_bytes()).hexdigest() == before
    result = {"validation_type": "Real immutable sources; deterministic interpretation only; no new model extraction or visual verification",
        "production_unchanged": True, "production_counts": counts, "new_model_calls": 0,
        "financial": financial_checks, "reports": synthesis["reports"],
        "institution_groups": {key: len(synthesis.get(key, [])) for key in ("consensus", "disagreements", "not_comparable", "unique_views")},
        "conclusions": [{"category": key, "conclusion": r["conclusion"]} for key in ("consensus", "disagreements", "not_comparable") for r in synthesis.get(key, [])],
        "comprehensive_conclusions": len(snapshot["comprehensive_interpretation"]["conclusions"]),
        "comprehensive_gaps": len(snapshot["comprehensive_interpretation"]["gaps"]),
        "new_original_sha256": new.sha256}
    (OUTPUT / "real-source-check.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in result.items() if key not in {"reports", "conclusions"}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
