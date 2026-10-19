"""Export the calculation, interpretation and remaining visual scope separately."""
from __future__ import annotations

import copy
import csv
import io
import json

import pdfplumber
import pytest
from test_chart_grounding import value

from viewpoint_archive.chart_grounding import ground_chart_review
from viewpoint_archive.exports import export_csv, export_json, export_pdf


def csv_rows(snapshot):
    return list(csv.DictReader(io.StringIO(export_csv(snapshot).decode("utf-8-sig"))))


def pdf_text(snapshot):
    with pdfplumber.open(io.BytesIO(export_pdf(snapshot))) as pdf:
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


def snapshot_for_cost(current_cost=9000000000):
    amounts = {"revenue": (10000000000, 12000000000), "cost_of_sales": (7000000000, current_cost)}
    bundle = {"reports": [{"report_document_id": "research", "filing_document_id": "filing",
        "filing_id": "600690-2025FY", "pdf_sha256": "a" * 64,
        "extended": {"values": [value(metric, amount, year, extended=True)
            for metric, pair in amounts.items() for year, amount in zip((2024, 2025), pair, strict=True)]}}]}
    observation = {"chart_id": "chart-13", "title": "图5：毛利率比较", "metric": "毛利率",
        "period": "2020—2025", "reading": "模型视觉观察声称长期改善，未逐年核对。",
        "series": [{"name": "毛利率", "metric": "gross_margin", "unit": "%", "axis": "left",
            "period_basis": "annual", "points": [{"period": "2025FY", "value": "29.0",
                "approximate": False, "read_method": "data_label"}]}],
        "source": {"title": "测试年报点评", "document_id": "research", "page": 3,
            "pdf_sha256": "b" * 64, "image_sha256": "c" * 64}}
    return {"id": "chart-export-v6", "schema_version": 4, "viewpoint_contract": "atomic-v2",
        "status": "completed", "findings": [], "sources": {"filing": {"title": "公司2025年度财报"}},
        "chart_review": ground_chart_review({"observations": [observation]}, bundle)}


@pytest.fixture
def grounded_snapshot():
    return snapshot_for_cost()


def test_csv_keeps_chart_calculation_and_exact_source_proof(grounded_snapshot):
    rows = csv_rows(grounded_snapshot)
    row = next(row for row in rows if row["变化类型"] == "图表原格比较结论")
    proof = grounded_snapshot["chart_review"]["chart_conclusions"][0]
    assert row["group"] == "confirmed_change" and row["certainty"] == "confirmed"
    assert "下降5.00个百分点" in row["比较结论"]
    assert json.loads(row["原文引用"]) == proof["source_pieces"]
    assert json.loads(row["财务原格"]) == proof["source_values"]
    assert json.loads(row["计算依据"]) == proof["calculations"]
    assert json.loads(row["图表结论"])["semantic_key"] == proof["semantic_key"]
    assert json.loads(row["图点一致性"])["status"] == "conflict"
    assert "不是未来盈利预测" in json.loads(row["条件推断"])["limitation"]


def test_visual_remainder_does_not_relabel_verified_comparison_as_unchecked(grounded_snapshot):
    row = next(row for row in csv_rows(grounded_snapshot) if row["结果ID"] == "chart-13")
    assert row["变化类型"] == "图表核对范围"
    assert "已有1项" in row["比较结论"]
    assert "全部待核" not in row["比较结论"]
    assert "未覆盖" in row["数值说明"]
    assert json.loads(row["图表观察"]) == grounded_snapshot["chart_review"]["observations"][0]
    assert json.loads(row["图表结论"])[0]["source_pieces"]


def test_pdf_reports_value_interpretation_conditional_and_conflict(grounded_snapshot):
    text = "".join(pdf_text(grounded_snapshot).split())
    for required in ("下降5.00个百分点", "毛利环节承压", "条件假设", "不是未来盈利预测",
                     "列明图点与原格存在差异", "超出已核对范围", "全历史走势", "原格标识"):
        assert required in text
    assert "原格金额未记录" not in text
    assert "视觉读数尚未与原格核对，保留为待核线索" not in text
    assert "".join("a" * 64) in text


@pytest.mark.parametrize("exporter", [export_json, export_csv, export_pdf])
def test_grounded_exports_preserve_frozen_snapshot(grounded_snapshot, exporter):
    original = copy.deepcopy(grounded_snapshot)
    assert exporter(grounded_snapshot)
    assert grounded_snapshot == original


