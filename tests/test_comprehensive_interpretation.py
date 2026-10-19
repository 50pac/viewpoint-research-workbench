import copy
import hashlib
import json
from datetime import date

import pytest
from test_financial_dimensions import report as financial_report

from viewpoint_archive.comprehensive_interpretation import build_comprehensive_interpretation
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest
from viewpoint_archive.financial_interpretation import build_financial_interpretation
from viewpoint_archive.research_synthesis import build_research_synthesis


def doc(identifier, text, *, institution="甲机构", published="2026-04-01", company="样本公司", kind="report", conflict=False):
    pages = [Page(number=1, text=text, status="text")]
    return Document(id=identifier, sha256=hashlib.sha256(identifier.encode()).hexdigest(),
        text_sha256=text_digest(pages), meta=DocumentMeta(company=company, institution=institution,
        title=institution + "研究资料", kind=kind, published_at=date.fromisoformat(published) if published else None,
        date_conflict=conflict, source_url="https://example.com/original/" + identifier),
        pages=pages, acquired_at="2026-10-19", parser="synthetic")


def quote(source):
    return {"document_id": source.id, "page": 1, "text": source.pages[0].text,
        "start": 0, "end": len(source.pages[0].text), "source_sha256": source.sha256,
        "text_sha256": source.text_sha256}


def setup(*, remaining=False, before=False, kind="fact", status="consistent", period="2025"):
    a = doc("a", "公司2025年营业收入为100亿元。", published="2026-02-01" if before else "2026-04-01")
    f = doc("filing", "本公司2025年营业收入为100亿元。", institution="上市公司", published="2026-03-01", kind="disclosure")
    point = {"statement": a.pages[0].text, "verified_quote": quote(a),
             "claim": {"kind": kind, "metric": "营业收入", "period": period, "measure": "amount"}}
    row = {"finding_id": "f1", "side": "new", "status": "insufficient" if remaining else status,
        "component_status": "consistent" if remaining else status, "statement": a.pages[0].text,
        "conclusion": "原格数值已经核验。", "fact_ids": ["bound-fact"], "citations": [quote(f)],
        "remaining": ["经营原因仍缺量化证据"] if remaining else [], "report_cutoff": str(a.meta.published_at)}
    fact = {"id": "bound-fact", "document_id": f.id, "available_before": [a.id],
        "proof_kind": "native_bound_value", "value": "10000000000", "key": {
        "metric": "revenue", "period": "2025FY", "company": "样本公司", "scope": "consolidated",
        "nature": "actual", "pdf_sha256": f.sha256, "unit": "CNY"},
        "source_pieces": [{"role": "value", "physical_page": 1, "exact_text": "10000000000"}]}
    snapshot = {"findings": [{"id": "f1", "new": point, "evidence": []}],
        "cross_validation": {"rows": [row]}, "fact_registry": {"facts": [fact]}}
    return snapshot, {a.id: a, f.id: f}


def test_bounded_supported_fact_has_operating_variables_sources_and_no_input_mutation():
    snapshot, docs = setup()
    before = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    result = build_comprehensive_interpretation(snapshot, docs)
    assert before == json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    assert len(result["conclusions"]) == 1 and not result["gaps"]
    row = result["conclusions"][0]
    assert row["category"] == "verified_fact" and row["period"] == "2025年全年"
    assert "事实基础" in row["business_meaning"] and "支撑" in row["conclusion"]
    assert row["assessments"][0]["verdict"] == "supported"
    assert row["verification_variables"] and all(e["source_url"] for e in row["evidence"])
    assert result["project_model_calls"] == 0


def test_supported_level_with_unproven_cause_is_partial_not_certified():
    snapshot, docs = setup(remaining=True)
    row = build_comprehensive_interpretation(snapshot, docs)["conclusions"][0]
    assert "部分支撑" in row["conclusion"]
    assert row["assessments"][0]["verdict"] == "partial"
    assert "经营原因仍缺量化证据" in row["assessments"][0]["conclusion"]


@pytest.mark.parametrize("field,value", [("published_at", None), ("date_conflict", True)])
def test_report_missing_or_conflicting_date_blocks_historical_decision(field, value):
    snapshot, docs = setup()
    a = docs["a"]
    docs["a"] = a.model_copy(update={"meta": a.meta.model_copy(update={field: value})})
    snapshot["cross_validation"]["rows"][0]["report_cutoff"] = None
    result = build_comprehensive_interpretation(snapshot, docs)
    assert not result["conclusions"] and result["gaps"]


