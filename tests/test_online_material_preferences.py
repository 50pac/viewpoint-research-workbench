from datetime import date

import httpx
import pytest
from test_online_analysis import Downloader, candidate, filing, run, spec
from test_online_analysis import resources as _shared_resources

from viewpoint_archive.company_sources import SourceLookupError
from viewpoint_archive.online_analysis import _normalize

resources = _shared_resources


def test_preference_absence_keeps_legacy_request_fingerprint():
    normalized = _normalize(spec())
    assert set(normalized) == {"request_id", "mode", "company", "cutoff", "end_date", "financial_start",
                               "report_start", "financial_count", "report_count"}
    assert normalized["report_start"] == "2025-09-01"


def test_explicit_publication_window_applies_to_both_kinds_and_is_frozen(resources):
    archive, _, make = resources
    manager = make([filing("fy25"), candidate("recent", published="2026-08-20"),
                    candidate("old", published="2025-12-20")])
    job = run(manager, spec("comprehensive", financial_count=1, report_count=1,
        material_start="2026-01-01", material_end="2026-08-25", financial_comparison_type="same_annual"))
    assert job["status"] == "completed", job
    assert all(kwargs["start_date"] == date(2026, 1, 1) and kwargs["end_date"] == date(2026, 8, 25)
               for _, kwargs in manager.discovery.calls)
    submitted = archive.submissions()[0]
    assert submitted["material_start"] == "2026-01-01" and submitted["material_end"] == "2026-08-25"
    assert submitted["financial_comparison_type"] == "same_annual"
    assert "old" not in manager.downloader.calls
    assert not any("old" == row["id"] for row in job["candidates"].get("report", []))


def test_annual_interim_operating_synthesis_can_request_no_research_report(resources):
    archive, _, make = resources
    manager = make([filing("fy25"), filing("h126", 2026, "半年度", "2026-08-28"),
                    filing("q126", 2026, "第一季度", "2026-04-25"), candidate("unused")])
    job = run(manager, spec("comprehensive", financial_comparison_type="annual_interim", report_count=0))
    assert job["status"] == "completed", job
    assert manager.downloader.calls == ["h126", "fy25", "q126"]
    assert archive.submissions()[0]["report_document_ids"] == []
    assert len(archive.submissions()[0]["supporting_document_ids"]) == 1
    assert job["selection_plans"]["disclosure"]["materials"][0]["report_period"] == "2026H1"


def test_annual_preference_skips_latest_interim_while_interim_preference_keeps_duration(resources):
    _, _, make = resources
    values = [filing("fy25"), filing("fy24", 2024, published="2025-03-20"),
        filing("h126", 2026, "半年度", "2026-08-28"), filing("q126", 2026, "第一季度", "2026-04-25"),
        filing("h125", 2025, "半年度", "2025-08-28")]
    annual = make(values)
    assert run(annual, spec("financial", financial_comparison_type="same_annual"))["status"] == "completed"
    assert annual.downloader.calls == ["fy25", "fy24"]
    interim = make(values)
    assert run(interim, spec("financial", request="interim", financial_comparison_type="same_interim"))["status"] == "completed"
    assert interim.downloader.calls == ["h126", "h125"]


def test_annual_interim_missing_annual_does_not_switch_to_an_old_complete_pair(resources):
    archive, _, make = resources
    manager = make([filing("h126", 2026, "半年度", "2026-08-28"),
        filing("fy24", 2024, published="2025-03-20"), filing("h125", 2025, "半年度", "2025-08-28")])
    job = run(manager, spec("comprehensive", financial_comparison_type="annual_interim", report_count=0))
    assert job["status"] == "failed", job
    assert manager.downloader.calls == ["h126"]
    assert any("不以其他年份替代" in gap for gap in job["gaps"])
    assert not archive.submissions()


