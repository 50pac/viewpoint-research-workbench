"""Quarterly relative periods require dated originals, scope and row geometry."""

import copy
import hashlib
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive._financial_pdf import capture_pdf
from viewpoint_archive.financial_dimensions import DimensionValue, analyze_dimension_evidence


def quarter_pdf(path, *, restated=False, dated_year=2025, security="600001", unit="单位：元",
                foreign=False, seam="", blank_inventory=False, split_header=False, inset=False,
                changes_table=True, native_date=None, report_quarter=1, flow_caption="",
                ytd_titles=False, balance_header=("项目", "期末余额", "期初余额"),
                question="公司是否需追溯调整或重述以前年度会计数据", answer=True):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(str(path), pagesize=(600, 800), invariant=1)
    page = 1

    def header():
        pdf.setFont("STSong-Light", 8)
        pdf.drawString(40, 780, f"样本股份有限公司2025年第{'一' if report_quarter == 1 else '三'}季度报告")
        pdf.drawString(280, 20, str(page))

    def next_page():
        nonlocal page
        pdf.showPage()
        page += 1
        header()

    def grid(rows, xs=(40, 250, 400, 560), top=650, font_size=8):
        pdf.setFont("STSong-Light", font_size)
        height = 18
        for i in range(len(rows) + 1):
            pdf.line(xs[0], top - i * height, xs[-1], top - i * height)
        for x in xs:
            pdf.line(x, top, x, top - len(rows) * height)
        if inset:
            for a, b in zip(xs, xs[1:]):
                pdf.line(a + 5, top, a + 5, top - height)
                pdf.line(b - 5, top, b - 5, top - height)
        for i, row in enumerate(rows):
            for col, text in enumerate(row):
                pdf.drawString(xs[col] + (7 if i == 0 and inset else 2), top - i * height - 12, text)
        pdf.setFont("STSong-Light", 8)

    header()
    pdf.drawString(40, 750, "证券代码：" + security + " 证券简称：样本")
    if foreign:
        pdf.drawString(40, 720, "功能货币为美元")
    next_page()
    pdf.drawString(40, 740, "（一）主要会计数据和财务指标")
    pdf.drawString(40, 720, question)
    if answer:
        pdf.drawString(40, 700, "追溯调整或重述：否" if not restated else "追溯调整或重述：是")
    if restated:
        grid([
            ("", "本报告期", "上年同期", "", "本报告期比上年同期增减（%）"),
            ("", "", "调整前", "调整后", "调整后"),
            ("营业收入（元）", "1000", "900", "900", "11.11%"),
            ("归属于上市公司股东的净利润（元）", "90", "75", "70", "28.57%"),
            ("归属于上市公司股东的扣除非经常性损益的净利润（元）", "80", "65", "60", "33.33%"),
            ("经营活动产生的现金流量净额（元）", "120", "100", "100", "20.00%"),
        ], xs=(10, 320, 380, 440, 500, 595), top=670, font_size=5)
    else:
        grid([
        ("", "本报告期", "上年同期", "本报告期比上年同期增减（%）"),
        ("营业收入（元）", "1000", "900", "11.11%"),
        ("归属于上市公司股东的净利润（元）", "90", "75", "20.00%"),
        ("归属于上市公司股东的扣除", "80", "70", "14.29%"),
        ("非经常性损益的净利润（元）", "", "", ""),
        ("经营活动产生的现金流量净额（元）", "120", "100", "20.00%"),
        ], xs=(40, 285, 370, 455, 590), top=670, font_size=6)
    next_page()
    if changes_table:
        grid([
            ("资产负债表项目", f"{dated_year}年3月31日", f"{dated_year - 1}年12月31日", "变动比例", "变动说明"),
            ("货币资金", "100", "90", "11.11%", "经营收款"),
            ("利润表及现金流量表项目", f"{dated_year}年1-3月", f"{dated_year - 1}年1-3月", "变动比例", "变动说明"),
            ("营业收入", "1000", "900", "11.11%", "销售增加"),
        ], xs=(40, 240, 330, 420, 485, 595), top=700)
    next_page()
    pdf.drawString(40, 740, "1、合并资产负债表")
    pdf.drawString(40, 720, "编制单位：样本股份有限公司")
    if native_date:
        pdf.drawString(300, 710, native_date)
    pdf.drawString(40, 700, unit)
    grid([
        balance_header,
        ("流动资产：", "", ""),
        ("货币资金", "100", "90"),
        ("应收账款", "60", "40"),
        ("存货", "" if blank_inventory else "80", "60"),
        ("预付款项", "20", "10"),
        ("流动资产合计", "260", "200"),
        ("非流动资产：", "", ""),
        ("资产总计", "500", "400"),
        ("流动负债：", "", ""),
        ("应付账款", "70", "50"),
        ("流动负债合计", "130", "110"),
        ("非流动负债：", "", ""),
        ("负债合计", "200", "160"),
        ("归属于母公司所有者权益合计", "300", "240"),
        ("所有者权益合计", "300", "240"),
        ("负债和所有者权益总计", "500", "400"),
    ])
    next_page()
    if split_header:
        pdf.drawString(40, 90, "2、合并利润表")
        pdf.drawString(40, 70, unit)
        next_page()
        if seam:
            pdf.drawString(40, 735, seam)
    else:
        pdf.drawString(40, 740, "2、合并年初到报告期末利润表" if ytd_titles else "2、合并利润表")
        if flow_caption:
            pdf.drawString(40, 720, flow_caption)
        pdf.drawString(40, 700, unit)
    grid([
        ("项目", "本期发生额", "上期发生额"),
        ("一、营业总收入", "1000", "900"),
        ("其中：营业收入", "1000", "900"),
        ("其中：营业成本", "600", "500"),
        ("四、利润总额", "120", "100"),
        ("五、净利润", "100", "80"),
        ("1.归属于母公司所有者的净利润", "90", "70" if restated else "75"),
    ])
    next_page()
    pdf.drawString(40, 740, "3、合并年初到报告期末现金流量表" if ytd_titles else "3、合并现金流量表")
    if flow_caption:
        pdf.drawString(40, 720, flow_caption)
    pdf.drawString(40, 700, unit)
    grid([
        ("项目", "本期发生额", "上期发生额"),
        ("销售商品、提供劳务收到的现金", "1100", "950"),
        ("经营活动产生的现金流量净额", "120", "100"),
        ("购建固定资产、无形资产和其他长期", "30", "25"),
        ("资产支付的现金", "", ""),
        ("六、期末现金及现金等价物余额", "100", "90"),
    ])
    pdf.save()
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    return capture_pdf(path, expected_sha256=sha, pages=tuple(range(1, page + 1)))