@pytest.mark.parametrize("published", ["2026-04-01", "2026-05-01"])
def test_same_day_or_later_financial_source_cannot_explain_earlier_report(published):
    snapshot, docs = setup()
    source = docs["filing"]
    docs["filing"] = source.model_copy(update={"meta": source.meta.model_copy(update={"published_at": date.fromisoformat(published)})})
    result = build_comprehensive_interpretation(snapshot, docs)
    assert not result["conclusions"] and "发表日前" in result["gaps"][0]["reason"]


def test_actual_facts_do_not_certify_forecast_realization_even_if_status_consistent():
    snapshot, docs = setup(kind="forecast", period="2026")
    row = build_comprehensive_interpretation(snapshot, docs)["conclusions"][0]
    assert row["assessments"][0]["verdict"] == "historical_support_only"
    assert "未来" in row["business_meaning"]
    assert not any("fact_id" in evidence for evidence in row["evidence"])


def test_majority_agreement_cannot_erase_one_well_located_conflict():
    snapshot, docs = setup()
    a = docs["a"]
    for identifier, institution, status in (("b", "乙机构", "conflict"), ("c", "丙机构", "consistent")):
        source = doc(identifier, "公司2025年营业收入为120亿元。", institution=institution)
        docs[identifier] = source
        point = copy.deepcopy(snapshot["findings"][0]["new"])
        point.update(statement=source.pages[0].text, verified_quote=quote(source))
        snapshot["findings"].append({"id": identifier, "new": point, "evidence": []})
        row = copy.deepcopy(snapshot["cross_validation"]["rows"][0])
        row.update(finding_id=identifier, status=status, component_status=status)
        snapshot["cross_validation"]["rows"].append(row)
        snapshot["fact_registry"]["facts"][0]["available_before"].append(identifier)
    result = build_comprehensive_interpretation(snapshot, docs)
    row = result["conclusions"][0]
    assert len(row["assessments"]) == 3
    assert "乙机构" in row["conclusion"] and "冲突" in row["conclusion"]
    assert {a["verdict"] for a in row["assessments"]} == {"supported", "conflict"}
    assert a.id in row["source_ids"]


def test_supporting_detail_conflict_does_not_invalidate_whole_claim():
    snapshot, docs = setup(status="conflict")
    snapshot["findings"][0]["evidence"] = [{"side": "new", "conflict_scope": "supporting_detail"}]
    row = build_comprehensive_interpretation(snapshot, docs)["conclusions"][0]
    assert row["assessments"][0]["verdict"] == "partial"
    assert "整项核心观点" in row["assessments"][0]["conclusion"]


def test_wrong_company_source_and_tampered_quotes_never_create_support():
    snapshot, docs = setup()
    source = docs["filing"]
    docs["filing"] = source.model_copy(update={"meta": source.meta.model_copy(update={"company": "另一家公司"})})
    assert not build_comprehensive_interpretation(snapshot, docs)["conclusions"]
    snapshot, docs = setup()
    snapshot["findings"][0]["new"]["verified_quote"]["text"] = "伪造原文"
    assert not build_comprehensive_interpretation(snapshot, docs)["conclusions"]


def test_same_topic_different_period_is_not_combined():
    snapshot, docs = setup()
    b = doc("b", "公司2024年营业收入为90亿元。", institution="乙机构")
    docs[b.id] = b
    point = {"statement": b.pages[0].text, "verified_quote": quote(b),
        "claim": {"kind": "fact", "metric": "营业收入", "period": "2024"}}
    old = doc("old-filing", "公司2024年营业收入为90亿元。", institution="上市公司", published="2025-03-01", kind="disclosure")
    docs[old.id] = old
    snapshot["findings"].append({"id": "b", "new": point})
    row = copy.deepcopy(snapshot["cross_validation"]["rows"][0])
    row.update(finding_id="b", fact_ids=[], citations=[quote(old)])
    snapshot["cross_validation"]["rows"].append(row)
    result = build_comprehensive_interpretation(snapshot, docs)
    assert len(result["conclusions"]) == 2
    assert {r["period"] for r in result["conclusions"]} == {"2024年全年", "2025年全年"}


