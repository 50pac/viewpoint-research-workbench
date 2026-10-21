"""Fiscal abbreviations retain only the period explicitly printed in a quote."""
import pytest

from viewpoint_archive.analysis_planning import SelectedExtraction, selected_extraction
from viewpoint_archive.analysis_planning import fact_statement_scope_gaps


@pytest.mark.parametrize("marker,period,expected", [
    ("26Q2", "2026Q2", "2026Q2"),
    ("2Q26", "2026Q2", "2026Q2"),
    ("1H26", "2026H1", "2026H1"),
    ("26H1", "2026H1", "2026H1"),
    ("2Q2026", "2026Q2", "2026Q2"),
    ("26Q2", "2025Q2", None),
    ("26H1", "2026Q1", None),
    ("26Q2", "2026H2", None),
    ("Q2", "2026Q2", None),
    ("26Q2", "2026", None),
    ("2026Q2", "2026", None),
    ("2026H1", "2026", None),
    ("2026年全年及26Q2", "2026", "2026"),
    ("126Q2", "2026Q2", None),
])
def test_selected_fact_keeps_explicit_fiscal_marker_without_backfilling_annual_base(marker, period, expected):
    text = f"{marker}收入为73.2亿元（同比下降14.5%）。"
    candidates = [{"id": "source", "page": 1, "text": text}]
    selected = SelectedExtraction(financial=[{"source_id": "source", "claim": {
        "kind": "fact", "subject": "公司整体", "metric": "收入", "raw_metric": "收入",
        "period": period, "measure": "amount"}, "statement": text}], narrative=[], outlook=[], risks=[])
    output = selected_extraction(selected, candidates, "frozen-report")
    point = output["financial"][0]
    assert point["claim"]["period"] == expected
    assert point["quantity"] is None
    assert point["quote"] == {"document_id": "frozen-report", "page": 1, "text": text}


def test_profit_fact_check_does_not_certify_a_cover_target_price_interleaved_in_the_same_statement():
    statement = "归母净利润44.65亿元，同比 目标价（人民币）50.0 增长0.3%；"
    point = {"claim": {"kind": "fact", "metric": "归母净利润"}, "statement": statement}
    assert any("多个财务指标" in reason for reason in fact_statement_scope_gaps(point))
    assert point["statement"] == statement
