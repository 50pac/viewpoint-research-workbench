"""Industry N/A stays separate from immutable financial values and real gaps."""
import copy
import json
from types import SimpleNamespace

import pytest
from test_financial_applicability import bank_document
from test_financial_applicability import document as method_document
from test_report_exports import report_fixture

from viewpoint_archive.analysis_workflow import (
    _financial_document,
    financial_analysis,
    project_financial_dimensions,
    verify_business_segment_proofs,
)
from viewpoint_archive.financial_applicability import (
    BANK_NOT_APPLICABLE_DIMENSIONS,
    _digest,
    build_financial_profile,
)
from viewpoint_archive.reading_brief import build_reading_brief
from viewpoint_archive.report_exports import export_report, report_rows
from viewpoint_archive.report_presentation import build_report_model


def bank_report():
    doc = bank_document()
    active = ["liabilities_assets", "balance_identity", "roe_simple_average", "roa_simple_average",
              "nonrecurring_parent_profit", "recurring_parent_profit_share"]
    dimensions = [{"key": key, "name": key, "status": "needs_evidence", "conclusion": "暂不能计算：缺少工业原格。",
                   "gaps": ["缺少工业原格"]} for key in sorted(BANK_NOT_APPLICABLE_DIMENSIONS)]
    dimensions.extend({"key": key, "name": key, "status": "calculated", "conclusion": "按原格计算的财务关系。"} for key in active)
    dimensions[len(BANK_NOT_APPLICABLE_DIMENSIONS) + 1].update(status="needs_evidence", conclusion="暂不能计算：缺少本期合并负债合计。", gaps=["缺少本期合并负债合计"])
    return doc, {"document_id": doc.id, "source_sha256": doc.sha256, "filing_id": "600001-2024FY",
        "analysis_profile": build_financial_profile(doc), "dimensions": {"pdf_sha256": doc.sha256,
            "values": [], "dimensions": dimensions}, "issues": [], "analysis": {}, "notes": {}, "reading": {}}


def sample_snapshot():
    doc, raw = bank_report()
    sample = report_fixture("financial")
    sample["source_ids"] = [doc.id]
    sample["sources"] = {doc.id: {**doc.meta.model_dump(mode="json"), "sha256": doc.sha256, "format": "pdf"}}
    sample["analysis_spec"]["financial_document_ids"] = [doc.id]
    cards = [{"id": "dimension-" + doc.id + "-" + row["key"], "title": row["name"],
              "document_id": doc.id, "fact_type": "financial_level", "category": "possible_change",
              "status": row["status"], "conclusion": row["conclusion"]} for row in raw["dimensions"]["dimensions"]]
    cards.extend({"id": "financial-insight-" + key, "title": key, "document_id": doc.id,
        "category": "confirmed_change", "conclusion": "工业现金支持比例100%。"}
        for key in ("cash_parent_profit_multiple", "cash_revenue_ratio"))
    sample["financial_result"] = {"reports": [raw], "conclusions": cards, "issues": []}
    sample["financial_interpretation"] = {"conclusions": [{"id": "cash-conflict", "title": "现金变动勾稽",
        "status": "conflict", "category": "conflict", "document_id": doc.id,
        "conclusion": "现金流四项合计100元，净增加额120元，仍有20元差异。", "business_meaning": "真实现金勾稽冲突仍需核清。"}]}
    return doc, raw, sample


def test_bank_dimension_projection_keeps_raw_19_and_the_real_applicable_gap():
    _, raw = bank_report()
    before = copy.deepcopy(raw)
    view = project_financial_dimensions(raw)
    assert len(view["dimensions"]) == 6 and len(view["not_applicable"]) == 13
    assert sum(row["status"] == "needs_evidence" for row in view["dimensions"]) == 1
    assert all(row["status"] == "not_applicable" and row["missing_evidence"] == [] for row in view["not_applicable"])
    assert raw == before and len(raw["dimensions"]["dimensions"]) == 19


def test_bank_report_and_reading_keep_true_gap_conflict_without_industrial_missing_counts():
    _, raw, sample = sample_snapshot()
    before = copy.deepcopy(sample)
    rows = report_rows(sample)
    dimensions = [row for row in rows if row["模块"] == "财务维度"]
    assert len(dimensions) == 6
    assert not any("工业原格" in row["结论与原文"] or "工业现金支持" in row["结论与原文"] for row in rows)
    model = build_report_model(sample)
    brief = build_reading_brief(model)
    assert any("20元差异" in row["text"] for row in brief["risks"])
    assert any("本期合并负债合计" in row["text"] for row in brief["risks"])
    assert not any("工业原格" in row["text"] for row in brief["risks"])
    assert not any(row.get("category") == "not_applicable" for row in model["editorial"]["core_findings"])
    assert any("行业适用性" in line and "不计为缺证" in line for line in model["metadata"])
    assert json.loads(export_report(sample, "json")) == before
    assert sample == before and len(raw["dimensions"]["dimensions"]) == 19


@pytest.mark.parametrize("profile", [None, {"kind": "bank", "company": "某银行"}])
def test_legacy_without_verified_profile_keeps_original_projection(profile):
    _, raw, sample = sample_snapshot()
    if profile is None:
        raw.pop("analysis_profile")
    else:
        raw["analysis_profile"] = profile
    assert len(project_financial_dimensions(raw)["dimensions"]) == 19
    assert len([r for r in report_rows(sample) if r["模块"] == "财务维度"]) == 19


