import copy
import hashlib
from datetime import date

import pytest

from viewpoint_archive.analysis_workflow import cross_validation, finalize_single
from viewpoint_archive.comprehensive_interpretation import build_comprehensive_interpretation
from viewpoint_archive.conclusion_groups import classify_finding, group_results
from viewpoint_archive.domain import Document, DocumentMeta, Page, Quote, text_digest, verify_quote
from viewpoint_archive.report_presentation import build_report_model
from viewpoint_archive.research_source_identity import (
    SCHEMA,
    build_source_identity_review,
    identity_notices,
    restrict_research_findings,
    validate_source_identity_review,
)
from viewpoint_archive.research_synthesis import build_research_synthesis


def document(identifier="a", *, header="银行点评 P 农业银行 2026 年中报点评：县域业务改善",
             kind="report", company="招商银行股份有限公司", institution="甲机构"):
    pages = [Page(number=1, text="招商银行(600036) 2026年中报点评：经营分析。", status="text"),
             Page(number=2, text=header + "\n公司2025年营业收入为100亿元。", status="text")]
    return Document(id=identifier, sha256=hashlib.sha256(identifier.encode()).hexdigest(),
        text_sha256=text_digest(pages), pages=pages, parser="synthetic", acquired_at="2026-10-21",
        meta=DocumentMeta(company=company, institution=institution, title="招商银行2026年中报点评",
            kind=kind, published_at=date(2026, 9, 22)))


def point(doc, *, page=2, value="100", forecast=False):
    text = "公司2025年营业收入为100亿元。" if page == 2 else "招商银行(600036)"
    quote = verify_quote(Quote(document_id=doc.id, page=page, text=text), {doc.id: doc}).model_dump(mode="json")
    return {"id": "v1", "topic": "营业收入", "statement": text, "stance": "未单独判断", "rationale": "",
        "quote": {k: quote[k] for k in Quote.model_fields}, "verified_quote": quote,
        "claim": {"kind": "forecast" if forecast else "fact", "subject": "公司整体", "metric": "营业收入",
            "raw_metric": "营业收入", "period": "2025", "measure": "amount"},
        "quantity": {"company": doc.meta.company, "metric": "营业收入", "period": "2025", "period_type": "annual",
            "scope": "公司整体", "basis": "unadjusted", "nature": "forecast" if forecast else "actual",
            "unit": "亿元", "value": value}}


def snapshot(*docs):
    result = {"findings": [{"id": f"f{i}", "kind": "single", "old": None, "new": point(doc),
        "quotes": [point(doc)["verified_quote"]], "evidence": [{"side": "new", "status": "supports",
            "explanation": "本期金额获单项支持。", "citations": [], "follow_up": []}]}
        for i, doc in enumerate(docs)]}
    result["research_source_identity_review"] = build_source_identity_review({doc.id: doc for doc in docs})
    return result


@pytest.mark.parametrize("header", [
    "银行点评 P 农业银行 2026 年中报点评：县域业务改善",
    "银行点评\nP3\n农业银行\n2026 年中报点评：县域业务改善",
    "公司研究 P2 农业银行（601288.SH）2025年年报点评：业务改善",
])
def test_explicit_leading_other_company_title_retains_exact_page_proof(header):
    doc = document(header=header)
    review = build_source_identity_review({doc.id: doc})
    risk = review["reports"][0]["anomalies"][0]
    assert risk["printed_company"] == "农业银行" and risk["page"] == 2
    assert risk["quote"]["source_sha256"] == doc.sha256
    assert risk["quote"]["text_sha256"] == doc.text_sha256
    assert doc.pages[1].text[risk["quote"]["start"]:risk["quote"]["end"]] == risk["quote"]["text"]
    assert risk["page_text_sha256"] == hashlib.sha256(doc.pages[1].text.encode()).hexdigest()
    assert validate_source_identity_review({"research_source_identity_review": review}, {doc.id: doc}) == review


@pytest.mark.parametrize("header", [
    "相关研究：农业银行2026年中报点评：经营分析",
    "历史研报\n农业银行2025年年报点评：经营分析",
    "资料来源：农业银行2026年中报点评：经营分析",
    "同业比较：农业银行2026年中报点评：经营分析",
    "公司经营情况。我们比较了农业银行2026年中报点评：经营分析",
    "农业银行的同行经营数据，仅供横向参照。",
    "招商银行2024年年报点评：跨年材料标题",
    "银行点评P3招商银行2025年年报点评：同公司旧报告标题",
    "表3：招商银行与农业银行的营业收入对比",
    "银行点评 P2 银行业2026年中报点评：规模增长稳定",
    "银行点评 P2 行业2026年中报点评：规模增长稳定",
    "农业银行2026年中报点评显示同业收入改善，本公司仍待验证。",
    "农业银行2026年中报点评 显示同业收入改善，本公司仍待验证。",
    "行业研究P2化工2026年中报点评：景气改善",
])
def test_related_research_prose_peer_mentions_and_other_year_same_company_are_not_header_conflicts(header):
    doc = document(header=header)
    assert not build_source_identity_review({doc.id: doc})["reports"][0]["anomalies"]