def test_duplicate_chart_proof_is_exported_once_as_conclusion_and_keeps_both_observations(grounded_snapshot):
    review = grounded_snapshot["chart_review"]
    other = copy.deepcopy(review["observations"][0])
    other["chart_id"] = "chart-second"
    other_claim = copy.deepcopy(review["chart_conclusions"][0])
    other_claim.update({"chart_id": "chart-second", "id": "second-chart-same-metric"})
    other["grounding"]["confirmed_subclaims"] = [other_claim]
    review["observations"].append(other)
    review["chart_conclusions"].append(other_claim)
    rows = csv_rows(grounded_snapshot)
    assert len([row for row in rows if row["变化类型"] == "图表原格比较结论"]) == 1
    observed = [row for row in rows if row["变化类型"] == "图表核对范围"]
    assert {row["结果ID"] for row in observed} == {"chart-13", "chart-second"}
    assert all(json.loads(row["图表结论"]) for row in observed)


def test_legacy_visual_export_retains_full_quotes_and_does_not_promote_candidate():
    quote = {"document_id": "old", "page": 2, "text": "毛利<10% & 原文>"}
    snapshot = {"id": "legacy", "status": "completed", "findings": [{"id": "f1", "kind": "uncertain",
        "quotes": [quote]}], "chart_review": {"observations": [{"chart_id": "legacy-chart",
        "category": "confirmed_change", "reading": "向上", "title": "旧图", "points": [],
        "source": {"document_id": "old", "page": 3}}]}}
    rows = csv_rows(snapshot)
    finding = next(row for row in rows if row["结果ID"] == "f1")
    assert json.loads(finding["原文引用"]) == [quote]
    observation = next(row for row in rows if row["结果ID"] == "legacy-chart")
    assert observation["group"] == "possible_change"
    assert observation["变化类型"] == "图表读数待核"
    text = pdf_text(snapshot)
    assert quote["text"] in text
    assert "图表视觉读数尚未与原格核对" in text


def test_unchanged_source_comparison_stays_reference():
    grounded_snapshot = snapshot_for_cost(current_cost=8400000000)
    row = next(row for row in csv_rows(grounded_snapshot) if row["变化类型"] == "图表原格比较结论")
    assert row["group"] == "unchanged" and row["certainty"] == "confirmed"
    assert "附录：已确认未变化" in pdf_text(grounded_snapshot)


def test_supplementary_readout_exports_without_a_category_or_extra_main_conclusion(grounded_snapshot):
    claim = grounded_snapshot["chart_review"]["chart_conclusions"][0]
    readout = {"id": "readout-value", "role": "value_readout", "status": "calculated",
        "title": "末季经营解读", "conclusion": "利润贡献低于收入贡献。", "business_meaning": "末季利润留存偏弱。",
        "filing_id": claim["filing_id"], "document_id": claim["document_id"], "pdf_sha256": claim["pdf_sha256"],
        "source_values": claim["source_values"], "source_pieces": claim["source_pieces"],
        "calculations": [{"name": "example", "formula": "20 / 100 × 100", "result": "20", "unit": "%"}],
        "scope": "补充经营解读，不重复计数。", "limitations": ["单季环比包含季节性。"]}
    grounded_snapshot["chart_review"]["value_readouts"] = [readout]
    original = copy.deepcopy(grounded_snapshot)
    rows = csv_rows(grounded_snapshot)
    row = next(row for row in rows if row["type"] == "chart_value_readout")
    assert row["group"] == "" and row["certainty"] == ""
    assert "不重复计数" in row["变化类型"]
    assert json.loads(row["图表经营解读"]) == readout
    assert json.loads(row["原文引用"]) == readout["source_pieces"]
    text = "".join(pdf_text(grounded_snapshot).split())
    assert "已确认变化：1项" in text
    assert "图表经营解读" in text and "利润贡献低于收入贡献" in text
    assert "末季利润留存偏弱" in text and "单季环比包含季节性" in text
    assert json.loads(export_json(grounded_snapshot)) == original
    assert grounded_snapshot == original


def test_readout_only_export_does_not_add_an_empty_finding_row():
    snapshot = {"chart_review": {"value_readouts": [{"id": "only-readout", "title": "补充解读",
        "conclusion": "只解释原表关系。", "scope": "不计主结论"}]}}
    rows = csv_rows(snapshot)
    assert len(rows) == 1 and rows[0]["type"] == "chart_value_readout"
    assert rows[0]["group"] == "" and rows[0]["certainty"] == ""
