from copy import deepcopy

from test_report_exports import report_fixture

from viewpoint_archive.report_exports import report_rows
from viewpoint_archive.report_presentation import build_report_model, report_company


def all_rows(model):
    return [row for section in model["sections"] for row in section["rows"]] + model["topics"]


def test_company_inference_uses_bound_primary_materials_and_does_not_guess_across_companies():
    snapshot = report_fixture()
    snapshot.pop("company")
    snapshot["new_document_id"] = "d1"
    snapshot["sources"]["other"] = {"company": "另一公司", "title": "行业材料"}
    assert report_company(snapshot) == "示例股份有限公司"
    snapshot["old_document_id"] = "other"
    assert report_company(snapshot) == "多公司资料（主体待确认）"


def test_summary_and_sections_keep_single_mode_labels_and_every_original_row():
    snapshot = report_fixture("comprehensive")
    before = deepcopy(snapshot)
    model = build_report_model(snapshot)
    assert snapshot == before
    assert [r["conclusion"] for r in all_rows(model)] == [r["结论与原文"] for r in report_rows(snapshot)]
    assert any(count["label"] == "可能判断／待核" for count in model["counts"])
    assert not any("旧研报" in section["title"] for section in model["sections"])


def test_notes_reuse_full_original_once_in_a_wide_appendix_without_changing_conclusions():
    snapshot = report_fixture("financial")
    quote = "公司预计在条件满足时拟执行相关计划。" * 60 + "FULL-NOTE-END"
    snapshot["financial_result"]["reports"] = [{"notes": {"findings": [
        {"topic_label": "关联方交易", "status": "needs_context", "conclusion": "需结合上下文核查。", "reported_statement": quote},
        {"topic_label": "承诺事项", "status": "needs_context", "conclusion": "需结合完整附注判断。", "reported_statement": quote},
    ]}}]
    before = deepcopy(snapshot)
    model = build_report_model(snapshot)
    note_rows = [row for row in all_rows(model) if row["module"] == "附注分析"]
    assert len(note_rows) == 2 and len(model["excerpts"]) == 1
    assert model["excerpts"][0]["text"] == quote
    assert len(model["excerpts"][0]["refs"]) == 2
    assert all("FULL-NOTE-END" not in row["display_conclusion"] for row in note_rows)
    assert all("FULL-NOTE-END" in row["conclusion"] for row in note_rows)
    assert snapshot == before


def test_source_and_evidence_indexes_deduplicate_only_the_same_original_and_keep_native_locators():
    snapshot = report_fixture("financial")
    snapshot["sources"]["alias"] = deepcopy(snapshot["sources"]["d1"])
    model = build_report_model(snapshot)
    assert len(model["sources"]) == 1
    assert model["sources"][0]["aliases"] == ["d1", "alias"]
    assert any("工作表 利润表 · 单元格 B2:C2" in row["text"] for row in model["evidence"])
    assert all("第 1 页" not in row["text"] for row in model["evidence"])
    evidence = {row["ref"] for row in model["evidence"]}
    assert all(set(row["evidence_refs"]) <= evidence for row in all_rows(model))


def test_explicit_material_order_is_source_bound_and_does_not_invent_a_comparison():
    snapshot = report_fixture()
    snapshot["analysis_spec"]["report_document_ids"] = ["d1"]
    model = build_report_model(snapshot)
    assert len(model["materials"]) == 1
    assert model["materials"][0]["label"] == "研报1"
    assert model["materials"][0]["published_at"] == "2026-03-31"
    assert not model["partial"]


def test_full_verified_pair_quote_replaces_truncated_model_excerpt_in_all_visual_reports():
    snapshot = report_fixture()
    snapshot.pop("single_report_result")
    snapshot["findings"] = [{"id": "pair", "kind": "uncertain", "explanation": "同口径依据不足。",
        "old": {"topic": "利润预测", "statement": "预计利润213/23", "verified_quote": {
            "document_id": "d1", "page": 1, "text": "预计利润213/237/263亿元，附条件且未实现。"}},
        "new": {"topic": "利润预测", "statement": "拟调整预测", "quote": {
            "document_id": "d1", "page": 1, "text": "拟调整预测，仍待后续实际经营验证。"}}}]
    model = build_report_model(snapshot)
    value = next(row for row in all_rows(model) if row["module"] == "研报对比" and row["topic"] == "利润预测")
    assert "213/237/263亿元，附条件且未实现" in value["conclusion"]
    assert "213/23\n" not in value["conclusion"]


def test_editorial_brief_excludes_generic_working_notes_but_preserves_them_in_model():
    snapshot = report_fixture("financial")
    snapshot["financial_result"]["conclusions"].append({"title": "上下文待补", "category": "possible_change", "conclusion": "需结合原文核查。"})
    model = build_report_model(snapshot)
    assert any(row["conclusion"] == "需结合原文核查。" for row in all_rows(model))
    assert all(item["text"] != "需结合原文核查。" for item in model["summary"])
    assert any(item["title"] == "上下文待补" for item in model["editorial"]["questions"])


def test_reading_and_core_identity_dependencies_invalidate_report_cache(monkeypatch):
    import viewpoint_archive.report_presentation as presentation

    original = presentation.Path.read_bytes
    before = presentation.presentation_fingerprint()
    for name in ("core_findings.py", "reading_brief.py", "result_editorial.py"):
        monkeypatch.setattr(presentation.Path, "read_bytes", lambda path, target=name:
                            original(path) + (b"changed" if path.name == target else b""))
        assert presentation.presentation_fingerprint() != before
