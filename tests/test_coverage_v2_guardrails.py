from copy import deepcopy

from test_chart_coverage import observation
from test_critical_topics import document

from viewpoint_archive.chart_coverage import build_chart_coverage
from viewpoint_archive.conclusion_groups import group_results
from viewpoint_archive.critical_topics import build_critical_topic_review
from viewpoint_archive.exports import export_csv, export_pdf


def test_legacy_forecast_and_segment_checks_cannot_certify_v2_chart_points():
    for mutation in ("forecast", "segment"):
        chart = observation(status="matched", latest="2025FY", period="2025FY")
        series = chart["series"][0]
        series.update(name="公司毛利率", period_basis="annual")
        if mutation == "forecast":
            series["points"][0]["period"] = "2025E"
            chart["points"] = []
        else:
            series["name"] = "海外毛利率"
        legacy = build_chart_coverage({"observations": [chart]}, schema_version="chart-coverage-v1")
        assert legacy["summary"]["exact_label_matched_points"] == 1
        current = build_chart_coverage({"observations": [chart]})
        assert current["summary"]["certified_read_points"] == 0
        assert current["summary"]["charts_latest_endpoint_supported"] == 0


def test_arithmetic_precision_tail_does_not_create_spurious_source_conflict():
    chart = observation()
    check = chart["grounding"]["confirmed_subclaims"][0]["chart_consistency"]["points"][0]
    check["source_value"] = "25.123456789012340"
    chart["registered_point_checks"] = [{**check, "source_value": "25.123456789012340000000001",
        "fact_ids": ["source-a"], "proof_kind": "shared_registered_point"}]
    current = build_chart_coverage({"observations": [chart]})
    assert current["summary"]["conflicting_points"] == 0
    assert current["summary"]["approximate_consistent_points"] == 1
    different = deepcopy(chart)
    different["registered_point_checks"][0]["source_value"] = "24.1"
    assert build_chart_coverage({"observations": [different]})["summary"]["conflicting_points"] == 1


def test_pending_rating_does_not_swallow_a_strict_topic_revision_and_exports():
    old, new = document("old", "维持买入评级。"), document("new", "调整为增持评级。")
    review = build_critical_topic_review(old, new)
    row = next(c for t in review["topics"] for c in t["comparisons"] if c["metric"] == "investment_rating")
    finding = {"id": "pending", "review_status": "pending", "old": {"claim": {"kind": "rating"}, "verified_quote": row["old"]["quote"]},
        "new": {"claim": {"kind": "rating"}, "verified_quote": row["new"]["quote"]}}
    snapshot = {"findings": [finding], "critical_topic_review": review}
    groups = group_results(snapshot)
    assert any(e["type"] == "critical_topic" for e in groups["confirmed_change"])
    assert "critical_topic" in export_csv(snapshot).decode("utf-8-sig")
    assert export_pdf(snapshot).startswith(b"%PDF")
