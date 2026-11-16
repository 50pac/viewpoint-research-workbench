"""Native source tests cover matching periods, average balances and refusal locality."""

import hashlib
from datetime import date
from decimal import Decimal

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive._financial_pdf import capture_pdf
from viewpoint_archive.financial_dimensions import (
    DimensionValue,
    analyze_dimension_evidence,
    dimension_results,
)


def statement_pdf(
    path,
    *,
    scope="合并",
    unit="单位：元 币种：人民币",
    missing_inventory=False,
    balance_header="2025年12月31日",
    flow_header="2025年度",
    split=False,
    seam="",
    cost_row=("营业成本", "600", "500"),
    capex="30",
    header_padding=False,
    header_conflict=False,
    title_number="",
    contract_row=None,
    impairment_row=None,
    continuation_drift=None,
    accounting_summary=None,
    summary_unit="单位：元 币种：人民币",
    quarter_summary=False,
    summary_next_other_table=False,
    cash_bridge=None,
    income_title_at_foot=None,
):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(str(path), pagesize=(600, 800), invariant=1)

    def grid(rows, top=680, xs=(40, 310, 430, 560)):
        for i in range(len(rows) + 1):
            pdf.line(xs[0], top - i * 16, xs[-1], top - i * 16)
        for x in xs:
            pdf.line(x, top, x, top - len(rows) * 16)
        if header_padding and rows[0][0] == "项目":
            for left, right in zip(xs, xs[1:]):
                pdf.line(left + 5, top, left + 5, top - 16)
                pdf.line(right - 5, top, right - 5, top - 16)
            if header_conflict:
                pdf.drawString(xs[1] - 5, top - 11, "注")
        for i, row in enumerate(rows):
            for x, text in zip(xs[:-1], row, strict=True):
                pdf.drawString(x + (7 if i == 0 and header_padding and rows[0][0] == "项目" else 2),
                               top - i * 16 - 11, text)

    def heading(title, caption):
        pdf.setFont("STSong-Light", 8)
        pdf.drawString(40, 790, "样本股份有限公司2025年第一季度报告" if quarter_summary else "样本股份有限公司2025年年度报告")
        pdf.drawString(40, 760, title_number + scope + title)
        pdf.drawString(40, 740, caption)
        pdf.drawString(40, 720, unit)

    balance = [
        ("项目", balance_header, "2024年12月31日"),
        ("流动资产：", "", ""),
        ("货币资金", "100", "90"),
        ("应收账款", "60", "40"),
        ("存货", "" if missing_inventory else "80", "60"),
        ("预付款项", "20", "10"),
        ("流动资产合计", "260", "200"),
        ("非流动资产：", "", ""),
        ("资产总计", "500", "400"),
        ("流动负债：", "", ""),
        ("应付账款", "70", "50"),
        ("短期借款", "30", "20"),
        ("流动负债合计", "130", "110"),
        ("非流动负债：", "", ""),
        ("长期借款", "20", "10"),
        ("应付债券", "0", "0"),
        ("租赁负债", "0", "0"),
        ("负债合计", "200", "160"),
        ("归属于母公司所有者权益合计", "300", "240"),
        ("所有者权益合计", "300", "240"),
        ("负债和所有者权益总计", "500", "400"),
    ]
    if contract_row:
        balance.insert(4, contract_row)
    heading("资产负债表", balance_header if quarter_summary else "2025年12月31日")
    if split:
        grid(balance[:9])
        pdf.drawString(280, 30, "1/4")
        pdf.showPage()
        pdf.setFont("STSong-Light", 8)
        pdf.drawString(40, 790, "样本股份有限公司2025年年度报告")
        if seam:
            pdf.drawString(40, 770, seam)
        grid(balance[9:], top=740, xs=continuation_drift or (40, 310, 430, 560))
    else:
        grid(balance)
    pdf.showPage()
    heading("利润表", "2025年1—3月" if quarter_summary else "2025年1—12月")
    if income_title_at_foot is not None:
        # Title, period and unit end one page; the grid opens the next.
        pdf.drawString(280, 30, "2/4")
        pdf.showPage()
        pdf.setFont("STSong-Light", 8)
        pdf.drawString(40, 790, "样本股份有限公司2025年年度报告")
        if income_title_at_foot:
            pdf.drawString(40, 760, income_title_at_foot)
    grid(
        [
            ("项目", flow_header, "2024年1—3月" if quarter_summary else "2024年度"),
            ("营业收入", "1000", "900"),
            cost_row,
            *([impairment_row] if impairment_row else []),
            ("归属于母公司股东的净利润", "90", "75"),
            ("净利润", "100", "80"),
        ]
    )
    pdf.showPage()
    heading("现金流量表", "2025年1—3月" if quarter_summary else "2025年1—12月")
    grid(
        [
            ("项目", flow_header, "2024年1—3月" if quarter_summary else "2024年度"),
            ("经营活动产生的现金流量净额", "120", "100"),
            ("购建固定资产、无形资产和其他长期资产支付的现金", capex, "25"),
            *([(label,*cash_bridge[metric]) for metric,label in (
                ("investing_cash_flow","投资活动产生的现金流量净额"),
                ("financing_cash_flow","筹资活动产生的现金流量净额"),
                ("fx_cash_effect","四、汇率变动对现金及现金等价物的影响"),
                ("cash_net_change","五、现金及现金等价物净增加额")) if metric in cash_bridge] if cash_bridge else []),
            ("六、期末现金及现金等价物余额", "100", "90"),
        ]
    )
    if accounting_summary is not None:
        pdf.showPage()
        pdf.setFont("STSong-Light", 8)
        pdf.drawString(40,720,summary_unit)
        pdf.setFont("STSong-Light", 3.3)
        summary_rows=[
            ("主要会计数据","2025年","2024年","本期比上年同期增减(%)","2023年"),
            ("营业收入",str(accounting_summary),"900","11.11","800"),
            ("归属于上市公司股东的净利润","90","75","20","70"),
            ("归属于上市公司股东的扣除非经常性损益的净利润","85","72","18","68"),
            ("经营活动产生的现金流量净额","120","100","20","90"),
        ]
        if quarter_summary:
            summary_rows=[("项目","本报告期","上年同期","本报告期比上年同期增减(%)"),
                          *(row[:4] for row in summary_rows[1:])]
        grid(summary_rows,xs=(40,310,390,470,560) if quarter_summary else (40,310,370,430,500,560))
        if summary_next_other_table:
            pdf.showPage()
            pdf.setFont("STSong-Light", 8)
            pdf.drawString(40,740,"股本变动情况")
            grid([("项目","期末股本","期初股本"),("股份总数","100","90")])
    pdf.save()
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    return capture_pdf(path, expected_sha256=sha, pages=tuple(range(1, (5 if split else 4)+(accounting_summary is not None)+summary_next_other_table+(income_title_at_foot is not None))))


