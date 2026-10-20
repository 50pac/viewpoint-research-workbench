from datetime import date

import pytest

from viewpoint_archive.domain import Document, DocumentMeta
from viewpoint_archive.material_selection import (
    declared_period,
    recommend_document_ids,
    recommend_materials,
    research_category,
)


def filing(identifier, year=2025, kind="年度", published="2026-03-20", **updates):
    return {"id": identifier, "kind": "disclosure", "title": f"公司{year}年{kind}报告",
            "published_at": published, **updates}


def report(identifier, title, published, institution="甲证券"):
    return {"id": identifier, "kind": "report", "title": title, "published_at": published,
            "institution": institution}


def test_latest_accounting_period_outranks_late_republication_of_an_older_year():
    plan = recommend_materials([filing("fy25"), filing("fy24", 2024, published="2026-04-01"),
                               filing("fy23", 2023, published="2024-03-01")], "same_annual")
    assert plan["selected_ids"] == ["fy25", "fy24"]
    assert plan["materials"][0]["report_period"] == "2025FY"
    assert plan["materials"][0]["period_end"] == "2025-12-31"
    assert plan["materials"][0]["published_at"] == "2026-03-20"
    assert not plan["gaps"]


@pytest.mark.parametrize("kind, token", [("第一季度", "Q1"), ("半年度", "H1"), ("第三季度", "Q3")])
def test_interim_comparison_never_mixes_cumulative_durations(kind, token):
    plan = recommend_materials([filing("fy25"), filing("current", 2026, kind, "2026-11-01"),
        filing("prior", 2025, kind, "2025-11-01"), filing("q124", 2024, "第一季度", "2024-04-25")], "same_interim")
    assert plan["selected_ids"] == ["current", "prior"]
    assert {row["report_period"][4:] for row in plan["materials"]} == {token}


def test_auto_uses_latest_interim_then_nearest_earlier_matching_year():
    plan = recommend_materials([filing("fy25"), filing("h126", 2026, "半年度", "2026-08-28"),
        filing("q126", 2026, "第一季度", "2026-04-25"),
        filing("h124", 2024, "半年度", "2024-08-28"), filing("h125", 2025, "半年度", "2025-08-28")])
    assert plan["selected_ids"] == ["h126", "h125"]


def test_annual_interim_uses_latest_operating_year_with_preceding_annual():
    plan = recommend_materials([filing("fy25"), filing("h126", 2026, "半年度", "2026-08-28"),
        filing("q126", 2026, "第一季度", "2026-04-25"), filing("fy24", 2024, published="2025-03-20")],
        "annual_interim")
    assert plan["selected_ids"] == ["h126", "fy25"]
    assert not plan["gaps"]
    assert "运营年度" in plan["reasons"]["h126"]


def test_annual_interim_missing_prior_annual_does_not_substitute_older_pair():
    plan = recommend_materials([filing("h126", 2026, "半年度", "2026-08-28"),
        filing("h125", 2025, "半年度", "2025-08-28"), filing("fy24", 2024, published="2025-03-20")],
        "annual_interim")
    assert plan["selected_ids"] == ["h126"]
    assert any("2025年完整年报" in gap for gap in plan["gaps"])


def test_annual_interim_is_not_tied_to_machine_calendar_year():
    plan = recommend_materials([filing("q124", 2024, "第一季度", "2024-04-25"),
        filing("fy23", 2023, published="2024-03-20")], "annual_interim")
    assert plan["selected_ids"] == ["q124", "fy23"]


def test_no_interim_makes_annual_operating_pair_explicitly_incomplete():
    plan = recommend_materials([filing("fy25"), filing("fy24", 2024, published="2025-03-20")], "annual_interim")
    assert plan["selected_ids"] == ["fy25"] and plan["gaps"]


def test_new_annual_never_falls_back_to_prior_year_interim_pair():
    plan = recommend_materials([filing("fy25"), filing("q325", 2025, "第三季度", "2025-10-30"),
        filing("fy24", 2024, published="2025-03-20")], "annual_interim")
    assert plan["selected_ids"] == ["fy25"]
    assert any("2026年季报" in gap for gap in plan["gaps"])


@pytest.mark.parametrize("update", [{"title": "公司2025年年度报告摘要"}, {"published_at": "未知"},
                                  {"published_at": "2025-03-20"}, {"date_conflict": True}])
def test_invalid_or_impossible_filing_metadata_is_never_recommended(update):
    assert recommend_materials([filing("bad", **update)])["selected_ids"] == []


def test_single_filing_preference_does_not_add_an_unsolicited_comparison():
    assert recommend_materials([filing("fy25"), filing("fy24", 2024, published="2025-03-20")],
                               count=1)["selected_ids"] == ["fy25"]


def test_research_prefers_latest_then_nearest_same_event_without_forcing_institution():
    values = [report("latest", "26Q3点评", "2026-10-30"),
        report("unrelated", "新产品事件点评", "2026-10-29", "乙证券"),
        report("same", "2026年三季报点评", "2026-10-28", "丙证券"),
        report("old", "25年年报点评", "2026-03-29")]
    plan = recommend_materials(values, count=2, kind="report")
    assert plan["selected_ids"] == ["latest", "same"]
    assert "同类" in plan["reasons"]["same"]


@pytest.mark.parametrize("title, expected", [("26Q1经营复苏", "Q1"), ("25年年报点评", "FY"),
    ("2026年半年报点评", "H1"), ("2026Q2盈利改善", "H1"), ("2026年前三季度业绩点评", "Q3")])
def test_research_topic_period_is_recognized_without_claiming_numeric_comparability(title, expected):
    assert research_category({"title": title}) == expected


def test_document_recommendation_uses_metadata_not_comparative_numbers_in_text():
    metadata = DocumentMeta(company="公司", institution="公司", title="公司2025年年度报告",
                            kind="disclosure", published_at=date(2026, 3, 20))
    document = Document(id="a", sha256="a" * 64, text_sha256="a" * 64, meta=metadata,
                        pages=[], acquired_at="2026-01-01", parser="test", format="txt")
    assert declared_period(document) == (2025, "FY")
    assert recommend_document_ids([document], count=1) == ["a"]


def test_unknown_comparison_type_is_rejected():
    with pytest.raises(ValueError, match="比较类型"):
        recommend_materials([], "annual_quarter_yoy")
