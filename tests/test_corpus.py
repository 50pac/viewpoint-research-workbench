from __future__ import annotations

import hashlib
import importlib.util
import io
import json
from datetime import date, datetime
from pathlib import Path

import httpx
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive import corpus
from viewpoint_archive.domain import (
    Document,
    DocumentMeta,
    Page,
    Quote,
    canonical_text,
    text_digest,
    verify_quote,
)

_FETCH_PATH = Path(__file__).resolve().parents[1] / "scripts" / "fetch_samples.py"
_FETCH_SPEC = importlib.util.spec_from_file_location("fetch_samples_for_tests", _FETCH_PATH)
assert _FETCH_SPEC is not None and _FETCH_SPEC.loader is not None
fetch_samples = importlib.util.module_from_spec(_FETCH_SPEC)
_FETCH_SPEC.loader.exec_module(fetch_samples)


def _meta(**changes) -> DocumentMeta:
    fields = dict(company="海尔智家", institution="海尔智家股份有限公司", title="半年度报告",
                  kind="disclosure", published_at=date(2025, 8, 29),
                  source_url="https://static.cninfo.com.cn/sample.PDF")
    fields.update(changes)
    return DocumentMeta(**fields)


def _pdf(lines: list[str | None]) -> bytes:
    stream = io.BytesIO()
    document = canvas.Canvas(stream, invariant=1)
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    for text in lines:
        if text:
            document.setFont("STSong-Light", 12)
            document.drawString(40, 760, text)
        document.showPage()
    document.save()
    return stream.getvalue()


def _document(identifier: str = "source", text: str = "海外收入增长10.5%，盈利能力提升。", **metadata) -> Document:
    pages = [Page(number=1, text=canonical_text(text), status="text")]
    return Document(id=identifier, sha256=hashlib.sha256(identifier.encode()).hexdigest(),
                    text_sha256=text_digest(pages), meta=_meta(**metadata), pages=pages,
                    acquired_at="2026-10-13T00:00:00+00:00", parser="fixture")


def _manifest(path: Path, entries: list[dict]) -> Path:
    path.write_text(json.dumps({"schema_version": 1, "items": entries}), encoding="utf-8")
    return path


def _entry(identifier: str = "sample", **changes) -> dict:
    result = {"id": identifier, "url": f"https://static.cninfo.com.cn/{identifier}.PDF", "verified": True}
    result.update(changes)
    return result


def test_parse_real_chinese_pdf_retains_every_physical_page_and_source_hash(tmp_path):
    source = tmp_path / "chinese.pdf"
    data = _pdf(["海尔智家2025年半年度报告", None, "海外收入增长10.5%"])
    source.write_bytes(data)
    parsed = corpus.parse_pdf(source, _meta())

    assert parsed.sha256 == hashlib.sha256(data).hexdigest()
    assert parsed.id == parsed.sha256[:24]
    assert [page.number for page in parsed.pages] == [1, 2, 3]
    assert [page.status for page in parsed.pages] == ["text", "needs_ocr", "text"]
    assert "海尔智家2025年半年度报告" in parsed.pages[0].text
    assert "海外收入增长10.5%" in parsed.pages[2].text
    assert parsed.text_sha256 == text_digest(parsed.pages)
    assert all(page.text == canonical_text(page.text) for page in parsed.pages)
    assert datetime.fromisoformat(parsed.acquired_at).utcoffset() is not None
    assert parsed.parser.startswith("pdfplumber/")
    quote = Quote(document_id=parsed.id, page=3, text="海外收入增长10.5%")
    assert verify_quote(quote, {parsed.id: parsed}).source_sha256 == parsed.sha256
    with pytest.raises(ValueError, match="需要 OCR"):
        verify_quote(quote.model_copy(update={"page": 2}), {parsed.id: parsed})
    with pytest.raises(ValueError, match="精确原文"):
        verify_quote(quote.model_copy(update={"text": "海外收入增长11.5%"}), {parsed.id: parsed})


