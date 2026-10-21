"""A catalogue/printed-date mismatch requires an explicit new frozen request."""
import copy
from dataclasses import replace

import httpx
import pytest
import test_online_analysis as shared
from test_online_explicit_selection import NoSearch, selection
from test_online_local_reuse import _pdf

from viewpoint_archive.company_sources import download_candidate
from viewpoint_archive.online_analysis import _normalize

resources = shared.resources


def _start(resources, *, printed="2026-08-29", listing="2026-09-02", window_start="2026-01-01", window_end="2026-10-19", extra_lines=False):
    archive, _, make = resources
    candidate = shared.candidate("printed-date", published=listing, institution="国信证券")
    printed_candidate = replace(candidate, published_at=printed)
    payload = _pdf(printed_candidate)
    calls = []

    def handle(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=payload, headers={"content-type": "application/pdf"})

    client = httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=False)

    def downloader(value, output_dir, **kwargs):
        return download_candidate(value, output_dir, client=client, **kwargs)

    manager = make(discovery=NoSearch(), downloader=downloader)
    supplied = selection(reports=[candidate], mode="research", material_start=window_start,
        material_end=window_end, cutoff=window_end)
    job = shared.run(manager, supplied)
    return archive, manager, client, calls, job


def test_explicit_date_confirmation_preserves_parent_and_uses_cached_verified_fulltext(resources):
    archive, manager, client, calls, parent = _start(resources)
    try:
        assert parent["status"] == "failed" and not archive.submissions() and len(calls) == 1
        assert "重新确认" in parent["materials"][0]["message"]
        with archive._db() as db:
            original_row = db.execute("SELECT spec,value FROM online_analysis_jobs WHERE id=?", (parent["id"],)).fetchone()
        options = manager.date_corrections(parent["id"])
        assert len(options) == 1 and options[0]["listing_date"] == "2026-09-02"
        assert options[0]["verified_date"] == "2026-08-29"
        child_id = manager.confirm_dates(parent["id"])
        manager.wait_idle(10)
        child = manager.get(child_id)
        assert child["status"] == "completed" and len(calls) == 1
        assert child["spec"]["parent_online_job_id"] == parent["id"]
        assert child["spec"]["date_confirmation"] == options
        candidate = child["spec"]["selected_candidates"]["report"][0]
        assert candidate["published_at"] == "2026-08-29"
        assert "2026-09-02" in candidate["date_basis"] and "用户确认" in candidate["date_basis"]
        assert len(archive.submissions()) == 1
        assert manager.confirm_dates(parent["id"]) == child_id
        manager.wait_idle(10)
        assert len(archive.submissions()) == 1 and len(calls) == 1
        with archive._db() as db:
            assert db.execute("SELECT spec,value FROM online_analysis_jobs WHERE id=?", (parent["id"],)).fetchone() == original_row
    finally:
        client.close()


def test_date_options_are_lightweight_and_confirmation_rechecks_corrupted_original(resources):
    archive, manager, client, calls, parent = _start(resources)
    try:
        options = manager.date_corrections(parent["id"])
        assert options
        path = archive.root / parent["materials"][0]["path"]
        path.write_bytes(b"corrupted after metadata verification")
        assert manager.date_corrections(parent["id"]) == options
        with pytest.raises(ValueError, match="重新核验"):
            manager.confirm_dates(parent["id"])
        assert not archive.submissions() and len(calls) == 1
        assert len(manager.jobs()) == 1
    finally:
        client.close()


@pytest.mark.parametrize("printed,window_start", [
    ("2026-10-20", "2026-01-01"), ("2026-10-21", "2026-01-01"),
])
def test_printed_date_outside_original_window_or_cutoff_cannot_be_confirmed(resources, printed, window_start):
    archive, manager, client, calls, parent = _start(resources, printed=printed, window_start=window_start)
    try:
        assert parent["status"] == "failed"
        assert manager.date_corrections(parent["id"]) == []
        with pytest.raises(ValueError, match="没有可确认"):
            manager.confirm_dates(parent["id"])
        assert not archive.submissions() and len(manager.jobs()) == 1
    finally:
        client.close()


