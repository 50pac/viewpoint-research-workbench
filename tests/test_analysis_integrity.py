import copy
import json

import pytest
from test_comprehensive_interpretation import doc, setup
from test_financial_dimensions import report

from viewpoint_archive.analysis_integrity import validate_analysis_interpretations
from viewpoint_archive.analysis_workflow import cross_validation
from viewpoint_archive.comprehensive_interpretation import build_comprehensive_interpretation
from viewpoint_archive.financial_interpretation import build_financial_interpretation
from viewpoint_archive.research_synthesis import build_research_synthesis


def research_snapshot():
    snapshot, docs = setup()
    raw = snapshot["cross_validation"]["rows"][0]
    snapshot["findings"][0]["evidence"] = [{
        "side": "new", "status": "supports", "explanation": raw["conclusion"], "citations": raw["citations"],
        "fact_reuse": {"fact_ids": raw["fact_ids"], "unproven_components": raw["remaining"]}}]
    snapshot["cross_validation"] = cross_validation(snapshot, docs)
    snapshot["research_synthesis"] = build_research_synthesis(snapshot, docs)
    snapshot["comprehensive_interpretation"] = build_comprehensive_interpretation(snapshot, docs)
    return snapshot, docs


def financial_snapshot(tmp_path):
    source = report(tmp_path)
    document = doc("filing", "样本公司年度报告。", kind="disclosure", institution="上市公司")
    document = document.model_copy(update={"sha256": source.pdf_sha256})
    snapshot = {"financial_result": {"reports": [{"document_id": document.id, "filing_id": source.filing_id,
        "source_sha256": source.pdf_sha256, "dimensions": source.model_dump(mode="json")} ]}}
    snapshot["financial_interpretation"] = build_financial_interpretation(snapshot["financial_result"])
    return snapshot, {document.id: document}


def test_same_rules_recompute_research_and_comprehensive_without_mutation():
    snapshot, docs = research_snapshot()
    before = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    result = validate_analysis_interpretations(snapshot, docs)
    assert result["recomputed_fields"] == ["research_synthesis", "comprehensive_interpretation"]
    assert result["source_only_fields"] == [] and result["quotes_verified"] >= 2
    assert before == json.dumps(snapshot, ensure_ascii=False, sort_keys=True)


def test_financial_replay_binds_every_input_to_original_result(tmp_path):
    snapshot, docs = financial_snapshot(tmp_path)
    result = validate_analysis_interpretations(snapshot, docs)
    assert result["recomputed_fields"] == ["financial_interpretation"]
    assert result["raw_cells_verified"] > 10
    altered = copy.deepcopy(snapshot)
    altered["financial_interpretation"]["conclusions"][0]["conclusion"] = "收入已经翻倍。"
    with pytest.raises(ValueError, match="确定性重算"):
        validate_analysis_interpretations(altered, docs)
    altered = copy.deepcopy(snapshot)
    altered["financial_interpretation"]["conclusions"][0]["inputs"][0]["amount_cny"] = "99999"
    with pytest.raises(ValueError, match="输入原格"):
        validate_analysis_interpretations(altered, docs)


