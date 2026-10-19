from __future__ import annotations

import hashlib
import json
import time
from datetime import date
from pathlib import Path

import httpx
import pytest

from viewpoint_archive import sources
from viewpoint_archive.sources import OfficialCatalog, SourceFetchError

PDF = b"%PDF-1.7\nknown source bytes\n%%EOF\n"
COMPANY = "海尔智家"
CUTOFF = date(2025, 9, 2)


def _item(identifier="annual", **changes):
    item = {
        "id": identifier, "verified": True, "kind": "disclosure", "company": COMPANY,
        "institution": "海尔智家股份有限公司", "title": "2024年年度报告",
        "published_at": "2025-03-28", "url": f"https://static.cninfo.com.cn/{identifier}.PDF",
        "verification_note": "已核对官网披露日期",
    }
    item.update(changes)
    return item


def _catalog(tmp_path: Path, items, handler):
    manifest = tmp_path / "sample_manifest.json"
    manifest.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OfficialCatalog(manifest, client=client), client


def _fetch(catalog, tmp_path, **changes):
    arguments = dict(query="利润变化", company=COMPANY, cutoff=CUTOFF, exclude_urls=set(),
                     output_dir=tmp_path / "lookups", deadline=time.monotonic() + 60,
                     cancelled=lambda: False)
    arguments.update(changes)
    return catalog.fetch(**arguments)


def test_catalog_filters_future_same_day_unknown_nonofficial_unverified_and_other_company(tmp_path):
    eligible = _item("prior", published_at="2025-08-29")
    items = [eligible, _item("same", published_at="2025-09-02"), _item("future", published_at="2025-09-03"),
             _item("unknown", published_at=None), _item("unverified", verified=False),
             _item("truthy", verified="true"), _item("report", kind="report"),
             _item("conflict", date_conflict=True), _item("midea", company="美的集团"),
             _item("nonofficial", url="https://pdf.dfcfw.com/disclosure.pdf"),
             _item("suffix", url="https://static.cninfo.com.cn.evil.test/file.pdf"),
             _item("insecure", url="http://static.cninfo.com.cn/file.pdf")]
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, content=PDF)

    catalog, client = _catalog(tmp_path, items, handler)
    try:
        results = _fetch(catalog, tmp_path)
        assert seen == [eligible["url"]]
        assert len(results) == 1
        path, meta = results[0]
        assert path.read_bytes() == PDF
        assert meta.kind == "disclosure"
        assert meta.published_at == date(2025, 8, 29)
        assert meta.source_url == eligible["url"]
        assert meta.date_note == eligible["verification_note"]
        assert not client.is_closed
    finally:
        client.close()


def test_title_matches_precede_unmatched_sources_then_sort_by_latest_date_and_cap_three(tmp_path):
    items = [
        _item("latest-unmatched", title="董事任免公告", published_at="2025-09-01"),
        _item("older-match", title="2024年年度报告", published_at="2025-03-28"),
        _item("latest-match", title="2025年年度业绩预告", published_at="2025-08-29"),
        _item("fourth", title="股票回购公告", published_at="2025-02-01"),
    ]
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, content=PDF)

    catalog, client = _catalog(tmp_path, items, handler)
    with client:
        results = _fetch(catalog, tmp_path, query="年度", limit=99)
    assert len(results) == 3
    assert seen == [items[2]["url"], items[1]["url"], items[0]["url"]]


def test_query_without_title_match_falls_back_to_newest_eligible_dates(tmp_path):
    items = [_item("old", published_at="2025-03-28"), _item("new", published_at="2025-08-29")]
    catalog, client = _catalog(tmp_path, items, lambda request: httpx.Response(200, content=PDF))
    with client:
        results = _fetch(catalog, tmp_path, query="完全不同的关键词", limit=1)
    assert results[0][1].source_url == items[1]["url"]


def test_excluded_and_duplicate_urls_are_not_downloaded_again(tmp_path):
    first, second = _item("first"), _item("second")
    catalog, client = _catalog(tmp_path, [first, second, second], lambda request: httpx.Response(200, content=PDF))
    with client:
        results = _fetch(catalog, tmp_path, exclude_urls={first["url"]})
    assert len(results) == 1
    assert results[0][1].source_url == second["url"]