@pytest.mark.parametrize("change", [
    {"date_conflict": True}, {"printed_dates": ["2026-08-29", "2026-08-30"]},
    {"institution_matched": False}, {"company_matched": False}, {"printed_dates": []},
])
def test_conflicting_missing_or_unverified_identity_date_is_not_offerable(resources, change):
    archive, manager, client, calls, parent = _start(resources)
    try:
        damaged = copy.deepcopy(parent)
        damaged["materials"][0]["provenance"]["verification"].update(change)
        manager._save(damaged)
        assert manager.date_corrections(parent["id"]) == []
        with pytest.raises(ValueError, match="没有可确认"):
            manager.confirm_dates(parent["id"])
        assert not archive.submissions()
    finally:
        client.close()


@pytest.mark.parametrize("field,value", [
    ("mode", "financial"), ("cutoff", "2026-10-20"),
    ("financial_document_ids", ["unselected"]), ("material_start", "2025-01-01"),
])
def test_confirmation_cannot_replace_mode_sources_or_time_scope(resources, field, value):
    archive, manager, client, calls, parent = _start(resources)
    try:
        corrections = manager.date_corrections(parent["id"])
        changed = manager._date_confirmation_spec(parent, corrections)
        changed[field] = value
        with pytest.raises(ValueError):
            manager.submit(changed)
        assert len(manager.jobs()) == 1 and not archive.submissions()
    finally:
        client.close()


def test_confirmation_rejects_forged_verified_date_and_unknown_parent(resources):
    archive, manager, client, calls, parent = _start(resources)
    try:
        corrections = manager.date_corrections(parent["id"])
        forged = manager._date_confirmation_spec(parent, corrections)
        forged["date_confirmation"][0]["verified_date"] = "2026-08-28"
        forged["selected_candidates"]["report"][0]["published_at"] = "2026-08-28"
        with pytest.raises(ValueError, match="冻结"):
            manager.submit(forged)
        forged["parent_online_job_id"] = "does-not-exist"
        with pytest.raises(ValueError, match="冻结"):
            manager.submit(forged)
        assert len(manager.jobs()) == 1 and not archive.submissions()
    finally:
        client.close()


def test_plain_retry_keeps_original_date_request_and_still_requires_confirmation(resources):
    archive, manager, client, calls, parent = _start(resources)
    try:
        manager.retry(parent["id"])
        manager.wait_idle(10)
        retried = manager.get(parent["id"])
        assert retried["status"] == "failed" and retried["spec"] == parent["spec"]
        assert manager.date_corrections(parent["id"])
        assert not archive.submissions() and len(calls) == 1
    finally:
        client.close()


def test_local_printed_date_and_new_catalogue_alias_can_confirm_then_reuse_once(resources, monkeypatch, tmp_path):
    from test_online_local_reuse import NeverDownload, _local
    archive, library, make = resources
    catalogue = shared.candidate("existing-date", published="2026-09-02", institution="国信证券")
    original = replace(catalogue, published_at="2026-08-29")
    identifier, _ = _local(archive, library, monkeypatch, tmp_path, original)
    count = len(library.jobs())
    downloader = NeverDownload()
    manager = make(discovery=NoSearch(), downloader=downloader)
    parent = shared.run(manager, selection(reports=[catalogue], mode="research", report_document_ids=[identifier],
        material_start="2026-01-01", material_end="2026-10-19", cutoff="2026-10-19"))
    assert parent["status"] == "failed" and not downloader.calls
    assert manager.date_corrections(parent["id"])[0]["verified_date"] == "2026-08-29"
    child_id = manager.confirm_dates(parent["id"])
    manager.wait_idle(10)
    child = manager.get(child_id)
    assert child["status"] == "completed" and not downloader.calls
    assert len(library.jobs()) == count
    assert archive.submissions()[0]["report_document_ids"] == [identifier]
    assert child["explicit_selection_summary"]["unique_document_count"] == 1
    assert child["explicit_selection_summary"]["covered_by_local"] == 1
    assert manager.get(parent["id"])["spec"]["selected_candidates"]["report"][0]["published_at"] == "2026-09-02"


