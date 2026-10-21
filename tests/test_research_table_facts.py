"""Strict annual-table ingestion and explicit-unit research comparisons."""
from __future__ import annotations

from decimal import Decimal

import pytest
from test_research_synthesis import _doc

from viewpoint_archive.domain import Page, text_digest
from viewpoint_archive.research_synthesis import build_research_synthesis
from viewpoint_archive.research_table_facts import annual_table_observations

HEADER = "指标/年度 2025A 2026E 2027E 2028E"
PROFIT = "归属母公司净利润（百万元） 19552.80 20774.70 22341.09 24025.30"


def test_explicit_year_nature_metric_unit_and_contiguous_quote_are_preserved():
    source = _doc("table", text="\n".join([HEADER,
        "营业收入（百万元） 302346.78 317540.63 336375.66 355156.11",
        PROFIT, "每股收益EPS（元） 2.09 2.22 2.38 2.56"]))
    result = annual_table_observations(source)
    assert len(result["observations"]) == 12 and not result["gaps"]
    profit = next(r for r in result["observations"] if r["metric"] == "归母净利润" and r["period"] == "2026")
    assert profit["value"] == "20774.70" and profit["unit"] == "百万元"
    assert profit["nature"] == "forecast" and profit["binding"]["header"] == "2026E"
    assert source.pages[0].text[profit["quote"]["start"]:profit["quote"]["end"]] == profit["quote"]["text"]
    assert "2025A" in profit["quote"]["text"] and "20774.70" in profit["quote"]["text"]
    assert {r["nature"] for r in result["observations"] if r["period"] == "2025"} == {"actual"}
    assert {r["unit"] for r in result["observations"] if r["metric"] == "每股收益"} == {"元/股"}


@pytest.mark.parametrize("text,reason", [
    (HEADER+"\n归属母公司净利润 19552.80 20774.70 22341.09 24025.30", "单位"),
    (HEADER+"\n归属母公司净利润（百万元） 19552.80 — 22341.09 24025.30", "不足"),
    (HEADER+"\n归属母公司净利润（百万元） 19552.80 20774.70\n22341.09 24025.30", "不足"),
    (HEADER+"\n"+PROFIT+" 30000.00", "多于"),
    (HEADER+"\n"+PROFIT+"\n年度 2025A 2026E", "多个"),
    ("2025A 2026E 2026E 2028E\n"+PROFIT, "重复"),
    ("2025 2026 2027 2028\n"+PROFIT, "没有唯一"),
])
def test_ambiguous_or_incomplete_table_refuses_instead_of_shifting_cells(text, reason):
    result = annual_table_observations(_doc("bad", text=text))
    assert not result["observations"]
    assert any(reason in gap["reason"] for gap in result["gaps"])


def test_never_borrows_a_header_from_previous_physical_page():
    pages = [Page(number=1, status="text", text=HEADER), Page(number=2, status="text", text=PROFIT)]
    source = _doc("pages").model_copy(update={"pages": pages, "text_sha256": text_digest(pages)})
    result = annual_table_observations(source)
    assert not result["observations"]
    assert result["gaps"][0]["page"] == 2


def test_forecast_f_marker_and_thousands_format_are_explicit():
    source = _doc("f", text="2025A 2026F\n归母净利润（万元） -19,552.80 20,774.70")
    rows = annual_table_observations(source)["observations"]
    assert [r["value"] for r in rows] == ["-19552.80", "20774.70"]
    assert rows[1]["nature"] == "forecast" and rows[1]["raw_value"] == "20,774.70"


def test_adjacent_pdf_column_prose_not_misread_as_extra_numeric_cells():
    source = _doc("side-column", text=HEADER+" 3. 相关研究\n"+PROFIT+" 盈利保持稳定(2025-05-07)")
    result = annual_table_observations(source)
    assert len(result["observations"]) == 4
    assert result["observations"][1]["value"] == "20774.70"
    assert "2025-05-07" not in result["observations"][1]["quote"]["text"]


def test_cross_institution_forecast_comparison_normalizes_explicit_scale_only():
    narrative = _doc("a", "明确合成甲机构", text="预计公司2026-2028年归母净利润分别为206/226/246亿元。")
    table = _doc("b", "明确合成乙机构", text=HEADER+"\n"+PROFIT)
    result = build_research_synthesis({}, {narrative.id: narrative, table.id: table})
    row = next(r for r in result["disagreements"] if r["period"] == "2026FY")
    assert Decimal(row["numeric_range"]["low"]) == Decimal("206")
    assert Decimal(row["numeric_range"]["high"]) == Decimal("207.747")
    assert Decimal(row["numeric_range"]["gap"]) == Decimal("1.747")
    original = next(o for o in row["observations"] if o["document_id"] == "b")
    assert original["raw_value"] == "20774.70" and original["raw_unit"] == "百万元"
    assert original["unit_normalization"]["factor"] == "0.01"
    assert "经济" in row["economic_comparability"]
    assert result["coverage"]["institutions"] == 2


def test_document_dictionary_order_does_not_change_recomputed_synthesis():
    a = _doc("a", "明确合成甲机构", text="预计公司2026-2028年归母净利润分别为206/226/246亿元。")
    b = _doc("b", "明确合成乙机构", text=HEADER+"\n"+PROFIT)
    assert build_research_synthesis({}, {"a": a, "b": b}) == build_research_synthesis({}, {"b": b, "a": a})


