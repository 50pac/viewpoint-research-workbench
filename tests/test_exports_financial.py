"""Financial conclusion exports preserve source cells and every saved calculation."""
from __future__ import annotations

import copy
import csv
import io
import json

import pdfplumber
import pytest
from test_exports_groups import report
from test_exports_groups import snapshot as legacy_snapshot

from viewpoint_archive.exports import export_csv, export_json, export_pdf
from viewpoint_archive.research_financial_bridge import _card
from viewpoint_archive.research_review import compare_report_forecasts


def value(side, raw, page):
    return {"side": side, "metric": "revenue", "amount_cny": raw, "raw_value": raw,
            "scale": "元", "currency": "CNY", "scope": "consolidated", "adjustment": "restated",
            "interval": {"start": "2024-01-01" if side == "prior" else "2025-01-01",
                         "end": "2024-12-31" if side == "prior" else "2025-12-31", "kind": "annual"},
            "row": {"kind": "native_grid", "table_id": "table-income", "row_id": "row-revenue",
                    "slot": 1 if side == "prior" else 0, "value_id": f"amount-{side}", "label_ids": ["label-revenue"]},
            "evidence": [{"id": f"amount-{side}", "role": "value", "kind": "cell",
                          "physical_page": page, "bbox": [10, 20, 30, 40], "exact_text": raw},
                         {"id": "label-revenue", "role": "label", "kind": "cell",
                          "physical_page": page, "bbox": [1, 2, 3, 4], "exact_text": "营业收入<原格> & 合并表"}]}


def card(identifier="financial-revenue", *, changed=True):
    calculations = [{"name": "revenue_growth_percent", "formula": "(current - prior) / prior * 100",
                     "inputs": {"prior": "100000.00", "current": "110000.00"}, "result": "10.000000000000000000",
                     "display_value": "10.00", "unit": "percent", "precision": 28,
                     "rounding": "ROUND_HALF_UP; display only: 2 decimal places"},
                    {"name": "difference", "formula": "current - prior", "difference_cny": "10000.00",
                     "proof": {"filing_id": "filing-2025", "pdf_sha256": "a" * 64,
                               "prior": {"row_id": "row-revenue", "value_id": "amount-prior"},
                               "current": {"row_id": "row-revenue", "value_id": "amount-current"}}}]
    result = _card(identifier, "营业收入同比变化" if changed else "归母利润保持稳定",
                   "2025年营业收入同比增长10.00%。" if changed else "归母利润列示金额保持不变。",
                   "收入规模扩大，盈利与现金获取须分别评价。", changed=changed,
                   values=[value("prior", "100000.00", 120), value("current", "110000.00", 121)],
                   calculations=calculations,
                   limitations=["按同披露重述金额比较；因果解释未由算术证明。", "不代表投资建议。"])
    return {**result, "filing_id": "filing-2025", "document_id": "filing-doc",
            "pdf_sha256": "a" * 64, "cutoff": "2026-04-04"}


def financial_snapshot():
    return {"id": "financial-export", "status": "completed", "schema_version": 4,
            "viewpoint_contract": "atomic-v2", "findings": [], "forecast_comparisons": [],
            "sources": {"filing-doc": {"title": "2025年年度报告", "published_at": "2026-03-27",
                                        "sha256": "a" * 64}},
            "financial_analysis": {"status": "completed", "conclusions": [card(), card("financial-stable", changed=False)],
                                   "issues": [], "proof": {"path": "financial-proofs/proof.json", "sha256": "b" * 64}},
            "limitations": ["已保存的任务边界。"]}


def rows(snapshot):
    return list(csv.DictReader(io.StringIO(export_csv(snapshot).decode("utf-8-sig"))))


def pdf_text(snapshot):
    with pdfplumber.open(io.BytesIO(export_pdf(snapshot))) as document:
        return "\n".join(page.extract_text() or "" for page in document.pages)


def test_financial_only_csv_has_no_empty_finding_and_preserves_every_calculation_and_source():
    snapshot = financial_snapshot()
    exported = rows(snapshot)
    assert len(exported) == 2
    assert [row["结果ID"] for row in exported] == ["financial-revenue", "financial-stable"]
    for row, original in zip(exported, snapshot["financial_analysis"]["conclusions"], strict=True):
        assert row["变化类型"] == "经营财务结论" and row["certainty"] == "confirmed"
        assert row["group"] == original["category"]
        assert row["经营含义"] == original["business_meaning"]
        assert row["比较结论"] == original["conclusion"]
        assert json.loads(row["财务原格"]) == original["values"]
        assert json.loads(row["计算依据"]) == original["calculations"]
        assert json.loads(row["数字比较"]) == original
        assert json.loads(row["经营财务结论"]) == original
        assert json.loads(row["原文引用"]) == original["values"]
        assert json.loads(row["财务来源"]) == {key: original[key] for key in (
            "filing_id", "document_id", "pdf_sha256", "cutoff")}
        assert json.loads(row["能力边界"]) == snapshot["limitations"] + original["limitations"]


