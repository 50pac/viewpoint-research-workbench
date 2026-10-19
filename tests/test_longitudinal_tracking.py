import copy
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from viewpoint_archive import longitudinal_tracking as tracking
from viewpoint_archive.longitudinal_tracking import (
    CASES,
    _path,
    compare_observations,
    digest,
    encoded,
    make_plan,
    render_review,
    save_version,
)
from viewpoint_archive.research_synthesis import _UNKNOWN as SYNTHESIS_UNKNOWN


def inputs():
    reports, filings = [], []
    for case in CASES:
        for index, identifier in enumerate(case["reports"]):
            reports.append({"id": identifier, "kind": "report", "code": case["code"], "state": "source_bound",
                "metadata": {"published_at": ("2024-11-04", "2025-09-02", "2026-09-10", "2026-08-30")[index]},
                "sha256": "a"*64, "text_object_sha256": "b"*64})
        for period, day in (("2025H1", "2025-08-30"), ("2026H1", "2026-08-29")):
            filings.append({"id": case["code"] + "-" + period, "kind": "disclosure", "code": case["code"],
                "state": "source_bound", "metadata": {"published_at": day},
                "sha256": "c"*64, "text_object_sha256": "d"*64})
    return {"catalog_sha256": "e"*64, "query_scope": {"start": "2024-10-15", "end": "2026-10-15"},
            "source_queries": [], "materials": reports}, filings


def test_frozen_batch_identity_reused_after_another_company_changes():
    audit, filings = inputs()
    first = make_plan(audit, filings)
    audit["materials"][-1]["sha256"] = "f" * 64
    second = make_plan(audit, filings)
    assert first["cases"][0]["request_id"] == second["cases"][0]["request_id"]
    assert first["cases"][1]["request_id"] != second["cases"][1]["request_id"]
    assert digest(first) != digest(second)
    assert sum(c["max_model_attempts"] for c in first["cases"]) == 32


@pytest.mark.parametrize("state,day", [("blocked", "2025-09-02"), ("date_conflict", "2025-09-02"),
                                      ("source_bound", "2026-10-20"), ("source_bound", None)])
def test_blocked_conflicting_or_future_report_cannot_complete_a_pilot(state, day):
    audit, filings = inputs()
    audit["materials"][1].update(state=state, metadata={"published_at": day})
    case = make_plan(audit, filings)["cases"][0]
    assert not case["ready"]
    assert case["reports"][1] in case["preferred_material_gaps"]


def observation(**changes):
    row = {"institution": "Broker", "company": "Company", "subject": "Company", "metric": "parent_profit",
           "nature": "forecast", "measure": "amount", "period": "2026FY", "period_type": "annual",
           "scope": "consolidated_parent", "basis": "reported", "unit": "亿元", "constraint": "unconditional",
           "quantity_company": "Company", "quantity_nature": "forecast",
           "numeric_located": True, "value": "12"}
    row.update(changes)
    return row


@pytest.mark.parametrize("field,value", [("period", "2027FY"), ("period_type", "quarter"), ("basis", ""),
                                      ("unit", "万元"), ("subject", "overseas"), ("scope", "adjusted_parent"),
                                      ("constraint", "if_raw_material_prices_fall"), ("basis", "未说明"),
                                      ("basis", "unknown"), ("constraint", "approximate"), ("constraint", "range")])
def test_incomparable_accounts_dates_units_or_conditions_never_become_numeric_revision(field, value):
    result = compare_observations(observation(), observation(**{field: value, "value": "15"}))
    assert result["numeric_revision"] is None and field in result["blockers"]


def test_forecast_revision_requires_located_values_and_preserves_cross_institution_boundary():
    assert compare_observations(observation(), observation(value="15"))["numeric_revision"] == "3"
    assert compare_observations(observation(), observation(value="15", numeric_located=False))["numeric_revision"] is None
    assert compare_observations(observation(), observation(institution="Other", value="15"))["kind"] == "cross_institution"
    assert compare_observations(observation(nature="actual"), observation(nature="actual", value="15"))["numeric_revision"] is None


@pytest.mark.parametrize("unknown", sorted(SYNTHESIS_UNKNOWN))
def test_all_existing_financial_unknown_labels_block_precise_tracking_differences(unknown):
    result = compare_observations(observation(basis=unknown), observation(basis=unknown, value="15"))
    assert result["numeric_revision"] is None and "basis" in result["blockers"]


def test_version_files_converge_and_keep_old_results(tmp_path):
    first = save_version(tmp_path, {"result": 1}, "case")
    assert first == save_version(tmp_path, {"result": 1}, "case")
    second = save_version(tmp_path, {"result": 2}, "case")
    assert second != first and first.read_bytes() == encoded({"result": 1})


def test_original_path_cannot_escape_case_workspace(tmp_path):
    with pytest.raises(ValueError, match="超出"):
        _path(tmp_path, "../outside.pdf")


