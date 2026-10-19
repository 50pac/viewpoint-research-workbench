from __future__ import annotations

import io
import os
import threading
import zipfile
from datetime import date

import pytest

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.corpus import ParsingStopped, parse_pdf
from viewpoint_archive.domain import Document, DocumentMeta, Quote, text_digest, verify_quote
from viewpoint_archive.limits import (
    CHUNK_BYTES,
    MAX_BATCH_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_PDF_PAGES,
    file_extension,
)
from viewpoint_archive.materials import (
    MaterialLibrary,
    parse_native,
    save_original,
    source_location_label,
    validate_batch,
)


def metadata(**updates):
    return DocumentMeta(company="测试公司", institution="测试机构", title="测试材料", kind="report",
                        published_at=date(2025, 1, 1), **updates)


def office(path, members):
    with zipfile.ZipFile(path, "w") as package:
        for name, text in members.items():
            package.writestr(name, text)
    return path


def test_legacy_pdf_canonical_serialization_stays_byte_for_byte_compatible():
    record = {"id": "original", "sha256": "a" * 64, "text_sha256": "b" * 64,
              "meta": metadata().model_dump(mode="json"),
              "pages": [{"number": 1, "text": "原始证据", "status": "text"}],
              "acquired_at": "2025-01-01T00:00:00+00:00", "parser": "legacy"}
    document = Document.model_validate(record)
    assert document.model_dump(mode="json") == record
    assert document.format == "pdf" and document.gaps == [] and document.pages[0].location == {}


def test_word_keeps_native_paragraph_table_locations_and_picture_gap(tmp_path):
    path = office(tmp_path / "sample.docx", {
        "word/document.xml": '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>收入增长</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>收入</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>100</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>',
        "word/media/image1.png": b"image",})
    document = parse_native(path, metadata())
    assert document.format == "docx"
    assert source_location_label(document, 1) == "Word 正文段落 1"
    assert document.pages[1].location["cells"][1] == {"column": 2, "text": "100"}
    assert any("未进行 OCR" in gap for gap in document.gaps)
    quote = Quote(document_id=document.id, page=2, text="100")
    assert verify_quote(quote, {document.id: document}).text == "100"
    changed = document.pages[1].model_copy(update={"location": {"kind": "table", "table": 999}})
    assert text_digest([document.pages[0], changed]) != document.text_sha256


def test_excel_keeps_formula_cache_sheet_cell_and_gaps_without_executing(tmp_path):
    path = office(tmp_path / "sample.xlsx", {
        "xl/workbook.xml": '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="利润表" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="4"><c r="A4" t="inlineStr"><is><t>收入</t></is></c><c r="B4"><f>SUM(B1:B3)</f><v>100</v></c><c r="C4"><f>HYPERLINK("http://invalid.test")</f></c></row></sheetData></worksheet>',
        "xl/externalLinks/externalLink1.xml": "<externalLink/>",
        "xl/charts/chart1.xml": "<chart/>",})
    document = parse_native(path, metadata())
    cells = document.pages[0].location["cells"]
    assert document.pages[0].location["sheet"] == "利润表"
    assert source_location_label(document, 1) == "Excel 利润表!A4:C4"
    assert cells[1]["formula"] == "SUM(B1:B3)" and cells[1]["value"] == "100"
    assert cells[2]["cached"] is False and cells[2]["value"] is None
    assert any("缺少已有缓存值" in gap for gap in document.gaps)
    assert any("不访问外部链接" in gap for gap in document.gaps)
    assert any("图表" in gap for gap in document.gaps)


def test_word_merged_cells_and_nested_text_are_not_silently_mislocated(tmp_path):
    path = office(tmp_path / "nested.docx", {
        "word/document.xml": '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:tbl><w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p><w:r><w:t>跨两列</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>第三列</w:t></w:r></w:p></w:tc></w:tr></w:tbl><w:sdt><w:sdtContent><w:p><w:r><w:t>嵌套重要信息</w:t></w:r></w:p></w:sdtContent></w:sdt></w:body></w:document>'})
    document = parse_native(path, metadata())
    cells = document.pages[0].location["cells"]
    assert cells[0]["column_end"] == 2 and cells[1]["column"] == 3
    assert document.pages[1].text == "嵌套重要信息"
    assert document.pages[1].location["kind"] == "word_object"
    assert any("嵌套对象" in gap for gap in document.gaps)