def test_financial_filings_are_not_subject_to_broker_header_rules():
    doc = document(kind="disclosure")
    assert build_source_identity_review({doc.id: doc})["reports"] == []


def test_unconfirmed_cover_does_not_assign_a_foreign_title_to_target():
    doc = document(company="另一目标公司")
    report = build_source_identity_review({doc.id: doc})["reports"][0]
    assert not report["cover_target_confirmed"] and not report["anomalies"]


def test_absent_optional_review_preserves_legacy_findings_and_classification():
    doc = document()
    value = snapshot(doc)
    value.pop("research_source_identity_review")
    before = copy.deepcopy(value)
    restrict_research_findings(value)
    assert value == before
    assert validate_source_identity_review(value, {}) is None


def test_bad_page_viewpoint_is_retained_but_cannot_be_recognized_as_fact_after_finalization():
    doc = document()
    value = snapshot(doc)
    original = copy.deepcopy(value["findings"][0]["new"])
    first = copy.deepcopy(value["findings"][0])
    first.update(id="cover", new=point(doc, page=1), evidence=[{"side": "new", "status": "supports", "citations": []}])
    value["findings"].append(first)
    value["single_report_result"] = {}
    restrict_research_findings(value)
    finalize_single(value)
    affected, cover = value["findings"]
    assert affected["new"] == original and affected["evidence"][0]["status"] == "insufficient"
    assert affected["category"] == "possible_judgment" and cover["category"] == "verified_fact"
    assert affected["evidence"][0]["source_identity_original_assessment"]["status"] == "supports"
    assert classify_finding(affected)["category"] == "possible_change"
    before = copy.deepcopy(value)
    restrict_research_findings(value)
    assert value == before


def test_risky_page_institution_observations_survive_but_do_not_form_consensus_or_difference():
    a = document()
    b = document("b", header="银行点评 P 招商银行2026年中报点评：经营分析", institution="乙机构")
    value = snapshot(a, b)
    result = build_research_synthesis(value, {a.id: a, b.id: b})
    assert len([row for row in result["observations"] if row["finding_id"]]) == 2
    assert not result["consensus"] and not result["disagreements"]
    assert result["not_comparable"] and any("公司标题" in row["conclusion"] for row in result["not_comparable"])
    assert any(row.get("source_identity") for row in result["observations"])
    assert "numeric_range" not in result["not_comparable"][0]


def test_new_revision_moved_to_clean_page_does_not_keep_parent_identity_marker():
    doc = document()
    value = snapshot(doc)
    restrict_research_findings(value)
    finding = value["findings"][0]
    finding["new"] = point(doc, page=1)
    finding["evidence"] = [{"side": "new", "status": "supports", "citations": []}]
    value["single_report_result"] = {}
    restrict_research_findings(value)
    finalize_single(value)
    assert "source_identity" not in finding and finding["category"] == "verified_fact"


def test_forecast_rows_and_important_topics_cannot_bypass_page_restriction():
    doc = document()
    value = snapshot(doc)
    raw = {"year": "2025", "metric": "营业收入", "difference": "1", "status": "reported_comparison",
        "old": {"value": "99", "unit": "亿元", "quote": point(doc)["verified_quote"]},
        "new": {"value": "100", "unit": "亿元", "quote": point(doc)["verified_quote"]},
        "basis": "同期间原文列示值", "conclusion": "同年预测差异1亿元。", "candidates": {}}
    value["forecast_comparisons"] = [raw]
    topic = {**raw, "id": "rating", "metric": "investment_rating", "status": "reported_change", "scope": "原文评级"}
    value["critical_topic_review"] = {"topics": [{"key": "rating", "label": "投资评级", "comparisons": [topic]}]}
    before = copy.deepcopy(value)
    groups = group_results(value)
    assert not groups["confirmed_change"] and not groups["unchanged"]
    assert {row["type"] for row in groups["possible_change"]} >= {"forecast", "critical_topic"}
    assert value == before  # Original comparison proofs remain immutable.


