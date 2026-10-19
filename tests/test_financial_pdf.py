from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pdfplumber
import pytest
from pydantic import ValidationError
from reportlab.pdfgen import canvas

from viewpoint_archive import _financial_pdf as financial_pdf


def _pdf(path: Path, *, total_pages: int = 2) -> tuple[Path, str]:
    stream = io.BytesIO()
    document = canvas.Canvas(stream, pagesize=(600, 400), invariant=1)
    for page in range(total_pages):
        if page == 0:
            document.setFont("Helvetica", 10)
            document.drawString(40, 370, "Unit: CNY thousand")
            for y in (200, 240, 280, 320):
                document.line(40, y, 400, y)
            for x in (40, 160, 400):
                document.line(x, 200, x, 320)
            document.line(280, 200, 280, 280)
            document.drawString(45, 295, "Metric")
            document.drawString(180, 295, "Merged header")
            document.drawString(45, 255, "Revenue")
            document.drawString(170, 255, "1,234.50")
            document.drawString(290, 255, "900.00")
            document.drawString(45, 215, "Blank test")
            document.drawString(290, 215, "N/A")
        document.showPage()
    document.save()
    data = stream.getvalue()
    path.write_bytes(data)
    return path, hashlib.sha256(data).hexdigest()


def _capture(tmp_path):
    path, digest = _pdf(tmp_path / "table.pdf")
    return path, financial_pdf.capture_pdf(path, expected_sha256=digest, pages=(1, 2))


def test_capture_real_pdf_keeps_merged_slots_empty_cells_and_exact_parser_text(tmp_path):
    path, captured = _capture(tmp_path)
    page, blank = captured.pages
    assert (page.physical_page, page.width, page.height, page.rotation, page.state) == (1, 600, 400, 0, "text")
    assert blank.state == "needs_ocr"
    assert blank.regions == blank.tables == ()
    assert len(page.tables) == 1
    table = page.tables[0]
    assert table.grid[0][2] is None
    regions = {region.id: region for region in page.regions}
    assert regions[table.grid[2][1]].exact_text == ""
    assert regions[table.grid[1][1]].exact_text == "1,234.50"
    assert any(region.kind == "line" and region.exact_text == "Unit: CNY thousand" for region in page.regions)
    with pdfplumber.open(path) as pdf:
        original = pdf.pages[0].find_tables()[0]
        assert table.bbox == original.bbox
        for stored_row, original_row, boxes in zip(table.grid, original.extract(), original.rows, strict=True):
            for region_id, text, bbox in zip(stored_row, original_row, boxes.cells, strict=True):
                if bbox is None:
                    assert region_id is None and text is None
                else:
                    assert regions[region_id].exact_text == text
                    assert regions[region_id].bbox == bbox


def test_capture_is_stable_for_repeated_runs_and_different_page_request_order(tmp_path):
    path, first = _capture(tmp_path)
    second = financial_pdf.capture_pdf(path, expected_sha256=first.pdf_sha256, pages=(2, 1))
    assert first.model_dump_json() == second.model_dump_json()
    changed_path, changed_digest = _pdf(tmp_path / "different-source.pdf", total_pages=3)
    changed = financial_pdf.capture_pdf(changed_path, expected_sha256=changed_digest, pages=(1, 2))
    assert first.pages[0].regions[0].id != changed.pages[0].regions[0].id


def test_rotated_page_retains_parser_coordinate_system_and_replays(tmp_path):
    path = tmp_path / "rotated.pdf"
    stream = io.BytesIO()
    document = canvas.Canvas(stream, pagesize=(600, 400), invariant=1)
    document.setPageRotation(90)
    document.drawString(60, 120, "Rotated evidence")
    document.showPage()
    document.save()
    data = stream.getvalue()
    path.write_bytes(data)
    evidence = financial_pdf.capture_pdf(path, expected_sha256=hashlib.sha256(data).hexdigest(), pages=(1,))
    page = evidence.pages[0]
    with pdfplumber.open(path) as source:
        original = source.pages[0]
        assert (page.width, page.height, page.rotation) == (original.width, original.height, 90)
        assert page.state == "text"
    assert page.regions
    ok, message = financial_pdf.replay_pdf_region(path, evidence, evidence_id=page.regions[0].id)
    assert ok, message


def test_replay_real_region_and_blank_cell_only_parses_target_page(tmp_path, monkeypatch):
    path, evidence = _capture(tmp_path)
    parsed = []
    original = financial_pdf.capture_pdf

    def capture(path, *, expected_sha256, pages):
        parsed.append(pages)
        return original(path, expected_sha256=expected_sha256, pages=pages)

    monkeypatch.setattr(financial_pdf, "capture_pdf", capture)
    identifiers = [r.id for r in evidence.pages[0].regions if r.kind == "cell" and not r.exact_text]
    identifiers.append(next(r.id for r in evidence.pages[0].regions if r.kind == "line"))
    for identifier in identifiers:
        ok, message = financial_pdf.replay_pdf_region(path, evidence, evidence_id=identifier)
        assert ok, message
    assert parsed == [(1,)] * len(identifiers)


