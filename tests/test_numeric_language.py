"""Numeric language guards retain qualifiers without accepting derived values."""
from datetime import date
from decimal import Decimal

import pytest

from viewpoint_archive.domain import Document, DocumentMeta, Page, VerifiedQuote, text_digest, verify_quote
from viewpoint_archive.numeric_language import requires_unproved_derivation
from viewpoint_archive.research_review import compare_report_forecasts, forecast_observations


def report(text, name="old"):
    pages = [Page(number=1, text=text, status="text")]
    return Document(id=name, sha256=name, text_sha256=text_digest(pages), pages=pages,
                    acquired_at="test", parser="fixture", meta=DocumentMeta(company="公司",
                    institution="券商", title=name, kind="report", published_at=date(2025, 1, 1)))


EXACT = "预计公司2025-2027年归母利润213/237/263亿。"


@pytest.mark.parametrize("text,types,qualifier", [
    ("预计公司2025-2027年归母利润213/237/263亿（均为预测下限）。", {"lower_bound"}, "均为预测下限"),
    ("预计公司2025-2027年归母利润213/237/263亿，上下浮动10%。", {"range"}, "上下浮动10%"),
    (EXACT + "以上均为区间下限。", {"lower_bound", "range"}, "以上均为区间下限"),
    ("悲观情景下" + EXACT, {"scenario"}, "悲观情景下"),
    ("预计公司2025-2027年归母利润不低于213/237/263亿。", {"lower_bound"}, "不低于"),
    ("预计公司2025-2027年归母利润约213/237/263亿。", {"approximate"}, "约"),
    ("预计公司2025-2027年归母利润213/237/263亿元以上。", {"lower_bound"}, "以上"),
    ("预计公司2025-2027年归母利润213/237/263亿元左右。", {"approximate"}, "左右"),
    ("预计公司2025-2027年归母利润不高于213/237/263亿。", {"upper_bound"}, "不高于"),
    ("假设销量增长10%，" + EXACT, {"conditional"}, "假设销量增长10%"),
    ("预计公司2025-2027年归母利润至少为213/237/263亿。", {"lower_bound"}, "至少为"),
    ("预计公司2025-2027年归母利润不大于213/237/263亿。", {"upper_bound"}, "不大于"),
    ("预计公司2025-2027年归母利润213/237/263亿（乐观）。", {"scenario"}, "乐观"),
])
def test_qualified_series_are_retained_with_complete_verified_scope(text, types, qualifier):
    old, new = report(text), report(EXACT, "new")
    observations = forecast_observations(old)
    assert list(observations) == [("2025", "归母净利润"), ("2026", "归母净利润"), ("2027", "归母净利润")]
    for year, values in observations.items():
        value = values[0]
        assert set(value["constraint_types"]) == types
        assert not value["comparable_as_point"]
        assert qualifier in value["quote"]["text"]
        assert value["constraint_reason"]
        verify_quote(VerifiedQuote.model_validate(value["quote"]), {old.id: old})
    for row in compare_report_forecasts(old, new):
        assert row["status"] == "qualified_forecast"
        assert row["old"] and row["new"] and row["candidates"]["old"]
        assert row["difference"] is None and row["percent"] is None
        assert "修订率" in row["conclusion"]


def test_qualified_one_sided_candidates_are_never_silently_dropped():
    rows = compare_report_forecasts(report("悲观情景下" + EXACT), report("无预测。", "new"))
    assert len(rows) == 3
    assert all(row["status"] == "qualified_forecast" and row["old"] and row["new"] is None for row in rows)


def test_unqualified_comparison_still_binds_the_actual_original_location_and_rate():
    old = report(EXACT + EXACT)
    new = report("预计公司2025-2027年归母利润200/230/260亿。", "new")
    values = forecast_observations(old)[("2025", "归母净利润")]
    assert len(values) == 2 and values[1]["quote"]["start"] == len(EXACT)
    row = compare_report_forecasts(old, new)[0]
    assert row["status"] == "reported_comparison"
    assert Decimal(row["difference"]) == -13
    assert Decimal(row["percent"]) == Decimal(-13) / 213 * 100


def test_other_statement_qualifier_does_not_contaminate_exact_forecast():
    rows = compare_report_forecasts(report(EXACT + "另一项目下限10亿。"), report(EXACT, "new"))
    assert all(row["status"] == "reported_comparison" for row in rows)


def test_differently_qualified_same_amounts_remain_ambiguous():
    old = report(EXACT + "悲观情景下" + EXACT)
    rows = compare_report_forecasts(old, report(EXACT, "new"))
    assert all(row["status"] == "ambiguous" and row["percent"] is None for row in rows)
    assert all(len(row["candidates"]["old"]) == 2 for row in rows)


@pytest.mark.parametrize("text", [
    "预计公司2025-2027年归母利润213/237亿。",
    "预计公司2027-2025年归母利润213/237/263亿。",
    "预计公司2025-2027年归母利润213/237/263亿港元。",
    "预计公司2025-2027年归母利润213/237/263亿港币。",
    "公司2025-2027年归母利润213/237/263亿。",
    "预计公司2025-2027年扣非归母净利润213/237/263亿。",
])
def test_invalid_mapping_or_unsupported_unit_does_not_become_point_forecast(text):
    assert not forecast_observations(report(text))


@pytest.mark.parametrize("text", [
    # Exact archived f14 assessment, data/archive/calls/000020/result.json.
    "公告以收入表述前三季度增速9.98%，按研报精度为10.0%，无需推算。",
    "公告直接列示增长9.98%，四舍五入为10.0%。",
    "无需推算。", "没有进行倒算。", "不依赖任何隐含推算。",
    "无需推算或倒算。", "不需要自行计算。", "推算无需进行。",
    "未能推算。", "无须对该比例进行倒算。",
    "没有必要推算。", "不含推算。", "无任何倒算。", "无法推算。",
    "公告9.98%，按研报精度换算为10.0%。",
    "公告9.98%，按研报精度计算为10.0%。",
])
def test_denied_derivation_and_verified_rounding_are_not_false_positives(text):
    assert not requires_unproved_derivation(text)


@pytest.mark.parametrize("text", [
    "金额一致，但公告隐含的另一项增幅不同。",
    "无需推算，但另一个比例需倒算。",
    "无需推算，另一个比例根据收入计算。",
    "不需要自行计算，但需按汇率换算。",
    "公告未直接列示，只能反推。",
    "并非无需推算。", "不是不需要计算。", "无法排除推算。",
    "不认为无需推算。", "不能证明无需计算。",
    "无法确认无需推算。", "无法排除另一个比例需要计算。",
    "9.98%按研报精度换算为11.0%。",
    "9.98亿元按研报精度换算为10.0万元。",
    "四舍五入后9.98%，另一个比例倒算得到10.0%。",
    "公告9.98%，按研报精度计算为10.0%，并据另一个口径计算为10%。",
    "公告9.98%，计算得到10.0%。",  # A coincidentally rounded pair is not sufficient.
])
def test_affirmative_or_uncertain_derivation_still_requires_proof(text):
    assert requires_unproved_derivation(text)