def test_comprehensive_does_not_adjudicate_an_affected_page_even_with_external_support():
    from test_comprehensive_interpretation import setup
    value, docs = setup()
    old = docs["a"]
    doc = document("a", company="样本公司", header="公司点评 P 其他公司2026年中报点评：经营分析")
    pages = [doc.pages[0].model_copy(update={"text": "样本公司(600001)2026年中报点评"}), doc.pages[1]]
    doc = doc.model_copy(update={"pages": pages, "text_sha256": text_digest(pages),
                                "meta": old.meta})
    docs["a"] = doc
    value["findings"][0]["new"]["verified_quote"] = point(doc)["verified_quote"]
    value["research_source_identity_review"] = build_source_identity_review(docs)
    result = build_comprehensive_interpretation(value, docs)
    assert not result["conclusions"] and any("公司标题" in gap["reason"] for gap in result["gaps"])


@pytest.mark.parametrize("field", ["page_text_sha256", "printed_company", "quote"])
def test_changed_identity_proof_is_rejected_not_silently_rebuilt(field):
    doc = document()
    value = snapshot(doc)
    risk = value["research_source_identity_review"]["reports"][0]["anomalies"][0]
    if field == "quote":
        risk[field]["start"] += 1
    else:
        risk[field] = "altered"
    with pytest.raises(ValueError):
        validate_source_identity_review(value, {doc.id: doc})


def test_report_model_displays_plain_language_identity_notice_and_keeps_original_text():
    from test_report_exports import report_fixture
    value = report_fixture()
    doc = document()
    value["research_source_identity_review"] = build_source_identity_review({doc.id: doc})
    before = copy.deepcopy(value)
    notices = build_report_model(value)["notices"]
    assert any("物理第2页" in notice and "农业银行" in notice and "招商银行" in notice for notice in notices)
    assert any("原文与观点已保留" in notice for notice in notices)
    assert value == before and identity_notices(value)


@pytest.mark.parametrize("mutation", ["unknown_digest", "drop_report", "replace_selected", "duplicate_report"])
def test_unknown_rule_hash_or_missing_selected_report_cannot_bypass_identity_review(mutation):
    doc = document()
    value = snapshot(doc)
    value["analysis_spec"] = {"report_document_ids": [doc.id]}
    review = value["research_source_identity_review"]
    if mutation == "unknown_digest":
        review["rules_sha256"] = "0" * 64
        review["reports"][0]["anomalies"] = []
    elif mutation == "drop_report":
        review["reports"] = []
    elif mutation == "replace_selected":
        value["analysis_spec"]["report_document_ids"] = ["another-source"]
    else:
        review["reports"].append(copy.deepcopy(review["reports"][0]))
    with pytest.raises(ValueError):
        validate_source_identity_review(value, {doc.id: doc})


def test_cross_validation_respects_restricted_assessment_status():
    doc = document()
    value = snapshot(doc)
    restrict_research_findings(value)
    rows = cross_validation(value, {doc.id: doc})["rows"]
    assert rows[0]["status"] == "insufficient" and rows[0]["report_quote"] == point(doc)["verified_quote"]


def test_new_policy_cannot_drop_entire_review_but_old_v2_without_review_is_unchanged():
    doc = document()
    old = {"analysis_spec": {"report_document_ids": [doc.id]},
           "shared_fact_ledger": {"rules_version": "shared-evidence-rules-v2"}}
    assert validate_source_identity_review(old, {doc.id: doc}) is None
    new = copy.deepcopy(old)
    new["analysis_spec"]["research_source_identity_policy"] = SCHEMA
    with pytest.raises(ValueError, match="新任务缺少"):
        validate_source_identity_review(new, {doc.id: doc})


def test_unknown_requested_identity_policy_is_rejected_before_old_request_reuse():
    from types import SimpleNamespace

    from viewpoint_archive.analysis_workflow import normalize_spec
    with pytest.raises(ValueError, match="策略无法识别"):
        normalize_spec(SimpleNamespace(), {"research_source_identity_policy": "unknown"})


def test_shared_v3_final_guard_cannot_upgrade_bad_page_and_replays_deterministically():
    from viewpoint_archive.shared_evidence import attach_shared_evidence, verify_shared_evidence
    doc = document()
    value = snapshot(doc)
    attach_shared_evidence(value, {doc.id: doc})
    assert value["shared_fact_ledger"]["rules_version"] == "shared-evidence-rules-v3"
    assert value["findings"][0]["evidence"][0]["status"] == "insufficient"
    before = copy.deepcopy(value)
    verify_shared_evidence(value, {doc.id: doc})
    assert before == value
    value["findings"][0]["evidence"][0]["status"] = "supports"
    attach_shared_evidence(value, {doc.id: doc})
    assert value["findings"][0]["evidence"][0]["status"] == "insufficient"