def test_relative_quarter_periods_native_rows_and_deducted_profit(tmp_path):
    evidence = quarter_pdf(tmp_path / "quarter.pdf", inset=True, split_header=True)
    result = analyze_dimension_evidence(evidence, "600001-2025Q1")
    assert len(result.values) == 46
    values = {(v.metric, v.end): v for v in result.values}
    revenue = values["revenue", date(2025, 3, 31)]
    assert revenue.amount_cny == 1000 and revenue.start == date(2025, 1, 1)
    assert values["cash_capex", date(2025, 3, 31)].amount_cny == 30
    assert values["parent_profit_ex_nonrecurring", date(2025, 3, 31)].amount_cny == 80
    assert values["cash", date(2024, 12, 31)].temporal == "instant"
    dimensions = {d.key: d for d in result.dimensions}
    assert dimensions["current_ratio"].result == 2
    assert dimensions["cash_after_capex"].result == 90
    assert dimensions["nonrecurring_parent_profit"].result == 10
    assert any("未单列币种" in text for text in dimensions["current_ratio"].limitations)
    assert result.project_model_calls == 0


@pytest.mark.parametrize("options", [
    {"dated_year": 2024}, {"security": "600002"}, {"unit": "单位：美元"},
    {"foreign": True}, {"split_header": True, "seam": "母公司专用报表"},
])
def test_unknown_period_subject_currency_or_cross_page_scope_never_silently_binds(tmp_path, options):
    result = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf", **options), "600001-2025Q1")
    if options.get("seam"):
        assert not any(v.statement == "income" for v in result.values)
    else:
        assert not result.values