def test_fact_period_mismatch_is_not_used_when_no_independent_citation_exists():
    snapshot, docs = setup()
    snapshot["cross_validation"]["rows"][0]["citations"] = []
    snapshot["fact_registry"]["facts"][0]["key"]["period"] = "2024FY"
    assert not build_comprehensive_interpretation(snapshot, docs)["conclusions"]


def test_repeated_insufficient_items_are_grouped_without_placeholder_conclusions():
    snapshot, docs = setup(before=True)
    snapshot["cross_validation"]["rows"] *= 4
    result = build_comprehensive_interpretation(snapshot, docs)
    assert not result["conclusions"] and len(result["gaps"]) == 1
    assert len(result["gaps"][0]["affected_findings"]) == 4


def test_financial_context_requires_same_period_and_available_source(tmp_path):
    snapshot, docs = setup()
    financial = financial_report(tmp_path)
    source = docs["filing"]
    # A synthetic original carries the same dimensions fingerprint and period.
    docs["filing"] = source.model_copy(update={"sha256": financial.pdf_sha256})
    for citation in snapshot["cross_validation"]["rows"][0]["citations"]:
        citation["source_sha256"] = financial.pdf_sha256
    snapshot["fact_registry"]["facts"][0]["key"]["pdf_sha256"] = financial.pdf_sha256
    snapshot["financial_interpretation"] = build_financial_interpretation({"reports": [{
        "document_id": "filing", "filing_id": financial.filing_id, "source_sha256": financial.pdf_sha256,
        "dimensions": financial.model_dump(mode="json")} ]})
    row = build_comprehensive_interpretation(snapshot, docs)["conclusions"][0]
    assert row["financial_context"] and "财报关系补充" in row["business_meaning"]
    assert row["financial_context"][0]["eligible_report_ids"] == ["a"]
    snapshot["cross_validation"]["rows"][0]["claim_period"] = "2024"
    assert not build_comprehensive_interpretation(snapshot, docs)["conclusions"]


def test_explicit_quarter_citation_cannot_certify_whole_year():
    snapshot, docs = setup()
    early = doc("q3", "公司2025年前三季度营业收入为80亿元。", institution="上市公司", published="2025-10-30", kind="disclosure")
    docs[early.id] = early
    snapshot["cross_validation"]["rows"][0].update(fact_ids=[], citations=[quote(early)])
    assert not build_comprehensive_interpretation(snapshot, docs)["conclusions"]


def test_future_full_year_is_not_actual_even_when_extraction_calls_it_fact():
    snapshot, docs = setup(kind="fact", period="2027")
    row = build_comprehensive_interpretation(snapshot, docs)["conclusions"][0]
    assert row["assessments"][0]["verdict"] == "historical_support_only"


def test_two_brokers_forecast_difference_is_reported_as_writing_not_actual_fact():
    a = doc("a", "预计2026年营业收入110亿元。")
    b = doc("b", "预计2026年营业收入130亿元。", institution="乙机构")
    snapshot = {"research_synthesis": {"disagreements": [{"id": "forecast-range", "nature": "forecast",
        "topic": "营业收入", "period": "2026FY", "institutions": ["甲机构", "乙机构"],
        "conclusion": "两家机构列示收入预测110至130亿元。", "observations": [
        {"document_id": a.id, "institution": "甲机构", "quote": quote(a)},
        {"document_id": b.id, "institution": "乙机构", "quote": quote(b)}]}]}}
    row = build_comprehensive_interpretation(snapshot, {"a": a, "b": b})["conclusions"][0]
    assert row["category"] == "verified_fact" and row["status"] == "reported_difference"
    assert "不能裁定哪家会实现" in row["conclusion"]
    assert "多数意见" in row["business_meaning"] and row["verification_variables"]
    snapshot["research_synthesis"]["disagreements"][0]["observations"][1]["quote"]["text"] = "伪造预测"
    assert not build_comprehensive_interpretation(snapshot, {"a": a, "b": b})["conclusions"]