def report(tmp_path, **kwargs):
    return analyze_dimension_evidence(statement_pdf(tmp_path / "statements.pdf", **kwargs), "600001-2025FY")


def test_subpoint_outer_rescaling_preserves_original_continuation_values(tmp_path):
    result = report(tmp_path, split=True, continuation_drift=(40, 310.2, 431.04, 560.4))
    assert any(v.metric == "total_liabilities" and v.amount_cny == 200 for v in result.values), result.refusals
    assert not any("续页格槽边界" in refusal for refusal in result.refusals)
    for value in result.values:
        assert DimensionValue.model_validate(value.model_dump()) == value


def test_statement_title_at_the_foot_of_a_page_binds_the_table_opening_the_next(tmp_path):
    result = report(tmp_path, income_title_at_foot="")
    by = {(v.metric, v.end.year): v for v in result.values if v.statement == "income"}
    assert by["revenue", 2025].amount_cny == 1000 and by["parent_profit", 2024].amount_cny == 75
    assert not any("没有同页原生格槽" in refusal for refusal in result.refusals)
    for value in result.values:
        assert DimensionValue.model_validate(value.model_dump()) == value


def test_unexplained_text_between_a_page_foot_title_and_the_next_page_table_refuses(tmp_path):
    result = report(tmp_path, income_title_at_foot="以下为母公司口径补充资料")
    assert not any(v.statement == "income" for v in result.values)
    assert any("未解释正文" in refusal for refusal in result.refusals)


def test_redrawn_outer_frame_with_unchanged_interior_columns_still_continues(tmp_path):
    # A real quarterly report widened only the outer frame of a continued table by 1.4 pt.
    result = report(tmp_path, split=True, continuation_drift=(38.6, 310, 430, 561.4))
    assert any(v.metric == "total_liabilities" and v.amount_cny == 200 for v in result.values), result.refusals
    assert not any("续页格槽边界" in refusal for refusal in result.refusals)