def test_blank_native_amount_stays_missing(tmp_path):
    result = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf", blank_inventory=True), "600001-2025Q1")
    assert not any(v.metric == "inventory" and v.end == date(2025, 3, 31) for v in result.values)
    assert next(d for d in result.dimensions if d.key == "quick_ratio").status == "needs_evidence"


@pytest.mark.parametrize("field,value", [
    ("start", "2025-02-01"), ("end", "2025-12-31"), ("adjustment", "restated"),
    ("scope", "parent"), ("amount_cny", "999"), ("metric", "parent_profit"),
])
def test_relative_value_fields_must_replay_original_proof(tmp_path, field, value):
    result = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf"), "600001-2025Q1")
    raw = next(v.model_dump(mode="json") for v in result.values if v.metric == "revenue")
    raw[field] = value
    with pytest.raises(ValueError):
        DimensionValue.model_validate(raw)


def test_relative_proof_source_mutation_and_unknown_basis_rejected(tmp_path):
    result = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf"), "600001-2025Q1")
    raw = next(v.model_dump(mode="python") for v in result.values if v.metric == "revenue")
    corrupt = copy.deepcopy(raw)
    corrupt["relative_proof"]["dated_table"]["regions"][0]["exact_text"] = "2024年1-3月"
    with pytest.raises(ValueError, match="原文、坐标或原件身份"):
        DimensionValue.model_validate(corrupt)
    raw["relative_proof"]["currency_basis"] = "assumed"
    with pytest.raises(ValueError, match="币种披露识别"):
        DimensionValue.model_validate(raw)


def test_summary_amount_needs_all_six_reconciled_main_statement_anchors(tmp_path):
    result = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf"), "600001-2025Q1")
    raw = next(v.model_dump(mode="python") for v in result.values if v.metric == "parent_profit_ex_nonrecurring")
    raw["relative_proof"]["anchors"] = raw["relative_proof"]["anchors"][:-1]
    with pytest.raises(ValueError, match="六个原格"):
        DimensionValue.model_validate(raw)


def test_adjusted_prior_columns_are_preserved_and_unknown_disclosure_cannot_downgrade(tmp_path):
    result = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf", restated=True), "600001-2025Q1")
    prior = next(v for v in result.values if v.metric == "parent_profit" and v.end.year == 2024)
    assert prior.amount_cny == 70 and prior.adjustment == "restated"
    deducted = next(v for v in result.values if v.metric == "parent_profit_ex_nonrecurring" and v.end.year == 2024)
    assert deducted.amount_cny == 60 and deducted.adjustment == "restated"
    corrupt = prior.model_dump(mode="python")
    corrupt["relative_proof"]["restatement"] = None
    corrupt["adjustment"] = "not_stated"
    with pytest.raises(ValueError, match="重述标记与原文"):
        DimensionValue.model_validate(corrupt)
    corrupt = prior.model_dump(mode="python")
    del corrupt["relative_proof"]["restatement_answer"]
    with pytest.raises(ValueError, match="证明结构不完整"):
        DimensionValue.model_validate(corrupt)


def test_old_value_shape_does_not_gain_null_relative_proof(tmp_path):
    result = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf"), "600001-2025Q1")
    value = result.values[0]
    assert value.relative_proof is not None
    # New field serializes only when present; old frozen JSON remains unchanged.
    assert DimensionValue.model_fields["relative_proof"].exclude_if(None)
    assert not DimensionValue.model_fields["relative_proof"].exclude_if({"version": "x"})
    assert Decimal(value.raw_value.replace(",", "")) == value.original_decimal


def context_boundary_pdf(path, text, *, placement="table", factory=quarter_pdf):
    """Put an actual context switch into a native grid or its leading gap."""
    original = canvas.Canvas

    class ContextCanvas(original):
        def drawString(self, x, y, content, *args, **kwargs):
            if content.endswith("合并利润表"):
                self.income_context = True
            elif content.endswith(("合并现金流量表", "合并资产负债表")):
                self.income_context = False
            active = getattr(self, "income_context", False)
            if active and placement == "table" and content == "四、利润总额":
                self.changed_row = y
                content = text
            elif active and placement == "table" and getattr(self, "changed_row", None) == y and x > 100:
                return None
            result = super().drawString(x, y, content, *args, **kwargs)
            if active and placement == "gap" and content == "单位：元":
                super().drawString(40, y - 20, text)
            return result

    with patch.object(canvas, "Canvas", ContextCanvas):
        return factory(path)