def test_latest_annual_with_no_next_year_interim_does_not_run_older_pair(resources):
    archive, _, make = resources
    manager = make([filing("fy25"), filing("q325", 2025, "第三季度", "2025-10-30"),
        filing("fy24", 2024, published="2025-03-20")])
    job = run(manager, spec("comprehensive", financial_comparison_type="annual_interim", report_count=0))
    assert manager.downloader.calls == ["fy25"]
    assert job["status"] == "failed" and not archive.submissions()
    assert "尚未启动综合经营分析" in job["error"]


def test_operating_supplement_does_not_advance_a_fallback_primary_period(resources):
    archive, _, make = resources
    manager = make([filing("fy25"), filing("h126", 2026, "半年度", "2026-08-28"),
        filing("q126", 2026, "第一季度", "2026-04-25")], downloader=Downloader(failures={"h126"}))
    job = run(manager, spec("comprehensive", financial_comparison_type="annual_interim", report_count=0))
    assert job["status"] == "completed"
    assert manager.downloader.calls == ["h126", "q126", "fy25"]
    assert not archive.submissions()[0]["supporting_document_ids"]
    assert any("2026Q1" in note for note in archive.submissions()[0]["online_acquisition"]["notes"])


@pytest.mark.parametrize("updates", [{"material_start": "2027-01-01"}, {"material_end": "2026-09-02"}, {"financial_comparison_type": "bad"},
    {"research_selection": "bad"}, {"report_count": 0},
    {"financial_comparison_type": "annual_interim", "mode": "financial"}])
def test_invalid_preferences_fail_before_network(resources, updates):
    _, _, make = resources
    manager = make([])
    with pytest.raises(ValueError):
        manager.submit(spec(**updates))
    assert manager.discovery.calls == []


def test_report_preference_uses_recent_same_event_even_from_other_institution(resources):
    _, _, make = resources
    manager = make([candidate("latest", title="26Q1点评", published="2026-05-03"),
        candidate("other", title="产品发布事件点评", published="2026-05-02", institution="乙证券"),
        candidate("same", title="2026年第一季度业绩点评", published="2026-05-01", institution="丙证券")])
    job = run(manager, spec(research_selection="latest_nearby"))
    assert job["status"] == "completed" and manager.downloader.calls[:2] == ["latest", "same"]


class TransientDownloader(Downloader):
    def __init__(self, failures):
        super().__init__()
        self.remaining = dict(failures)

    def __call__(self, value, output_dir, **kwargs):
        if self.remaining.get(value.id, 0):
            self.calls.append(value.id)
            self.remaining[value.id] -= 1
            try:
                raise httpx.ReadTimeout("temporary read timeout")
            except httpx.ReadTimeout as cause:
                raise SourceLookupError("原文下载失败：timed out") from cause
        return super().__call__(value, output_dir, **kwargs)


def test_latest_half_year_transport_failure_is_retried_before_any_old_filing(resources):
    _, _, make = resources
    downloader = TransientDownloader({"h126": 1})
    manager = make([filing("h126", 2026, "半年度", "2026-08-28"),
        filing("q126", 2026, "第一季度", "2026-04-25"), filing("h125", 2025, "半年度", "2025-08-28")], downloader=downloader)
    job = run(manager, spec("financial"))
    assert job["status"] == "completed", job
    assert downloader.calls == ["h126", "h126", "h125"]
    assert job["materials"][0]["download_attempts"] == 2
    assert not any("最新材料" in gap for gap in job["gaps"])


def test_exhausted_retry_fallback_discloses_missing_latest_and_actual_period(resources):
    _, _, make = resources
    downloader = TransientDownloader({"h126": 3})
    manager = make([filing("h126", 2026, "半年度", "2026-08-28"),
        filing("q126", 2026, "第一季度", "2026-04-25"), filing("q125", 2025, "第一季度", "2025-04-25")], downloader=downloader)
    job = run(manager, spec("financial"))
    assert job["status"] == "completed", job
    assert downloader.calls == ["h126", "h126", "h126", "q126", "q125"]
    assert any("最新材料" in gap and "2026Q1" in gap and "不覆盖" in gap for gap in job["gaps"])