def test_no_eligible_catalog_result_returns_empty_without_network_or_output(tmp_path):
    def no_network(request):
        raise AssertionError("no eligible catalog entry should cause no request")

    catalog, client = _catalog(tmp_path, [_item(published_at="2030-01-01")], no_network)
    with client:
        assert _fetch(catalog, tmp_path) == []
    assert not (tmp_path / "lookups").exists()


@pytest.mark.parametrize("status,changes", [
    ("cancelled", {"cancelled": lambda: True}),
    ("timeout", {"deadline": 0.0}),
])
def test_cancelled_or_expired_request_fails_before_network(tmp_path, status, changes):
    def no_network(request):
        raise AssertionError("cancelled or expired request must never connect")

    catalog, client = _catalog(tmp_path, [_item()], no_network)
    with client, pytest.raises(SourceFetchError) as captured:
        _fetch(catalog, tmp_path, **changes)
    assert captured.value.status == status
    assert captured.value.completed == []
    assert not (tmp_path / "lookups").exists()


class ChunkStream(httpx.SyncByteStream):
    def __init__(self, before_second):
        self.before_second = before_second

    def __iter__(self):
        yield b"%PDF-"
        self.before_second()
        yield b"1.7 rest of file"


def test_cancelled_mid_download_stops_before_writing_unfinished_file(tmp_path):
    state = {"cancelled": False}

    def cancel():
        state["cancelled"] = True

    catalog, client = _catalog(tmp_path, [_item()], lambda request: httpx.Response(200, stream=ChunkStream(cancel)))
    with client, pytest.raises(SourceFetchError) as captured:
        _fetch(catalog, tmp_path, cancelled=lambda: state["cancelled"])
    assert captured.value.status == "cancelled"
    assert not list((tmp_path / "lookups").glob("*.pdf"))


def test_deadline_checked_on_each_response_chunk(tmp_path, monkeypatch):
    clock = {"now": 100.0}
    monkeypatch.setattr(sources.time, "monotonic", lambda: clock["now"])

    def expire():
        clock["now"] = 201.0

    catalog, client = _catalog(tmp_path, [_item()], lambda request: httpx.Response(200, stream=ChunkStream(expire)))
    with client, pytest.raises(SourceFetchError) as captured:
        _fetch(catalog, tmp_path, deadline=200.0)
    assert captured.value.status == "timeout"


def test_redirect_to_nonofficial_host_is_rejected_without_contacting_it(tmp_path):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://pdf.dfcfw.com/other.pdf"})

    catalog, client = _catalog(tmp_path, [_item()], handler)
    with client, pytest.raises(SourceFetchError) as captured:
        _fetch(catalog, tmp_path)
    assert len(seen) == 1
    assert captured.value.status == "failed"
    assert "仅允许" in captured.value.failures[0]["error"]


def test_relative_official_redirect_is_followed_and_recorded(tmp_path):
    def handler(request):
        if request.url.path != "/final.PDF":
            return httpx.Response(302, headers={"location": "/final.PDF"})
        return httpx.Response(200, content=PDF)

    catalog, client = _catalog(tmp_path, [_item()], handler)
    with client:
        path, _metadata = _fetch(catalog, tmp_path)[0]
    record = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    assert record["final_url"] == "https://static.cninfo.com.cn/final.PDF"
    assert record["sha256"] == hashlib.sha256(PDF).hexdigest()


def test_redirect_loop_is_bounded(tmp_path):
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(302, headers={"location": "/loop.PDF"})

    catalog, client = _catalog(tmp_path, [_item()], handler)
    with client, pytest.raises(SourceFetchError):
        _fetch(catalog, tmp_path)
    assert len(seen) == sources.MAX_REDIRECTS + 1