def test_outer_frame_drift_does_not_excuse_a_moved_interior_column(tmp_path):
    result = report(tmp_path, split=True, continuation_drift=(38.6, 310, 433, 561.4))
    assert any("续页格槽边界" in refusal for refusal in result.refusals)
    assert not any(v.metric == "total_liabilities" for v in result.values)


def test_interior_competing_column_still_refuses_despite_small_outer_drift(tmp_path):
    result = report(tmp_path, split=True, continuation_drift=(40, 310, 435, 560.4))
    assert any("续页格槽边界" in refusal for refusal in result.refusals)
    assert not any(v.metric == "total_liabilities" for v in result.values)


def test_ordinary_summary_requires_all_six_native_amounts_and_replays(tmp_path):
    from copy import deepcopy
    result=report(tmp_path,accounting_summary=1000)
    values=[v for v in result.values if v.metric=="parent_profit_ex_nonrecurring"]
    assert sorted(v.amount_cny for v in values)==[72,85],result.refusals
    assert not any(reason.startswith("第4页主要会计数据：") for reason in result.refusals)
    for value in values:
        assert value.summary_proof["version"]=="reconciled-summary-native-v2"
        assert len(value.summary_proof["anchors"])==6
        assert DimensionValue.model_validate(value.model_dump())==value
        damaged=deepcopy(value.model_dump())
        damaged["summary_proof"]["anchors"][0]["scope"]="parent"
        with pytest.raises(ValueError):
            DimensionValue.model_validate(damaged)
        damaged=deepcopy(value.model_dump())
        damaged["row"]["slot"]=3
        with pytest.raises(ValueError):
            DimensionValue.model_validate(damaged)


def test_complete_q1_summary_does_not_absorb_following_stock_table(tmp_path):
    evidence=statement_pdf(tmp_path/"q1-complete.pdf",scope="合并",balance_header="2025年3月31日",
        flow_header="2025年1—3月",accounting_summary=1000,quarter_summary=True,summary_next_other_table=True)
    result=analyze_dimension_evidence(evidence,"600001-2025Q1")
    values=[v for v in result.values if (v.summary_proof or {}).get("version")=="reconciled-summary-native-v2"]
    assert sorted(v.amount_cny for v in values)==[72,85],result.refusals
    assert all(len(v.summary_proof["tables"])==1 for v in values)
    assert all(v.evidence[0].physical_page==4 for v in values)
    assert all(v.end==date(2025 if v.amount_cny==85 else 2024,3,31) for v in values)
    for value in values:
        assert DimensionValue.model_validate(value.model_dump())==value


@pytest.mark.parametrize("settings",[{"accounting_summary":999},
    {"accounting_summary":1000,"scope":"母公司"},
    {"accounting_summary":1000,"summary_unit":"单位：万元 币种：人民币"},
    {"accounting_summary":1000,"summary_unit":"单位：元 币种：美元"}])
def test_ordinary_summary_rejects_mismatch_parent_only_and_conflicting_units(tmp_path,settings):
    result=report(tmp_path,**settings)
    assert not any(v.metric=="parent_profit_ex_nonrecurring" for v in result.values)


