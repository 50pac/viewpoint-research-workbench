from dataclasses import asdict
from datetime import date

import pytest

from viewpoint_archive.temporal_material_plan import filing_period, plan_historical_materials


def filing(identifier, title, published):
    return {"id": identifier, "title": title, "published_at": published}


def test_each_report_uses_its_own_publication_window_and_latest_annual():
    candidates = [filing("fy25", "公司2025年年度报告", "2026-03-27"),
        filing("q126", "公司2026年第一季度报告", "2026-05-15"),
        filing("h126", "公司2026年半年度报告", "2026-08-28"),
        filing("same-day", "公司2026年半年度报告", "2026-08-21")]
    reports = [{"id": "may", "title": "26Q1经营复苏", "published_at": "2026-05-22"},
        {"id": "aug", "title": "26Q2毛利率提升", "published_at": "2026-08-21"}]
    result = plan_historical_materials(reports, candidates)
    assert set(result["candidate_ids"]) == {"fy25", "q126"}
    assert result["plans"][1]["missing_periods"] == ["2026H1"]
    assert all(set(row["candidate_ids"]) == {"fy25", "q126"} for row in result["plans"])


@pytest.mark.parametrize("title", ["2026年半年度报告摘要", "2025年年度报告英文版", "2025年年度报告取消公告",
    "2025年年度报告更正公告", "2026年第二季度业绩预告"])
def test_summaries_forecasts_and_cancelled_filings_are_not_full_sources(title):
    assert filing_period(title) is None


def test_text_mentions_do_not_turn_future_forecast_year_into_historical_source():
    reports = [{"id": "r", "title": "25年年报点评", "text": "预计2026年度、2027年度利润增长；26Q1经营改善。",
        "published_at": "2026-05-22"}]
    result = plan_historical_materials(reports, [filing("fy25", "2025年年度报告", "2026-03-20"),
        filing("future", "2026年年度报告", "2026-01-01"), filing("bad", "2025年年度报告", "未知")])
    assert result["candidate_ids"] == ["fy25"]
    assert result["plans"][0]["requested_periods"] == ["2026Q1", "2025FY"]
    assert result["plans"][0]["missing_periods"] == ["2026Q1"]


def test_dated_reference_originals_are_downloaded_once_and_passed_to_analysis(tmp_path):
    # Reuse the real queue test doubles, not the pytest resource fixture.
    from test_online_analysis import Archive, Discovery, Downloader, candidate, spec
    from test_online_analysis import filing as make_filing

    from viewpoint_archive.materials import MaterialLibrary
    from viewpoint_archive.online_analysis import OnlineAnalysisManager

    archive = Archive(tmp_path / "archive")
    library = MaterialLibrary(archive)
    values = [candidate("may", published="2026-05-22"), candidate("aug", published="2026-08-21"),
        make_filing("fy25", published="2026-03-27"),
        make_filing("q126", year=2026, period="第一季度", published="2026-05-15"),
        make_filing("h126", year=2026, period="半年度", published="2026-08-28")]
    downloader = Downloader()
    manager = OnlineAnalysisManager(archive, library, discovery=Discovery(values), downloader=downloader, poll_interval=0.01)
    try:
        identifier = manager.submit(spec("comprehensive"))
        manager.wait_idle(15)
        job = manager.get(identifier)
        assert job["status"] == "completed", job
        submitted = archive.submissions()[0]
        assert len(submitted["financial_document_ids"]) == 1  # Latest matching H1 main filing.
        assert len(submitted["supporting_document_ids"]) == 2  # Earlier Q1 + annual.
        assert all(downloader.calls.count(value.id) == 1 for value in values)
        for plan in job["evidence_plan"]["plans"]:
            assert len(plan["available_sources"]) == 2
            assert all(date.fromisoformat(row["published_at"]) < date.fromisoformat(plan["report_published_at"])
                       for row in plan["available_sources"])
        assert len({row["document_id"] for row in job["materials"] if row["status"] == "ready"}) == 5
        assert plan_historical_materials([], [asdict(value) for value in values])["candidate_ids"] == []
    finally:
        manager.close()
        library.close()
