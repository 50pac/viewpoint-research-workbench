from copy import deepcopy
from datetime import date

import pytest
from test_critical_topics import document

from viewpoint_archive.fact_registry import attach_fact_checks, build_fact_registry, verify_fact_registry


def sample():
    research = document("research", "公司2025年实现营业收入3023.5亿/+5.7%。Q4毛利率同比-5.1pct至24.8%，受原材料上涨拖累。")
    filing = document("filing", "合并利润表", year=2026).model_copy(update={
        "meta": document("f", "", year=2026).meta.model_copy(update={"kind": "disclosure", "published_at": date(2026, 3, 30)})})
    native = {"metric": "revenue", "amount_cny": "302346783918.30", "scope": "consolidated",
        "adjustment": "not_stated", "interval": {"start": "2025-01-01", "end": "2025-12-31", "kind": "annual"},
        "evidence": [{"exact_text": "302,346,783,918.30", "physical_page": 122}], "row": {"value_id": "cell"}}
    source = {"report_document_id": research.id, "filing_document_id": filing.id, "pdf_sha256": filing.sha256,
        "analysis": {"comparisons": [{"current": native}]}}

    def finding(identifier, raw, measure, period, text):
        return {"id": identifier, "old": None, "new": {"claim": {"kind": "fact", "subject": "公司整体",
            "metric": raw, "raw_metric": raw, "period": period, "measure": measure},
            "verified_quote": {"document_id": research.id, "text": text}}, "evidence": [{"side": "new",
            "status": "insufficient", "explanation": "需要派生或缺少单位", "citations": [], "follow_up": ["重新查数字"]}]}

    chart = {"id": "chart-gross", "status": "calculated", "document_id": filing.id, "pdf_sha256": filing.sha256,
        "metric": "gross_margin", "current_period": "2025Q4", "comparison_type": "current_year_cross_filing_qoq",
        "chart_source": {"document_id": research.id}, "values": [{"period": "2025Q4", "value": "24.786313246", "unit": "%"}],
        "calculations": [{"current": "(68293165960.96 - 51365807920.26) / 68293165960.96 × 100"}],
        "source_pieces": [{"exact_text": "302346783918.30", "physical_page": 122}]}
    snapshot = {"financial_analysis": {"reports": [source]}, "chart_review": {"chart_conclusions": [chart]},
        "findings": [finding("f24", "营业收入", "amount", "2025", "公司2025年实现营业收入3023.5亿/+5.7%。"),
            finding("f27", "毛利率", "ratio", "2025Q4", "Q4毛利率同比-5.1pct至24.8%，受原材料上涨拖累。") ]}
    return snapshot, {research.id: research, filing.id: filing}


def test_native_and_derived_level_reused_but_yoy_and_cause_never_proven():
    snapshot, docs = sample()
    attach_fact_checks(snapshot, docs)
    assert len(snapshot["fact_registry"]["facts"]) == 2
    for finding in snapshot["findings"]:
        assert finding["fact_checks"][0]["status"] == "level_supported"
        evidence = finding["evidence"][0]
        assert evidence["status"] == "supports" and evidence["model_assessment"]["status"] == "insufficient"
        assert evidence["fact_reuse"]["unproven_components"]
        assert "同比" in evidence["fact_reuse"]["unproven_components"][0]
    assert "因果" in snapshot["findings"][1]["fact_checks"][0]["unproven_components"][1]
    verify_fact_registry(snapshot, docs)
    changed = deepcopy(snapshot)
    changed["fact_registry"]["facts"][0]["value"] = "0"
    with pytest.raises(ValueError, match="注册"):
        verify_fact_registry(changed, docs)


@pytest.mark.parametrize("field,value", [("period", "20259M"), ("subject", "国内"), ("measure", "growth_rate"), ("kind", "forecast")])
def test_different_claim_dimensions_do_not_borrow_annual_consolidated_fact(field, value):
    snapshot, docs = sample()
    snapshot["findings"][0]["new"]["claim"][field] = value
    attach_fact_checks(snapshot, docs)
    assert not snapshot["findings"][0]["fact_checks"]
    assert snapshot["findings"][0]["evidence"][0]["status"] == "insufficient"


def test_wrong_company_future_publication_and_pdf_identity_are_rejected():
    for mutation in ("company", "future", "sha"):
        snapshot, docs = sample()
        filing = docs["filing"]
        if mutation == "company":
            docs["filing"] = filing.model_copy(update={"meta": filing.meta.model_copy(update={"company": "另一公司"})})
        elif mutation == "future":
            docs["filing"] = filing.model_copy(update={"meta": filing.meta.model_copy(update={"published_at": date(2027, 1, 1)})})
        else:
            docs["filing"] = filing.model_copy(update={"sha256": "different"})
        attach_fact_checks(snapshot, docs)
        assert not any(f["fact_checks"] for f in snapshot["findings"])


def test_ambiguous_revenue_alias_only_proves_numeric_level_and_preserves_model_status():
    snapshot, docs = sample()
    point = snapshot["findings"][0]["new"]
    point["claim"].update(metric="营收", raw_metric="营收")
    point["verified_quote"]["text"] = "公司2025年实现营收3023.5亿/+5.7%。"
    attach_fact_checks(snapshot, docs)
    finding = snapshot["findings"][0]
    assert finding["fact_checks"][0]["status"] == "numeric_level_supported"
    assert finding["evidence"][0]["status"] == "insufficient"
    assert "语义等价性" in finding["fact_checks"][0]["unproven_components"][-1]
    assert "重新查数字" not in str(finding["evidence"][0]["follow_up"])


def test_registry_retains_scope_adjustment_formula_as_separate_identity():
    snapshot, docs = sample()
    source = snapshot["financial_analysis"]["reports"][0]
    other = deepcopy(source["analysis"]["comparisons"][0]["current"])
    other.update(scope="parent_only", adjustment="restated")
    source["analysis"]["comparisons"].append({"current": other})
    registry = build_fact_registry(snapshot, docs)
    assert len(registry["facts"]) == 3
    assert any(f["key"]["adjustment"] == "restated" and f["key"]["scope"] == "parent_only" for f in registry["facts"])
    assert any(f["key"]["derivation_formula"] for f in registry["facts"])
    attach_fact_checks(snapshot, docs)
    assert len(snapshot["findings"][0]["fact_checks"][0]["fact_ids"]) == 1
