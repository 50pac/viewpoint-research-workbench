import hashlib

import pytest
from test_research_review import report

from viewpoint_archive.chart_analysis import (
    ChartReview,
    accept_chart_review,
    chart_payload,
    chart_titles,
    verify_chart_sources,
)


def test_chart_titles_retain_metrics_and_never_extract_numbers_from_axis():
    assert chart_titles("图1：营业收入及增速 资料来源：公告 图2：毛利率 资料来源：公告") == [
        "图1：营业收入及增速", "图2：毛利率"]
    assert chart_titles("图表数量20份，2025收入100亿") == []


def test_visual_results_only_accept_registered_id_and_bind_program_source(tmp_path):
    source = {"image_id": "image-1", "image_path": str(tmp_path / "source.png"), "page": 2,
        "document_id": "doc", "image_sha256": "sha"}
    review = {"schema_version": "chart-reading-v2", "images": [source], "charts": [{"chart_id": "c1", "image_id": "image-1", "title": "毛利率"}],
        "scope": "视觉候选，不作算术证明"}
    observation = {"chart_id": "c1", "readable": False, "metric": "毛利率", "unit": "%", "period": "2025",
        "reading": "图例不清楚", "series": [{"name": "毛利率", "metric": "gross_margin", "unit": "%",
            "axis": "single", "period_basis": "annual", "points": [{"period": "2025", "value": "99",
                "approximate": False, "read_method": "data_label", "lower": "", "upper": ""}]}],
        "trends": [], "unreadable_reason": "图例不清楚"}
    result = ChartReview(schema_version="chart-reading-v2", observations=[observation, {**observation, "chart_id": "unregistered"}, observation])
    accept_chart_review(review, result)
    assert review["status"] == "partial"
    assert len(review["observations"]) == 1
    assert review["observations"][0]["points"] == []
    assert review["observations"][0]["source"] == source
    assert review["observations"][0]["category"] == "possible_change"
    assert "image_path" not in chart_payload(review)["images"][0]


def test_archive_visual_replay_rejects_mutated_or_relocated_image(tmp_path):
    doc = report("text")
    output = tmp_path / "chart-previews"
    output.mkdir()
    path = output / "page.png"
    data = b"image fixture"
    path.write_bytes(data)
    image = {"document_id": doc.id, "pdf_sha256": doc.sha256, "page": 1,
        "image_path": str(path), "image_sha256": hashlib.sha256(data).hexdigest()}
    verify_chart_sources(tmp_path, {"images": [image]}, {doc.id: doc})
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="改变"):
        verify_chart_sources(tmp_path, {"images": [image]}, {doc.id: doc})
    image["image_path"] = str(tmp_path / "outside.png")
    with pytest.raises(ValueError):
        verify_chart_sources(tmp_path, {"images": [image]}, {doc.id: doc})