def test_csv_multiline_cells_and_text_empty_lines_keep_original_coordinates(tmp_path):
    csv_path = tmp_path / "sample.csv"
    csv_path.write_text('项目,金额\n"第一行\n第二行",100\n', encoding="utf-8")
    document = parse_native(csv_path, metadata())
    assert document.pages[1].location["line_start"] == 2
    assert document.pages[1].location["line_end"] == 3
    assert document.pages[1].location["cells"][1]["address"] == "B2"
    text = tmp_path / "sample.txt"
    text.write_text("第一行\n\n第三行\n", encoding="utf-8")
    document = parse_native(text, metadata())
    assert [p.location["line"] for p in document.pages] == [1, 3]
    assert source_location_label(document, 2) == "文本第 3 行"


def test_old_office_and_unsupported_format_are_explicit():
    for extension in ("doc", "xls"):
        with pytest.raises(ValueError, match="转换"):
            file_extension("test." + extension)
    with pytest.raises(ValueError, match="仅支持"):
        file_extension("test.xlsm")


class SizedStream:
    def __init__(self, size):
        self.size = size
        self.position = 0
    def tell(self):
        return self.position
    def seek(self, position, whence=0):
        self.position = self.size if whence == 2 else position


def test_uniform_capacity_boundaries_and_batch_limits():
    assert MAX_FILE_BYTES == 200 * 1024 * 1024
    assert MAX_BATCH_BYTES == 1024 * 1024 * 1024
    assert MAX_FILES == 20 and MAX_PDF_PAGES == 1200
    def item(size):
        return {"name": "test.pdf", "stream": SizedStream(size)}
    validate_batch([item(MAX_FILE_BYTES)])
    validate_batch([item(1) for _ in range(20)])
    validate_batch([item(MAX_FILE_BYTES) for _ in range(5)])
    with pytest.raises(ValueError, match="200 MB"):
        validate_batch([item(MAX_FILE_BYTES + 1)])
    with pytest.raises(ValueError, match="1 GB"):
        validate_batch([item(MAX_FILE_BYTES) for _ in range(6)])
    with pytest.raises(ValueError, match="20"):
        validate_batch([item(1) for _ in range(21)])


