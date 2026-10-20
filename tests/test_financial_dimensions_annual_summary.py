"""Seven annual columns keep unadjusted, adjusted, percentage and older years separate."""
import copy
from decimal import Decimal
from unittest.mock import patch

import pytest
from reportlab.pdfgen import canvas
from test_financial_analysis_restatement import prepared
from test_financial_dimensions_annual import annual_pdf
from test_financial_interpretation import bundle, by_key

from viewpoint_archive._financial_pdf import capture_pdf
from viewpoint_archive.financial_dimensions import DimensionValue, analyze_dimension_evidence
from viewpoint_archive.financial_interpretation import _Report, _Unavailable, build_financial_interpretation


def summary_pdf(tmp_path, *, revenue="1000", profit="90", cash="120", prior="60", header="调整后",
                current_year="2025年", unit="元", statement="是", duplicate=False):
    original = canvas.Canvas

    class SummaryCanvas(original):
        def save(self):
            self.showPage()
            self.setFont("STSong-Light", 6)
            self.drawString(20, 790, "样本股份有限公司2025年年度报告全文")
            self.drawString(20, 770, "主要会计数据和财务指标")
            self.drawString(20, 750, "公司是否需追溯调整或重述以前年度会计数据")
            self.drawString(20, 730, "追溯调整或重述：" + statement)
            self.drawString(460, 715, "单位：" + unit)
            xs = (20, 280, 325, 370, 415, 460, 505, 550)
            rows = [("营业收入（元）", revenue, "980", "900", "11.11%", "850", "800"),
                    ("归属于上市公司股东的净利润（元）", profit, "88", "75", "20%", "70", "60"),
                    ("归属于上市公司股东的扣除非经常性损益的净利润（元）", "80", "65", prior, "33.33%", "55", "50"),
                    ("经营活动产生的现金流量净额（元）", cash, "101", "100", "20%", "90", "80")]
            if duplicate:
                rows.append(rows[2])
            self.line(20, 700, 550, 700)
            self.line(325, 680, 550, 680)
            for index in range(len(rows) + 1):
                self.line(20, 660 - index * 20, 550, 660 - index * 20)
            for x in xs:
                self.line(x, 680 if x in (370, 505) else 700, x, 660 - len(rows) * 20)
            for x, text in ((282, current_year), (327, "2024年"), (417, "本年比上年增减"), (462, "2023年")):
                self.drawString(x, 688, text)
            for x, text in ((327, "调整前"), (372, header), (417, "调整后"), (462, "调整前"), (507, "调整后")):
                self.drawString(x, 668, text)
            for index, row in enumerate(rows):
                for x, text in zip(xs, row):
                    self.drawString(x + 2, 660 - index * 20 - 11, text)
            super().save()

    path = tmp_path / "annual-summary.pdf"
    with patch.object(canvas, "Canvas", SummaryCanvas):
        captured = annual_pdf(path)
    return capture_pdf(path, expected_sha256=captured.pdf_sha256, pages=(1, 2, 3, 4, 5, 6))


def result(tmp_path, **options):
    return analyze_dimension_evidence(summary_pdf(tmp_path, **options), "600001-2025FY")


def test_annual_recurring_profit_reconciles_all_six_anchors_and_selects_adjusted_not_old_or_rate_columns(tmp_path):
    report = result(tmp_path)
    values = [v for v in report.values if v.metric == "parent_profit_ex_nonrecurring"]
    assert len(values) == 2
    assert {v.end.year: v.amount_cny for v in values} == {2025: Decimal(80), 2024: Decimal(60)}
    assert {v.row.slot for v in values} == {1, 3}
    for value in values:
        assert len(value.relative_proof["anchors"]) == 6
        assert DimensionValue.model_validate_json(value.model_dump_json()) == value
    dimensions = {row.key: row for row in report.dimensions}
    assert dimensions["nonrecurring_parent_profit"].result == 10
    assert dimensions["recurring_parent_profit_share"].status == "calculated"
    complete = prepared(report)
    recurring = next(c for c in complete.comparisons if c.metric == "parent_profit_ex_nonrecurring")
    assert recurring.result.status == "calculated" and recurring.arithmetic.ratio.display_percent == "33.33"
    assert all(row.status == "calculated" for row in complete.insights)
    interpretation = by_key(build_financial_interpretation(bundle(report)))
    assert "parent_profit_quality" in interpretation
    assert "33.33%" in interpretation["parent_profit_quality"]["conclusion"]
    assert any("跨版本冲突已解除" in text for text in interpretation["parent_profit_quality"]["limitations"])
    # Source flags remain as printed/unknown, even though exact six-cell matching
    # proves a limited bridge to the summary's explicitly adjusted comparative.
    assert {v.adjustment for v in report.values if v.metric == "parent_profit"} == {"not_stated"}


@pytest.mark.parametrize("options", [
    {"revenue": "999"}, {"profit": "91"}, {"cash": "121"}, {"prior": ""},
    {"header": "调整前"}, {"current_year": "2026年"}, {"unit": "万元"},
    {"statement": "否"}, {"duplicate": True},
])
def test_missing_or_conflicting_summary_evidence_keeps_main_statements_but_does_not_bind_recurring(tmp_path, options):
    report = result(tmp_path, **options)
    assert [v for v in report.values if v.metric == "revenue"]
    assert not [v for v in report.values if v.metric == "parent_profit_ex_nonrecurring"]


@pytest.mark.parametrize("mutation", ["rate_slot", "unadjusted_slot", "side", "amount", "missing_anchor", "foreign_anchor", "header", "declaration"])
def test_annual_summary_proof_replay_rejects_mutations(tmp_path, mutation):
    value = next(v for v in result(tmp_path).values if v.metric == "parent_profit_ex_nonrecurring" and v.end.year == 2024)
    raw = value.model_dump(mode="python")
    proof = copy.deepcopy(raw["relative_proof"])
    if mutation in {"rate_slot", "unadjusted_slot"}:
        raw["row"]["slot"] = 4 if mutation == "rate_slot" else 2
    elif mutation == "side":
        proof["side"] = 0
    elif mutation == "amount":
        raw["amount_cny"] = Decimal(65)
    elif mutation == "missing_anchor":
        proof["anchors"] = proof["anchors"][:-1]
    elif mutation == "foreign_anchor":
        proof["anchors"][0]["pdf_sha256"] = "f" * 64
    elif mutation == "header":
        proof["regions"][0]["exact_text"] += "9"
    else:
        proof["restatement_answer"]["exact_text"] = "追溯调整或重述：否"
    raw["relative_proof"] = proof
    with pytest.raises(ValueError):
        DimensionValue.model_validate(raw)


def test_annual_anchor_bridge_does_not_extend_to_unanchored_cost_or_other_source(tmp_path):
    report = result(tmp_path)
    reader = _Report(bundle(report)["reports"][0])
    # Cost is absent from the summary's six anchors. A recurring-profit proof
    # must not certify an unrelated main-table adjustment or another original.
    with pytest.raises(_Unavailable):
        reader.join([("cost_of_sales", "current"), ("cost_of_sales", "prior"),
                     ("parent_profit_ex_nonrecurring", "current"), ("parent_profit_ex_nonrecurring", "prior")])