@pytest.mark.parametrize("response,error", [
    (httpx.Response(200, content=b"<html>blocked</html>"), "不是 PDF"),
    (httpx.Response(200, content=b""), "为空"),
    (httpx.Response(200, headers={"content-length": "100"}, stream=httpx.ByteStream(b"%PDF-")), "声明大小"),
    (httpx.Response(200, stream=httpx.ByteStream(b"%PDF-" + b"x" * 40)), "实际大小"),
])
def test_pdf_magic_and_streaming_size_failures_are_explicit(tmp_path, monkeypatch, response, error):
    monkeypatch.setattr(sources, "MAX_PDF_BYTES", 25)
    catalog, client = _catalog(tmp_path, [_item()], lambda request: response)
    with client, pytest.raises(SourceFetchError) as captured:
        _fetch(catalog, tmp_path)
    assert error in captured.value.failures[0]["error"]
    assert captured.value.completed == []
    assert not list((tmp_path / "lookups").glob("*.pdf"))


def test_verified_download_cache_is_reused_but_corrupt_or_unknown_cache_is_refetched(tmp_path):
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(200, content=PDF)

    catalog, client = _catalog(tmp_path, [_item()], handler)
    with client:
        path, _ = _fetch(catalog, tmp_path)[0]
        assert len(seen) == 1
        assert _fetch(catalog, tmp_path)[0][0] == path
        assert len(seen) == 1

        path.write_bytes(b"%PDF-corrupted")
        assert _fetch(catalog, tmp_path)[0][0].read_bytes() == PDF
        assert len(seen) == 2

        path.with_suffix(".json").unlink()
        _fetch(catalog, tmp_path)
        assert len(seen) == 3


def test_existing_sample_download_hash_can_supply_cache_without_network(tmp_path):
    item = _item()
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "annual.pdf").write_bytes(PDF)
    status = {"schema_version": 1, "items": {"annual": {
        "status": "downloaded", "source_url": item["url"], "final_url": item["url"],
        "sha256": hashlib.sha256(PDF).hexdigest(), "acquired_at": "2026-10-13T00:00:00+00:00",
    }}}
    (tmp_path / "download_status.json").write_text(json.dumps(status), encoding="utf-8")

    def no_network(request):
        raise AssertionError("verified existing sample should be reusable")

    catalog, client = _catalog(tmp_path, [item], no_network)
    with client:
        path, meta = _fetch(catalog, tmp_path)[0]
    assert path.parent == tmp_path / "lookups"
    assert path.read_bytes() == PDF
    assert meta.source_url == item["url"]
    record = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    assert record["status"] == "cached"
    assert record["acquired_at"] == "2026-10-13T00:00:00+00:00"


def test_failed_download_preserves_successful_files_in_error_completed(tmp_path):
    items = [_item("good", published_at="2025-08-29"), _item("bad", published_at="2025-03-28")]

    def handler(request):
        return httpx.Response(503) if request.url.path == "/bad.PDF" else httpx.Response(200, content=PDF)

    catalog, client = _catalog(tmp_path, items, handler)
    with client, pytest.raises(SourceFetchError) as captured:
        _fetch(catalog, tmp_path)
    assert captured.value.status == "failed"
    assert len(captured.value.completed) == 1
    assert captured.value.completed[0][0].read_bytes() == PDF
    assert captured.value.completed[0][1].source_url == items[0]["url"]
    assert captured.value.failures[0]["source_url"] == items[1]["url"]


def test_cancellation_keeps_previously_completed_download(tmp_path):
    state = {"count": 0, "cancelled": False}

    def handler(request):
        state["count"] += 1
        if state["count"] == 2:
            state["cancelled"] = True
        return httpx.Response(200, content=PDF)

    catalog, client = _catalog(tmp_path, [_item("new", published_at="2025-08-29"), _item("old")], handler)
    with client, pytest.raises(SourceFetchError) as captured:
        _fetch(catalog, tmp_path, cancelled=lambda: state["cancelled"])
    assert captured.value.status == "cancelled"
    assert len(captured.value.completed) == 1
    assert state["count"] == 2


def test_limit_zero_does_not_connect_and_negative_limit_is_rejected(tmp_path):
    def no_network(request):
        raise AssertionError("limit zero must not connect")

    catalog, client = _catalog(tmp_path, [_item()], no_network)
    with client:
        assert _fetch(catalog, tmp_path, limit=0) == []
        with pytest.raises(ValueError, match="不能为负数"):
            _fetch(catalog, tmp_path, limit=-1)