@pytest.mark.parametrize("text", ["母公司利润表", "公司利润表", "个别财务报表", "单位：千元", "2024年1-3月", "调整后"])
def test_first_quarter_grid_cannot_inherit_context_past_an_embedded_scope_unit_or_period(tmp_path, text):
    result = analyze_dimension_evidence(context_boundary_pdf(tmp_path / "changed-grid.pdf", text), "600001-2025Q1")
    assert not any(value.statement == "income" for value in result.values)
    assert any("新的范围" in reason for reason in result.refusals)


def test_quarter_unit_to_first_grid_gap_cannot_hide_parent_company_context(tmp_path):
    result = analyze_dimension_evidence(context_boundary_pdf(tmp_path / "changed-gap.pdf", "母公司专用报表", placement="gap"),
                                       "600001-2025Q1")
    assert not any(value.statement == "income" for value in result.values)
    assert any("首表之间" in reason for reason in result.refusals)


def test_quarter_matching_date_caption_between_unit_and_first_grid_remains_valid(tmp_path):
    result = analyze_dimension_evidence(context_boundary_pdf(tmp_path / "valid-gap.pdf", "2025年3月31日", placement="gap"),
                                       "600001-2025Q1")
    assert next(value for value in result.values if value.metric == "consolidated_net_profit" and value.end.year == 2025).amount_cny == 100


# v2 proves Q1 from the original balance date rather than an optional changes table.
def test_q1_native_balance_date_without_optional_changes_table(tmp_path):
    evidence = quarter_pdf(tmp_path / "native-q1.pdf", changes_table=False,
                           native_date="2025年3月31日", inset=True)
    result = analyze_dimension_evidence(evidence, "600001-2025Q1")
    by = {(v.metric, v.end): v for v in result.values}
    assert by["revenue", date(2025, 3, 31)].amount_cny == 1000
    assert by["parent_profit", date(2025, 3, 31)].amount_cny == 90
    assert by["operating_cash_flow", date(2025, 3, 31)].amount_cny == 120
    assert by["parent_profit_ex_nonrecurring", date(2025, 3, 31)].amount_cny == 80
    assert by["cash", date(2024, 12, 31)].temporal == "instant"
    assert {v.relative_proof["version"] for v in result.values} == {
        "quarter-relative-native-v2", "quarter-summary-native-v2"}
    assert next(d for d in result.dimensions if d.key == "current_ratio").result == 2
    assert not any("缺少唯一明确的人民币单位或期间" in x for x in result.refusals)
    for value in result.values:
        assert DimensionValue.model_validate_json(value.model_dump_json()).model_dump(mode="json") == value.model_dump(mode="json")


@pytest.mark.parametrize("options", [
    {"native_date": None}, {"native_date": "2024年3月31日"},
    {"native_date": "2025年6月30日"}, {"native_date": "2025年3月31日", "security": "600002"},
    {"native_date": "2025年3月31日", "foreign": True},
    {"native_date": "2025年3月31日", "unit": "单位：美元"},
])
def test_q1_native_unknown_date_currency_identity_or_adjustment_stays_unbound(tmp_path, options):
    evidence = quarter_pdf(tmp_path / "unsafe-q1.pdf", changes_table=False, **options)
    result = analyze_dimension_evidence(evidence, "600001-2025Q1")
    assert not result.values


def test_native_restatement_has_versioned_proof_and_comparative_basis(tmp_path):
    evidence = quarter_pdf(tmp_path / "restated-native.pdf", changes_table=False,
                           native_date="2025年3月31日", restated=True,
                           question="公司需追溯调整或重述以前年度会计数据", answer=False)
    result = analyze_dimension_evidence(evidence, "600001-2025Q1")
    values = [v for v in result.values if v.statement in {"balance", "income", "cash_flow"}]
    assert values and all(v.relative_proof["version"] == "quarter-relative-native-v3" for v in values)
    assert next(v for v in values if v.metric == "revenue" and v.end.year == 2024).adjustment == "restated"
    assert next(v for v in values if v.metric == "revenue" and v.end.year == 2025).adjustment == "not_stated"
    _roundtrip(result)
    raw = next(v.model_dump(mode="python") for v in values if v.metric == "revenue")
    raw["relative_proof"]["version"] = "quarter-relative-native-v2"
    with pytest.raises(ValueError):
        DimensionValue.model_validate(raw)