@pytest.mark.parametrize("field,value", [
    ("exact_text", "fabricated"), ("bbox", (1.0, 2.0, 30.0, 40.0)),
    ("id", "region-forged"), ("physical_page", 2),
])
def test_replay_rejects_tampered_region(tmp_path, field, value):
    path, evidence = _capture(tmp_path)
    page = evidence.pages[0]
    region = page.regions[0].model_copy(update={field: value})
    page = page.model_copy(update={"regions": (region, *page.regions[1:])})
    evidence = evidence.model_copy(update={"pages": (page, *evidence.pages[1:])})
    assert not financial_pdf.replay_pdf_region(path, evidence, evidence_id=region.id)[0]


@pytest.mark.parametrize("change", ["recipe", "duplicate", "grid", "dimensions", "original", "unknown"])
def test_replay_rejects_recipe_ids_structure_and_original_tampering(tmp_path, change):
    path, evidence = _capture(tmp_path)
    page = evidence.pages[0]
    identifier = page.regions[0].id
    if change == "recipe":
        recipe = evidence.recipe.model_copy(update={"geometry_tolerance_pt": 4.0})
        evidence = evidence.model_copy(update={"recipe": recipe})
    elif change == "duplicate":
        page = page.model_copy(update={"regions": (*page.regions, page.regions[0])})
    elif change == "grid":
        table = page.tables[0]
        table = table.model_copy(update={"grid": (tuple(reversed(table.grid[0])), *table.grid[1:])})
        page = page.model_copy(update={"tables": (table,)})
    elif change == "dimensions":
        page = page.model_copy(update={"width": 601.0})
    elif change == "original":
        path.write_bytes(path.read_bytes() + b"\n% altered\n")
    else:
        identifier = "absent"
    if change in {"duplicate", "grid", "dimensions"}:
        evidence = evidence.model_copy(update={"pages": (page, *evidence.pages[1:])})
    assert not financial_pdf.replay_pdf_region(path, evidence, evidence_id=identifier)[0]


@pytest.mark.parametrize("pages", [(), (1, 1), (0,), (-1,), (True,), (1.5,), tuple(range(1, 18)), [1]])
def test_capture_rejects_invalid_page_selection_before_opening_file(tmp_path, pages):
    with pytest.raises(ValueError):
        financial_pdf.capture_pdf(tmp_path / "not-opened.pdf", expected_sha256="0" * 64, pages=pages)


def test_capture_rejects_out_of_range_page_hash_and_parser_version(tmp_path, monkeypatch):
    path, digest = _pdf(tmp_path / "table.pdf")
    with pytest.raises(ValueError, match="越界"):
        financial_pdf.capture_pdf(path, expected_sha256=digest, pages=(3,))
    with pytest.raises(ValueError, match="SHA256 不符"):
        financial_pdf.capture_pdf(path, expected_sha256="0" * 64, pages=(1,))
    monkeypatch.setattr(pdfplumber, "__version__", "0.11.9")
    with pytest.raises(ValueError, match="版本"):
        financial_pdf.capture_pdf(path, expected_sha256=digest, pages=(1,))


@pytest.mark.parametrize("content", [b"", b"not-pdf", b"%PDF-1.7\nbroken"])
def test_capture_rejects_non_pdf_and_corrupt_pdf(tmp_path, content):
    path = tmp_path / "invalid.pdf"
    path.write_bytes(content)
    with pytest.raises(ValueError):
        financial_pdf.capture_pdf(path, expected_sha256=hashlib.sha256(content).hexdigest(), pages=(1,))


def test_capture_rejects_pdf_byte_limit_before_parser(tmp_path):
    path = tmp_path / "large.pdf"
    with path.open("wb") as stream:
        stream.write(b"%PDF-")
        stream.seek(financial_pdf.MAX_PDF_BYTES)
        stream.write(b"x")
    with pytest.raises(ValueError, match="200 MB"):
        financial_pdf.capture_pdf(path, expected_sha256="0" * 64, pages=(1,))


@pytest.mark.parametrize("count", [0, 1201])
def test_capture_rejects_pdf_page_limit_using_real_pdf(tmp_path, count):
    path, digest = _pdf(tmp_path / "pages.pdf", total_pages=count)
    with pytest.raises(ValueError, match="页数"):
        financial_pdf.capture_pdf(path, expected_sha256=digest, pages=(1,))


def test_records_are_frozen_and_forbid_unknown_fields(tmp_path):
    _, evidence = _capture(tmp_path)
    region = evidence.pages[0].regions[0]
    with pytest.raises(ValidationError):
        region.exact_text = "changed"
    with pytest.raises(ValidationError):
        financial_pdf.Region.model_validate({**region.model_dump(), "financial_meaning": "confirmed"})
