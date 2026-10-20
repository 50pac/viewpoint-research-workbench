"""A valid arithmetic subclaim cannot hide a conflicting point/version."""
from __future__ import annotations

import copy

from test_chart_grouping_v6 import add_second_chart
from test_exports_chart_v6 import snapshot_for_cost as original_snapshot_for_cost

from viewpoint_archive.chart_pending_review import chart_pending_reviews
from viewpoint_archive.conclusion_groups import group_results


def snapshot_for_cost(current_cost=9000000000):
    snapshot = original_snapshot_for_cost(current_cost)
    snapshot["chart_review"]["observations"][0]["title"] = "图5：公司毛利率"
    return snapshot


def test_confirmed_arithmetic_and_visual_conflict_have_separate_cards_without_demotion():
    snapshot = snapshot_for_cost()
    frozen = copy.deepcopy(snapshot)
    groups = group_results(snapshot)
    assert len(groups["confirmed_change"]) == 1
    assert len(groups["possible_change"]) == 1
    confirmed, pending = groups["confirmed_change"][0], groups["possible_change"][0]
    assert confirmed["row"]["status"] == "calculated" and confirmed["id"] != pending["id"]
    assert pending["type"] == "chart" and pending["id"] == "chart-13"
    assert "图点或来源数值存在差异" in pending["classification"]["reason"]
    assert "局部算术结论继续保留" in pending["classification"]["reason"]
    assert snapshot == frozen


def version_difference_snapshot():
    snapshot = snapshot_for_cost(8520000000)
    review = snapshot["chart_review"]
    claim = review["chart_conclusions"][0]
    other = copy.deepcopy(claim)
    other["id"] = "second-listed-source"
    other["pdf_sha256"] = "e" * 64
    other["semantic_key"] = "same-period-different-original"
    other["chart_consistency"]["points"][0]["source_value"] = "29.1"
    # Both originals fit the same rough image interval. This is a source-version
    # problem, not proof that the model misread the bar.
    observation = review["observations"][0]
    observation["series"][0]["points"][0].update(value="29", approximate=True,
        read_method="axis_estimate", lower="28", upper="30")
    for candidate in (claim, other):
        candidate["chart_consistency"].update(status="approximate_consistent")
        candidate["chart_consistency"]["points"][0].update(status="approximate_consistent", visual_value="29")
    observation["grounding"]["confirmed_subclaims"].append(other)
    review["chart_conclusions"].append(other)
    return snapshot


def test_two_originals_inside_visual_interval_still_raise_explicit_version_difference():
    snapshot = version_difference_snapshot()
    frozen = copy.deepcopy(snapshot)
    result = chart_pending_reviews(snapshot["chart_review"])["chart-13"]
    assert result["source_version_difference_points"] == 1
    assert result["points"][0]["source_values"] == ["29.00", "29.1"]
    assert "来源版本差异待核" in result["reason"]
    assert "29.00%" in result["reason"] and "29.1%" in result["reason"]
    assert "不能直接归因为模型误读" in result["reason"]
    groups = group_results(snapshot)
    assert len(groups["confirmed_change"]) == 2
    assert len(groups["possible_change"]) == 1
    assert snapshot == frozen


def test_read_failure_is_not_hidden_by_independent_source_calculation():
    snapshot = snapshot_for_cost(8520000000)
    observation = snapshot["chart_review"]["observations"][0]
    observation.update(readable=False, reading_status="not_completed", series=[], points=[])
    snapshot["chart_review"]["unreviewed_chart_ids"] = ["chart-13"]
    groups = group_results(snapshot)
    assert len(groups["confirmed_change"]) == 1
    assert len(groups["possible_change"]) == 1
    assert "不能用已完成的原表计算替代读图" in groups["possible_change"][0]["classification"]["reason"]


def test_generic_history_limit_is_not_a_new_pending_card_when_read_points_are_supported():
    snapshot = snapshot_for_cost(8520000000)
    assert snapshot["chart_review"]["observations"][0]["grounding"]["unsupported_scope"]
    groups = group_results(snapshot)
    assert len(groups["confirmed_change"]) == 1
    assert not groups["possible_change"]


def test_concrete_uncompared_read_point_stays_pending_while_proven_comparison_remains():
    snapshot = snapshot_for_cost(8520000000)
    series = snapshot["chart_review"]["observations"][0]["series"][0]
    series["points"].append({"period": "2020FY", "value": "26", "approximate": True,
        "read_method": "axis_estimate", "lower": "25", "upper": "27"})
    groups = group_results(snapshot)
    assert len(groups["confirmed_change"]) == len(groups["possible_change"]) == 1
    assert "2020年全年" in groups["possible_change"][0]["classification"]["reason"]
    assert "尚无对应原格对照" in groups["possible_change"][0]["classification"]["reason"]


def test_each_affected_chart_retains_its_own_pending_scope_when_arithmetic_is_deduplicated():
    snapshot = version_difference_snapshot()
    add_second_chart(snapshot)
    review = snapshot["chart_review"]
    other = copy.deepcopy(review["chart_conclusions"][1])
    other.update(chart_id="chart-second", id="second-chart-second-version")
    review["chart_conclusions"].append(other)
    review["observations"][-1]["grounding"]["confirmed_subclaims"].append(other)
    groups = group_results(snapshot)
    assert len(groups["confirmed_change"]) == 2
    assert {row["id"] for row in groups["possible_change"]} == {"chart-13", "chart-second"}


def test_legacy_unstructured_packet_is_read_only_and_does_not_acquire_source_proof():
    legacy = {"schema_version": "chart-reading-v1", "observations": [{"chart_id": "old",
        "title": "旧图", "reading": "旧视觉趋势", "points": [], "category": "confirmed_change"}]}
    frozen = copy.deepcopy(legacy)
    groups = group_results({"chart_review": legacy})
    assert groups["possible_change"][0]["classification"]["reason"] == "旧视觉趋势"
    assert not groups["confirmed_change"] and legacy == frozen