def test_pdf_financial_summary_and_details_do_not_require_forecast_year():
    snapshot = financial_snapshot()
    assert all("year" not in row for row in snapshot["financial_analysis"]["conclusions"])
    text = pdf_text(snapshot)
    assert "已确认变化：1项" in text and "已确认未变化：1项" in text
    assert text.count("营业收入同比变化") >= 2
    assert text.count("收入规模扩大，盈利与现金获取须分别评价。") >= 2
    assert "财报来源：2025年年度报告" in text and "历史截止日：2026-04-04" in text
    assert "PDF第120页" in text and "PDF第121页" in text
    assert "营业收入<原格> & 合并表" in text
    assert "原值 100000.00 元" in text and "原值 110000.00 元" in text
    assert "2024-01-01 至 2024-12-31" in text and "2025-01-01 至 2025-12-31" in text
    assert "计算依据1" in text and "计算依据2" in text and "完整计算记录" in text
    assert "10.000000000000000000" in text and "row-revenue" in text
    assert "按同披露重述金额比较；因果解释未由算术证明。" in text
    assert text.index("归母利润保持稳定", text.index("附录：已确认未变化（对照）")) > 0


def test_mixed_exports_keep_findings_forecasts_and_chart_and_prioritize_financial_details():
    snapshot = legacy_snapshot()
    snapshot.update(financial_analysis=financial_snapshot()["financial_analysis"])
    snapshot["forecast_comparisons"] = compare_report_forecasts(
        report("预计公司2025-2026年归母利润100/120亿。", "old"),
        report("预计公司2025-2026年归母利润110/130亿。", "new"))
    exported = rows(snapshot)
    assert [row["结果ID"] for row in exported[:2]] == ["financial-revenue", "financial-stable"]
    assert len(exported) == 8  # Two financial, two annual forecast, three finding, one chart.
    assert {"forecast-1", "forecast-2", "confirmed", "possible", "unchanged", "chart-1"} <= {
        row["结果ID"] for row in exported}
    finding = next(row for row in exported if row["结果ID"] == "confirmed")
    assert json.loads(finding["证据核查"]) == snapshot["findings"][0]["evidence"]
    chart = next(row for row in exported if row["结果ID"] == "chart-1")
    assert chart["group"] == "possible_change" and json.loads(chart["数字比较"]) == {}
    text = pdf_text(snapshot)
    detail = text[text.index("已确认变化详情"):]
    assert detail.index("营业收入同比变化") < detail.index("正文预测逐年对照")
    assert "完整历史证据：费用下降，海外收入改善。" in text
    assert "图2：归母利润变化" in text and "附录：正文预测逐年对照与完整绑定记录" in text


def test_ratio_calculations_keep_substituted_formulas_and_input_only_values():
    snapshot = financial_snapshot()
    target = snapshot["financial_analysis"]["conclusions"][0]
    target["calculations"] = [{"formula": "(revenue - cost_of_sales) / revenue * 100",
                               "substituted_formulas": ["(100 - 70) / 100 * 100", "(110 - 80) / 110 * 100"],
                               "prior_percent": "30", "current_percent": "27.27272727272727", "change_pp": "-2.72727272727273"}]
    for item in target["values"]:
        item.pop("raw_value")
        item.pop("row")
        item["period"] = item.pop("side")
    assert json.loads(rows(snapshot)[0]["计算依据"]) == target["calculations"]
    text = pdf_text(snapshot)
    assert "substituted_formulas" in text and "27.27272727272727" in text


@pytest.mark.parametrize("exporter", [export_json, export_csv, export_pdf])
def test_financial_exports_do_not_mutate_the_frozen_snapshot(exporter):
    snapshot = financial_snapshot()
    original = copy.deepcopy(snapshot)
    assert exporter(snapshot)
    assert snapshot == original
    assert json.loads(export_json(snapshot))["financial_analysis"] == original["financial_analysis"]
