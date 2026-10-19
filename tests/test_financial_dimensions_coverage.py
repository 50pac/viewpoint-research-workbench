"""Continue repeated statement headers without weakening scope or column checks."""

import hashlib
from datetime import date
from decimal import Decimal

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive._financial_pdf import capture_pdf
from viewpoint_archive.financial_dimensions import DimensionValue, analyze_dimension_evidence


def coverage_pdf(tmp_path, *, seam="", repeated_period="2025年12月31日", shift=0,
                 summary_revenue="1000", summary_unit="元", tail="填列）", missing_page=False):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    path = tmp_path / "coverage.pdf"
    pdf = canvas.Canvas(str(path), pagesize=(600, 800), invariant=1)

    def page(title=None, caption="2025年1—12月", unit="元"):
        pdf.setFont("STSong-Light", 8)
        pdf.drawString(40, 790, "样本股份有限公司2025年年度报告")
        if title:
            pdf.drawString(40, 760, title)
            pdf.drawString(40, 740, caption)
            pdf.drawString(40, 720, f"单位：{unit} 币种：人民币")

    def grid(rows, *, top=680, offset=0):
        xs = tuple(x + offset for x in (40, 310, 430, 560)) if len(rows[0]) == 3 else (40, 280, 380, 480, 560)
        for i in range(len(rows) + 1):
            pdf.line(xs[0], top - i * 18, xs[-1], top - i * 18)
        for x in xs:
            pdf.line(x, top, x, top - len(rows) * 18)
        for i, row in enumerate(rows):
            for x, text in zip(xs[:-1], row, strict=True):
                for line_number, line in enumerate(text.splitlines()):
                    pdf.drawString(x + 2, top - i * 18 - 7 - line_number * 8, line)

    page("合并资产负债表", "2025年12月31日")
    grid([("项目", "2025年12月31日", "2024年12月31日"),
          ("流动资产：", "", ""), ("货币资金", "100", "90"),
          ("应收账款", "60", "40"), ("存货", "80", "60"),
          ("预付款项", "20", "10"), ("流动资产合计", "260", "200"),
          ("非流动资产：", "", ""), ("资产总计", "500", "400")])
    pdf.showPage()
    page()
    if seam:
        pdf.drawString(40, 760, seam)
    grid([("项目", repeated_period, "2024年12月31日"),
          ("流动负债：", "", ""), ("应付账款", "70", "50"),
          ("流动负债合计", "130", "110"), ("非流动负债：", "", ""),
          ("负债合计", "200", "160"), ("归属于母公司所有者权益合计", "300", "240"),
          ("所有者权益合计", "300", "240"), ("负债和所有者权益总计", "500", "400")],
         top=735, offset=shift)
    pdf.showPage()
    page("合并利润表")
    grid([("项目", "2025年度", "2024年度"), ("营业收入", "1000", "900"),
          ("营业成本", "600", "500"), ("利润总额", "100", "80"),
          ("净利润", "100", "80"), ("1.归属于母公司股东的净利润（净亏损以“-”号", "90", "75")])
    pdf.showPage()
    page()
    grid([("项目", "2025年度", "2024年度"), (tail, "", ""),
          ("2.少数股东损益", "10", "5")], top=735)
    pdf.showPage()
    page("合并现金流量表")
    grid([("项目", "2025年度", "2024年度"), ("经营活动产生的现金流量净额", "120", "100"),
          ("购建固定资产、无形资产和其他长期资产支付的现金", "30", "25"),
          ("六、期末现金及现金等价物余额", "100", "90")])
    pdf.showPage()
    page()
    pdf.drawString(40, 720, f"单位：{summary_unit} 币种：人民币")
    grid([("主要会计数据", "本报告期", "上年同期", "本报告期比上年\n同期增减(%)"),
          ("营业收入", summary_revenue, "900", "11.1"),
          ("利润总额", "100", "80", "25.0"),
          ("归属于上市公司股东的净利润", "90", "75", "20.0"),
          ("归属于上市公司股东的扣除非经常性损益的净利润", "70", "60", "16.7"),
          ("经营活动产生的现金流量净额", "120", "100", "20.0")])
    pdf.save()
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    pages = (1, 3, 4, 5, 6) if missing_page else (1, 2, 3, 4, 5, 6)
    return capture_pdf(path, expected_sha256=sha, pages=pages)