def test_review_html_escapes_original_text_and_retains_version_bound_pending_decisions(tmp_path):
    (tmp_path / "original.pdf").write_bytes(b"synthetic original, not financial evidence")
    malicious = "</script><script>alert(1)</script>"
    view = {"plan_sha256": "0"*64, "limitations": [malicious], "cases": [{"id": "case", "company": malicious,
        "topic": "Overseas", "counts": {"source_bound": 1}, "model_calls": 0, "materials": [{
        "id": "document", "title": malicious, "institution": "Broker", "metadata": {"published_at": "2025-01-01"},
        "listed_at": "2025-01-02", "sha256": "1"*64, "selected_for_pilot": True, "state": "source_bound",
        "path": "original.pdf", "excerpts": [{"page": 1, "start": 0, "end": len(malicious), "text": malicious}]}]}]}
    before = copy.deepcopy(view)
    output = tmp_path / "review.html"
    context = render_review(tmp_path, output, view)
    rendered = output.read_text(encoding="utf-8")
    assert malicious not in rendered and "&lt;/script&gt;" in rendered
    assert context["plan_sha256"] == view["plan_sha256"] and len(context["allowed_review_keys"]) == 1
    assert view == before and "value='pending'" in rendered and "#page=1" in rendered
    assert json.loads(json.dumps(context)) == context
    assert Path(output).is_file()


@pytest.mark.parametrize("change", ["engine", "model", "effort", "parser", "text"])
def test_execution_identity_changes_never_reach_model_submission(tmp_path, monkeypatch, change):
    audit, filings = inputs()
    for row in audit["materials"] + filings:
        row.update(path="original.pdf")
        row["metadata"].update(company="Company", institution="Broker", title="Synthetic fixture", kind=row["kind"])
    plan = make_plan(audit, filings)
    with sqlite3.connect(tmp_path / "archive.sqlite3") as db:
        db.execute("CREATE TABLE runs(id TEXT,request_id TEXT)")
    frozen = SimpleNamespace(sha256="a"*64, text_sha256="b"*64, parser="pinned-parser")
    monkeypatch.setattr(tracking, "_document", lambda *args: frozen)
    provider = SimpleNamespace(**plan["cases"][0]["task"]["model_identity"])
    if change == "engine":
        monkeypatch.setattr(tracking, "engine_signature", lambda: "changed")
    elif change == "model":
        provider.model = "changed-model"
    elif change == "effort":
        provider.reasoning_effort = "changed-effort"
    document = SimpleNamespace(sha256=frozen.sha256, text_sha256="changed" if change == "text" else frozen.text_sha256,
                               parser="changed" if change == "parser" else frozen.parser)
    archive = SimpleNamespace(root=tmp_path, provider=provider, ingest=lambda *args: document,
                              submit_analysis=lambda *args: pytest.fail("model task submitted"))
    with pytest.raises(ValueError, match="不一致"):
        tracking.execute_case(tmp_path, archive, plan, "haier-overseas", max_attempts=16)


def test_topic_projection_does_not_promote_unrelated_profit_views_or_full_task_disagreement(tmp_path):
    from viewpoint_archive.domain import Document, DocumentMeta, Page, Quote, text_digest, verify_quote

    audit, filings = inputs()
    plan = make_plan(audit, filings)
    plan["cases"][0]["materials"] = []
    pages = [Page(number=1, text="海外收入增长。公司利润预测。", status="text")]
    doc = Document(id="doc", sha256="a"*64, text_sha256=text_digest(pages), pages=pages,
        parser="fixture", acquired_at="2026-10-19", meta=DocumentMeta(company="海尔智家", institution="Broker",
            title="Synthetic fixture", kind="report", published_at="2025-01-01"))
    observations = [{"finding_id": name, "document_id": "doc", "institution": "Broker", "published_at": "2025-01-01",
        "metric": "revenue" if name == "overseas" else "profit", "quote": verify_quote(
            Quote(document_id="doc", page=1, text=text), {"doc": doc}).model_dump(mode="json")}
        for name, text in (("overseas", "海外收入增长。"), ("profit", "公司利润预测。"))]
    observations[0]["quote"]["location"] = {}
    observations.append({**observations[0], "finding_id": "rating", "statement": "优于大市", "subject": "公司"})
    snapshot = {"status": "completed", "research_synthesis": {"observations": observations, "disagreements": [{"metric": "profit"}]},
        "cross_validation": {"rows": [{"finding_id": name, "report_document_id": "doc"} for name in ("overseas", "profit")]}}
    reader = SimpleNamespace(run_for_request=lambda key: "run", replay=lambda key: snapshot,
        documents=lambda: [doc], source_path=lambda value: tmp_path / "original.pdf")
    result = tracking.compile_case(tmp_path, reader, plan, "haier-overseas")
    assert [r["finding_id"] for r in result["historical_evidence"]] == ["overseas"]
    assert len(result["cross_institution"]["observations"]) == 1
    assert all(row["finding_id"] != "rating" for row in result["cross_institution"]["observations"])
    assert result["task_background"]["disagreements"] == [{"metric": "profit"}]
    assert not result["branches"][0]["confirmed_topic_chain"]