def test_quarter_front_matter_has_separate_bounded_capture_without_false_omission(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from viewpoint_archive import financial_dimensions as module
    sha="a"*64
    pages=[SimpleNamespace(number=n,text="合并利润表2026年1-3月 单位：元" if n in {5,9,13,17} else "普通正文")
           for n in range(1,21)]
    document=SimpleNamespace(sha256=sha,pages=pages)
    monkeypatch.setattr(module,"load_reading_record",lambda path:(document,SimpleNamespace(source_sha256=sha)))
    captures=[]
    def capture(path,**kwargs):
        captures.append(kwargs)
        return SimpleNamespace(pages=())
    monkeypatch.setattr(module,"capture_pdf",capture)
    monkeypatch.setattr(module,"analyze_dimension_evidence",lambda evidence,filing_id,**kwargs:kwargs)
    result=module.prepare_dimensions(tmp_path/"not-read.pdf",tmp_path,filing_id="600001-2026Q1",expected_sha256=sha)
    assert [len(row["pages"]) for row in captures]==[16,4]
    assert captures[1]["pages"]==(1,2,3,4)
    assert all(row["expected_sha256"]==sha for row in captures)
    assert result["omitted_candidate_pages"]==()
    assert result["attempted_pages"]==tuple(range(1,21))


def test_source_bound_liquidity_average_turnover_and_cash_matching(tmp_path):
    r = report(tmp_path)
    by = {d.key: d for d in r.dimensions}
    assert by["current_ratio"].result == 2
    assert abs(by["quick_ratio"].result - Decimal(160) / 130) < Decimal("1e-25")
    assert by["liabilities_assets"].result == 40
    assert by["receivables_days"].result == Decimal("18.25")
    assert abs(by["inventory_days"].result - Decimal(70) / 600 * 365) < Decimal("1e-25")
    assert by["payables_days_cost_proxy"].result == Decimal("36.5")
    assert abs(by["roe_simple_average"].result - Decimal(90) / 270 * 100) < Decimal("1e-25")
    assert by["cash_net_profit"].result == Decimal("1.2")
    assert by["cash_after_capex"].result == 90
    assert by["balance_identity"].result == 0
    assert by["net_cash"].status == "needs_evidence"
    assert "current_interest_bearing_debt:end" in by["net_cash"].gaps
    assert by["payables_days_purchases"].status == "needs_evidence"
    assert "替代" in "".join(by["cash_cycle_cost_proxy"].limitations)
    assert all(d.observation_ids and d.inputs and d.formula for d in r.dimensions if d.status == "calculated")
    assert all(v.evidence and v.row.value_id for v in r.values)


def test_partial_debt_lines_give_a_labelled_floor_never_a_full_total_or_a_zero(tmp_path):
    r = report(tmp_path)
    by = {d.key: d for d in r.dimensions}
    # One line (due within a year) has no source cell, so the full measures stay open.
    assert by["interest_bearing_debt"].status == by["net_cash"].status == "needs_evidence"
    ending = {v.metric: v.amount_cny for v in r.values if v.temporal == "instant" and v.end == date(2025, 12, 31)}
    bound = ("short_term_borrowings", "long_term_borrowings", "bonds_payable", "lease_liabilities")
    floor, ceiling = by["interest_bearing_debt_floor"], by["net_cash_ceiling"]
    assert floor.status == ceiling.status == "calculated"
    assert floor.result == sum(ending[m] for m in bound)
    assert ceiling.result == by["net_cash"].inputs[0].amount_cny - floor.result
    assert "下限" in floor.name and "上限" in ceiling.name
    assert "一年内到期的有息债务" in "".join(floor.limitations) and "未按零处理" in "".join(floor.limitations)
    assert "不高于" in "".join(ceiling.limitations)
    assert all(d.observation_ids and d.inputs and d.formula for d in (floor, ceiling))
    # Nothing bound at all: no floor is invented.
    stripped = [v for v in r.values if v.metric not in bound]
    from viewpoint_archive.financial_dimensions import dimension_results
    keys = {d.key for d in dimension_results(stripped, "600001-2025FY")}
    assert not keys & {"interest_bearing_debt_floor", "net_cash_ceiling"}


def test_missing_amount_never_zero_only_affected_dimensions_stop(tmp_path):
    r = report(tmp_path, missing_inventory=True)
    by = {d.key: d for d in r.dimensions}
    assert by["inventory_days"].status == by["quick_ratio"].status == "needs_evidence"
    assert by["current_ratio"].result == 2
    assert any("存货" in s and "未补零" in s for s in r.refusals)


def test_blank_header_padding_recovers_columns_and_keeps_original_slots(tmp_path):
    evidence = statement_pdf(tmp_path / "padded.pdf", header_padding=True, split=True)
    assert len(evidence.pages[0].tables[0].grid[0]) > 4
    result = analyze_dimension_evidence(evidence, "600001-2025FY")
    by = {d.key: d for d in result.dimensions}
    assert by["current_ratio"].result == 2
    assert by["receivables_days"].result == Decimal("18.25")
    assert by["cash_after_capex"].result == 90
    originals = {t.id: t for p in evidence.pages for t in p.tables}
    regions = {r.id: r for p in evidence.pages for r in p.regions}
    for value in result.values:
        row_number = int(value.row.row_id.rsplit(":", 1)[1])
        assert originals[value.row.table_id].grid[row_number][value.row.slot] == value.row.value_id
        assert regions[value.row.value_id].exact_text == value.raw_value
        assert all(regions[p.id].exact_text == p.exact_text and regions[p.id].bbox == p.bbox
                   for p in value.evidence)


def test_header_padding_does_not_hide_extra_text_or_relabel_wrong_period(tmp_path):
    conflicting = report(tmp_path, header_padding=True, header_conflict=True)
    assert not conflicting.values
    assert conflicting.refusals
    wrong_period = report(tmp_path, header_padding=True,
                          balance_header="2025年6月30日", flow_header="2025年半年度")
    assert not wrong_period.values
    assert wrong_period.refusals


def test_parent_scope_retained_but_not_combined_with_consolidated(tmp_path):
    r = report(tmp_path, scope="母公司")
    assert r.values and all(v.scope == "parent" for v in r.values)
    assert all(d.status == "needs_evidence" for d in r.dimensions)


def test_wrong_balance_date_or_income_interval_not_silently_relabelled(tmp_path):
    r = report(tmp_path, balance_header="2025年6月30日", flow_header="2025年半年度")
    assert not r.values
    assert r.refusals


def test_geometric_continuation_preserves_balances_but_unexplained_seam_refuses(tmp_path):
    r = report(tmp_path, split=True)
    by = {d.key: d for d in r.dimensions}
    assert by["current_ratio"].result == 2
    assert any(p.role == "continuation" for v in r.values for p in v.evidence)
    r = report(tmp_path, split=True, seam="本表仅适用母公司")
    by = {d.key: d for d in r.dimensions}
    assert by["current_ratio"].status == "needs_evidence"
    assert by["receivables_days"].result == Decimal("18.25")


@pytest.mark.parametrize(
    "field,change",
    [("metric", "total_assets"), ("scope", "parent"), ("end", date(2026, 12, 31)), ("scale", "万元")],
)
def test_bypassed_model_mutation_cannot_be_used_as_a_fact(tmp_path, field, change):
    r = report(tmp_path)
    source = next(v for v in r.values if v.metric == "current_assets" and v.end.year == 2025)
    with pytest.raises(ValueError):
        DimensionValue.model_validate(source.model_copy(update={field: change}).model_dump())


def test_conflicting_candidates_localize_refusal(tmp_path):
    r = report(tmp_path)
    value = next(v for v in r.values if v.metric == "current_assets" and v.end.year == 2025)
    changed = value.model_copy(update={"pdf_sha256": "b" * 64, "observation_id": "alternate"})
    results = {d.key: d for d in dimension_results((*r.values, changed), r.filing_id)}
    assert results["current_ratio"].status == "not_comparable"
    assert results["inventory_days"].status == "calculated"


def test_explicit_deduction_cost_normalizes_only_calculation_and_keeps_original_sign(tmp_path):
    r = report(tmp_path, cost_row=("减：营业成本", "(600)", "(500)"))
    by = {d.key: d for d in r.dimensions}
    assert by["inventory_days"].status == "calculated"
    assert any(v.amount_cny == Decimal(-600) for v in by["inventory_days"].inputs)
    assert "计算支出时转为正额" in "".join(by["inventory_days"].limitations)
    assert "原格-600" in by["inventory_days"].substituted_formula
    r = report(tmp_path, cost_row=("营业成本", "(600)", "(500)"), capex="-30")
    by = {d.key: d for d in r.dimensions}
    assert by["inventory_days"].status == "not_comparable"
    assert by["cash_after_capex"].status == "not_comparable"


@pytest.mark.parametrize("number", ["1、", "2.", "三、", "3．"])
def test_conventional_statement_numbers_preserve_original_scope_evidence(tmp_path, number):
    result = report(tmp_path, title_number=number)
    assert next(d for d in result.dimensions if d.key == "current_ratio").result == 2
    assert next(d for d in result.dimensions if d.key == "cash_after_capex").result == 90
    assert result.values
    for value in result.values:
        assert next(p.exact_text for p in value.evidence if p.role == "scope").startswith(number)
        assert DimensionValue.model_validate_json(value.model_dump_json()).model_dump(mode="json") == value.model_dump(mode="json")


@pytest.mark.parametrize("number", ["预计1、", "注1、", "1、预测"])
def test_numbered_title_normalization_does_not_strip_qualifying_or_forecast_words(tmp_path, number):
    result = report(tmp_path, title_number=number)
    assert not result.values
