"""Post-sentence forecast constraints and qualified ratings never imply certainty."""
from __future__ import annotations

from datetime import date

import pytest

from viewpoint_archive.conclusion_groups import classify_finding, group_results
from viewpoint_archive.domain import Document, DocumentMeta, Page, Quote, text_digest, verify_quote
from viewpoint_archive.research_review import compare_report_forecasts


def report(identifier, text, year=2025):
    pages = [Page(number=1, text=text, status="text")]
    return Document(id=identifier, sha256=identifier, text_sha256=text_digest(pages), pages=pages,
                    parser="fixture", acquired_at="fixture", meta=DocumentMeta(
                        company="公司", institution="券商", title="研报", kind="report",
                        published_at=date(year, 1, 1)))


@pytest.mark.parametrize("reference", ["该预测", "该组预测", "本预测", "此预测", "以上预测"])
def test_explicit_following_forecast_reference_retains_constraint_and_stays_possible(reference):
    old = report("old", f"预计公司2025-2027年归母利润213/237/263亿。{reference}为区间下限。")
    new = report("new", "预计公司2025-2027年归母利润210/230/260亿。", 2026)
    rows = compare_report_forecasts(old, new)
    assert len(rows) == 3 and all(row["status"] == "qualified_forecast" for row in rows)
    assert all("lower_bound" in row["old"]["constraint_types"] for row in rows)
    assert all(reference in row["old"]["quote"]["text"] for row in rows)
    groups = group_results({"findings": [], "forecast_comparisons": rows})
    assert not groups["confirmed_change"] and len(groups["possible_change"]) == 3


@pytest.mark.parametrize("following", [
    "另一业务采用区间下限。", "下一段讨论原材料价格的下限。", "该预测表另列业务说明。",
    "公司新项目的下限另行披露。",
])
def test_unrelated_following_statement_does_not_qualify_exact_sequence(following):
    old = report("old", "预计公司2025-2027年归母利润213/237/263亿。" + following)
    new = report("new", "预计公司2025-2027年归母利润210/230/260亿。", 2026)
    rows = compare_report_forecasts(old, new)
    assert all(row["status"] == "reported_comparison" for row in rows)
    assert all(row["old"]["constraint_types"] == [] for row in rows)


def rating(identifier, text, year):
    document = report(identifier, text, year)
    return {"claim": {"kind": "rating", "subject": "公司整体", "metric": "评级", "raw_metric": "评级",
                      "period": None, "measure": "qualitative"},
            "verified_quote": verify_quote(Quote(document_id=document.id, page=1, text=text),
                                           {document.id: document}).model_dump(mode="json")}


@pytest.mark.parametrize("text", [
    "不再维持买入评级。", "暂不予以买入评级。", "尚未给予买入评级。", "撤回买入评级。",
    "若经营改善，维持买入评级。", "如果销量增长，将给予买入评级。", "拟给予买入评级。",
    "可能维持买入评级。", "预计给予买入评级。", "维持买入评级，以经营改善为前提。",
])
def test_negated_conditional_or_intended_rating_is_never_confirmed(text):
    finding = {"kind": "changed", "old": rating("old", "维持买入评级。", 2025),
               "new": rating("new", text, 2026)}
    assert classify_finding(finding)["category"] == "possible_change"


def test_explicit_rating_and_separate_earnings_forecast_remain_comparable():
    old = rating("old", "预计公司盈利增长，维持买入评级。", 2025)
    assert classify_finding({"kind": "maintained", "old": old,
                            "new": rating("new", "维持买入评级。", 2026)})["category"] == "unchanged"
    assert classify_finding({"kind": "changed", "old": old,
                            "new": rating("new", "下调至增持评级。", 2026)})["category"] == "confirmed_change"
