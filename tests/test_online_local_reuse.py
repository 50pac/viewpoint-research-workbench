"""Checked local/online aliases must not block acquisition or inflate coverage."""
import json
from dataclasses import asdict, replace
from datetime import date
from io import BytesIO

import pytest
import test_online_analysis as shared
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas
from test_online_explicit_selection import NoSearch, selection

from viewpoint_archive.company_sources import verify_local_material
from viewpoint_archive.domain import Document, DocumentMeta
from viewpoint_archive.online_analysis import _normalize

resources = shared.resources


def _pdf(candidate):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    output = BytesIO()
    canvas = Canvas(output)
    canvas.setFont("STSong-Light", 12)
    lines = [candidate.company_name + " " + candidate.code, candidate.title,
             candidate.institution, candidate.published_at]
    for index, line in enumerate(lines):
        canvas.drawString(35, 810 - index * 22, line)
    canvas.save()
    return output.getvalue()


def _local(archive, library, monkeypatch, tmp_path, candidate, *, metadata=None, payload=None):
    def documents(ids):
        with archive._db() as db:
            return [Document.model_validate_json(row[0]) for identifier in ids
                    for row in db.execute("SELECT value FROM docs WHERE id=?", (identifier,))]
    monkeypatch.setattr(archive, "documents", documents, raising=False)
    monkeypatch.setattr(archive, "source_path", lambda doc: archive.root / "sources" / f"{doc.sha256}.pdf", raising=False)
    source = tmp_path / (candidate.id + ".pdf")
    source.write_bytes(payload or _pdf(candidate))
    meta = DocumentMeta(company=candidate.company_name, institution=candidate.institution, title=candidate.title,
                        kind=candidate.kind, published_at=date.fromisoformat(candidate.published_at),
                        source_url=candidate.source_url)
    if metadata:
        meta = meta.model_copy(update=metadata)
    job = library.enqueue_batch([{"name": source.name, "path": source,
                                  "metadata": meta.model_dump(mode="json")}])[0]
    library.wait_idle(10)
    result = library.get(job["id"])
    assert result["status"] == "completed"
    return result["document_id"], source.read_bytes()


class NeverDownload:
    def __init__(self):
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append(args[0].id)
        raise AssertionError("已核验的已选同源本地原件不得重复下载")


class PdfDownload:
    def __init__(self, payload):
        self.payload, self.calls = payload, []

    def __call__(self, candidate, output_dir, **kwargs):
        from viewpoint_archive.limits import hash_file
        self.calls.append(candidate.id)
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / (candidate.id + ".pdf")
        path.write_bytes(self.payload)
        return verify_local_material(candidate, path, expected_sha256=hash_file(path))


def test_two_checked_local_and_online_filings_reuse_two_originals_not_four(resources, monkeypatch, tmp_path):
    archive, library, make = resources
    candidates = [shared.filing("annual"), shared.filing("half", 2026, "半年度", "2026-08-28")]
    local_ids = [_local(archive, library, monkeypatch, tmp_path, candidate)[0] for candidate in candidates]
    count = len(library.jobs())
    downloader = NeverDownload()
    manager = make(discovery=NoSearch(), downloader=downloader)
    job = shared.run(manager, selection(candidates, financial_document_ids=local_ids))
    assert job["status"] == "completed" and not downloader.calls
    assert len(library.jobs()) == count
    assert archive.submissions()[0]["financial_document_ids"] == local_ids
    assert len(job["remote_local_reuse"]) == 2
    assert job["selected_bytes"] == sum(row["bytes"] for row in job["selected_local_materials"])
    assert job["explicit_selection_summary"] == {"selected_remote": 2, "selected_local": 2,
        "remote_ready": 2, "local_ready": 2, "covered_by_local": 2,
        "unique_document_count": 2, "unique_remote_count": 0}
    assert job["explicit_selection_progress"]["disclosure"] == {"selected": 2, "ready": 2}
    assert not job["explicit_selection_failures"]
    assert any("独立财报2份" in note for note in archive.submissions()[0]["online_acquisition"]["notes"])
    assert manager.submit(selection(candidates, financial_document_ids=local_ids)) == job["id"]
    assert len(archive.submissions()) == 1


def test_report_alias_reuses_checked_report_and_remains_single_article(resources, monkeypatch, tmp_path):
    archive, library, make = resources
    candidate = shared.candidate("single-report", institution="华泰证券")
    identifier, _ = _local(archive, library, monkeypatch, tmp_path, candidate)
    downloader = NeverDownload()
    manager = make(discovery=NoSearch(), downloader=downloader)
    job = shared.run(manager, selection(reports=[candidate], mode="research", report_document_ids=[identifier]))
    assert job["status"] == "completed" and not downloader.calls
    assert archive.submissions()[0]["report_document_ids"] == [identifier]
    assert job["explicit_selection_summary"]["unique_document_count"] == 1
    assert any("单篇" in warning for warning in job["warnings"])


def test_new_online_url_matching_local_upload_hash_reuses_parser_but_still_verifies_download(resources, monkeypatch, tmp_path):
    archive, library, make = resources
    candidate = shared.filing("uploaded-annual")
    identifier, payload = _local(archive, library, monkeypatch, tmp_path, candidate, metadata={"source_url": ""})
    downloader = PdfDownload(payload)
    manager = make(discovery=NoSearch(), downloader=downloader)
    count = len(library.jobs())
    job = shared.run(manager, selection([candidate], financial_document_ids=[identifier]))
    assert job["status"] == "completed" and downloader.calls == [candidate.id]
    assert len(library.jobs()) == count
    assert archive.submissions()[0]["financial_document_ids"] == [identifier]
    assert job["explicit_selection_summary"]["covered_by_local"] == 1


