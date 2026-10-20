from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from viewpoint_archive.company_sources import Candidate, DiscoveryResult, DownloadedMaterial
from viewpoint_archive.domain import Document, DocumentMeta
from viewpoint_archive.materials import MaterialLibrary
from viewpoint_archive.online_analysis import OnlineAnalysisManager, get_online_analysis_manager

COMPANY = {"name": "陌生科技股份有限公司", "short_name": "陌生科技", "code": "688981", "exchange": "上交所"}


class Archive:
    """Synthetic archive: real SQLite/material queue, with no model or production data."""

    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self._guard = threading.RLock()
        self.financial_config = None
        with self._db() as db:
            db.executescript("CREATE TABLE docs(id TEXT PRIMARY KEY,value TEXT);"
                             "CREATE TABLE submissions(id TEXT PRIMARY KEY,request TEXT UNIQUE,spec TEXT)")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.root / "test.sqlite3", timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def ingest(self, path, metadata, **kwargs):
        if kwargs.get("cancelled", lambda: False)():
            raise ValueError("已取消")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        document = Document(id=digest[:24], sha256=digest, text_sha256=digest, meta=metadata,
                            pages=[], acquired_at="2026-01-01", parser="synthetic", format="txt")
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO docs VALUES(?,?)", (document.id, document.model_dump_json()))
        return document

    def submit_analysis(self, spec):
        ids = spec["financial_document_ids"] + spec["report_document_ids"]
        assert ids and len(set(ids)) == len(ids)
        with self._db() as db:
            for identifier in ids:
                doc = Document.model_validate_json(db.execute("SELECT value FROM docs WHERE id=?", (identifier,)).fetchone()[0])
                assert doc.meta.company in {spec["company"]["name"], spec["company"]["short_name"]}
                assert doc.meta.published_at <= date.fromisoformat(spec["cutoff"])
            identifier = hashlib.sha256(spec["request_id"].encode()).hexdigest()[:24]
            db.execute("INSERT OR IGNORE INTO submissions VALUES(?,?,?)", (identifier, spec["request_id"], json.dumps(spec)))
        return identifier

    def submissions(self):
        with self._db() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT spec FROM submissions")]


def candidate(identifier, *, kind="report", title="陌生科技经营跟踪", published="2026-08-20", institution="甲证券", **updates):
    base = Candidate(identifier, "上交所:688981", COMPANY["name"], COMPANY["code"], COMPANY["exchange"],
        kind, title, "", published, institution, "测试官方目录", f"https://www.cninfo.com.cn/{identifier}",
        "https://static.cninfo.com.cn/test.pdf", fulltext_available=True, short_name=COMPANY["short_name"])
    return replace(base, **updates)


def filing(identifier, year=2025, period="年度", published="2026-03-20", **updates):
    return candidate(identifier, kind="disclosure", title=updates.pop("title", f"陌生科技{year}年{period}报告"), published=published,
                     institution=COMPANY["name"], **updates)


class Discovery:
    def __init__(self, values=(), error=None):
        self.values, self.error, self.calls = list(values), error, []

    def search(self, company, **kwargs):
        self.calls.append((company, kwargs))
        if self.error:
            raise self.error
        return DiscoveryResult([row for row in self.values if row.kind == kwargs["kind"]], ["公开渠道，全文仍须核验"])


