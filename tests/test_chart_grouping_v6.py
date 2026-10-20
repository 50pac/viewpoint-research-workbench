"""Count distinct economic comparisons while preserving their chart references."""
from __future__ import annotations

import copy

import pytest
from test_exports_chart_v6 import snapshot_for_cost

from viewpoint_archive.conclusion_groups import group_results


def financial_and_chart():
    snapshot = snapshot_for_cost()
    claim = snapshot["chart_review"]["chart_conclusions"][0]
    financial = {**copy.deepcopy(claim), "id": "financial-ratio-gross_margin",
        "values": copy.deepcopy(claim["source_values"]), "cutoff": "2026-04-01"}
    snapshot["financial_analysis"] = {"conclusions": [financial]}
    return snapshot


def main_entries(groups):
    return [entry for key in ("confirmed_change", "unchanged") for entry in groups[key]]


def test_same_original_amounts_metric_period_and_pdf_reuse_financial_card():
    snapshot = financial_and_chart()
    # Input ordering does not change the identity of the underlying amount set.
    snapshot["financial_analysis"]["conclusions"][0]["values"].reverse()
    groups = group_results(snapshot)
    assert len(main_entries(groups)) == 1
    entry = groups["confirmed_change"][0]
    assert entry["type"] == "financial"
    refs = entry["row"]["chart_refs"]
    assert len(refs) == 1 and refs[0]["chart_id"] == "chart-13"
    assert refs[0]["source"] == snapshot["chart_review"]["observations"][0]["source"]
    assert refs[0]["chart_consistency"]["status"] == "conflict"


@pytest.mark.parametrize("difference", ["period", "metric", "pdf", "amount", "missing_value"])
def test_different_financial_proof_does_not_absorb_chart_comparison(difference):
    snapshot = financial_and_chart()
    financial = snapshot["financial_analysis"]["conclusions"][0]
    if difference == "period":
        for value in financial["values"]:
            value["interval"]["end"] = value["interval"]["end"][:4] + "-09-30"
    elif difference == "metric":
        financial["id"] = "financial-ratio-selling_expense_ratio"
    elif difference == "pdf":
        financial["pdf_sha256"] = "d" * 64
        for value in financial["values"]:
            value["pdf_sha256"] = "d" * 64
    elif difference == "amount":
        financial["values"][0]["amount_cny"] = "9999999999"
    else:
        financial["values"].pop()
    entries = main_entries(group_results(snapshot))
    assert [entry["type"] for entry in entries] == ["financial", "chart_conclusion"]
    assert not entries[0]["row"].get("chart_refs")


def add_second_chart(snapshot):
    review = snapshot["chart_review"]
    claim = copy.deepcopy(review["chart_conclusions"][0])
    claim.update({"id": "second-chart-same-originals", "chart_id": "chart-second"})
    observation = copy.deepcopy(review["observations"][0])
    observation["chart_id"] = "chart-second"
    observation["grounding"]["confirmed_subclaims"] = [claim]
    review["chart_conclusions"].append(claim)
    review["observations"].append(observation)


@pytest.mark.parametrize("existing_financial", [False, True])
def test_two_charts_share_one_subclaim_and_residual_scope_is_not_a_second_pending_result(existing_financial):
    snapshot = snapshot_for_cost(8520000000)
    snapshot["chart_review"]["observations"][0]["title"] = "图5：公司毛利率"
    if existing_financial:
        claim = snapshot["chart_review"]["chart_conclusions"][0]
        snapshot["financial_analysis"] = {"conclusions": [{**copy.deepcopy(claim),
            "id": "financial-ratio-gross_margin", "values": copy.deepcopy(claim["source_values"]),
            "cutoff": "2026-04-01"}]}
    add_second_chart(snapshot)
    groups = group_results(snapshot)
    assert len(main_entries(groups)) == 1
    refs = main_entries(groups)[0]["row"]["chart_refs"]
    assert {reference["chart_id"] for reference in refs} == {"chart-13", "chart-second"}
    assert not groups["possible_change"]
    assert all(observation["grounding"]["unsupported_scope"]
               for observation in snapshot["chart_review"]["observations"])


@pytest.mark.parametrize("difference", ["period", "metric", "pdf"])
def test_distinct_chart_comparisons_are_kept_separate(difference):
    snapshot = snapshot_for_cost()
    add_second_chart(snapshot)
    claim = snapshot["chart_review"]["chart_conclusions"][1]
    if difference == "period":
        claim["prior_period"], claim["current_period"] = "2024Q3", "2025Q3"
    elif difference == "metric":
        claim["metric"] = "parent_net_margin"
    else:
        claim["pdf_sha256"] = "d" * 64
    claim["semantic_key"] = ":".join(claim[key] for key in ("pdf_sha256", "metric", "prior_period", "current_period"))
    entries = main_entries(group_results(snapshot))
    assert len(entries) == 2
    assert all(len(entry["row"]["chart_refs"]) == 1 for entry in entries)


@pytest.mark.parametrize("existing_financial", [False, True])
def test_grouping_does_not_change_saved_snapshot_and_is_repeatable(existing_financial):
    snapshot = financial_and_chart() if existing_financial else snapshot_for_cost()
    add_second_chart(snapshot)
    original = copy.deepcopy(snapshot)
    first = group_results(snapshot)
    second = group_results(snapshot)
    assert snapshot == original
    assert first == second
    assert "chart_refs" not in snapshot["chart_review"]["chart_conclusions"][0]


def test_unverified_visual_remains_possible_even_if_visual_model_claimed_certainty():
    snapshot = {"chart_review": {"observations": [{"chart_id": "unverified", "title": "仅视觉图",
        "reading": "线条向上", "category": "confirmed_change", "scope": "尚无原表组合",
        "grounding": {"status": "no_source_comparison", "confirmed_subclaims": [],
            "unsupported_scope": ["缺少对应期原格"]}}]}}
    groups = group_results(snapshot)
    assert not main_entries(groups)
    assert len(groups["possible_change"]) == 1
    assert groups["possible_change"][0]["type"] == "chart"


def test_returned_chart_references_are_independent_of_saved_snapshot():
    snapshot = financial_and_chart()
    original = copy.deepcopy(snapshot)
    grouped = group_results(snapshot)
    reference = grouped["confirmed_change"][0]["row"]["chart_refs"][0]
    reference["source"]["page"] = 999
    reference["chart_consistency"]["status"] = "matched"
    assert snapshot == original