@pytest.mark.parametrize("metadata,role", [
    ({"institution": "另一家机构"}, "financial_document_ids"),
    ({"published_at": date(2026, 3, 21)}, "financial_document_ids"),
    ({"title": "陌生科技2024年年度报告"}, "financial_document_ids"),
    ({"company": "另一家公司"}, "financial_document_ids"),
    ({}, "supporting_document_ids"),
])
def test_same_source_does_not_bypass_role_company_period_date_or_institution(resources, monkeypatch, tmp_path, metadata, role):
    archive, library, make = resources
    candidate = shared.filing("mismatched")
    identifier, _ = _local(archive, library, monkeypatch, tmp_path, candidate, metadata=metadata)
    downloader = NeverDownload()
    manager = make(discovery=NoSearch(), downloader=downloader)
    job = shared.run(manager, selection([candidate], **{role: [identifier]}))
    assert job["status"] == "failed" and not archive.submissions() and not downloader.calls
    assert not job.get("remote_local_reuse")


def test_two_remote_candidates_sharing_local_hash_still_fail_instead_of_counting_alias_twice(resources, monkeypatch, tmp_path):
    archive, library, make = resources
    first = shared.filing("first")
    second = replace(first, id="second")
    identifier, _ = _local(archive, library, monkeypatch, tmp_path, first)
    downloader = NeverDownload()
    manager = make(discovery=NoSearch(), downloader=downloader)
    job = shared.run(manager, selection([first, second], financial_document_ids=[identifier]))
    assert job["status"] == "failed" and not archive.submissions() and not downloader.calls
    assert job["explicit_selection_progress"]["disclosure"] == {"selected": 2, "ready": 1}
    assert len(job["remote_local_reuse"]) == 1
    assert any("重复" in row["reason"] for row in job["explicit_selection_failures"])


def test_old_failed_duplicate_job_retries_original_frozen_request_without_new_download_or_parser(resources, monkeypatch, tmp_path):
    archive, library, make = resources
    candidate = shared.filing("old-ready")
    identifier, _ = _local(archive, library, monkeypatch, tmp_path, candidate)
    document = archive.documents(ids=[identifier])[0]
    frozen = _normalize(selection([candidate], financial_document_ids=[identifier]))
    old = {"id": "old-job", "spec": frozen, "status": "failed", "stage": "取材受阻", "attempt": 1,
        "created_at": "2026-10-20T01:00:00+00:00", "updated_at": "2026-10-20T01:00:01+00:00",
        "error": "勾选1份财报仅0份就绪", "analysis_run_id": "", "candidates": {}, "warnings": [], "gaps": [],
        "events": [{"at": "2026-10-20T01:00:01+00:00", "stage": "取材受阻", "message": "原错误保留"}],
        "materials": [{"candidate": asdict(candidate), "status": "ready", "document_id": identifier,
            "sha256": document.sha256, "bytes": archive.source_path(document).stat().st_size,
            "metadata": document.meta.model_dump(mode="json"), "message": "与已选原文重复", "gaps": []}]}
    with archive._db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS online_analysis_jobs (id TEXT PRIMARY KEY,request_id TEXT UNIQUE NOT NULL,spec TEXT NOT NULL,status TEXT NOT NULL,cancelled INTEGER NOT NULL DEFAULT 0,value TEXT NOT NULL)")
        db.execute("INSERT INTO online_analysis_jobs(id,request_id,spec,status,value) VALUES(?,?,?,?,?)",
                   (old["id"], frozen["request_id"], json.dumps(frozen, ensure_ascii=False, sort_keys=True), "failed", json.dumps(old, ensure_ascii=False)))
    downloader = NeverDownload()
    manager = make(discovery=NoSearch(), downloader=downloader)
    count = len(library.jobs())
    assert manager.submit(selection([candidate], financial_document_ids=[identifier])) == old["id"]
    manager.retry(old["id"])
    manager.wait_idle(10)
    retried = manager.get(old["id"])
    assert retried["status"] == "completed" and retried["attempt"] == 2
    assert retried["spec"] == frozen and retried["events"][0] == old["events"][0]
    assert len(library.jobs()) == count and not downloader.calls
    assert archive.submissions()[0]["request_id"] == "online-analysis:old-job"
    assert archive.submissions()[0]["financial_document_ids"] == [identifier]
    assert retried["explicit_selection_summary"]["covered_by_local"] == 1


def test_changed_local_original_rejects_reuse_before_network(resources, monkeypatch, tmp_path):
    archive, library, make = resources
    candidate = shared.filing("corrupted")
    identifier, _ = _local(archive, library, monkeypatch, tmp_path, candidate)
    archive.source_path(archive.documents(ids=[identifier])[0]).write_bytes(b"changed")
    downloader = NeverDownload()
    manager = make(discovery=NoSearch(), downloader=downloader)
    job = shared.run(manager, selection([candidate], financial_document_ids=[identifier]))
    assert job["status"] == "failed" and "指纹" in job["error"] and not downloader.calls
    assert not archive.submissions()
