from copy import deepcopy

import pytest
from test_shared_evidence import bind_text, growth_sample

from viewpoint_archive.analysis_planning import fact_statement_scope_gaps
from viewpoint_archive.analysis_workflow import cross_validation, finalize_single
from viewpoint_archive.research_synthesis import _observation
from viewpoint_archive.shared_evidence import attach_shared_evidence, verify_shared_evidence


@pytest.mark.parametrize("statement", [
    "公司2025年营业收入110亿元，同比增长10%，预计Q4需求恢复。",
    "公司2025年营业收入110亿元，归母净利润20亿元。",
    "公司2025年营业收入110亿元，毛利率20%，研发费用同比下降。",
])
def test_single_claim_support_does_not_certify_whole_restored_sentence(statement):
    snapshot, docs = growth_sample()
    bind_text(snapshot, docs, statement)
    finding = snapshot["findings"][0]
    finding["new"]["statement"] = statement
    finding["evidence"] = [{"side": "new", "status": "supports", "explanation": "仅营业收入原值取得支持。",
                            "citations": [deepcopy(finding["new"]["verified_quote"])], "follow_up": []}]
    snapshot["single_report_result"] = {"groups": {}, "findings": []}
    attach_shared_evidence(snapshot, docs)
    finalize_single(snapshot)
    assert finding["category"] == "possible_judgment"
    evidence = finding["evidence"][0]
    assert evidence["status"] == "insufficient"
    assert evidence["statement_scope_original"]["status"] == "supports"
    assert finding["new"]["statement"] == statement
    assert finding["new"]["verified_quote"]["text"] == statement
    assert cross_validation(snapshot, docs)["rows"][0]["status"] == "insufficient"
    point = finding["new"]
    observed = _observation(point, finding["evidence"], finding["id"], docs["research"], point["verified_quote"])
    assert observed["evidence_status"] == "insufficient"
    before = deepcopy(evidence)
    attach_shared_evidence(snapshot, docs)
    assert evidence == before
    verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("statement", [
    "公司2025年营业收入110亿元，同比增长10%。",
    "公司2025年营业收入低于预期。",
    "公司2025年营业收入超预期。",
    "公司截至2025年末尚未实施回购。",
    "公司2025年未能达到已公告的利润目标。",
    "公司2025年对若干项资产计提减值。",
])
def test_short_single_fact_and_expectation_comparison_are_not_blanket_blocked(statement):
    point = {"claim": {"kind": "fact"}, "statement": statement}
    assert fact_statement_scope_gaps(point) == []


def test_forecast_point_retains_its_original_classification():
    assert fact_statement_scope_gaps({"claim": {"kind": "forecast"}, "statement": "预计公司收入、利润增长。"}) == []
