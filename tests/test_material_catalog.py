"""Offline checks for report discovery closure and PDF inspection boundaries."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive.material_catalog import (
    ReportCandidate,
    audit_report_pages,
    inspect_report_pdf,
)

START = date(2024, 10, 15)
END = date(2026, 10, 15)
_SPEC = importlib.util.spec_from_file_location(
    "catalog_cli_for_tests", Path(__file__).resolve().parents[1] / "scripts/audit_material_catalog.py")
catalog_cli = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(catalog_cli)


def _row(identifier: str = "AP202503120000000001", **changes) -> dict:
    row = {
        "stockCode": "600690",
        "stockName": "海尔智家",
        "orgCode": "80000001",
        "orgName": "国信证券股份有限公司",
        "orgSName": "国信证券",
        "title": "海尔智家年度跟踪报告",
        "publishDate": "2025-03-12 00:00:00.000",
        "infoCode": identifier,
    }
    row.update(changes)
    return row


def _page(number: int = 1, rows: list[dict] | None = None, *, hits: int | None = None,
          size: int = 10, total_pages: int = 1) -> dict:
    rows = [_row()] if rows is None else rows
    return {"pageNo": number, "hits": len(rows) if hits is None else hits,
            "size": size, "TotalPage": total_pages, "data": rows}


def _audit(pages: list[dict]):
    return audit_report_pages(pages, code="600690", company="海尔智家", start=START, end=END)


def _candidate() -> ReportCandidate:
    return _audit([_page()]).candidates[0]


def test_matching_code_is_only_a_candidate_with_observed_query_closure():
    result = _audit([_page()])
    assert result.query_closed
    assert len(result.candidates) == 1
    assert result.candidates[0].listed_at == "2025-03-12"
    assert result.to_dict()["closure_scope"] == "observed source query only; global coverage unknown"


def test_stock_code_query_parameter_does_not_excuse_foreign_response_rows():
    # The real source once ignored stockCode= in the request. Validate every returned row.
    result = _audit([_page(rows=[_row(stockCode="000333", stockName="美的集团")])])
    assert not result.query_closed
    assert result.candidates == ()
    assert any("issuer_mismatch" in issue for issue in result.issues)


@pytest.mark.parametrize("pages", [
    [_page(number=1, hits=2, size=1, total_pages=2)],
    [_page(number=1, hits=2, size=1, total_pages=2),
     _page(number=1, hits=2, size=1, total_pages=2)],
    [_page(number=1, hits=2, size=1, total_pages=2),
     _page(number=2, rows=[_row("AP202503130000000002")], hits=3, size=1, total_pages=3)],
])
def test_missing_repeated_or_drifting_pages_never_close_a_query(pages):
    result = _audit(pages)
    assert not result.query_closed


def test_distinct_pages_with_stable_totals_close_the_observed_query():
    result = _audit([
        _page(number=1, hits=2, size=1, total_pages=2),
        _page(number=2, rows=[_row("AP202503130000000002")], hits=2, size=1, total_pages=2),
    ])
    assert result.query_closed
    assert len(result.candidates) == 2


def test_page_size_drift_cannot_close_even_when_totals_and_unique_record_count_match():
    pages = []
    next_id = 0
    for number, size in enumerate((16, 18, 20, 18), 1):
        count = min(size, max(0, 61 - (number - 1) * size))
        rows = [_row(f"AP{next_id + i:018d}") for i in range(count)]
        next_id += count
        pages.append(_page(number, rows, hits=61, size=size, total_pages=4))
    result = _audit(pages)
    assert len(result.candidates) == 61
    assert not result.query_closed
    assert "pagination_size_drift" in result.issues


@pytest.mark.parametrize("change", [
    {"code": "000333"}, {"beginTime": "2025-01-01"},
    {"endTime": "2026-01-01"}, {"pageSize": 20},
])
def test_request_scope_and_page_size_must_match_the_observed_query(change):
    params = {"code": "600690", "beginTime": START.isoformat(),
              "endTime": END.isoformat(), "pageSize": 10}
    params.update(change)
    result = audit_report_pages([_page()], code="600690", company="海尔智家",
                                start=START, end=END, request_params=params)
    assert not result.query_closed


def test_source_size_can_be_returned_count_when_the_requested_page_contains_all_hits():
    params = {"code": "600690", "beginTime": START.isoformat(),
              "endTime": END.isoformat(), "pageSize": 100}
    result = audit_report_pages([_page(size=1)], code="600690", company="海尔智家",
                                start=START, end=END, request_params=params)
    assert result.query_closed


def test_returned_count_on_last_page_uses_requested_page_offsets_and_expected_rows():
    params = {"code": "600690", "beginTime": START.isoformat(),
              "endTime": END.isoformat(), "pageSize": 2}
    pages = [_page(1, [_row(), _row("AP202503120000000002")], hits=3, size=2, total_pages=2),
             _page(2, [_row("AP202503120000000003")], hits=3, size=1, total_pages=2)]
    result = audit_report_pages(pages, code="600690", company="海尔智家",
                                start=START, end=END, request_params=params)
    assert result.query_closed
    pages[1]["data"] = []
    assert not audit_report_pages(pages, code="600690", company="海尔智家",
                                  start=START, end=END, request_params=params).query_closed


@pytest.mark.parametrize("rows, issue", [
    ([_row(), _row()], "duplicate_source_id"),
    ([_row("bad-id")], "invalid_identity_fields"),
    ([_row(publishDate="2024-10-14 23:59:59.000")], "date_outside_scope_or_invalid"),
    ([_row(publishDate="2026-10-16 00:00:00.000")], "date_outside_scope_or_invalid"),
    ([_row(stockName="美的集团")], "issuer_name_mismatch"),
])
def test_invalid_id_identity_and_out_of_window_listing_dates_are_not_accepted(rows, issue):
    result = _audit([_page(rows=rows, hits=len(rows))])
    assert not result.query_closed
    assert any(issue in item for item in result.issues)
    assert len(result.candidates) < len(rows)


def _pdf(path, *, blank_second_page: bool = False):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    writer = canvas.Canvas(str(path), invariant=1)
    writer.setFont("STSong-Light", 12)
    writer.drawString(40, 760, "海尔智家 600690 国信证券")
    writer.drawString(40, 730, "报告日期 2025年3月12日")
    if blank_second_page:
        writer.showPage()
        writer.line(40, 40, 80, 40)  # Force a page with graphics but no extractable text.
    writer.save()
    return path


def test_cover_markers_and_cover_date_remain_observations_not_public_date_or_quality(tmp_path):
    path = _pdf(tmp_path / "cover.pdf")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    inspection, frozen_document = inspect_report_pdf(path, _candidate(), digest)

    assert inspection["cover_markers"] == {
        "company": True, "security_code": True, "institution": True}
    assert inspection["cover_marker_status"] == "observed"
    assert any(item["value"] == "2025-03-12" for item in inspection["cover_date_candidates"])
    assert inspection["document_date"] is None
    assert inspection["publicly_available_at"] is None
    assert inspection["date_status"] == "needs_review"
    assert inspection["content_quality"] == "not_assessed"
    assert inspection["human_confirmation"] == "pending"
    assert frozen_document["meta"]["published_at"] is None
    assert inspection["pdf_sha256"] == digest


def test_empty_page_does_not_become_content_quality_pass(tmp_path):
    path = _pdf(tmp_path / "blank-page.pdf", blank_second_page=True)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    inspection, _ = inspect_report_pdf(path, _candidate(), digest)
    assert inspection["empty_text_pages"] == [2]
    assert inspection["readability"] == "needs_ocr_or_review"
    assert inspection["content_quality"] == "not_assessed"


def test_pdf_sha256_mismatch_is_rejected_before_inspection(tmp_path):
    path = _pdf(tmp_path / "changed.pdf")
    with pytest.raises(ValueError, match="散列不一致"):
        inspect_report_pdf(path, _candidate(), "0" * 64)


@pytest.mark.parametrize("failure", ["missing", "hash_mismatch", "url_mismatch"])
def test_successful_download_receipt_does_not_count_an_unverified_original(tmp_path, failure):
    root = tmp_path / "catalog"
    (root / "discovery").mkdir(parents=True)
    (root / "reports-raw").mkdir()
    identifier = _candidate().id
    for code, rows in (("600690", [_row()]), ("000333", [])):
        (root / "discovery" / f"reports-{code}-page1.json").write_text(
            json.dumps(_page(rows=rows, total_pages=1 if rows else 0)), encoding="utf-8")
        params = {"code": code, "beginTime": START.isoformat(),
                  "endTime": END.isoformat(), "pageSize": 10}
        (root / "discovery" / f"reports-{code}-request.json").write_text(
            json.dumps({"params": params}), encoding="utf-8")
    source = root / "reports-raw" / f"{identifier}.pdf"
    source.write_bytes(b"original bytes")
    receipt = {"status": "downloaded", "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
               "source_url": _candidate().pdf_url}
    if failure == "missing":
        source.unlink()
    elif failure == "hash_mismatch":
        source.write_bytes(b"altered bytes")
    else:
        receipt["source_url"] = "https://pdf.dfcfw.com/pdf/other.pdf"
    (root / "reports-download-status.json").write_text(
        json.dumps({"items": {identifier: receipt}}), encoding="utf-8")
    report = catalog_cli.audit(root)
    assert report["counts"]["download_states"] == {"downloaded": 1}
    assert report["counts"]["pdf_integrity_states"] == {"failed": 1}
    assert "pdf_object" not in report["materials"][0]