@pytest.mark.parametrize("metadata,role", [
    ({"institution": "另一证券"}, "report_document_ids"), ({}, "supporting_document_ids"),
])
def test_date_mismatch_cannot_confirm_away_wrong_local_role_or_institution(resources, monkeypatch, tmp_path, metadata, role):
    from test_online_local_reuse import NeverDownload, _local
    archive, library, make = resources
    catalogue = shared.candidate("wrong-local-date", published="2026-09-02", institution="国信证券")
    original = replace(catalogue, published_at="2026-08-29")
    identifier, _ = _local(archive, library, monkeypatch, tmp_path, original, metadata=metadata)
    manager = make(discovery=NoSearch(), downloader=NeverDownload())
    parent = shared.run(manager, selection(reports=[catalogue], mode="research", **{role: [identifier]},
        material_start="2026-01-01", material_end="2026-10-19", cutoff="2026-10-19"))
    assert parent["status"] == "failed" and not archive.submissions()
    assert manager.date_corrections(parent["id"]) == []
    with pytest.raises(ValueError, match="没有可确认"):
        manager.confirm_dates(parent["id"])


def test_normalization_requires_both_parent_and_bounded_date_confirmation():
    supplied = selection(reports=[shared.candidate("date")], mode="research")
    for update in ({"parent_online_job_id": "p"}, {"date_confirmation": []},
                   {"parent_online_job_id": "p", "date_confirmation": [{}]}):
        with pytest.raises(ValueError):
            _normalize({**supplied, **update})


def test_narrow_publication_window_accepts_confirmed_earlier_authorship_without_backdating_availability(resources):
    from viewpoint_archive.material_availability import source_available_dates
    archive, manager, client, calls, parent = _start(resources,
        window_start="2026-09-01", window_end="2026-09-03")
    try:
        assert parent["status"] == "failed"
        assert manager.date_corrections(parent["id"])[0]["verified_date"] == "2026-08-29"
        child_id = manager.confirm_dates(parent["id"])
        manager.wait_idle(10)
        child = manager.get(child_id)
        assert child["status"] == "completed" and len(calls) == 1
        with archive._db() as db:
            documents = [shared.Document.model_validate_json(row[0]) for row in db.execute("SELECT value FROM docs")]
        assert len(documents) == 1
        assert documents[0].meta.published_at.isoformat() == "2026-08-29"
        assert source_available_dates(archive, documents)[documents[0].id].isoformat() == "2026-09-02"
    finally:
        client.close()


@pytest.mark.parametrize("changed", [
    {"material_end": "2026-08-30", "end_date": "2026-08-30", "cutoff": "2026-08-30"},
    {"material_start": "2026-09-03", "report_start": "2026-09-03", "financial_start": "2026-09-03"},
])
def test_confirmation_cannot_make_original_directory_date_eligible_outside_parent_scope(resources, changed):
    archive, manager, client, calls, parent = _start(resources)
    try:
        parent["spec"].update(changed)
        manager._save(parent)
        assert manager.date_corrections(parent["id"]) == []
        with pytest.raises(ValueError, match="没有可确认"):
            manager.confirm_dates(parent["id"])
        assert len(manager.jobs()) == 1 and not archive.submissions() and len(calls) == 1
    finally:
        client.close()


def test_narrow_window_local_alias_confirms_then_reuses_one_original(resources, monkeypatch, tmp_path):
    from test_online_local_reuse import NeverDownload, _local
    archive, library, make = resources
    catalogue = shared.candidate("narrow-local", published="2026-09-02", institution="国信证券")
    original = replace(catalogue, published_at="2026-08-29")
    identifier, _ = _local(archive, library, monkeypatch, tmp_path, original,
        metadata={"date_note": "目录原标示日期2026-09-02；原文报告日期2026-08-29"})
    downloader = NeverDownload()
    manager = make(discovery=NoSearch(), downloader=downloader)
    parent = shared.run(manager, selection(reports=[catalogue], mode="research", report_document_ids=[identifier],
        material_start="2026-09-01", material_end="2026-09-03", cutoff="2026-09-03"))
    assert parent["status"] == "failed" and manager.date_corrections(parent["id"])
    child_id = manager.confirm_dates(parent["id"])
    manager.wait_idle(10)
    assert manager.get(child_id)["status"] == "completed" and not downloader.calls
    assert archive.submissions()[0]["report_document_ids"] == [identifier]