def test_real_canonical_flat_page_shape_reads_only_metric_local_complete_rows():
    # read_page/parse_pdf canonical_text/v1 collapses physical lines. This is
    # the actual shape of the Southwest cover, including adjacent-column prose
    # inserted between the revenue label and its cells. Do not skip that prose.
    text = ("证券研究报告 2026年04月04日 相关研究3.样本公司高端成长迅速 / "
            "2025A 2026E 2027E 2028E 营业收入（百万元） 盈利能力保持稳定(2025-05-07) "
            "302346.78 317540.63 336375.66 355156.11 增长率5.72% 5.03% 5.93% 5.58% "
            "归属母公司净利润（百万元） 19552.80 20774.70 22341.09 24025.30 "
            "增长率4.33% 6.25% 7.54% 7.54% 每股收益EPS（元） 2.09 2.22 2.38 2.56 "
            "净资产收益率ROE 16.01% 15.06% 14.25% 13.63% 数据来源：Wind，合成机构")
    document = _doc("canonical", text=text).model_copy(update={"parser": "canonical_text/v1"})
    result = annual_table_observations(document)
    assert len(result["observations"]) == 8
    assert {r["metric"] for r in result["observations"]} == {"归母净利润", "每股收益"}
    profit = next(r for r in result["observations"] if r["metric"] == "归母净利润" and r["period"] == "2026")
    assert profit["value"] == "20774.70" and profit["binding"]["canonical_flat_text"]
    assert text[profit["quote"]["start"]:profit["quote"]["end"]] == profit["quote"]["text"]
    assert any("营业收入" in gap["reason"] and "不足" in gap["reason"] for gap in result["gaps"])
    other = _doc("narrative", "合成另一机构", text="预计公司2026-2028年归母净利润分别为206/226/246亿元。")
    combined = build_research_synthesis({}, {document.id: document, other.id: other})
    row = next(r for r in combined["disagreements"] if r["period"] == "2026FY" and r["metric"] == "归母净利润")
    assert Decimal(row["numeric_range"]["gap"]) == Decimal("1.747")


@pytest.mark.parametrize("text", [
    "2025A 2026E 2027E 2028E 归母净利润（百万元） 100 200 — 400 每股收益EPS（元）1 2 3 4",
    "2025A 2026E 2027E 2028E 归母净利润 100 200 300 400 每股收益EPS（元）1 2 3 4",
    "2025A 2026E 归母净利润（百万元）100 200 另一张表 2027E 2028E 每股收益EPS（元）3 4",
])
def test_flat_canonical_shape_does_not_weaken_missing_cell_unit_or_header_guards(text):
    result = annual_table_observations(_doc("bad-flat", text=text))
    assert not any(row["metric"] == "归母净利润" for row in result["observations"])
    assert result["gaps"]


@pytest.mark.parametrize("unit", ["人民币百万元", "单位：人民币百万元", "(百万人民币）"])
def test_same_table_explicit_cny_header_unit_binds_forecasts_and_exact_unit_witness(unit):
    text = ("图表：盈利预测和财务指标 " + unit + " 2024A 2025A 2026E 2027E 2028E "
            "营业收入 27,985 31,629 33,121 38,494 42,897 同比变动（%）22.6% 13.0% 4.7% 16.2% 11.4% "
            "归母净利润 6,337 7,711 10,810 11,837 12,748 同比变动（%）47.3% 21.7% 40.2% 9.5% 7.7%")
    document = _doc("header-unit", text=text)
    result = annual_table_observations(document)
    assert len(result["observations"]) == 10 and not result["gaps"]
    profit = next(row for row in result["observations"] if row["metric"] == "归母净利润" and row["period"] == "2026")
    assert profit["value"] == "10810" and profit["unit"] == "百万元"
    assert profit["binding"]["unit_binding"] == "same-table-explicit-CNY-header"
    assert unit in profit["quote"]["text"]
    assert text[profit["quote"]["start"]:profit["quote"]["end"]] == profit["quote"]["text"]
    other = _doc("row-unit", "另一机构", text="2025A 2026E 2027E 2028E "
        "营业收入（百万元）31629 34002 37921 41952 归母净利润（百万元）7711.05 8471.94 9765.80 11473.69")
    combined = build_research_synthesis({}, {document.id: document, other.id: other})
    rows = [row for row in combined["disagreements"] if row["period"] == "2026FY"]
    assert {row["metric"] for row in rows} == {"营业收入", "归母净利润"}
    profit_gap = next(row for row in rows if row["metric"] == "归母净利润")
    assert Decimal(profit_gap["numeric_range"]["gap"]) == Decimal("23.3806")


@pytest.mark.parametrize("prefix", ["百万元", "港币百万元", "人民币百万元 相关研究", "人民币百万元 2023年数据"])
def test_table_unit_cannot_be_guessed_from_remote_or_ambiguous_currency_context(prefix):
    result = annual_table_observations(_doc("unsafe-header-unit", text=prefix + " 2025A 2026E "
        "归母净利润 100 200"))
    assert not result["observations"] and result["gaps"]


def test_amount_header_cannot_supply_eps_unit_or_fill_missing_cells():
    result = annual_table_observations(_doc("header-unit-gap", text="人民币百万元 2025A 2026E "
        "营业收入 100 — 归母净利润 20 30 每股收益 1 2"))
    assert len(result["observations"]) == 2
    assert {row["metric"] for row in result["observations"]} == {"归母净利润"}
    assert any("每股收益" in gap["reason"] and "单位" in gap["reason"] for gap in result["gaps"])
    assert any("营业收入" in gap["reason"] and "不足" in gap["reason"] for gap in result["gaps"])