def test_parse_all_blank_pdf_is_explicitly_ocr_needed(tmp_path):
    source = tmp_path / "blank.pdf"
    source.write_bytes(_pdf([None]))
    parsed = corpus.parse_pdf(source, _meta())
    assert len(parsed.pages) == 1
    assert parsed.pages[0].status == "needs_ocr"
    assert corpus.search([parsed], "收入", "海尔智家", date(2025, 9, 2)) == []


@pytest.mark.parametrize("arguments,status", [
    ({"cancelled": lambda: True}, "cancelled"),
    ({"deadline": 0.0}, "timeout"),
])
def test_parse_already_cancelled_or_expired_does_not_open_source(tmp_path, arguments, status):
    with pytest.raises(corpus.ParsingStopped) as captured:
        corpus.parse_pdf(tmp_path / "file-not-opened.pdf", _meta(), **arguments)
    assert captured.value.status == status
    assert not isinstance(captured.value, ValueError)


@pytest.mark.parametrize("stop_kind", ["cancelled", "timeout"])
def test_parse_interruption_after_page_extraction_never_extracts_later_pages(tmp_path, monkeypatch, stop_kind):
    source = tmp_path / "interrupt.pdf"
    source.write_bytes(_pdf(["第一物理页", "第二物理页", "第三物理页"]))
    extracted = []
    state = {"cancelled": False, "clock": 0.0}
    original_extract = corpus.pdfplumber.page.Page.extract_text

    def extract_and_interrupt(page, *args, **kwargs):
        extracted.append(page.page_number)
        text = original_extract(page, *args, **kwargs)
        if stop_kind == "cancelled":
            state["cancelled"] = True
        else:
            state["clock"] = 2.0
        return text

    monkeypatch.setattr(corpus.pdfplumber.page.Page, "extract_text", extract_and_interrupt)
    monkeypatch.setattr(corpus.time, "monotonic", lambda: state["clock"])
    with pytest.raises(corpus.ParsingStopped) as captured:
        corpus.parse_pdf(source, _meta(), deadline=1.0, cancelled=lambda: state["cancelled"])
    assert captured.value.status == stop_kind
    assert extracted == [1]
    assert not isinstance(captured.value, ValueError)


def test_parse_cancellation_between_pages_is_checked_before_next_extract(tmp_path, monkeypatch):
    source = tmp_path / "between-pages.pdf"
    source.write_bytes(_pdf(["第一物理页", "第二物理页"]))
    state = {"cancelled": False}
    extracted = []
    original_extract = corpus.pdfplumber.page.Page.extract_text
    original_close = corpus.pdfplumber.page.Page.close

    def record_extract(page, *args, **kwargs):
        extracted.append(page.page_number)
        return original_extract(page, *args, **kwargs)

    def close_and_cancel(page):
        original_close(page)
        if page.page_number == 1:
            state["cancelled"] = True

    monkeypatch.setattr(corpus.pdfplumber.page.Page, "extract_text", record_extract)
    monkeypatch.setattr(corpus.pdfplumber.page.Page, "close", close_and_cancel)
    with pytest.raises(corpus.ParsingStopped) as captured:
        corpus.parse_pdf(source, _meta(), cancelled=lambda: state["cancelled"])
    assert captured.value.status == "cancelled"
    assert extracted == [1]


@pytest.mark.parametrize("content", [b"", b"<html>Access denied</html>", b"%PDF-1.7\nnot a PDF"])
def test_parse_empty_fake_and_corrupt_pdf_fail(tmp_path, content):
    source = tmp_path / "invalid.pdf"
    source.write_bytes(content)
    with pytest.raises(ValueError):
        corpus.parse_pdf(source, _meta())