def test_existing_conflicting_dated_table_cannot_be_bypassed_with_native_date(tmp_path):
    evidence = quarter_pdf(tmp_path / "date-conflict.pdf", native_date="2025年3月31日", dated_year=2024)
    result = analyze_dimension_evidence(evidence, "600001-2025Q1")
    assert not result.values
    assert any("冲突" in x for x in result.refusals)


@pytest.mark.parametrize("caption", ["", "2025年7-9月"])
def test_q3_relative_flow_never_defaults_to_cumulative_or_single_quarter(tmp_path, caption):
    evidence = quarter_pdf(tmp_path / "ambiguous-q3.pdf", changes_table=False,
                           native_date="2025年9月30日", report_quarter=3, flow_caption=caption)
    result = analyze_dimension_evidence(evidence, "600001-2025Q3")
    assert any(v.statement == "balance" for v in result.values)
    assert not any(v.statement in {"income", "cash_flow", "key_accounting"} for v in result.values)


def test_q3_explicit_cumulative_caption_binds_nine_months_but_not_single_quarter_summary(tmp_path):
    evidence = quarter_pdf(tmp_path / "cumulative-q3.pdf", changes_table=False,
                           native_date="2025年9月30日", report_quarter=3, flow_caption="2025年1-9月")
    result = analyze_dimension_evidence(evidence, "600001-2025Q3")
    flows = [v for v in result.values if v.statement in {"income", "cash_flow"}]
    assert flows and all(v.start.month == 1 and v.start.day == 1 and v.end.month == 9 for v in flows)
    assert next(v for v in flows if v.metric == "revenue" and v.end.year == 2025).amount_cny == 1000
    assert not any(v.metric == "parent_profit_ex_nonrecurring" for v in result.values)
    assert any("单季扣非" in x for x in result.refusals)


def _roundtrip(result):
    for value in result.values:
        assert DimensionValue.model_validate_json(value.model_dump_json()).model_dump(mode="json") == value.model_dump(mode="json")


def test_shenzhen_q3_zero_padded_date_and_year_to_date_titles_bind_nine_months(tmp_path):
    # Shenzhen layout: "2025年09月30日" above the balance sheet, and the cumulative
    # period named in the statement titles instead of a "1-9月" caption.
    evidence = quarter_pdf(tmp_path / "sz-q3.pdf", changes_table=False, native_date="2025年09月30日",
                           report_quarter=3, ytd_titles=True)
    result = analyze_dimension_evidence(evidence, "600001-2025Q3")
    by = {(v.metric, v.end): v for v in result.values}
    assert by["total_assets", date(2025, 9, 30)].amount_cny == 500
    assert by["cash", date(2024, 12, 31)].temporal == "instant"
    flows = [v for v in result.values if v.statement in {"income", "cash_flow"}]
    assert flows and all((v.start.month, v.start.day, v.end.month) == (1, 1, 9) for v in flows)
    assert by["revenue", date(2025, 9, 30)].amount_cny == 1000
    assert by["operating_cash_flow", date(2024, 9, 30)].amount_cny == 100
    _roundtrip(result)


def test_plain_q3_titles_still_need_an_explicit_cumulative_caption(tmp_path):
    evidence = quarter_pdf(tmp_path / "plain-q3.pdf", changes_table=False, native_date="2025年09月30日",
                           report_quarter=3)
    result = analyze_dimension_evidence(evidence, "600001-2025Q3")
    assert not any(v.statement in {"income", "cash_flow"} for v in result.values)


def test_balance_dates_printed_in_the_column_header_prove_the_period(tmp_path):
    evidence = quarter_pdf(tmp_path / "header-dated.pdf", changes_table=False, report_quarter=3, ytd_titles=True,
                           balance_header=("项目", "2025年9月30日", "2024年12月31日"))
    result = analyze_dimension_evidence(evidence, "600001-2025Q3")
    by = {(v.metric, v.end): v for v in result.values}
    assert by["total_assets", date(2025, 9, 30)].amount_cny == 500
    assert by["total_assets", date(2024, 12, 31)].amount_cny == 400
    assert by["revenue", date(2025, 9, 30)].amount_cny == 1000
    assert next(d for d in result.dimensions if d.key == "current_ratio").result == 2
    _roundtrip(result)


