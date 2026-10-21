"""Version-labelled originals are fetched separately even at a mutable source URL."""
import hashlib
import json
from dataclasses import replace

import httpx
import pytest
import test_online_analysis as shared
from test_online_explicit_selection import NoSearch, selection
from test_online_local_reuse import _local, _pdf

from viewpoint_archive.company_sources import SourceLookupError, download_candidate

resources = shared.resources


def test_changed_title_fetches_new_original_preserves_old_path_and_caches_each_version(tmp_path):
    first = shared.filing("same-source")
    corrected = replace(first, title=first.title + "（更正后）")
    payloads = [_pdf(first), _pdf(corrected)]
    requests = []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(200, content=payloads[len(requests) - 1])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        original = download_candidate(first, tmp_path, client=client)
        revised = download_candidate(corrected, tmp_path, client=client)
        original_again = download_candidate(first, tmp_path, client=client)
        revised_again = download_candidate(corrected, tmp_path, client=client)
    assert len(requests) == 2
    assert original.path != revised.path and original.provenance["sha256"] != revised.provenance["sha256"]
    assert original.path.read_bytes() == payloads[0] and revised.path.read_bytes() == payloads[1]
    assert original_again.path == original.path and revised_again.path == revised.path
    assert original_again.provenance["status"] == revised_again.provenance["status"] == "cached"


@pytest.mark.parametrize("change", [
    {"period": "2025年度（更正）"}, {"kind": "report"}, {"institution": "其他证券"},
    {"company_name": "陌生科技（曾用名）"}, {"exchange": "深交所"}, {"org_id": "new-issuer"},
    {"source_code": "000630"}, {"source_url": "https://www.cninfo.com.cn/new-location"},
    {"download_url": "https://static.cninfo.com.cn/new-original.pdf"},
])
def test_changed_source_version_claim_forces_a_real_fetch_before_identity_verification(tmp_path, change):
    original = shared.filing("version-fields")
    payload, requests = _pdf(original), []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(200, content=payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first = download_candidate(original, tmp_path, client=client)
        try:
            second = download_candidate(replace(original, **change), tmp_path, client=client)
        except SourceLookupError:
            pass  # A changed broker/type may legitimately fail the fresh check.
        else:
            assert second.path != first.path
    assert len(requests) == 2
    assert first.path.read_bytes() == payload


def test_normalized_title_and_explicit_date_reconfirmation_keep_the_same_cached_original(tmp_path):
    original = shared.filing("typography")
    payload, requests = _pdf(original), []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(200, content=payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first = download_candidate(original, tmp_path, client=client)
        second = download_candidate(replace(original, title="  " + original.title + "  ",
            published_at="2026-03-21", date_basis="用户确认采用原文日期，目录日期单独保留"), tmp_path, client=client)
    assert len(requests) == 1 and first.path == second.path


def test_exact_legacy_cache_is_reused_but_title_change_cannot_reuse_it(tmp_path):
    original = shared.filing("legacy")
    payload, requests = _pdf(original), []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(200, content=payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first = download_candidate(original, tmp_path / "create", client=client)
        legacy = tmp_path / "legacy"
        legacy.mkdir()
        key = hashlib.sha256(original.id.encode()).hexdigest()[:32]
        path = legacy / f"source-{key}.pdf"
        path.write_bytes(first.path.read_bytes())
        path.with_suffix(".json").write_text(json.dumps(first.provenance, ensure_ascii=False), encoding="utf-8")
        same = download_candidate(original, legacy, client=client)
        changed = download_candidate(replace(original, title=original.title + "（修订版）"), legacy, client=client)
    assert same.path == path and changed.path != path
    assert len(requests) == 2 and path.read_bytes() == payload


def test_local_old_title_does_not_short_circuit_fetch_of_corrected_original(resources, monkeypatch, tmp_path):
    archive, library, make = resources
    original = shared.filing("corrected-version")
    corrected = replace(original, title=original.title + "（更正后）")
    local_id, _ = _local(archive, library, monkeypatch, tmp_path, original)
    payload, requests = _pdf(corrected), []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(200, content=payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        def downloader(candidate, output_dir, **kwargs):
            return download_candidate(candidate, output_dir, client=client, **kwargs)
        manager = make(discovery=NoSearch(), downloader=downloader)
        job = shared.run(manager, selection([corrected], financial_document_ids=[local_id]))
    assert job["status"] == "completed" and len(requests) == 1
    identifiers = archive.submissions()[0]["financial_document_ids"]
    assert len(identifiers) == 2 and identifiers[0] == local_id
    assert not job["remote_local_reuse"]


def test_same_hash_with_different_revision_titles_is_rejected_after_fresh_fetch(resources, monkeypatch, tmp_path):
    archive, library, make = resources
    original = shared.filing("same-bytes-version")
    corrected = replace(original, title=original.title + "（更正后）")
    local_id, payload = _local(archive, library, monkeypatch, tmp_path, original)
    requests = []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(200, content=payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        def downloader(candidate, output_dir, **kwargs):
            return download_candidate(candidate, output_dir, client=client, **kwargs)
        manager = make(discovery=NoSearch(), downloader=downloader)
        job = shared.run(manager, selection([corrected], financial_document_ids=[local_id]))
    assert job["status"] == "failed" and not archive.submissions() and len(requests) == 1
    assert "标题版本" in job["materials"][0]["message"]
    assert not job["remote_local_reuse"]


def test_local_report_printed_before_cutoff_but_first_proven_available_later_is_rejected(resources, monkeypatch, tmp_path):
    from test_online_local_reuse import NeverDownload
    archive, library, make = resources
    report = shared.candidate("future-available", published="2026-08-29", institution="国信证券")
    local_id, _ = _local(archive, library, monkeypatch, tmp_path, report,
        metadata={"date_note": "目录原标示日期2026-09-02；原文报告日期2026-08-29"})
    downloader = NeverDownload()
    manager = make(discovery=NoSearch(), downloader=downloader)
    job = shared.run(manager, selection(reports=[report], mode="research", report_document_ids=[local_id],
        material_start="2026-08-01", material_end="2026-08-30", cutoff="2026-08-30"))
    assert job["status"] == "failed" and "公开日期" in job["error"]
    assert not downloader.calls and not archive.submissions()


def test_local_support_report_eligibility_uses_proven_availability_not_earlier_authorship(resources, monkeypatch, tmp_path):
    archive, library, make = resources
    report = shared.candidate("earlier-authored", published="2026-08-29", institution="国信证券")
    local_id, _ = _local(archive, library, monkeypatch, tmp_path, report,
        metadata={"date_note": "目录原标示日期2026-09-02；原文报告日期2026-08-29"})
    filing = shared.filing("later-file", published="2026-09-02")
    manager = make(discovery=NoSearch())
    job = shared.run(manager, selection([filing], supporting_document_ids=[local_id],
        material_start="2026-09-01", material_end="2026-09-03", cutoff="2026-09-03"))
    assert job["status"] == "completed"
    local = job["selected_local_materials"][0]
    assert local["available_at"] == "2026-09-02" and local["published_at"] == "2026-08-29"
    assert archive.documents(ids=[local_id])[0].meta.published_at.isoformat() == "2026-08-29"
