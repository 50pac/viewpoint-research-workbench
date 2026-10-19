from copy import deepcopy

import pytest
from test_critical_topics import document
from test_fact_registry import sample

from viewpoint_archive.chart_coverage import build_chart_coverage
from viewpoint_archive.shared_evidence import attach_shared_evidence, verify_shared_evidence


def growth_sample():
    snapshot, docs = sample()
    row = snapshot["financial_analysis"]["reports"][0]["analysis"]["comparisons"][0]
    row["current"]["amount_cny"] = "11000000000"
    row["prior"] = deepcopy(row["current"])
    row["prior"].update(amount_cny="10000000000", interval={"start": "2024-01-01", "end": "2024-12-31", "kind": "annual"})
    finding = snapshot["findings"][0]
    bind_text(snapshot, docs, "公司2025年实现营业收入110亿元，同比增长10%，受新品带动。")
    snapshot["findings"] = [finding]
    snapshot["chart_review"] = {"observations": [{"chart_id": "history", "readable": True,
        "period": "2024FY—2025FY", "source": {"document_id": "research"}, "series": [{"name": "收入",
        "metric": "revenue", "unit": "亿元", "period_basis": "annual", "points": [
            {"period": "2024FY", "value": "100", "read_method": "data_label", "approximate": False},
            {"period": "2025FY", "value": "110", "read_method": "data_label", "approximate": False}]}]}]}
    return snapshot, docs


def bind_text(snapshot, docs, text):
    research = document("research", text)
    docs["research"] = research
    snapshot["findings"][0]["new"]["verified_quote"] = {"document_id": research.id, "text": text,
        "page": 1, "start": 0, "end": len(text), "source_sha256": research.sha256, "text_sha256": research.text_sha256}


def test_level_and_yoy_share_sources_but_do_not_prove_cause():
    snapshot, docs = growth_sample()
    attach_shared_evidence(snapshot, docs)
    checks = snapshot["findings"][0]["shared_fact_checks"]
    assert {c["component"] for c in checks} == {"numeric_level", "year_on_year"}
    assert all(c["status"] == "supported" for c in checks)
    assert all("经营原因" in c["unproven_components"][0] for c in checks)
    verify_shared_evidence(snapshot, docs)
    snapshot["findings"][0]["shared_fact_checks"][1]["source_value"] = "999"
    with pytest.raises(ValueError, match="统一证据"):
        verify_shared_evidence(snapshot, docs)


def test_each_historical_chart_point_is_compared_without_fabricating_trend():
    snapshot, docs = growth_sample()
    attach_shared_evidence(snapshot, docs)
    review = snapshot["chart_review"]
    assert len(review["observations"][0]["registered_point_checks"]) == 2
    coverage = build_chart_coverage(review)
    assert coverage["summary"]["exact_label_matched_points"] == 2
    assert coverage["summary"]["charts_latest_endpoint_supported"] == 1
    assert not coverage["charts"][0]["whole_chart_certified"]
    assert "trend" not in coverage["charts"][0]


@pytest.mark.parametrize("change", ["period", "company", "future", "forecast", "scope"])
def test_no_reuse_across_period_company_future_forecast_or_scope(change):
    snapshot, docs = growth_sample()
    if change == "period":
        snapshot["findings"][0]["new"]["claim"]["period"] = "20259M"
    elif change == "forecast":
        snapshot["findings"][0]["new"]["claim"]["kind"] = "forecast"
    elif change == "scope":
        for v in snapshot["financial_analysis"]["reports"][0]["analysis"]["comparisons"][0].values():
            v["scope"] = "parent_only"
    else:
        filing = docs["filing"]
        meta = filing.meta.model_copy(update={"company": "另一公司"} if change == "company" else {"published_at": filing.meta.published_at.replace(year=2027)})
        docs["filing"] = filing.model_copy(update={"meta": meta})
    attach_shared_evidence(snapshot, docs)
    assert not snapshot["findings"][0]["shared_fact_checks"]


def test_wrong_reported_growth_is_conflict_and_negative_base_not_rate():
    snapshot, docs = growth_sample()
    bind_text(snapshot, docs, "公司2025年营业收入110亿元，同比增长15%。")
    attach_shared_evidence(snapshot, docs)
    growth = next(c for c in snapshot["findings"][0]["shared_fact_checks"] if c["component"] == "year_on_year")
    assert growth["status"] == "conflict" and growth["source_value"] == "10.0"
    snapshot["financial_analysis"]["reports"][0]["analysis"]["comparisons"][0]["prior"]["amount_cny"] = "-10000000000"
    attach_shared_evidence(snapshot, docs)
    assert not any(c["component"] == "year_on_year" for c in snapshot["findings"][0]["shared_fact_checks"])


def test_coverage_partition_accounts_for_unread_inventory_without_accuracy_claim():
    snapshot, docs = growth_sample()
    attach_shared_evidence(snapshot, docs)
    review = snapshot["chart_review"]
    review.update(charts=[{"chart_id": "history"}, {"chart_id": "not-read"}], omitted=[{"page": 10, "titles": ["图9", "图10"]}])
    coverage = build_chart_coverage(review)
    assert coverage["summary"]["catalogued_charts"] == 4
    assert coverage["summary"]["unreviewed_charts"] == 1
    assert coverage["summary"]["omitted_charts"] == 2
    assert sum(coverage["point_status_counts"].values()) == coverage["summary"]["unique_read_points"]
    assert "accuracy" not in coverage["summary"]
    legacy = build_chart_coverage({}, schema_version="chart-coverage-v1")
    assert legacy["schema_version"] == "chart-coverage-v1" and "point_status_counts" not in legacy