@pytest.mark.parametrize("header", [
    ("项目", "2025年6月30日", "2024年12月31日"), ("项目", "2025年9月30日", "2024年9月30日"),
    ("项目", "2024年12月31日", "2025年9月30日"),
])
def test_header_dates_for_another_period_or_order_bind_nothing(tmp_path, header):
    evidence = quarter_pdf(tmp_path / "wrong-header.pdf", changes_table=False, report_quarter=3, ytd_titles=True,
                           balance_header=header)
    assert not analyze_dimension_evidence(evidence, "600001-2025Q3").values


def test_restatement_question_naming_its_cause_is_the_same_question(tmp_path):
    evidence = quarter_pdf(tmp_path / "question.pdf", changes_table=False, native_date="2025年3月31日",
                           question="公司是否因会计政策变更及会计差错更正等追溯调整或重述以前年度会计数据")
    result = analyze_dimension_evidence(evidence, "600001-2025Q1")
    assert {(v.metric, v.end): v for v in result.values}["revenue", date(2025, 3, 31)].amount_cny == 1000
    unrelated = quarter_pdf(tmp_path / "other-question.pdf", changes_table=False, native_date="2025年3月31日",
                            question="公司是否存在其他需要说明的以前年度会计数据")
    assert not analyze_dimension_evidence(unrelated, "600001-2025Q1").values


def test_declarative_no_restatement_binds_without_a_checkbox_answer(tmp_path):
    evidence = quarter_pdf(tmp_path / "declaration.pdf", changes_table=False,
                           native_date="2025年3月31日", answer=False,
                           question="公司无需追溯调整或重述以前年度会计数据")
    result = analyze_dimension_evidence(evidence, "600001-2025Q1")
    assert next(v for v in result.values if v.metric == "revenue" and v.end.year == 2025).amount_cny == 1000
    _roundtrip(result)


def test_contradictory_declaration_and_checkbox_do_not_bind(tmp_path):
    evidence = quarter_pdf(tmp_path / "contradiction.pdf", changes_table=False,
                           native_date="2025年3月31日", restated=True,
                           question="公司无需追溯调整或重述以前年度会计数据")
    assert not analyze_dimension_evidence(evidence, "600001-2025Q1").values


@pytest.mark.parametrize("mutator", [
    lambda raw: raw["relative_proof"]["balance_period_context"]["point"].update(exact_text="2024年3月31日"),
    lambda raw: raw["relative_proof"]["balance_period_context"]["between"].clear(),
    lambda raw: raw["relative_proof"].pop("restatement_answer"),
    lambda raw: raw.update(start="2025-02-01"),
    lambda raw: raw.update(scope="parent"),
])
def test_q1_native_proof_mutation_cannot_change_source_date_scope_or_interval(tmp_path, mutator):
    result = analyze_dimension_evidence(quarter_pdf(tmp_path / "proof-q1.pdf", changes_table=False,
                                        native_date="2025年3月31日"), "600001-2025Q1")
    raw = next(v.model_dump(mode="python") for v in result.values if v.metric == "revenue")
    mutator(raw)
    with pytest.raises(ValueError):
        DimensionValue.model_validate(raw)


def test_native_income_scope_switch_and_missing_continuation_are_not_ignored(tmp_path):
    evidence = quarter_pdf(tmp_path / "native-seam.pdf", changes_table=False,
                           native_date="2025年3月31日", split_header=True, seam="母公司专用报表")
    result = analyze_dimension_evidence(evidence, "600001-2025Q1")
    assert not any(v.statement == "income" for v in result.values)
    evidence = quarter_pdf(tmp_path / "missing-page.pdf", changes_table=False,
                           native_date="2025年3月31日", split_header=True)
    evidence = evidence.model_copy(update={"pages": tuple(p for p in evidence.pages if p.physical_page != 6)})
    result = analyze_dimension_evidence(evidence, "600001-2025Q1")
    assert not any(v.statement == "income" for v in result.values)