def padded_pdf(path, total_size):
    """Real one-page PDF with an unreferenced large binary stream, no bogus extension."""
    offsets = [0]
    with path.open("wb") as output:
        output.write(b"%PDF-1.4\n")
        for value in (b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                      b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>"):
            offsets.append(output.tell())
            output.write(f"{len(offsets)-1} 0 obj\n".encode() + value + b"\nendobj\n")
        offsets.append(output.tell())
        padding = total_size - 1024
        output.write(f"4 0 obj\n<< /Length {padding} >>\nstream\n".encode())
        block = b"0" * CHUNK_BYTES
        while padding:
            take = min(padding, len(block))
            output.write(block[:take])
            padding -= take
        output.write(b"\nendstream\nendobj\n")
        xref = output.tell()
        output.write(b"xref\n0 5\n0000000000 65535 f \n")
        for offset in offsets[1:]:
            output.write(f"{offset:010d} 00000 n \n".encode())
        output.write(f"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
        remaining = total_size - output.tell()
        assert remaining >= 0
        output.write(b" " * remaining)
    assert path.stat().st_size == total_size


@pytest.mark.parametrize("size", [51 * 1024 * 1024, MAX_FILE_BYTES])
def test_real_large_pdf_above_old_limit_and_at_200mb_is_saved_and_fully_parsed(tmp_path, size):
    from viewpoint_archive._financial_pdf import capture_pdf
    from viewpoint_archive._financial_words import capture_words
    original = tmp_path / "large.pdf"
    padded_pdf(original, size)
    saved, digest, saved_size = save_original(tmp_path / "sources", original.name, path=original)
    document = parse_pdf(saved, metadata())
    assert saved_size == size and document.sha256 == digest
    assert len(document.pages) == 1 and document.pages[0].status == "needs_ocr"
    assert capture_pdf(saved, expected_sha256=digest, pages=(1,)).pages[0].physical_page == 1
    assert capture_words(saved, expected_sha256=digest, pages=(1,)).pages[0].physical_page == 1


def test_chunked_original_write_cancel_keeps_no_incomplete_original(tmp_path):
    class CheckedStream(io.BytesIO):
        def read(self, size=-1):
            assert 0 < size <= CHUNK_BYTES
            return super().read(size)
    stopped = {"value": False}
    with pytest.raises(ParsingStopped):
        save_original(tmp_path, "source.txt", stream=CheckedStream(b"x" * (CHUNK_BYTES + 3)),
                      progress=lambda size: stopped.update(value=True), cancelled=lambda: stopped["value"])
    assert not list(tmp_path.iterdir())


def test_pdf_1200_page_boundary_and_excess_are_not_silently_truncated(tmp_path):
    from reportlab.pdfgen.canvas import Canvas
    path = tmp_path / "1200.pdf"
    writer = Canvas(str(path))
    for _ in range(1200):
        writer.showPage()
    writer.save()
    document = parse_pdf(path, metadata())
    assert len(document.pages) == 1200
    path = tmp_path / "1201.pdf"
    writer = Canvas(str(path))
    for _ in range(1201):
        writer.showPage()
    writer.save()
    with pytest.raises(ValueError, match="1200"):
        parse_pdf(path, metadata())


def test_registration_failure_does_not_erase_parsed_document(tmp_path):
    from reportlab.pdfgen.canvas import Canvas
    path = tmp_path / "filing.pdf"
    writer = Canvas(str(path))
    writer.drawString(10, 10, "Annual report")
    writer.save()
    archive = RunArchive(tmp_path / "archive", financial_config=tmp_path / "missing.json")
    library = MaterialLibrary(archive)
    try:
        meta = metadata().model_copy(update={"kind": "disclosure"})
        job = library.enqueue_batch([{"name": path.name, "path": path, "metadata": meta}])[0]
        library.wait_idle()
        saved = library.get(job["id"])
        assert saved["status"] == "completed" and saved["document_id"]
        assert saved["registration_error"]
        assert any("财务台账登记未完成" in gap for gap in saved["gaps"])
    finally:
        library.close()
        archive.close()


def test_saved_queue_interruption_is_recoverable_on_restart(tmp_path):
    archive = RunArchive(tmp_path / "archive")
    library = MaterialLibrary(archive)
    original, digest, _ = save_original(archive.root / "sources", "one.txt", stream=io.BytesIO(b"one"))
    library._save({"id": "interrupted-example", "name": "one.txt", "path": str(original), "sha256": digest,
                   "status": "queued", "metadata": metadata().model_dump(mode="json"), "attempt": 1})
    library.close()
    archive.close()
    archive = RunArchive(tmp_path / "archive")
    library = MaterialLibrary(archive)
    try:
        assert library.get("interrupted-example")["status"] == "interrupted"
        library.retry("interrupted-example")
        library.wait_idle()
        assert library.get("interrupted-example")["status"] == "completed"
    finally:
        library.close()
        archive.close()


def test_queue_deduplicates_parse_reuses_original_and_survives_reopen(tmp_path, monkeypatch):
    import viewpoint_archive.materials as materials
    calls = []
    original_parse = materials.parse_native
    def observed(*args, **kwargs):
        calls.append(1)
        return original_parse(*args, **kwargs)
    monkeypatch.setattr(materials, "parse_native", observed)
    archive = RunArchive(tmp_path / "archive")
    library = MaterialLibrary(archive)
    try:
        jobs = library.enqueue_batch([{"name": "one.txt", "stream": io.BytesIO(b"income 100"), "metadata": metadata(),
                                       "provenance": {"original_url": "https://example.test/file"}},
                                      {"name": "two.txt", "stream": io.BytesIO(b"income 100"), "metadata": metadata()}])
        library.wait_idle()
        stored = [library.get(j["id"]) for j in jobs]
        assert {j["status"] for j in stored} == {"completed"}
        assert stored[0]["document_id"] == stored[1]["document_id"]
        assert stored[0]["provenance"]["original_url"].startswith("https://")
        assert calls == [1]
        assert len(list((archive.root / "sources").glob("*.txt"))) == 1
        revised = library.enqueue_batch([{"name": "third.txt", "stream": io.BytesIO(b"income 100"),
                                          "metadata": metadata().model_copy(update={"title": "元数据修订"})}])[0]
        library.wait_idle()
        assert library.get(revised["id"])["document_id"] != stored[0]["document_id"]
        assert calls == [1] and len(archive.documents()) == 2
    finally:
        library.close()
        archive.close()
    reopened = RunArchive(tmp_path / "archive")
    second = MaterialLibrary(reopened)
    try:
        assert len(second.jobs()) == 3
        assert all(j["status"] == "completed" for j in second.jobs())
    finally:
        second.close()
        reopened.close()


def test_managed_downloads_and_duplicates_share_one_physical_original(tmp_path):
    directory = tmp_path / "archive" / "sources"
    downloads = tmp_path / "archive" / "downloads"
    downloads.mkdir(parents=True)
    first, second = downloads / "first.txt", downloads / "second.txt"
    first.write_bytes(b"original report")
    second.write_bytes(b"original report")
    saved, digest, _ = save_original(directory, first.name, path=first, adopt_managed=True)
    same, second_digest, _ = save_original(directory, second.name, path=second, adopt_managed=True)
    assert same == saved and second_digest == digest
    assert os.path.samefile(first, saved) and os.path.samefile(second, saved)
    outside = tmp_path / "user-original.txt"
    outside.write_bytes(b"original report")
    with pytest.raises(ValueError, match="托管"):
        save_original(directory, outside.name, path=outside, adopt_managed=True)


def test_text_exceeding_20m_characters_fails_explicitly_and_keeps_original(tmp_path):
    from viewpoint_archive.corpus import MAX_TEXT_CHARACTERS
    source = tmp_path / "oversized-text.txt"
    with source.open("wb") as stream:
        stream.write(b"x" * (MAX_TEXT_CHARACTERS + 1))
    archive = RunArchive(tmp_path / "archive")
    library = MaterialLibrary(archive)
    try:
        job = library.enqueue_batch([{"name": source.name, "path": source, "metadata": metadata()}])[0]
        library.wait_idle()
        saved = library.get(job["id"])
        assert saved["status"] == "failed" and "未保留截断结果" in saved["error"]
        assert not saved["document_id"] and not archive.documents()
        assert (archive.root / "sources" / f"{saved['sha256']}.txt").stat().st_size == MAX_TEXT_CHARACTERS + 1
    finally:
        library.close()
        archive.close()


def test_queue_cancel_retry_and_failed_retry_preserve_original(tmp_path, monkeypatch):
    archive = RunArchive(tmp_path / "archive")
    library = MaterialLibrary(archive)
    entered = threading.Event()
    released = threading.Event()
    real_ingest = archive.ingest
    def hold(*args, **kwargs):
        entered.set()
        assert released.wait(5)
        return real_ingest(*args, **kwargs)
    monkeypatch.setattr(archive, "ingest", hold)
    try:
        jobs = library.enqueue_batch([{"name": "one.txt", "stream": io.BytesIO(b"one"), "metadata": metadata()},
                                      {"name": "two.txt", "stream": io.BytesIO(b"two"), "metadata": metadata()}])
        assert entered.wait(5)
        library.cancel(jobs[1]["id"])
        released.set()
        library.wait_idle()
        assert library.get(jobs[0]["id"])["status"] == "completed"
        assert library.get(jobs[1]["id"])["status"] == "cancelled"
        monkeypatch.setattr(archive, "ingest", real_ingest)
        library.retry(jobs[1]["id"])
        library.wait_idle()
        assert library.get(jobs[1]["id"])["status"] == "completed"
        assert library.get(jobs[1]["id"])["attempt"] == 2
        monkeypatch.setattr(archive, "ingest", lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("模拟暂时故障")))
        third = library.enqueue_batch([{"name": "three.txt", "stream": io.BytesIO(b"three"), "metadata": metadata()}])[0]
        library.wait_idle()
        assert library.get(third["id"])["status"] == "failed"
        monkeypatch.setattr(archive, "ingest", real_ingest)
        library.retry(third["id"])
        library.wait_idle()
        assert library.get(third["id"])["status"] == "completed"
    finally:
        released.set()
        library.close()
        archive.close()