def test_actual_institution_difference_connects_to_the_bounded_evidence_decision():
    snapshot, docs = setup()
    b = doc("b", "公司2025年营业收入为120亿元。", institution="乙机构")
    docs[b.id] = b
    snapshot["research_synthesis"] = {"disagreements": [{"id": "actual-range", "nature": "actual",
        "classification": "disagreements", "topic": "营业收入", "period": "2025FY",
        "institutions": ["甲机构", "乙机构"], "source_ids": ["a", "b"],
        "conclusion": "两家机构对同期间收入列示100和120亿元，存在数值差异。", "observations": [
        {"document_id": "a", "institution": "甲机构", "quote": quote(docs["a"])},
        {"document_id": "b", "institution": "乙机构", "quote": quote(b)}]}]}
    result = build_comprehensive_interpretation(snapshot, docs)
    assert len(result["conclusions"]) == 1
    assert result["conclusions"][0]["institution_comparison"]["classification"] == "disagreements"
    assert "机构原文对照" in result["conclusions"][0]["business_meaning"]
    assert any(e["document_id"] == "b" for e in result["conclusions"][0]["evidence"])
    snapshot["cross_validation"]["rows"] = []
    separate = build_comprehensive_interpretation(snapshot, docs)["conclusions"][0]
    assert separate["status"] == "reported_difference"
    assert "依据尚不足" in separate["conclusion"]


def test_real_synthesis_quote_shape_with_display_location_keeps_broker_forecast_decisions():
    a = doc("a", "预计2026年营业收入110亿元。")
    b = doc("b", "预计2026年营业收入130亿元。", institution="乙机构")
    points = []
    for source, amount in ((a, "110"), (b, "130")):
        points.append({"id": source.id, "topic": "营业收入", "statement": source.pages[0].text,
            "verified_quote": quote(source), "claim": {"kind": "forecast", "metric": "营业收入",
            "raw_metric": "营业收入", "subject": "公司整体", "period": "2026", "measure": "amount"},
            "quantity": {"company": "样本公司", "metric": "营业收入", "period": "2026",
            "period_type": "annual", "scope": "公司整体", "basis": "unadjusted",
            "nature": "forecast", "unit": "亿元", "value": amount}})
    snapshot = {"findings": [{"id": str(i), "new": point} for i, point in enumerate(points)]}
    docs = {"a": a, "b": b}
    snapshot["research_synthesis"] = build_research_synthesis(snapshot, docs)
    assert len(snapshot["research_synthesis"]["disagreements"]) == 1
    source_quote = snapshot["research_synthesis"]["disagreements"][0]["observations"][0]["quote"]
    assert source_quote["location"] == {}
    result = build_comprehensive_interpretation(snapshot, docs)
    assert len(result["conclusions"]) == 1
    assert "不能裁定哪家会实现" in result["conclusions"][0]["conclusion"]
    source_quote["location"] = {"worksheet": "伪造位置", "cell": "A1"}
    assert not build_comprehensive_interpretation(snapshot, docs)["conclusions"]


@pytest.mark.parametrize("field,value", [("start", 1), ("source_sha256", "b" * 64), ("text_sha256", "c" * 64)])
def test_display_location_projection_does_not_bypass_quote_proofs(field, value):
    snapshot, docs = setup()
    source = snapshot["findings"][0]["new"]["verified_quote"]
    source["location"] = {}
    source[field] = value
    assert not build_comprehensive_interpretation(snapshot, docs)["conclusions"]


def test_archived_full_quotes_work_read_only_without_live_docs():
    snapshot, docs = setup()
    snapshot["sources"] = [{"document_id": d.id, "sha256": d.sha256, **d.meta.model_dump(mode="json")} for d in docs.values()]
    result = build_comprehensive_interpretation(snapshot)
    assert result["conclusions"]
    assert result["conclusions"][0]["evidence"][0]["verification"] == "archived_verified_quote"


def test_parent_scope_fact_is_not_substituted_for_company_consolidated_claim():
    snapshot, docs = setup()
    snapshot["cross_validation"]["rows"][0]["citations"] = []
    snapshot["fact_registry"]["facts"][0]["key"]["scope"] = "parent"
    assert not build_comprehensive_interpretation(snapshot, docs)["conclusions"]


def test_empty_input_does_not_manufacture_research_conclusions():
    result = build_comprehensive_interpretation({})
    assert result["conclusions"] == [] and result["gaps"] == []
