"""Date-window multi-filing selection preserves periods, versions and limits."""
from datetime import date

import pytest
import test_online_analysis as online_test

from viewpoint_archive.material_selection import recommend_materials
from viewpoint_archive.online_analysis import _normalize

resources = online_test.resources


def _filings():
    rows = []
    for year in range(2022, 2026):
        for period, publication in (("第一季度", f"{year}-04-26"),
                                    ("半年度", f"{year}-08-26"),
                                    ("第三季度", f"{year}-10-26"),
                                    ("年度", f"{year + 1}-03-26")):
            rows.append(online_test.filing(f"{year}-{period}", year, period, publication))
    return rows


def _spec(**updates):
    if "request" in updates:
        updates["request_id"] = updates.pop("request")
    return {**online_test.spec("financial", financial_comparison_type="range_analysis",
                           material_start="2022-01-01", material_end="2026-09-01"), **updates}


def test_range_default_limit_and_old_request_shape_remain_distinct():
    assert _normalize(_spec())["financial_count"] == 14
    old = _normalize(online_test.spec("financial"))
    assert old["financial_count"] == 2 and "financial_comparison_type" not in old
    with pytest.raises(ValueError):
        _normalize(_spec(financial_count=15))
    with pytest.raises(ValueError):
        _normalize(online_test.spec("financial", financial_count=3))
    with pytest.raises(ValueError):
        _normalize(_spec(mode="comprehensive", report_count=0))


def test_range_recommendation_keeps_mixed_periods_and_same_period_versions():
    values = [online_test.filing("fy25"),
        online_test.filing("h126", 2026, "半年度", "2026-08-28"),
        online_test.filing("q126", 2026, "第一季度", "2026-04-28"),
        online_test.filing("h125", 2025, "半年度", "2025-08-28"),
        online_test.filing("h125-republished", 2025, "半年度", "2026-08-29")]
    plan = recommend_materials(values, "range_analysis", count=14)
    assert plan["selected_ids"] == ["h126", "q126", "fy25", "h125-republished", "h125"]
    assert not plan["gaps"] and not plan["unselected_ids"]
    assert {row["report_period"] for row in plan["materials"]} == {"2026H1", "2026Q1", "2025FY", "2025H1"}


def test_recommendation_lists_exact_sources_beyond_limit():
    plan = recommend_materials(_filings(), "range_analysis", count=14)
    assert len(plan["selected_ids"]) == 14 and len(plan["unselected_ids"]) == 2
    assert any("未纳入" in gap for gap in plan["gaps"])


def test_range_downloads_up_to_fourteen_distinct_filings_and_explains_remainder(resources):
    archive, _, make = resources
    manager = make(_filings())
    job = online_test.run(manager, _spec())
    assert job["status"] == "completed"
    assert len(manager.downloader.calls) == 14
    assert len(archive.submissions()[0]["financial_document_ids"]) == 14
    assert archive.submissions()[0]["mode"] == "financial"
    assert len(job["range_unselected_candidates"]) == 2
    assert any("不覆盖全部日期范围" in gap for gap in job["gaps"])
    plan = job["selection_plans"]["disclosure"]
    assert plan["verified_selected_count"] == 14 and len(plan["unselected_candidates"]) == 2


def test_range_fewer_sources_is_normal_and_includes_different_durations(resources):
    archive, _, make = resources
    manager = make([online_test.filing("annual"),
                    online_test.filing("q126", 2026, "第一季度", "2026-04-27"),
                    online_test.filing("h126", 2026, "半年度", "2026-08-27")])
    job = online_test.run(manager, _spec())
    assert job["status"] == "completed" and manager.downloader.calls == ["h126", "q126", "annual"]
    assert len(archive.submissions()[0]["financial_document_ids"]) == 3
    assert not any("不足" in gap or "计划 14" in gap for gap in job["gaps"])


def test_range_retains_different_fulltext_versions_but_never_counts_duplicate_sha_twice(resources):
    archive, _, make = resources
    values = [online_test.filing("version-new", published="2026-04-01"),
              online_test.filing("version-original", published="2026-03-20")]
    manager = make(values)
    first = online_test.run(manager, _spec())
    assert len(first["financial_document_ids"]) == 2
    duplicate_manager = make(values, downloader=online_test.Downloader(identical=True))
    second = online_test.run(duplicate_manager, _spec(request="same-sha"))
    assert len(second["financial_document_ids"]) == 1
    assert second["selection_plans"]["disclosure"]["verified_selected_count"] == 1
    assert len(second["selection_plans"]["disclosure"]["materials"]) == 1
    assert len(archive.submissions()) == 2


def test_range_checks_actual_downloaded_publication_against_window(resources):
    archive, _, make = resources
    values = [online_test.filing("bad-date"), online_test.filing("valid", 2024, published="2025-03-20")]
    downloader = online_test.Downloader(metadata={"bad-date": {"published_at": date(2022, 1, 1)}})
    manager = make(values, downloader=downloader)
    job = online_test.run(manager, _spec(material_start="2025-01-01"))
    assert job["status"] == "completed" and len(archive.submissions()[0]["financial_document_ids"]) == 1
    assert next(row for row in job["materials"] if row["candidate"]["id"] == "bad-date")["status"] == "failed"
    assert job["selection_plans"]["disclosure"]["failed_candidates"][0]["candidate_id"] == "bad-date"
    assert any("原文核验失败" in gap for gap in job["gaps"])


def test_range_does_not_raise_aggregate_capacity_or_deadline(resources, monkeypatch):
    archive, _, make = resources
    monkeypatch.setattr("viewpoint_archive.online_analysis.MAX_BATCH_BYTES", 1)
    manager = make([online_test.filing("annual")])
    job = online_test.run(manager, _spec())
    assert job["status"] == "failed" and "1GB" in job["error"] and not archive.submissions()
    expired = make([online_test.filing("annual")], timeout=0.01)
    original = expired.downloader
    def delayed(*args, **kwargs):
        import time
        time.sleep(0.025)
        return original(*args, **kwargs)
    expired.downloader = delayed
    timeout_job = online_test.run(expired, _spec(request="timeout"))
    assert timeout_job["status"] == "failed" and "时限" in timeout_job["error"]
    assert not archive.submissions()


def test_range_comprehensive_reuses_primary_evidence_with_fourteen_total_filing_cap(resources, monkeypatch):
    archive, _, make = resources
    def historical_plan(reports, candidates):
        ids = ["2022-第一季度", "2025-年度"]
        return {"candidate_ids": ids, "plans": [{"candidate_ids": ids,
            "report_title": reports[0]["title"], "report_published_at": reports[0]["published_at"],
            "requested_periods": ["2022Q1", "2025FY"]}]}
    monkeypatch.setattr("viewpoint_archive.temporal_material_plan.plan_historical_materials", historical_plan)
    manager = make([*_filings(), online_test.candidate("research")])
    job = online_test.run(manager, _spec(mode="comprehensive", report_count=1))
    assert job["status"] == "completed"
    assert len(job["financial_document_ids"]) == 14 and not job["supporting_document_ids"]
    assert "2022-第一季度" not in manager.downloader.calls
    assert any("合计最多14份" in warning for warning in job["warnings"])
    sources = job["evidence_plan"]["plans"][0]["available_sources"]
    assert len(sources) == 1 and "2025年年度" in sources[0]["title"]
    assert len(archive.submissions()[0]["financial_document_ids"]) == 14