def test_parse_zero_page_pdf_fails(tmp_path):
    source = tmp_path / "zero.pdf"
    source.write_bytes(_pdf([]))
    with pytest.raises(ValueError, match="页数"):
        corpus.parse_pdf(source, _meta())


@pytest.mark.parametrize("setting,cap,error", [
    ("MAX_PDF_BYTES", 10, "MB 上限"),
    ("MAX_PDF_PAGES", 1, "页数"),
    ("MAX_TEXT_CHARACTERS", 1, "文字超过上限"),
])
def test_parse_limits_reject_without_silent_truncation(tmp_path, monkeypatch, setting, cap, error):
    source = tmp_path / "limited.pdf"
    source.write_bytes(_pdf(["收入增长", "第二页"]))
    monkeypatch.setattr(corpus, setting, cap)
    with pytest.raises(ValueError, match=error):
        corpus.parse_pdf(source, _meta())


def test_search_excludes_same_day_future_unknown_conflicts_other_company_and_reports():
    cutoff = date(2025, 9, 2)
    eligible = _document("eligible")
    excluded = [
        _document("same-day", published_at=cutoff),
        _document("future", published_at=date(2025, 9, 3)),
        _document("unknown", published_at=None),
        _document("conflict", date_conflict=True),
        _document("other-company", company="美的集团"),
        _document("research-report", kind="report"),
    ]
    hits = corpus.search(excluded + [eligible], "海外收入增长", "海尔智家", cutoff)
    assert [hit.quote.document_id for hit in hits] == [eligible.id]
    assert hits[0].score > 0
    assert hits[0].published_at < cutoff
    verify_quote(hits[0].quote, {eligible.id: eligible})
    assert corpus.search([eligible], "海外收入增长", "海尔智家", date(2025, 8, 29)) == []


def test_search_one_document_and_chinese_tokenization_return_exact_original_text():
    source = _document(text="公司海外业务收入同比增长10.5%，利润提升。")
    hits = corpus.search([source], "海外收入增长", "海尔智家", date(2025, 9, 2))
    assert len(hits) == 1
    checked = verify_quote(hits[0].quote, {source.id: source})
    assert source.pages[0].text[checked.start:checked.end] == checked.text
    assert hits[0].score > 0


def test_search_overlapping_passages_find_boundary_and_limit_to_one_hit_per_page():
    text = "甲" * (corpus.PASSAGE_LENGTH - 3) + "海外收入增长" + "乙" * 900
    source = _document(text=text)
    hits = corpus.search([source], "海外收入增长", "海尔智家", date(2025, 9, 2), limit=6)
    assert len(hits) == 1
    assert "海外收入增长" in hits[0].quote.text
    assert len(hits[0].quote.text) <= corpus.PASSAGE_LENGTH
    verify_quote(hits[0].quote, {source.id: source})


def test_search_no_match_empty_query_and_zero_limit_return_no_candidates():
    source = _document()
    assert corpus.search([source], "银行资本充足率", "海尔智家", date(2025, 9, 2)) == []
    assert corpus.search([source], "  ！？ ", "海尔智家", date(2025, 9, 2)) == []
    assert corpus.search([source], "收入", "海尔智家", date(2025, 9, 2), limit=0) == []
    with pytest.raises(ValueError, match="不能为负"):
        corpus.search([source], "收入", "海尔智家", date(2025, 9, 2), limit=-1)


def test_search_tampered_frozen_text_fails_instead_of_citing_it():
    source = _document()
    tampered = source.model_copy(update={"pages": [Page(number=1, text="收入伪造", status="text")]})
    with pytest.raises(ValueError, match="冻结文本校验失败"):
        corpus.search([tampered], "收入", "海尔智家", date(2025, 9, 2))


def test_search_deduplicates_equal_documents_and_rejects_conflicting_duplicate_ids():
    source = _document()
    assert len(corpus.search([source, source], "收入", "海尔智家", date(2025, 9, 2))) == 1
    changed = _document(text="海外收入下降")
    with pytest.raises(ValueError, match="相同文档 ID"):
        corpus.search([source, changed], "收入", "海尔智家", date(2025, 9, 2))