def test_shared_quote_keeps_two_model_review_objects_and_notes_separate(tmp_path):
    (tmp_path / "original.pdf").write_bytes(b"synthetic fixture")
    quote = {"page": 1, "start": 0, "end": 5, "text": "Source"}
    rows = [{"observation_id": identifier, "run_id": "run", "document_id": "doc", "path": "original.pdf",
             "quote": quote, "published_at": "2025-01-01", "statement": identifier, "evidence_status": "insufficient"}
            for identifier in ("revenue", "profit")]
    view = {"plan_sha256": "0"*64, "cases": [], "limitations": []}
    analysis = {"case_id": "case", "status": "completed", "branches": [{"institution": "Broker", "days": ["2025-01-01"],
                 "observations": rows}], "followup": []}
    path = tmp_path / "review.html"
    context = render_review(tmp_path, path, view, [analysis])
    assert len(context["allowed_review_keys"]) == len(set(context["allowed_review_keys"])) == 2
    assert {ref["observation_id"] for ref in context["references"].values()} == {"revenue", "profit"}
    assert "e.closest('blockquote').querySelector('textarea')" in path.read_text(encoding="utf-8")


def test_new_execution_text_is_frozen_separately_without_overwriting_old_parse(tmp_path, monkeypatch):
    from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest

    meta = DocumentMeta(company="Company", institution="Broker", title="Synthetic", kind="report", published_at="2025-01-01")
    old_pages = [Page(number=1, text="Old mixed columns", status="text")]
    old = Document(id="old", sha256="a"*64, text_sha256=text_digest(old_pages), pages=old_pages,
                   meta=meta, parser="old-parser", acquired_at="2025-01-02")
    pages = [Page(number=1, text="New separated columns", status="text")]
    current = old.model_copy(update={"pages": pages, "text_sha256": text_digest(pages), "parser": "new-parser"})
    monkeypatch.setattr(tracking, "_document", lambda *args: old)
    monkeypatch.setattr("viewpoint_archive.corpus.parse_pdf", lambda *args: current)
    row = {"id": "fixture", "sha256": old.sha256, "path": "original.pdf", "metadata": meta.model_dump(mode="json")}
    draft = {"cases": [{"task": {"pins": [{"id": "fixture"}]}}]}
    tracking.freeze_execution_materials(tmp_path, [row], draft)
    restored = tracking._execution_document(tmp_path, row)
    assert restored.parser == "new-parser" and restored.pages[0].text == "New separated columns"
    assert old.pages[0].text == "Old mixed columns"
    first = copy.deepcopy(row["execution"])
    tracking.freeze_execution_materials(tmp_path, [row], draft)
    assert row["execution"] == first
    path = tmp_path / row["execution"]["path"]
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="指纹不一致"):
        tracking._execution_document(tmp_path, row)


def test_partial_result_displays_financial_failure_and_located_comparison_without_claiming_approval(tmp_path):
    (tmp_path / "original.pdf").write_bytes(b"synthetic fixture")
    quote = {"page": 1, "start": 0, "end": 5, "text": "Source"}
    rows = [{"observation_id": name, "run_id": "run", "document_id": "doc", "path": "original.pdf",
             "quote": quote, "published_at": day, "statement": name, "evidence_status": "supports"}
            for name, day in (("old", "2024-11-04"), ("new", "2025-09-02"))]
    view = {"plan_sha256": "0"*64, "cases": [], "limitations": []}
    analysis = {"case_id": "case", "status": "partial", "errors": ["财报原格绑定失败<script>"],
        "stages": {"research": "partial", "cross_validation": "completed"},
        "branches": [{"institution": "Broker", "days": [r["published_at"] for r in rows], "observations": rows,
                      "comparisons": [{"old": "old", "new": "new", "numeric_revision": None,
                                       "detail": "不同期间，未计算差额"}]}], "followup": []}
    path = tmp_path / "review.html"
    render_review(tmp_path, path, view, [analysis])
    rendered = path.read_text(encoding="utf-8")
    assert "部分完成，存在未通过环节" in rendered and "财报原格绑定失败&lt;script&gt;" in rendered
    assert "#obs-old" in rendered and "id='obs-old'" in rendered
    assert "不同期间，未计算差额" in rendered and "精确差额：" not in rendered
    assert "（仍待人审）" in rendered and "相同指标可产生多组候选" in rendered
    assert "研报分析：部分完成" in rendered and "综合核验：已运行完成" in rendered
