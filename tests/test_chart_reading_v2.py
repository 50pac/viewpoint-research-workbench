"""Precision, chart-series separation and source-bound rendering regressions."""
from __future__ import annotations

import copy
import hashlib

import pdfplumber
import pytest
from pydantic import ValidationError
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive.chart_analysis import (
    ChartReview,
    accept_chart_review,
    chart_payload,
    prepare_charts,
    verify_chart_sources,
)
from viewpoint_archive.domain import Document, DocumentMeta, Page


def review_fixture():
    return {"schema_version": "chart-reading-v2", "images": [{"image_id": "i1", "page": 1,
        "document_id": "doc", "image_sha256": "hash", "image_path": "unused"}],
        "charts": [{"chart_id": "c1", "image_id": "i1", "title": "图1：单季毛利及净利率",
            "bbox": [10, 10, 100, 100], "normalized_bbox": [0, 0, 1, 1]}], "scope": "自动交叉核对"}


def point(period="2025Q4", value="25", low="24", high="26", *, method="axis_estimate", approximate=True):
    return {"period": period, "value": value, "lower": low, "upper": high,
            "read_method": method, "approximate": approximate}


def result_fixture(points=None):
    return {"schema_version": "chart-reading-v2", "observations": [{"chart_id": "c1", "readable": True,
        "metric": "毛利率及净利率", "unit": "%", "period": "2025Q3至2025Q4", "reading": "末季盈利能力承压",
        "series": [{"name": "毛利率", "metric": "gross_margin", "unit": "%", "axis": "single",
            "period_basis": "quarterly", "points": [point()] if points is None else points}],
        "trends": [{"series_name": "毛利率", "start_period": "2025Q3", "end_period": "2025Q4",
            "direction": "down", "basis": "geometry", "turning_periods": [], "meaning": "末季毛利率下滑"}],
        "unreadable_reason": ""}]}


def accept(result):
    return accept_chart_review(review_fixture(), ChartReview.model_validate(result))["observations"][0]


def test_axis_reading_forces_approximate_and_retains_interval_without_promoting_fact():
    row = accept(result_fixture([point(approximate=False)]))
    assert row["points"][0]["approximate"] is True
    assert row["points"][0]["verification_status"] == "visual_estimate"
    assert row["points"][0]["lower"] == "24"
    assert row["series"][0]["metric"] == "gross_margin"
    assert row["category"] == "possible_change"
    assert row["verification_status"] == "structured_visual_reading"


@pytest.mark.parametrize("bad", [point(low="", high=""), point(low="25", high="25"),
    point(low="26", high="27"), point(low="26", high="24"), point(value="nan"),
    point(value="约25%"), point(value="1e12")])
def test_invalid_visual_intervals_or_fake_precision_are_not_accepted(bad):
    row = accept(result_fixture([bad]))
    assert row["points"] == []
    assert row["validation_issues"]


def test_printed_label_remains_exact_candidate_and_cannot_claim_geometric_estimate_is_label():
    exact = point(value="24.8", low="", high="", method="data_label", approximate=False)
    row = accept(result_fixture([exact]))
    assert row["points"][0]["verification_status"] == "visible_label_unreconciled"
    assert row["points"][0]["approximate"] is False
    row = accept(result_fixture([point(method="data_label")]))
    assert row["points"] == [] and row["validation_issues"]


def test_label_based_trend_without_two_actual_label_endpoints_is_downgraded_to_geometry():
    data = result_fixture()
    data["observations"][0]["trends"][0]["basis"] = "labeled_values"
    row = accept(data)
    assert row["trends"][0]["basis"] == "geometry"
    assert "无明示标签" in row["validation_issues"][0]


def test_same_period_in_distinct_metrics_is_preserved_but_duplicate_series_and_period_are_rejected():
    data = result_fixture([point(), point(value="24")])
    profit = copy.deepcopy(data["observations"][0]["series"][0])
    profit.update(name="净利率", metric="consolidated_net_margin")
    profit["points"] = [point(value="4", low="3", high="5")]
    data["observations"][0]["series"].extend([profit, copy.deepcopy(profit)])
    row = accept(data)
    assert [series["metric"] for series in row["series"]] == ["gross_margin", "consolidated_net_margin"]
    assert len(row["points"]) == 2
    assert row["points"][1]["value"] == "4"
    assert len(row["validation_issues"]) == 2


def test_point_budget_applies_across_all_series_not_each_series():
    data = result_fixture([point("2025Q3"), point("2025Q4")])
    for index in range(3):
        series = copy.deepcopy(data["observations"][0]["series"][0])
        series["name"] = f"系列{index}"
        data["observations"][0]["series"].append(series)
    row = accept(data)
    assert len(row["points"]) == 4
    assert any("四个" in issue for issue in row["validation_issues"])


def test_unknown_series_trend_is_not_bound_to_another_series():
    data = result_fixture()
    data["observations"][0]["trends"][0]["series_name"] = "不存在的归母净利率"
    assert accept(data)["trends"] == []


def test_old_schema_cannot_be_read_as_new_or_upgrade_legacy_review():
    with pytest.raises(ValidationError):
        ChartReview.model_validate({"observations": [{"chart_id": "c1", "points": []}]})
    old = review_fixture()
    old.pop("schema_version")
    old["observations"] = [{"chart_id": "c1", "reading": "历史趋势", "points": []}]
    accept_chart_review(old, ChartReview.model_validate(result_fixture()))
    assert old["verification_status"] == "legacy_visual_only"
    assert old["observations"] == [{"chart_id": "c1", "reading": "历史趋势", "points": []}]


def test_real_pdf_region_render_retains_source_page_caption_and_separate_graph_boundaries(tmp_path):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    path = tmp_path / "fixture.pdf"
    drawing = canvas.Canvas(str(path), pagesize=(600, 800))
    drawing.setFont("STSong-Light", 11)
    for x, number in [(50, 1), (310, 2)]:
        drawing.drawString(x, 650, f"图{number}：季度盈利趋势")
        drawing.drawString(x, 600, "25%")
        drawing.drawString(x, 500, "资料来源：公司公告")
    drawing.save()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / f"{digest}.pdf").write_bytes(path.read_bytes())
    with pdfplumber.open(path) as pdf:
        text = pdf.pages[0].extract_text()
    doc = Document(id="fixture", sha256=digest, text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        meta=DocumentMeta(company="样本公司", institution="样本券商", title="季度报告", kind="report", published_at=None),
        pages=[Page(number=1, text=text, status="text")], acquired_at="2026-10-17", parser="fixture")
    review = prepare_charts(tmp_path, [doc])
    assert len(review["images"]) == 1 and len(review["charts"]) == 2
    first, second = review["charts"]
    assert first["bbox"][2] < second["bbox"][0]
    assert first["normalized_bbox"][0] == 0 and second["normalized_bbox"][2] == 1
    assert first["native_tokens"][0]["text"] == "25%"
    image = review["images"][0]
    assert image["pixel_size"][0] > 1400
    assert image["bbox"][1] > 100 and image["bbox"][3] < 350
    assert image["render"].endswith("-v2")
    payload = chart_payload(review)
    assert "image_path" not in payload["images"][0]
    assert payload["_images"][0]["sha256"] == image["image_sha256"]
    verify_chart_sources(tmp_path, review, {doc.id: doc})
    image["bbox"][2] = 1000
    with pytest.raises(ValueError, match="超出原页"):
        verify_chart_sources(tmp_path, review, {doc.id: doc})