@pytest.mark.parametrize("url", [
    "http://static.cninfo.com.cn/file.PDF",
    "https://static.cninfo.com.cn.evil.test/file.PDF",
    "https://127.0.0.1/file.PDF",
    "https://user:secret@static.cninfo.com.cn/file.PDF",
    "https://static.cninfo.com.cn:444/file.PDF",
    "https://static.cninfo.com.cn\\@evil.test/file.PDF",
    "https://www.midea.com.cn.evil.test/file.PDF",
    "https://disc.static.szse.cn.evil.test/file.PDF",
])
def test_download_disallowed_origin_makes_no_request(url):
    def forbidden_request(request):
        raise AssertionError(f"unexpected network request: {request.url}")

    with httpx.Client(transport=httpx.MockTransport(forbidden_request)) as client:
        with pytest.raises(ValueError):
            fetch_samples.fetch_pdf(client, url)


def test_download_validates_redirect_before_contacting_new_host():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://evil.test/stolen.PDF"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="来源名单"):
            fetch_samples.fetch_pdf(client, "https://static.cninfo.com.cn/start.PDF")
    assert seen == ["https://static.cninfo.com.cn/start.PDF"]


@pytest.mark.parametrize("host", ["www.midea.com.cn", "disc.static.szse.cn"])
def test_download_official_filing_hosts_keep_redirect_origin_checks(host):
    seen = []
    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://evil.test/file.PDF"})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="来源名单"):
            fetch_samples.fetch_pdf(client, f"https://{host}/file.PDF")
    assert seen == [f"https://{host}/file.PDF"]


def test_download_allows_checked_relative_redirect_and_records_final_url():
    seen = []
    pdf = _pdf(["收入增长"])

    def handler(request):
        seen.append(str(request.url))
        if request.url.path == "/old.PDF":
            return httpx.Response(302, headers={"location": "/new.PDF"})
        return httpx.Response(200, content=pdf)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        content, final_url = fetch_samples.fetch_pdf(client, "https://static.cninfo.com.cn/old.PDF")
    assert content == pdf
    assert final_url == "https://static.cninfo.com.cn/new.PDF"
    assert len(seen) == 2


@pytest.mark.parametrize("response,error", [
    (httpx.Response(200, content=b"HTML error"), "PDF 文件头"),
    (httpx.Response(200, content=b""), "为空"),
    (httpx.Response(200, headers={"content-length": "100"}, stream=httpx.ByteStream(b"%PDF-")), "声明大小"),
    (httpx.Response(200, stream=httpx.ByteStream(b"%PDF-" + b"x" * 30)), "实际大小"),
])
def test_download_checks_magic_and_both_size_limits(response, error):
    with httpx.Client(transport=httpx.MockTransport(lambda request: response)) as client:
        with pytest.raises(ValueError, match=error):
            fetch_samples.fetch_pdf(client, "https://static.cninfo.com.cn/test.PDF", max_bytes=20)


def test_download_redirect_loop_has_finite_attempts():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "/loop.PDF"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="重定向次数"):
            fetch_samples.fetch_pdf(client, "https://static.cninfo.com.cn/loop.PDF")
    assert len(seen) == fetch_samples.MAX_REDIRECTS + 1


def test_download_total_deadline_is_checked_during_stream(monkeypatch):
    readings = iter([0.0, 0.0, 91.0])
    monkeypatch.setattr(fetch_samples.time, "monotonic", lambda: next(readings))
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"%PDF-test"))) as client:
        with pytest.raises(TimeoutError, match="总时限"):
            fetch_samples.fetch_pdf(client, "https://static.cninfo.com.cn/test.PDF")