class Downloader:
    def __init__(self, *, failures=(), metadata=None, identical=False):
        self.calls, self.failures = [], set(failures)
        self.metadata, self.identical = metadata or {}, identical

    def __call__(self, value, output_dir, **kwargs):
        self.calls.append(value.id)
        assert kwargs["deadline"] > time.monotonic()
        if value.id in self.failures:
            raise ValueError("测试下载失败，未获取全文")
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / (value.id + ".txt")
        path.write_text("相同正文" if self.identical else value.id + "的测试原件正文", encoding="utf-8")
        metadata = DocumentMeta(company=COMPANY["short_name"], institution=value.institution, title=value.title,
            kind=value.kind, published_at=date.fromisoformat(value.published_at), source_url=value.source_url)
        metadata = metadata.model_copy(update=self.metadata.get(value.id, {}))
        return DownloadedMaterial(path, metadata, {"original_source_url": value.source_url,
                                                  "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})


@pytest.fixture
def resources(tmp_path):
    archive = Archive(tmp_path / "archive")
    library = MaterialLibrary(archive)
    managers = []

    def make(values=(), *, discovery=None, downloader=None, **kwargs):
        manager = OnlineAnalysisManager(archive, library, discovery=discovery or Discovery(values),
                                        downloader=downloader or Downloader(), poll_interval=0.01, **kwargs)
        managers.append(manager)
        return manager

    yield archive, library, make
    for manager in managers:
        manager.close()
    library.close()


def spec(mode="research", request="request-1", **updates):
    return {"request_id": request, "company": COMPANY, "mode": mode, "cutoff": "2026-09-01", **updates}


def run(manager, supplied=None):
    identifier = manager.submit(supplied or spec())
    manager.wait_idle(10)
    return manager.get(identifier)


def test_unknown_company_single_report_really_downloads_parses_and_submits(resources):
    archive, _, make = resources
    manager = make([candidate("new-company-report")])
    job = run(manager)
    assert job["status"] == "completed" and job["stage"] == "已转入分析"
    assert job["analysis_run_id"] and len(archive.submissions()) == 1
    assert len(job["materials"]) == 1 and job["materials"][0]["status"] == "ready"
    assert job["materials"][0]["provenance"]["original_source_url"].endswith("new-company-report")
    assert any("实际可用 1 份" in gap for gap in job["gaps"])
    acquisition = archive.submissions()[0]["online_acquisition"]
    assert acquisition["job_id"] == job["id"] and acquisition["requested_financial_count"] == 0
    assert acquisition["requested_report_count"] == 2
    assert any("实际可用 1 份" in note for note in acquisition["notes"])
    assert any("不制造前后变化" in note for note in acquisition["notes"])


def test_same_request_refresh_is_idempotent_and_changed_request_is_rejected(resources):
    archive, _, make = resources
    manager = make([candidate("a")])
    first = run(manager)
    assert manager.submit(spec()) == first["id"]
    manager.wait_idle()
    assert manager.downloader.calls == ["a"] and len(archive.submissions()) == 1
    with pytest.raises(ValueError, match="不同"):
        manager.submit(spec(mode="financial"))


def test_financial_chooses_latest_period_and_same_type_cross_year(resources):
    archive, _, make = resources
    manager = make([filing("annual"), filing("old-q3", 2024, "第三季度", "2024-10-30"),
                    filing("q3", 2025, "第三季度", "2025-10-30"),
                    filing("q3-update", 2025, "第三季度", "2026-06-01"),
                    filing("half", 2026, "半年度", "2026-08-30"),
                    filing("old-half", 2025, "半年度", "2025-08-30")])
    job = run(manager, spec("financial"))
    assert job["status"] == "completed"
    assert manager.downloader.calls == ["half", "old-half"]
    assert len(archive.submissions()[0]["financial_document_ids"]) == 2


def test_financial_does_not_compare_latest_quarter_with_annual(resources):
    _, _, make = resources
    manager = make([filing("annual"), filing("q3", 2025, "第三季度", "2025-10-30")])
    job = run(manager, spec("financial"))
    assert job["status"] == "completed" and manager.downloader.calls == ["annual"]
    assert any("不将季度与年度混作同比" in gap for gap in job["gaps"])


def test_same_period_duplicates_do_not_hide_older_comparable_filing(resources):
    _, _, make = resources
    manager = make([*[filing(f"duplicate-{index:02d}") for index in range(14)],
                    filing("older", 2024, published="2025-03-20")])
    job = run(manager, spec("financial"))
    assert job["status"] == "completed" and len(manager.downloader.calls) == 2
    assert manager.downloader.calls[-1] == "older"


@pytest.mark.parametrize("title", ["2025年度报告摘要", "2025年度报告英文", "2025年度报告更正公告", "2025年度报告披露提示性公告",
                                 "港股公告：2025年年报", "2025年度报告（H股）", "海外监管公告：2025年度报告"])
def test_summary_english_and_notices_are_not_complete_filings(resources, title):
    _, _, make = resources
    manager = make([candidate("invalid", kind="disclosure", title=title)])
    job = run(manager, spec("financial"))
    assert job["status"] == "failed" and manager.downloader.calls == []
    assert not job["analysis_run_id"]


def test_same_period_corrected_fulltext_is_allowed(resources):
    _, _, make = resources
    manager = make([filing("corrected", title="陌生科技2025年度报告（更正后）")])
    job = run(manager, spec("financial", financial_count=1))
    assert job["status"] == "completed"


def test_later_h_share_release_does_not_displace_a_share_annual_filing(resources):
    _, _, make = resources
    manager = make([filing("a-share", published="2026-03-27"),
                    filing("h-share", title="港股公告：2025年年报", published="2026-04-09"),
                    filing("old-a-share", 2024, published="2025-03-28")])
    job = run(manager, spec("financial"))
    assert job["status"] == "completed"
    assert manager.downloader.calls == ["a-share", "old-a-share"]


def test_reports_prefer_nearest_and_fallback_after_broken_fulltext(resources):
    archive, _, make = resources
    downloader = Downloader(failures={"a"})
    manager = make([candidate("a", published="2026-08-30"), candidate("b", published="2026-08-29"),
        candidate("c", published="2026-08-28", institution="乙证券")], downloader=downloader)
    job = run(manager)
    assert job["status"] == "completed" and downloader.calls == ["a", "b", "c"]
    assert len(archive.submissions()[0]["report_document_ids"]) == 2
    assert job["materials"][0]["status"] == "failed"
    assert any("最新材料" in gap for gap in job["gaps"])


def test_future_foreign_company_and_summary_candidates_never_download(resources):
    _, _, make = resources
    manager = make([candidate("future", published="2026-10-01"),
        candidate("foreign", code="000001", company_id="深交所:000001"),
        candidate("summary", fulltext_available=False)])
    job = run(manager)
    assert job["status"] == "failed" and not job["analysis_run_id"]
    assert manager.downloader.calls == []


@pytest.mark.parametrize("updates", [{"date_conflict": True}, {"published_at": date(2026, 10, 1)},
                                      {"company": "其他公司"}, {"kind": "disclosure"}])
def test_original_metadata_must_pass_cutoff_company_and_type_checks(resources, updates):
    archive, _, make = resources
    manager = make([candidate("a")], downloader=Downloader(metadata={"a": updates}))
    job = run(manager)
    assert job["status"] == "failed" and not archive.submissions()
    assert (archive.root / "online-sources/a.txt").is_file()


def test_network_failure_is_not_local_fallback_or_success(resources):
    archive, _, make = resources
    manager = make(discovery=Discovery(error=OSError("测试离线")))
    job = run(manager)
    assert job["status"] == "failed" and "测试离线" in job["error"]
    assert not archive.submissions() and not job["analysis_run_id"]


def test_comprehensive_financial_and_reports_in_one_analysis(resources):
    archive, _, make = resources
    manager = make([filing("annual"), candidate("a"), candidate("b", institution="乙证券")])
    job = run(manager, spec("comprehensive", financial_count=1))
    assert job["status"] == "completed"
    submitted = archive.submissions()
    assert len(submitted) == 1 and len(submitted[0]["financial_document_ids"]) == 1
    assert len(submitted[0]["report_document_ids"]) == 2


def test_retry_keeps_saved_material_and_uses_same_analysis_identity(resources):
    archive, library, make = resources
    downloader = Downloader(failures={"report"})
    manager = make([filing("annual"), candidate("report")], downloader=downloader)
    job = run(manager, spec("comprehensive", financial_count=1, report_count=1))
    assert job["status"] == "failed" and len(library.jobs()) == 1
    financial_id = job["materials"][0]["document_id"]
    downloader.failures.clear()
    assert manager.retry(job["id"]) == job["id"]
    manager.wait_idle(10)
    retried = manager.get(job["id"])
    assert retried["status"] == "completed" and retried["attempt"] == 2
    assert retried["materials"][0]["document_id"] == financial_id
    assert downloader.calls.count("annual") == 1 and len(library.jobs()) == 2
    assert len(archive.submissions()) == 1


def test_byte_identical_reports_do_not_create_false_independent_evidence(resources):
    archive, _, make = resources
    manager = make([candidate("a"), candidate("b", institution="乙证券")], downloader=Downloader(identical=True))
    job = run(manager)
    assert job["status"] == "completed"
    assert len(archive.submissions()[0]["report_document_ids"]) == 1
    assert any("重复" in row["message"] for row in job["materials"])


def test_company_mode_request_histories_are_isolated(resources):
    _, _, make = resources
    manager = make([filing("annual"), candidate("a")])
    first = run(manager)
    second = run(manager, spec("financial", request="request-2", financial_count=1))
    assert first["analysis_run_id"] != second["analysis_run_id"]
    assert [job["id"] for job in manager.jobs(company=COMPANY, mode="research")] == [first["id"]]
    assert not manager.jobs(company={"code": "000001", "exchange": "深交所"})
    assert len(manager.jobs(company="上交所:688981")) == 2


def test_restart_marks_running_request_interrupted_and_reuses_parser_job(resources):
    archive, library, make = resources
    manager = make([candidate("a")])
    job = run(manager, spec(report_count=1))
    job.update(status="running", analysis_run_id="", stage="创建分析任务")
    manager._save(job)
    manager.close()
    # Simulate a lost state write after archive.submit_analysis returned.
    job.update(status="running", analysis_run_id="")
    manager._save(job)
    restored = make([candidate("a")])
    assert restored.get(job["id"])["status"] == "interrupted"
    restored.retry(job["id"])
    restored.wait_idle(10)
    assert restored.get(job["id"])["status"] == "completed"
    assert restored.downloader.calls == [] and len(library.jobs()) == 1
    assert len(archive.submissions()) == 1


def test_migrated_retry_recovers_relative_original_without_old_machine_path(resources):
    archive, library, make = resources
    manager = make([candidate("a")])
    job = run(manager, spec(report_count=1))
    material = job["materials"][0]
    assert not Path(material["path"]).is_absolute()
    parser_job = library.get(material["material_job_id"])
    parser_job.update(status="interrupted", path=str(archive.root / "absent-old-machine" / "a.txt"))
    library._save(parser_job)
    material.update(status="parsing", document_id="")
    job.update(status="interrupted", analysis_run_id="")
    manager._save(job)
    manager.retry(job["id"])
    manager.wait_idle(10)
    restored = manager.get(job["id"])
    assert restored["status"] == "completed"
    assert len(manager.downloader.calls) == 1 and len(library.jobs()) == 2
    assert restored["materials"][0]["previous_material_job_ids"] == [parser_job["id"]]
    assert len(archive.submissions()) == 1


def test_lost_parser_job_id_reconciles_by_persisted_request_provenance(resources):
    archive, library, make = resources
    manager = make([candidate("a")])
    job = run(manager, spec(report_count=1))
    material = job["materials"][0]
    material.pop("material_job_id")
    material.pop("document_id")
    material["status"] = "downloaded"
    job.update(status="interrupted", analysis_run_id="")
    manager._save(job)
    manager.retry(job["id"])
    manager.wait_idle(10)
    assert manager.get(job["id"])["status"] == "completed"
    assert manager.downloader.calls == ["a"] and len(library.jobs()) == 1
    assert len(archive.submissions()) == 1


def test_cancel_during_download_keeps_original_and_does_not_submit(resources):
    archive, _, make = resources
    entered, release = threading.Event(), threading.Event()
    downloader = Downloader()

    def blocking(candidate, output, **kwargs):
        result = downloader(candidate, output, **kwargs)
        entered.set()
        release.wait(3)
        return result

    manager = make([candidate("a")], downloader=blocking)
    identifier = manager.submit(spec())
    assert entered.wait(3)
    manager.cancel(identifier)
    release.set()
    manager.wait_idle(5)
    assert manager.get(identifier)["status"] == "cancelled"
    assert (archive.root / "online-sources/a.txt").is_file() and not archive.submissions()


def test_parser_wait_timeout_is_bounded_and_cancels_parse_task(tmp_path):
    archive = Archive(tmp_path / "archive")

    class PendingLibrary:
        def __init__(self):
            self.job, self.cancelled = None, []

        def jobs(self):
            return [self.job] if self.job else []

        def get(self, identifier):
            return self.job

        def enqueue_batch(self, items):
            self.job = {"id": "pending", "status": "queued", "provenance": items[0]["provenance"]}
            return [self.job]

        def cancel(self, identifier):
            self.cancelled.append(identifier)

    library = PendingLibrary()
    manager = OnlineAnalysisManager(archive, library, discovery=Discovery([candidate("a")]),
                                    downloader=Downloader(), timeout=2, poll_interval=0.01)
    try:
        job = run(manager)
        assert job["status"] == "failed" and "时限" in job["error"]
        assert "pending" in library.cancelled and not archive.submissions()
    finally:
        manager.close()


def test_manager_cached_on_archive(resources):
    archive, library, _ = resources
    first = get_online_analysis_manager(archive, library)
    try:
        assert first is get_online_analysis_manager(archive, library)
    finally:
        first.close()


def test_failure_candidate_budget_is_finite(resources):
    archive, _, make = resources
    values = [candidate(f"broken-{index:02d}") for index in range(30)]
    downloader = Downloader(failures={value.id for value in values})
    manager = make(values, downloader=downloader)
    job = run(manager)
    assert job["status"] == "failed" and len(downloader.calls) == 12
    assert not archive.submissions()


def test_online_batch_limit_covers_financial_and_reports_together(resources, monkeypatch):
    archive, _, make = resources
    monkeypatch.setattr("viewpoint_archive.online_analysis.MAX_BATCH_BYTES", 30)
    manager = make([filing("annual"), candidate("report")])
    job = run(manager, spec("comprehensive", financial_count=1, report_count=1))
    assert job["status"] == "failed" and "1GB" in job["error"]
    assert all(material["status"] == "ready" for material in job["materials"])
    assert not archive.submissions()


def test_online_batch_limit_allows_exact_boundary(resources, monkeypatch):
    archive, _, make = resources
    byte_count = len(("annual的测试原件正文").encode()) + len(("report的测试原件正文").encode())
    monkeypatch.setattr("viewpoint_archive.online_analysis.MAX_BATCH_BYTES", byte_count)
    manager = make([filing("annual"), candidate("report")])
    job = run(manager, spec("comprehensive", financial_count=1, report_count=1))
    assert job["status"] == "completed" and job["selected_bytes"] == byte_count
    assert len(archive.submissions()) == 1


@pytest.mark.parametrize("updates", [{"company": {"name": "未确认公司"}}, {"financial_count": 3},
                                     {"report_count": 7}, {"financial_start": "2027-01-01"}])
def test_invalid_selection_is_rejected_before_background_work(resources, updates):
    _, _, make = resources
    manager = make()
    with pytest.raises(ValueError):
        manager.submit(spec(**updates))
    assert manager.jobs() == []
