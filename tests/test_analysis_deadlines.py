from types import SimpleNamespace

import pytest

from viewpoint_archive.analysis_deadlines import POLICY, execution_time_plan


def document(identifier, pages, *, sha=None, kind="disclosure", format="pdf"):
    return SimpleNamespace(id=identifier, sha256=sha or identifier, pages=[None] * pages,
        meta=SimpleNamespace(kind=kind), format=format)


def spec(*, reports=1):
    return {"financial_document_ids": ["annual", "interim"],
        "supporting_document_ids": [], "report_document_ids": [f"r{i}" for i in range(reports)]}


def test_real_selected_workload_gets_one_bounded_limit_not_stage_resets():
    limit, plan = execution_time_plan(spec(), [document("annual", 350), document("interim", 246)], 300)
    assert limit == 750
    assert plan["schema_version"] == POLICY
    assert plan["financial_pages"] == 596
    assert plan["preparation_allowance_seconds"] == 450
    assert plan["limit_seconds"] == limit


@pytest.mark.parametrize("pages", [0, 1, 199])
def test_short_existing_tasks_keep_the_original_limit_and_no_new_marker(pages):
    assert execution_time_plan(spec(reports=2), [document("annual", pages)], 300) == (600, None)


def test_counts_only_unique_selected_pdf_financial_originals():
    selected = spec()
    selected["supporting_document_ids"] = ["duplicate", "word", "broker"]
    limit, plan = execution_time_plan(selected, [document("annual", 350, sha="same"),
        document("duplicate", 350, sha="same"), document("word", 900, format="docx"),
        document("broker", 900, kind="report"), document("unselected", 1000)], 300)
    assert plan["financial_pages"] == 350
    assert plan["unique_financial_originals"] == 1
    assert limit == 570


def test_large_selected_workload_has_a_cap_and_keeps_report_limit():
    limit, plan = execution_time_plan(spec(reports=6), [document("annual", 16800)], 300)
    assert plan["preparation_allowance_seconds"] == 900
    assert limit == 2700


def test_finding_revision_keeps_parent_limit_and_immutable_policy():
    selected = {**spec(), "finding_id": "finding"}
    parent = {"timeout_seconds": 750, "execution_time_plan": {"schema_version": POLICY, "limit_seconds": 750}}
    limit, plan = execution_time_plan(selected, [document("annual", 1200)], 300, parent=parent)
    assert limit == 750 and plan == parent["execution_time_plan"]
    plan["limit_seconds"] = 0
    assert parent["execution_time_plan"]["limit_seconds"] == 750


def test_legacy_finding_revision_does_not_gain_a_new_allowance():
    assert execution_time_plan({**spec(), "finding_id": "f"}, [document("annual", 1200)],
        300, parent={"timeout_seconds": 300}) == (300, None)


def test_small_configured_time_limit_is_not_promoted_to_production_minutes():
    limit, plan = execution_time_plan(spec(), [document("annual", 1200)], 0.5)
    assert limit == 2 and plan["preparation_allowance_seconds"] == 1.5


@pytest.mark.parametrize("base", [31, 45, 301])
def test_rounding_cannot_exceed_preparation_cap_for_nonround_base(base):
    limit, plan = execution_time_plan(spec(), [document("annual", 2000)], base)
    assert plan["preparation_allowance_seconds"] == base * 3
    assert limit == base * 4