def test_samples_selection_unverified_default_hash_cache_and_corruption_repair(tmp_path):
    manifest = _manifest(tmp_path / "manifest.json", [_entry("one"), _entry("two", verified=False), _entry("three")])
    output_dir, status_path = tmp_path / "raw", tmp_path / "status.json"
    seen = []
    pdf = _pdf(["海外收入增长"])

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, content=pdf)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first = fetch_samples.download_samples(client, manifest, output_dir, status_path,
                                               selected_ids={"one", "two"})
        assert first["items"]["one"]["status"] == "downloaded"
        assert first["items"]["one"]["sha256"] == hashlib.sha256(pdf).hexdigest()
        assert first["items"]["two"]["status"] == "skipped_unverified"
        assert "three" not in first["items"]
        assert len(seen) == 1
        acquired_at = first["items"]["one"]["acquired_at"]

        cached = fetch_samples.download_samples(client, manifest, output_dir, status_path, selected_ids={"one"})
        assert cached["items"]["one"]["status"] == "cached"
        assert cached["items"]["one"]["acquired_at"] == acquired_at
        assert len(seen) == 1

        (output_dir / "one.pdf").write_bytes(b"%PDF-corrupted")
        repaired = fetch_samples.download_samples(client, manifest, output_dir, status_path, selected_ids={"one"})
        assert repaired["items"]["one"]["status"] == "downloaded"
        assert repaired["items"]["one"]["cache_check"] == "unverified_or_hash_mismatch"
        assert (output_dir / "one.pdf").read_bytes() == pdf
        assert len(seen) == 2
    assert json.loads(status_path.read_text(encoding="utf-8"))["items"]["two"]["status"] == "skipped_unverified"
    assert not list(tmp_path.rglob("*.part"))


def test_samples_failure_is_recorded_and_later_sources_continue(tmp_path):
    manifest = _manifest(tmp_path / "manifest.json", [_entry("broken"), _entry("good")])
    pdf = _pdf(["收入增长"])

    def handler(request):
        if request.url.path == "/broken.PDF":
            return httpx.Response(503, text="temporarily unavailable")
        return httpx.Response(200, content=pdf)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        status = fetch_samples.download_samples(client, manifest, tmp_path / "raw", tmp_path / "status.json")
    assert status["items"]["broken"]["status"] == "failed"
    assert status["items"]["broken"]["error_type"] == "HTTPStatusError"
    assert "sha256" not in status["items"]["broken"]
    assert status["items"]["good"]["status"] == "downloaded"
    assert not (tmp_path / "raw" / "broken.pdf").exists()


@pytest.mark.parametrize("entries,selected_ids,error", [
    ([_entry("../escape")], None, "ID 无效"),
    ([_entry("CON")], None, "保留文件名"),
    ([_entry("same"), _entry("same")], None, "ID 重复"),
    ([_entry("known")], {"missing"}, "找不到样本 ID"),
])
def test_manifest_rejects_unsafe_duplicate_and_missing_ids_before_network(tmp_path, entries, selected_ids, error):
    manifest = _manifest(tmp_path / "manifest.json", entries)

    def forbidden_request(request):
        raise AssertionError("manifest error must precede requests")

    with httpx.Client(transport=httpx.MockTransport(forbidden_request)) as client:
        with pytest.raises(ValueError, match=error):
            fetch_samples.download_samples(client, manifest, tmp_path / "raw", tmp_path / "status.json",
                                           selected_ids=selected_ids)
    assert not (tmp_path / "raw").exists()


def test_samples_unverified_opt_in_keeps_its_source_flag(tmp_path):
    manifest = _manifest(tmp_path / "manifest.json", [_entry(verified=False)])
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=_pdf(["报告"])))) as client:
        status = fetch_samples.download_samples(client, manifest, tmp_path / "raw", tmp_path / "status.json",
                                                include_unverified=True)
    assert status["items"]["sample"]["status"] == "downloaded"
    assert status["items"]["sample"]["source_verified"] is False
