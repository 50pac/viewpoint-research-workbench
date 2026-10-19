"""Reading-order, numeric fidelity, explicit omissions and immutable-version regressions."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import pdfplumber
import pytest
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive import _pdf_reading
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.corpus import ParsingStopped, parse_pdf
from viewpoint_archive.domain import DocumentMeta, Page, text_digest
from viewpoint_archive.pdf_reading import (
    packet_page,
    read_document,
    verify_packet,
)

ROOT = Path(__file__).resolve().parents[1]


def meta():
    return DocumentMeta(company="样本公司", institution="样本机构", title="阅读测试",
                        kind="disclosure", published_at=date(2025, 1, 1))


def columns_pdf(path):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(str(path), pagesize=(600, 800), invariant=1)
    pdf.setFont("STSong-Light", 11)
    left = ["公司前三季度中国区收", "入同比增长9.5%", "主营业务稳步发展", "海外市场持续增长",
            "现金流保持稳定", "经营情况需要复核", "报告期间没有改变"]
    right = ["基础数据资料需要单独核对", "股票价格资料需要单独核对", "公司行业资料需要单独核对",
             "市场表现资料需要单独核对", "历史价格资料需要单独核对", "风险提示资料需要单独核对",
             "其他参考资料需要单独核对"]
    for i, (a, b) in enumerate(zip(left, right, strict=True)):
        pdf.drawString(40, 720 - i * 17, a)
        pdf.drawString(380, 720 - i * 17, b + "。")
    pdf.showPage()
    pdf.drawString(40, 720, "最后一页金额123,456.78，不得截断。")
    pdf.save()
    return path


def test_two_column_wrap_is_repaired_without_dropping_sidebar_or_last_page(tmp_path):
    source = columns_pdf(tmp_path / "columns.pdf")
    document, receipt = read_document(source, meta(), tmp_path / "reading")
    text = document.pages[0].text
    assert "中国区收入同比增长9.5%" in text
    assert text.index("报告期间没有改变") < text.index("基础数据资料")
    assert "股票价格资料" in text and "其他参考资料" in text
    assert "123,456.78" in document.pages[-1].text
    assert receipt.pages == 2 and receipt.column_pages == (1,)
    assert receipt.visible_glyphs == receipt.assigned_glyphs
    assert receipt.unassigned_glyphs == receipt.duplicate_assignments == 0
    assert receipt.numeric_boundary_pages == ()
    page = packet_page(tmp_path / "reading", receipt, 1)
    assert "基础数据资料" in page["raw_text"]
    assert len(page["glyphs"]) == page["quality"]["source_glyphs"]


def test_numeric_rows_keep_order_minus_brackets_and_empty_grid_slots(tmp_path):
    path = tmp_path / "table.pdf"
    pdf = canvas.Canvas(str(path), pagesize=(600, 800), invariant=1)
    pdf.setFont("Helvetica", 11)
    for y in (720, 690, 660, 630):
        pdf.line(40, y, 560, y)
    for x in (40, 240, 400, 560):
        pdf.line(x, 630, x, 720)
    for x, text in [(50, "Metric"), (250, "2025"), (410, "2024")]:
        pdf.drawString(x, 700, text)
    for x, text in [(50, "Revenue"), (250, "1,234.50"), (410, "0")]:
        pdf.drawString(x, 670, text)
    for x, text in [(50, "Profit"), (250, "(25.10)")]:
        pdf.drawString(x, 640, text)
    pdf.save()
    _, receipt = read_document(path, meta(), tmp_path / "reading")
    page = packet_page(tmp_path / "reading", receipt, 1)
    assert page["column_cut"] is None
    assert page["tables"][0]["cells"][1] == ["Revenue", "1,234.50", "0"]
    assert page["tables"][0]["cells"][2] == ["Profit", "(25.10)", ""]
    assert "(25.10)" in page["text"] and page["quality"]["numeric_tokens_conserved"]


def test_text_plus_large_image_is_not_declared_fully_read(tmp_path):
    path = tmp_path / "image.pdf"
    pdf = canvas.Canvas(str(path), pagesize=(600, 800), invariant=1)
    pdf.drawString(40, 760, "Only a caption")
    pdf.drawImage(ImageReader(Image.new("RGB", (300, 400), "white")), 40, 100, 500, 600)
    pdf.save()
    document, receipt = read_document(path, meta(), tmp_path / "reading")
    assert any("图片区域" in gap for gap in document.gaps)
    assert document.pages[0].status == "text"
    assert receipt.review_pages == (1,)
    assert receipt.warnings["image_region_needs_review"] == 1


def test_missing_or_duplicated_character_cannot_be_published(tmp_path, monkeypatch):
    path = columns_pdf(tmp_path / "missing.pdf")
    ordered = _pdf_reading._ordered
    monkeypatch.setattr(_pdf_reading, "_ordered", lambda items, cut: ordered(items, cut)[1:])
    with pytest.raises(ValueError, match="字符分配未守恒"):
        read_document(path, meta(), tmp_path / "reading")
    assert not list((tmp_path / "reading").iterdir())


def test_cancelled_reading_cannot_leave_a_complete_packet(tmp_path):
    path = columns_pdf(tmp_path / "cancelled.pdf")
    with pytest.raises(ParsingStopped):
        read_document(path, meta(), tmp_path / "reading", cancelled=lambda: True)
    assert not list((tmp_path / "reading").iterdir())


def test_packet_is_deterministic_and_tampered_packet_is_rejected(tmp_path):
    path = columns_pdf(tmp_path / "repeat.pdf")
    _, first = read_document(path, meta(), tmp_path / "reading")
    _, second = read_document(path, meta(), tmp_path / "reading")
    assert first == second
    packet = verify_packet(tmp_path / "reading", first)
    packet.write_bytes(packet.read_bytes() + b"tampered")
    with pytest.raises(ValueError, match="散列不符"):
        packet_page(tmp_path / "reading", first, 1)


def test_new_ingest_does_not_return_old_parser_version_with_identical_pdf_and_metadata(tmp_path):
    path = columns_pdf(tmp_path / "version.pdf")
    document = parse_pdf(path, meta())
    old_id = hashlib.sha256((document.sha256 + meta().model_dump_json()).encode()).hexdigest()[:24]
    pages = [Page(number=1, text="旧解析冻结文本", status="text")]
    old = document.model_copy(update={"id": old_id, "parser": "pdfplumber/old;canonical_text/v1",
                                      "pages": pages, "text_sha256": text_digest(pages)})
    archive = RunArchive(tmp_path / "archive")
    try:
        with archive._db() as db:
            db.execute("INSERT INTO documents VALUES(?,?)", (old_id, old.model_dump_json()))
        source = archive.root / "sources" / f"{document.sha256}.pdf"
        source.parent.mkdir(exist_ok=True)
        source.write_bytes(path.read_bytes())
        new = archive.ensure_reading_version(old_id)
        assert new.id != old_id
        assert next(d for d in archive.documents() if d.id == old_id) == old
        assert archive.reading_record(new.id).pages == 2
        assert archive.ingest(path, meta()).id == new.id
        assert archive.ensure_reading_version(new.id).id == new.id
        source.write_bytes(source.read_bytes() + b"tampered")
        with pytest.raises(ValueError, match="原件散列不符"):
            archive.ensure_reading_version(new.id)
    finally:
        archive.close()


@pytest.mark.parametrize("name,page,needles", [
    ("data/raw/haier-guosen-20251103.pdf", 1, ["中国区收入同比增长9.5%", "基础数据"]),
    ("data/longitudinal-20261015/financial/raw/600690-2025FY.pdf", 122,
     ["302,346,783,918.30", "286,015,294,936.52", "人民币"]),
    ("data/longitudinal-20261015/financial/raw/600690-2025FY.pdf", 123,
     ["19,552,798,222.85", "18,731,046,273.17"]),
    ("data/longitudinal-20261015/financial/raw/000333-2025FY.pdf", 135,
     ["人民币千元", "456,451,731", "407,149,600", "(335,989,528)"]),
    ("data/longitudinal-20261015/financial/raw/000333-2025FY.pdf", 178,
     ["湖北美的洗衣机有限公司GR2023420005222023年10月16日三年",
      "上海瑞仕格医疗科技有限公司GR2023310053552023年12月12日三年"]),
])
def test_real_original_pages_retain_independently_checked_values(name, page, needles):
    path = ROOT / name
    if not path.exists():
        pytest.skip("Local original PDF is not included in this source-only checkout")
    with pdfplumber.open(path) as pdf:
        original = pdf.pages[page - 1]
        reading = _pdf_reading.read_page(original, raw_text=original.extract_text() or "")
    compact = reading["text"].replace(" ", "")
    assert all(needle in compact for needle in needles)
    assert reading["quality"]["characters_conserved"]
    assert reading["quality"]["numeric_tokens_conserved"]


def test_reading_page_full_flow_and_changed_original_withdraws_results(tmp_path):
    from streamlit.testing.v1 import AppTest

    financial = tmp_path / "financial"
    (financial / "raw").mkdir(parents=True)
    source = columns_pdf(financial / "raw/600690-2025FY.pdf")
    manifest = {"items": [{"id": "600690-2025FY", "company": "样本公司", "institution": "样本机构",
                           "title": "样本年报", "url": "https://example.invalid/sample.pdf"}]}
    receipt = {"items": {"600690-2025FY": {"status": "downloaded",
               "source_url": manifest["items"][0]["url"],
               "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}}}
    (financial / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (financial / "download-status.json").write_text(json.dumps(receipt), encoding="utf-8")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"financial_root": "financial"}), encoding="utf-8")
    test = AppTest.from_string("from pathlib import Path\n"
        "from viewpoint_archive.reading_page import reading_page\n"
        f"reading_page(Path({str(config)!r}))", default_timeout=20).run()
    assert not test.exception and not test.error
    test.button(key="reading-start").click().run()
    assert not test.exception and not test.error
    assert [metric.value for metric in test.metric][:2] == ["2", "0"]
    assert any("字符保留检查通过" in message.value for message in test.success)
    test.number_input(key="reading-page-600690-2025FY").set_value(2).run()
    assert any("123,456.78" in text.value for text in test.text)
    source.write_bytes(source.read_bytes() + b"changed")
    test.run()
    assert not test.metric and not test.success
    assert any("原件已变化" in message.value for message in test.error)