def test_unknown_financial_rules_preserve_history_and_still_bind_original_cells(tmp_path, monkeypatch):
    snapshot, docs = financial_snapshot(tmp_path)
    saved = snapshot["financial_interpretation"]
    saved["rules_sha256"] = "a" * 64
    saved["conclusions"][0]["conclusion"] = "旧规则保存的历史解释。"
    monkeypatch.setattr("viewpoint_archive.financial_interpretation.build_financial_interpretation",
                        lambda *args: pytest.fail("未知旧规则不应套用当前公式"))
    result = validate_analysis_interpretations(snapshot, docs)
    assert result["source_only_fields"] == ["financial_interpretation"]
    saved["conclusions"][0]["inputs"][0]["pdf_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="指纹|输入原格"):
        validate_analysis_interpretations(snapshot, docs)


def test_future_schema_cell_extra_fields_are_not_reinterpreted_with_current_model(tmp_path):
    snapshot, docs = financial_snapshot(tmp_path)
    saved = snapshot["financial_interpretation"]
    saved["schema_version"] = "financial-interpretation-v9"
    for value in snapshot["financial_result"]["reports"][0]["dimensions"]["values"]:
        value["future_extra"] = "保留未来原始证明"
    for conclusion in saved["conclusions"]:
        for value in conclusion["inputs"]:
            value["future_extra"] = "保留未来原始证明"
    result = validate_analysis_interpretations(snapshot, docs)
    assert result["source_only_fields"] == ["financial_interpretation"]


def test_source_only_financial_evidence_still_matches_input_value_unit_and_page(tmp_path):
    snapshot, docs = financial_snapshot(tmp_path)
    saved = snapshot["financial_interpretation"]
    saved["rules_sha256"] = "a" * 64
    saved["conclusions"][0]["evidence"][0]["physical_page"] = 999
    with pytest.raises(ValueError, match="物理页"):
        validate_analysis_interpretations(snapshot, docs)


def test_legacy_research_version_without_rule_hash_only_checks_sources(monkeypatch):
    snapshot, docs = research_snapshot()
    snapshot.pop("comprehensive_interpretation")
    snapshot["research_synthesis"].pop("rules_sha256")
    monkeypatch.setattr("viewpoint_archive.research_synthesis.build_research_synthesis",
                        lambda *args: pytest.fail("缺少旧规则指纹时不得重算"))
    result = validate_analysis_interpretations(snapshot, docs)
    assert result["source_only_fields"] == ["research_synthesis"]
    assert result["quotes_verified"]


@pytest.mark.parametrize("field,value", [("institution", "冒名机构"), ("title", "改写来源标题"),
                                        ("source_url", "https://example.com/unrelated"),
                                        ("published_at", "2020-01-01")])
def test_source_identity_stays_bound_even_under_old_rules(field, value):
    snapshot, docs = research_snapshot()
    snapshot.pop("comprehensive_interpretation")
    saved = snapshot["research_synthesis"]
    saved["rules_sha256"] = "a" * 64
    saved["reports"][0][field] = value
    with pytest.raises(ValueError, match="身份摘要"):
        validate_analysis_interpretations(snapshot, docs)


def test_forged_quote_is_rejected_even_if_rule_version_has_changed():
    snapshot, docs = research_snapshot()
    snapshot.pop("comprehensive_interpretation")
    saved = snapshot["research_synthesis"]
    saved["version"] = "legacy-rule"
    saved["observations"][0]["quote"]["text"] = "伪造的引文"
    with pytest.raises(ValueError, match="引用"):
        validate_analysis_interpretations(snapshot, docs)


def test_native_display_locator_is_verified_even_under_older_rule_hash():
    snapshot, docs = research_snapshot()
    snapshot.pop("comprehensive_interpretation")
    saved = snapshot["research_synthesis"]
    saved["rules_sha256"] = "a" * 64
    saved["observations"][0]["quote"]["location"] = {"worksheet": "伪造工作表"}
    with pytest.raises(ValueError, match="展示位置"):
        validate_analysis_interpretations(snapshot, docs)


def test_old_comprehensive_rule_does_not_recompute_but_still_checks_fingerprints(monkeypatch):
    snapshot, docs = research_snapshot()
    snapshot.pop("research_synthesis")
    saved = snapshot["comprehensive_interpretation"]
    saved["rules_sha256"] = "a" * 64
    monkeypatch.setattr("viewpoint_archive.comprehensive_interpretation.build_comprehensive_interpretation",
                        lambda *args: pytest.fail("旧综合规则不得重算"))
    assert validate_analysis_interpretations(snapshot, docs)["source_only_fields"] == ["comprehensive_interpretation"]
    saved["conclusions"][0]["evidence"][0]["quote"]["source_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="指纹|引用"):
        validate_analysis_interpretations(snapshot, docs)


def test_current_comprehensive_cannot_rebuild_from_independently_changed_cross_status():
    snapshot, docs = research_snapshot()
    snapshot.pop("research_synthesis")
    snapshot["cross_validation"]["rows"][0]["status"] = "conflict"
    snapshot["cross_validation"]["rows"][0]["component_status"] = "conflict"
    snapshot["comprehensive_interpretation"] = build_comprehensive_interpretation(snapshot, docs)
    with pytest.raises(ValueError, match="原证据评价"):
        validate_analysis_interpretations(snapshot, docs)


def test_altered_frozen_text_and_unknown_document_identity_are_rejected():
    snapshot, docs = research_snapshot()
    a = docs["a"]
    docs["a"] = a.model_copy(update={"text_sha256": "f" * 64})
    with pytest.raises(ValueError, match="冻结文本"):
        validate_analysis_interpretations(snapshot, docs)
    snapshot, docs = research_snapshot()
    docs["unknown-id"] = docs.pop("a")
    with pytest.raises(ValueError, match="身份"):
        validate_analysis_interpretations(snapshot, docs)


def test_old_archives_with_no_new_fields_remain_compatible():
    assert validate_analysis_interpretations({}, {})["checked_fields"] == []