def test_source_profile_hook_uses_original_short_name_instead_of_task_full_name(tmp_path, monkeypatch):
    doc = bank_document()
    original = doc.model_copy(update={"meta": doc.meta.model_copy(update={"company": "样本银行"})})
    archive = SimpleNamespace(root=tmp_path, financial_config=None, documents=lambda **kw: [original],
                              reading_record=lambda key: None)
    monkeypatch.setattr("viewpoint_archive.materials.source_path", lambda *args: tmp_path / "source.txt")
    result = _financial_document(archive, doc, {"company": {"name": doc.meta.company}}, lambda: None)
    assert result["analysis_profile"] == build_financial_profile(original)
    assert result["analysis_profile"] != build_financial_profile(doc)
    snapshot = {"financial_result": {"reports": [result]}}
    assert verify_business_segment_proofs(archive, snapshot, {doc.id: doc}) == 0


def test_profile_replay_rejects_self_consistent_hash_with_forged_original_page():
    doc, raw = bank_report()
    archive = SimpleNamespace(documents=lambda **kw: [doc])
    forged = copy.deepcopy(raw)
    forged["analysis_profile"]["evidence"][0]["physical_page"] = 99
    profile = forged["analysis_profile"]
    profile["profile_sha256"] = _digest({k: v for k, v in profile.items() if k != "profile_sha256"})
    with pytest.raises(ValueError, match="行业适用性"):
        verify_business_segment_proofs(archive, {"financial_result": {"reports": [forged]}}, {doc.id: doc})
    legacy = copy.deepcopy(raw)
    legacy.pop("analysis_profile")
    assert verify_business_segment_proofs(archive, {"financial_result": {"reports": [legacy]}}, {doc.id: doc}) == 0


def test_profile_history_replays_saved_source_witnesses_after_classifier_changes(monkeypatch):
    from viewpoint_archive.financial_applicability import unknown_profile
    doc, raw = bank_report()
    archive = SimpleNamespace(documents=lambda **kw: [doc])
    # Replaying an old bank must not rediscover, reorder or strengthen evidence.
    monkeypatch.setattr("viewpoint_archive.financial_applicability.build_financial_profile",
                        lambda document: (_ for _ in ()).throw(AssertionError("new classifier must not run")))
    assert verify_business_segment_proofs(archive, {"financial_result": {"reports": [raw]}}, {doc.id: doc}) == 0
    old_unknown = copy.deepcopy(raw)
    old_unknown["analysis_profile"] = unknown_profile()
    before = copy.deepcopy(old_unknown)
    assert verify_business_segment_proofs(archive, {"financial_result": {"reports": [old_unknown]}}, {doc.id: doc}) == 0
    assert old_unknown == before and len(project_financial_dimensions(old_unknown)["dimensions"]) == 19


@pytest.mark.parametrize("pages,company", [
    (["样本银行股份有限公司\n合并资产负债表\n发放贷款及垫款 200",
      "合并资产负债表（续）\n吸收存款 300"], "样本银行股份有限公司"),
    (["合并资产负债表\n发放贷款和垫款 200\n吸收存款 300",
      "合并利润表\n净利息收入 100\n手续费及佣金净收入 20"], "金融样本股份有限公司"),
])
def test_fixed_profile_replay_supports_continuation_and_bank_income_corroboration(pages, company):
    doc = method_document(pages, company=company)
    raw = {"document_id": doc.id, "source_sha256": doc.sha256, "analysis_profile": build_financial_profile(doc)}
    assert raw["analysis_profile"]["kind"] == "bank"
    archive = SimpleNamespace(documents=lambda **kw: [doc])
    assert verify_business_segment_proofs(archive, {"financial_result": {"reports": [raw]}}, {doc.id: doc}) == 0


def test_new_workflow_cards_filter_industrial_angles_without_changing_frozen_dimensions(tmp_path, monkeypatch):
    doc, raw = bank_report()
    raw["analysis"] = {"comparisons": [], "insights": [{"key": key, "name": key, "status": "calculated",
        "signal": "changed", "conclusion": "工业现金支持100%。", "business_meaning": "工业现金质量。",
        "inputs": [], "calculations": [], "limitations": []}
        for key in ("cash_parent_profit_multiple", "cash_revenue_ratio")]}
    before = copy.deepcopy(raw["dimensions"])
    monkeypatch.setattr("viewpoint_archive.analysis_workflow._financial_document", lambda *args: copy.deepcopy(raw))
    archive = SimpleNamespace(root=tmp_path, _save=lambda row: None)
    snapshot = {"stages": {}, "errors": [], "limitations": []}
    spec = {"financial_document_ids": [doc.id], "report_document_ids": [], "cutoff": "2026-01-01",
            "company": {"name": doc.meta.company}}
    financial_analysis(archive, snapshot, spec, {doc.id: doc}, lambda: None)
    result = snapshot["financial_result"]
    assert len(result["conclusions"]) == 6
    assert {r["dimension_key"] for r in result["conclusions"]}.isdisjoint(BANK_NOT_APPLICABLE_DIMENSIONS)
    assert result["reports"][0]["dimensions"] == before


def test_financial_ui_separates_13_na_from_applicable_dimensions():
    from streamlit.testing.v1 import AppTest
    _, _, sample = sample_snapshot()
    script = ("import json\nfrom viewpoint_archive.workflow_page import _financial_results\n"
        + "snapshot=json.loads(" + repr(json.dumps(sample, ensure_ascii=True)) + ")\n"
        + "_financial_results(snapshot['financial_result'],'bank-test',snapshot=snapshot)\n")
    app = AppTest.from_string(script, default_timeout=30).run()
    assert not app.exception
    captions = " ".join(item.value for item in app.caption)
    assert "6项适用维度" in captions and "13项工业维度不适用" in captions
    assert "工业现金支持" not in " ".join(item.value for item in app.markdown)