def analysis(tmp_path, **kwargs):
    return analyze_dimension_evidence(coverage_pdf(tmp_path, **kwargs), "600001-2025FY")


def test_repeated_headers_and_split_profit_recover_exact_source_rows(tmp_path):
    result = analysis(tmp_path)
    dimensions = {d.key: d for d in result.dimensions}
    assert dimensions["current_ratio"].result == 2
    assert dimensions["nonrecurring_parent_profit"].result == 20
    assert abs(dimensions["roe_simple_average"].result - Decimal(90) / 270 * 100) < Decimal("1e-24")
    split = [v for v in result.values if v.metric == "parent_profit" and v.statement == "income"]
    assert len(split) == 2
    assert all(len(v.row.label_ids) == 2 for v in split)
    assert {p.physical_page for p in split[0].evidence if p.role == "label"} == {3, 4}
    assert any(p.role == "continuation" and p.exact_text == "2025年度" and p.physical_page == 4
               for p in split[0].evidence)
    for value in result.values:
        DimensionValue.model_validate(value.model_dump())


@pytest.mark.parametrize("options", [
    {"seam": "母公司资产负债表"}, {"seam": "单位：万元 币种：人民币"},
    {"repeated_period": "2025年6月30日"}, {"shift": 8}, {"missing_page": True},
])
def test_scope_unit_period_geometry_and_adjacency_changes_refuse_continuation(tmp_path, options):
    result = analysis(tmp_path, **options)
    assert {d.key: d for d in result.dimensions}["current_ratio"].status == "needs_evidence"
    assert not [v for v in result.values if v.metric == "current_liabilities"]
    assert any("续表未接通" in reason for reason in result.refusals)


def test_unrelated_or_numeric_tail_never_completes_parent_label(tmp_path):
    result = analysis(tmp_path, tail="另一项注释")
    assert not [v for v in result.values if v.metric == "parent_profit" and v.statement == "income"]
    assert any("续表未接通" in reason for reason in result.refusals)


def test_summary_uses_two_amount_columns_with_six_main_statement_anchors(tmp_path):
    result = analysis(tmp_path)
    deductions = [v for v in result.values if v.metric == "parent_profit_ex_nonrecurring"]
    assert {v.amount_cny for v in deductions} == {Decimal(70), Decimal(60)}
    assert {v.start for v in deductions} == {date(2025, 1, 1), date(2024, 1, 1)}
    assert all(len(v.summary_proof["anchors"]) == 6 for v in deductions)
    assert all(v.row.slot in (1, 2) for v in deductions)


@pytest.mark.parametrize("options", [{"summary_revenue": "1001"}, {"summary_unit": "万元"}])
def test_summary_scope_or_scale_cannot_be_inferred_without_reconciliation(tmp_path, options):
    result = analysis(tmp_path, **options)
    assert not [v for v in result.values if v.statement == "key_accounting"]
    assert any("主要会计数据" in reason for reason in result.refusals)


@pytest.mark.parametrize("changes", [
    {"metric": "revenue"}, {"scope": "parent"}, {"row_slot": 3},
    {"end": date(2025, 6, 30)}, {"summary_proof": {}},
])
def test_tampered_summary_proof_or_growth_column_cannot_be_used(tmp_path, changes):
    source = next(v for v in analysis(tmp_path).values if v.metric == "parent_profit_ex_nonrecurring")
    if "row_slot" in changes:
        changes = {"row": source.row.model_copy(update={"slot": changes["row_slot"]})}
    with pytest.raises(ValueError):
        DimensionValue.model_validate(source.model_copy(update=changes).model_dump())
