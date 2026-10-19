from __future__ import annotations

import copy

from viewpoint_archive.chart_coverage import build_chart_coverage


def series(name, *, metric="other", value="10", basis="unknown", unit="%"):
    return {"name": name, "metric": metric, "unit": unit, "period_basis": basis, "axis": "single",
        "points": [{"period": "2024FY", "value": value, "read_method": "data_label", "approximate": False},
                   {"period": "2025FY", "value": value, "read_method": "data_label", "approximate": False}]}


def review(*, aware=True):
    result = {"inventory_version": "native-layout-inventory-v1", "observations": [
        {"chart_id": identifier, "title": "市场表现", "readable": True, "series": [
            series("目标公司", value="10"), series("市场基准", value="20")]}
        for identifier in ("chart-1", "chart-2")]}
    if aware:
        result["point_identity_version"] = "chart-series-identity-v1"
    return result


def test_two_market_figures_preserve_eight_points_and_legacy_counts():
    incoming = review()
    frozen = copy.deepcopy(incoming)
    result = build_chart_coverage(incoming)
    assert result["schema_version"] == "chart-coverage-v3"
    assert result["summary"]["unique_read_points"] == 8
    assert result["summary"]["certified_read_points"] == 0
    assert build_chart_coverage(incoming, schema_version="chart-coverage-v2")["summary"]["unique_read_points"] == 4
    assert build_chart_coverage(review(aware=False))["schema_version"] == "chart-coverage-v2"
    assert incoming == frozen
    assert build_chart_coverage(incoming, schema_version=result["schema_version"]) == result


def test_duplicate_reads_of_the_same_series_and_flattened_points_do_not_inflate():
    incoming = review()
    for chart in incoming["observations"]:
        chart["series"].append(copy.deepcopy(chart["series"][0]))
        chart["series"][0]["points"].append(copy.deepcopy(chart["series"][0]["points"][0]))
        chart["points"] = [copy.deepcopy(point) for item in chart["series"] for point in item["points"]]
    incoming["observations"].append(copy.deepcopy(incoming["observations"][0]))
    assert build_chart_coverage(incoming)["summary"]["unique_read_points"] == 8


def test_known_metric_different_series_do_not_merge_or_borrow_checks():
    chart = {"chart_id": "c", "title": "公司营业收入", "period": "2024—2025", "readable": True,
        "series": [series("营业收入", metric="revenue", value="100", basis="annual", unit="亿元"),
                   series("集团营业收入", metric="revenue", value="200", basis="annual", unit="亿元")],
        "registered_point_checks": [{"metric": "revenue", "period": "2025FY", "unit": "亿元",
            "visual_value": "100", "source_value": "100", "status": "matched", "fact_ids": ["fact-1"],
            "proof_kind": "shared_registered_point"}]}
    result = build_chart_coverage({"point_identity_version": "chart-series-identity-v1", "observations": [chart]})
    assert result["summary"]["unique_read_points"] == 4
    assert result["summary"]["exact_label_matched_points"] == 1
    assert result["charts"][0]["latest_read_series_count"] == 2
    assert result["charts"][0]["latest_supported_series_count"] == 1
    assert all(not point["checks"] for point in result["charts"][0]["points"]
        if point["series_name"] == "集团营业收入")


def test_different_frequency_unit_or_scope_retains_separate_series_identity():
    variants = [series("营业收入", metric="revenue", basis="annual", unit="亿元"),
        series("营业收入", metric="revenue", basis="unknown", unit="亿元"),
        series("营业收入", metric="revenue", basis="annual", unit="万元")]
    peer = copy.deepcopy(variants[0])
    peer["subject"] = "同行公司"
    variants.append(peer)
    result = build_chart_coverage({"point_identity_version": "chart-series-identity-v1", "observations": [
        {"chart_id": "c", "title": "公司营业收入", "readable": True, "series": variants}]})
    assert result["summary"]["unique_read_points"] == 8
    assert result["charts"][0]["latest_read_series_count"] == 4
    peer_points = [point for point in result["charts"][0]["points"] if point["series_identity"]["subject"] == "同行公司"]
    assert len(peer_points) == 2 and all(point["status"] == "scope_unproved" for point in peer_points)


def test_old_checks_without_series_identity_cannot_certify_multiple_matching_series():
    chart = {"chart_id": "c", "title": "公司营业收入", "readable": True,
        "series": [series("营业收入", metric="revenue", basis="annual", unit="亿元"),
            series("集团营业收入", metric="revenue", basis="annual", unit="亿元")],
        "registered_point_checks": [{"metric": "revenue", "period": "2025FY", "unit": "亿元",
            "source_value": "10", "status": "matched", "fact_ids": ["fact-1"], "proof_kind": "shared_registered_point"}]}
    result = build_chart_coverage({"point_identity_version": "chart-series-identity-v1", "observations": [chart]})
    assert result["summary"]["source_compared_points"] == 0
