from __future__ import annotations

import copy

import pytest

from viewpoint_archive.chart_coverage import build_chart_coverage


def observation(*, period="2023Q1—2025Q4", latest="2025Q4", status="approximate_consistent", definition=False):
    point = {"period": latest, "value": "25.0", "approximate": status != "matched",
             "read_method": "data_label" if status == "matched" else "axis_estimate", "lower": "24", "upper": "26"}
    check = {"period": latest, "metric": "gross_margin", "unit": "%", "source_value": "25", "status": status}
    claim = {"id": "claim", "chart_id": "c", "metric": "gross_margin", "status": "calculated",
             "prior_period": "2025Q3", "current_period": latest, "period_basis": "quarterly",
             "source_values": [{"value": "25"}], "source_pieces": [{"id": "cell"}],
             "chart_consistency": {"status": status, "points": [check]}}
    if definition:
        claim["chart_consistency"]["definition_status"] = "definition_unproved"
    return {"chart_id": "c", "title": "公司毛利率", "period": period, "readable": True,
            "series": [{"name": "毛利率", "metric": "gross_margin", "unit": "%", "period_basis": "quarterly", "points": [point]}],
            "points": [copy.deepcopy(point)], "grounding": {"confirmed_subclaims": [claim]}}


def test_unique_point_is_not_counted_again_for_flattened_visual_or_reused_claim():
    chart = observation()
    chart["grounding"]["confirmed_subclaims"].append(copy.deepcopy(chart["grounding"]["confirmed_subclaims"][0]))
    review = {"observations": [chart, copy.deepcopy(chart)], "chart_conclusions": chart["grounding"]["confirmed_subclaims"]}
    original = copy.deepcopy(review)
    result = build_chart_coverage(review)
    s = result["summary"]
    assert s["charts_read"] == s["charts_partially_supported"] == s["charts_latest_endpoint_supported"] == 1
    assert s["unique_read_points"] == s["source_compared_points"] == s["approximate_consistent_points"] == 1
    assert s["exact_label_matched_points"] == 0
    assert "accuracy" not in result and "accuracy" not in s
    assert review == original


def test_historical_source_interval_is_not_latest_endpoint_support():
    chart = observation()
    claim = chart["grounding"]["confirmed_subclaims"][0]
    claim.update(prior_period="2024Q3", current_period="2024Q4")
    claim["chart_consistency"]["points"] = []
    result = build_chart_coverage({"observations": [chart]})
    assert result["summary"]["charts_partially_supported"] == 1
    assert result["summary"]["charts_latest_endpoint_supported"] == 0
    assert result["summary"]["unchecked_points"] == 1
    assert result["charts"][0]["supported_periods"] == ["2024Q3", "2024Q4"]


def test_unread_latest_endpoint_in_stated_range_is_not_replaced_by_old_read_point():
    chart = observation(latest="2025Q3")
    result = build_chart_coverage({"observations": [chart]})
    assert result["charts"][0]["latest_period"] == "2025Q4"
    assert not result["charts"][0]["latest_endpoint_supported"]


@pytest.mark.parametrize("status,field", [("matched", "exact_label_matched_points"),
    ("approximate_consistent", "approximate_consistent_points"), ("conflict", "conflicting_points")])
def test_exact_estimate_and_conflict_are_different_counts(status, field):
    s = build_chart_coverage({"observations": [observation(status=status)]})["summary"]
    assert s[field] == 1
    assert sum(s[k] for k in ("exact_label_matched_points", "approximate_consistent_points", "conflicting_points")) == 1


def test_definition_unknown_has_numeric_comparison_but_no_certified_match():
    s = build_chart_coverage({"observations": [observation(definition=True)]})["summary"]
    assert s["source_compared_points"] == s["definition_unproved_points"] == s["unchecked_points"] == 1
    assert s["exact_label_matched_points"] == s["approximate_consistent_points"] == 0
    assert s["charts_latest_endpoint_supported"] == 0


def test_precisely_matching_source_without_data_label_does_not_count_exact():
    chart = observation(status="matched")
    chart["series"][0]["points"][0].update(approximate=True, read_method="axis_estimate")
    s = build_chart_coverage({"observations": [chart]})["summary"]
    assert s["exact_label_matched_points"] == 0
    assert s["approximate_consistent_points"] == 1


def test_no_source_proof_never_follows_claim_category_label():
    chart = observation()
    chart["grounding"]["confirmed_subclaims"][0].pop("source_values")
    s = build_chart_coverage({"observations": [chart]})["summary"]
    assert s["charts_partially_supported"] == s["source_compared_points"] == 0
    assert s["unchecked_points"] == 1


def test_no_read_points_cannot_become_perfect_accuracy():
    result = build_chart_coverage({"observations": [{"chart_id": "c", "readable": False}], "unreviewed_chart_ids": ["c2"]})
    assert result["summary"]["unique_read_points"] == result["summary"]["conflicting_points"] == 0
    assert result["summary"]["charts_read"] == 0
    assert result["summary"]["unreviewed_charts"] == 1
    assert "不等于准确率100%" in result["scope_note"]


def test_alias_is_resolved_but_units_are_never_silently_equated():
    chart = observation()
    chart["series"][0]["metric"] = "admin_expense_ratio"
    chart["series"][0]["name"] = "管理费用率"
    chart["title"] = "公司管理费用率"
    claim = chart["grounding"]["confirmed_subclaims"][0]
    claim["metric"] = claim["chart_consistency"]["points"][0]["metric"] = "administrative_expense_ratio"
    assert build_chart_coverage({"observations": [chart]})["summary"]["source_compared_points"] == 1
    claim["chart_consistency"]["points"][0]["unit"] = "亿元"
    assert build_chart_coverage({"observations": [chart]})["summary"]["source_compared_points"] == 0


def test_zero_nan_and_duplicate_conflicting_source_values_are_handled():
    chart = observation()
    point = chart["series"][0]["points"][0]
    point["value"] = "NaN"
    assert build_chart_coverage({"observations": [chart]})["summary"]["unique_read_points"] == 0
    point["value"] = "0"
    check = chart["grounding"]["confirmed_subclaims"][0]["chart_consistency"]["points"][0]
    chart["grounding"]["confirmed_subclaims"][0]["chart_consistency"]["points"].append({**check, "source_value": "24"})
    assert build_chart_coverage({"observations": [chart]})["summary"]["conflicting_points"] == 1