def test_identity_failure_is_never_retried_as_network_failure(resources):
    _, _, make = resources
    downloader = Downloader(metadata={"latest": {"company": "其他公司"}})
    manager = make([candidate("latest", published="2026-08-21"), candidate("valid")], downloader=downloader)
    job = run(manager)
    assert job["status"] == "completed" and downloader.calls == ["latest", "valid"]
    assert job["materials"][0]["download_attempts"] == 1


def test_original_financial_title_cannot_silently_change_selected_report_period(resources):
    _, _, make = resources
    downloader = Downloader(metadata={"h126": {"title": "陌生科技2026年第一季度报告"}})
    manager = make([filing("h126", 2026, "半年度", "2026-08-28")], downloader=downloader)
    job = run(manager, spec("financial", financial_count=1))
    assert job["status"] == "failed" and "报告期" in job["materials"][0]["message"]
    assert downloader.calls == ["h126"]


def test_cancellation_during_transient_error_does_not_wait_or_retry(resources):
    _, _, make = resources

    class CancelDownload(Downloader):
        def __call__(self, value, output_dir, **kwargs):
            self.calls.append(value.id)
            manager.cancel(manager.jobs()[0]["id"])
            raise httpx.ReadTimeout("temporary failure after cancellation")

    downloader = CancelDownload()
    manager = make([candidate("a")], downloader=downloader)
    job = run(manager)
    assert job["status"] == "cancelled" and downloader.calls == ["a"]
    assert not job["analysis_run_id"]


def test_retry_backoff_respects_original_task_deadline(resources):
    _, _, make = resources
    downloader = TransientDownloader({"a": 3})
    manager = make([candidate("a")], downloader=downloader, timeout=0.05)
    job = run(manager)
    assert job["status"] == "failed" and "时限" in job["error"]
    # Scheduling and archive I/O may consume the entire 50 ms before download;
    # either way no second attempt may start after the shared deadline.
    assert downloader.calls in ([], ["a"]) and not job["analysis_run_id"]


def test_selection_receipt_uses_original_publication_date_not_platform_date(resources):
    _, _, make = resources
    downloader = Downloader(metadata={"a": {"published_at": date(2026, 8, 18)}})
    manager = make([candidate("a", published="2026-08-20")], downloader=downloader)
    job = run(manager, spec(report_count=1))
    plan = job["selection_plans"]["report"]
    assert plan["materials"][0]["published_at"] == "2026-08-18"
    assert job["materials"][0]["candidate"]["published_at"] == "2026-08-20"


def test_retry_clock_crossing_during_checkpoint_never_sleeps_negative(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import viewpoint_archive.online_analysis as module

    clock = [10.0]
    checks, calls, sleeps = [], [], []

    def checkpoint(identifier, deadline):
        checks.append(identifier)
        if len(checks) == 3:
            clock[0] = 10.5  # Archive/cancellation I/O crosses the 250ms backoff.
        assert clock[0] < deadline

    def download(value, output, **kwargs):
        calls.append(value.id)
        if len(calls) == 1:
            raise httpx.ReadTimeout("temporary transport failure")
        return "saved-original"

    manager = SimpleNamespace(_checkpoint=checkpoint, downloader=download,
        archive=SimpleNamespace(root=tmp_path), cache_dir=tmp_path,
        _cancelled=lambda identifier: False, _event=lambda *args: None)
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module.time, "sleep", lambda seconds: sleeps.append(seconds))
    material = {}
    result = module.OnlineAnalysisManager._download_with_retry(
        manager, {"id": "clock-race"}, material, candidate("selected"), 100.0)
    assert result == "saved-original"
    assert calls == ["selected", "selected"] and material["download_attempts"] == 2
    assert sleeps == []
