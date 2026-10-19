from copy import deepcopy
from datetime import date
from types import SimpleNamespace

import pytest
from test_chart_grounding import bundle, review
from test_chart_value_inference import inputs
from test_critical_topics import document

from viewpoint_archive.analysis_workflow import cross_validation, single_research
from viewpoint_archive.chart_grounding import ground_chart_review
from viewpoint_archive.chart_value_inference import build_chart_value_readouts
from viewpoint_archive.domain import Quote, verify_quote
from viewpoint_archive.financial_report_bindings import bind_financial_reports
from viewpoint_archive.provider import CodexProvider


def selected_bundle(bundle):
    source = bundle["reports"][0]
    source.pop("report_document_id")
    source.update(available_before=["research"], cutoff="2026-10-18", side="selected")


def source_documents():
    return {
        "research": SimpleNamespace(meta=SimpleNamespace(company="公司", published_at=date(2026, 4, 1))),
        "earlier": SimpleNamespace(meta=SimpleNamespace(company="公司", published_at=date(2025, 11, 3))),
        "filing": SimpleNamespace(sha256="a"*64,
            meta=SimpleNamespace(company="公司", published_at=date(2026, 3, 25))),
    }


def test_new_selected_original_reuses_same_chart_proof_as_legacy(bundle):
    docs = source_documents()
    expected = ground_chart_review(review(), bundle, docs)
    assert expected["chart_conclusions"]
    selected_bundle(bundle)
    frozen = deepcopy(bundle)
    actual = ground_chart_review(review(), bundle, docs)
    assert actual == expected
    assert bundle == frozen
    adapted, rejected = bind_financial_reports(bundle, docs)
    assert not rejected
    assert adapted["reports"][0]["cutoff"] == "2026-04-01"


def test_two_research_dates_never_borrow_later_selected_annual_source(bundle):
    selected_bundle(bundle)
    # Even an erroneously claimed available-before flag cannot override dates.
    bundle["reports"][0]["available_before"] = ["earlier", "research"]
    observations = review()["observations"]
    old = deepcopy(observations[0])
    old.update(chart_id="early-chart", source={"document_id": "earlier"})
    result = ground_chart_review({"observations": [old, *observations]}, bundle, source_documents())
    assert result["chart_conclusions"]
    assert all(c["chart_source"]["document_id"] == "research" for c in result["chart_conclusions"])
    assert result["observations"][0]["grounding"]["status"] == "no_source_comparison"
    assert result["grounding"]["rejected_sources"][0]["document_id"] == "earlier"


@pytest.mark.parametrize("cause", ["missing_metadata", "company", "sha", "same_day", "task_cutoff", "not_selected"])
def test_invalid_workflow_bindings_are_rejected_with_visible_reason(bundle, cause):
    selected_bundle(bundle)
    docs = source_documents()
    if cause == "missing_metadata":
        docs = None
    elif cause == "company":
        docs["filing"].meta.company = "另一公司"
    elif cause == "sha":
        docs["filing"].sha256 = "c"*64
    elif cause == "same_day":
        docs["filing"].meta.published_at = date(2026, 4, 1)
    elif cause == "task_cutoff":
        bundle["reports"][0]["cutoff"] = "2026-03-31"
    else:
        bundle["reports"][0]["available_before"] = []
    result = ground_chart_review(review(), bundle, docs)
    assert not result["chart_conclusions"]
    assert result["grounding"]["rejected_sources"]


def test_selected_original_keeps_quarterly_value_readouts_and_report_cutoff(inputs):
    bundle, docs = inputs
    expected = build_chart_value_readouts(bundle, docs)
    assert {card["rules_sha256"] for card in expected} == {
        "d4803cfa2acff2d67649320324f1da53e822e197379d905a355066aea931184e"}
    selected_bundle(bundle)
    actual = build_chart_value_readouts(bundle, docs)
    assert len(actual) == 3 and actual == expected
    bundle["reports"][0]["available_before"].insert(0, "earlier")
    bundle["quarterly_facts"][0]["available_before"].insert(0, "earlier")
    docs["earlier"] = SimpleNamespace(meta=SimpleNamespace(company="样本公司", published_at=date(2025, 11, 3)))
    assert build_chart_value_readouts(bundle, docs) == expected


def test_single_workflow_reaches_fact_reuse_guards_after_real_chart_grounding(bundle):
    text = "公司2025年实现营业收入120亿元，同比增长20%，受价格上涨带动。"
    research = document("research", text).model_copy(update={"sha256": "b"*64})
    filing = document("filing", "合并利润表").model_copy(update={"sha256": "a"*64})
    filing = filing.model_copy(update={"meta": filing.meta.model_copy(update={
        "kind": "disclosure", "published_at": date(2026, 3, 25)})})
    docs = {"research": research, "filing": filing}
    selected_bundle(bundle)
    verified = verify_quote(Quote(document_id="research", page=1, text=text), docs).model_dump(mode="json")
    point = {"statement": text, "quote": verified, "verified_quote": verified,
        "claim": {"kind": "fact", "subject": "公司整体", "metric": "营业收入", "raw_metric": "营业收入",
            "period": "2025", "measure": "amount"}}
    snapshot = {"financial_analysis": bundle, "findings": []}

    class Archive:
        provider = CodexProvider()

        def _save(self, snapshot):
            pass

        def _extract(self, *args):
            return [point]

        def _assess(self, findings, *args):
            findings[0]["evidence"] = [{"side": "new", "status": "supports", "explanation": "模型支持原句",
                "citations": [], "follow_up": []}]

        def _review_charts(self, old, new, snapshot, deadline, docs):
            snapshot["chart_review"] = ground_chart_review(review("公司营业收入及增速"), bundle, docs)
            snapshot["chart_review"]["value_readouts"] = build_chart_value_readouts(bundle, docs)

    single_research(Archive(), snapshot, {"report_document_ids": ["research"]}, docs, 0)
    assert snapshot["chart_review"]["chart_conclusions"]
    assert snapshot["fact_registry"]["facts"] and snapshot["shared_fact_ledger"]["facts"]
    finding = snapshot["findings"][0]
    assert finding["fact_checks"] and finding["shared_fact_checks"]
    assert finding["evidence"][0]["fact_reuse"]["unproven_components"]
    assert finding["category"] == "possible_judgment"
    cross = cross_validation(snapshot, docs)["rows"][0]
    assert cross["status"] == "insufficient" and cross["component_status"] == "consistent"
