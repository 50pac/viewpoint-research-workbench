"""Offline course demo regression using synthetic PDFs and the real archive and exporters."""
from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import pdfplumber
from reportlab.pdfgen import canvas
from test_archive import SyntheticProvider, finish, pdf
from test_financial_dimensions import statement_pdf

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.report_exports import export_report


def _sample_documents(archive, root, name, code, revenue):
    """Adapt the existing three-statement PDF fixture only while drawing its input pages."""
    path = root / f"{code}.pdf"
    draw = canvas.Canvas.drawString

    def draw_sample(writer, x, y, text, *args, **kwargs):
        if text == "样本股份有限公司2025年年度报告":
            text = name + "2025年年度报告"
        if text == "1000":
            text = str(revenue)
            # A searchable English label for SyntheticProvider's Revenue claim on page 2.
            writer.saveState()
            writer.setFont("Helvetica", 10)
            draw(writer, 360, 790, f"Revenue {revenue}")
            writer.restoreState()
        return draw(writer, x, y, text, *args, **kwargs)

    with patch.object(canvas.Canvas, "drawString", draw_sample):
        statement_pdf(path)
    filing = archive.ingest(path, DocumentMeta(
        company=name, institution=name, title=name + "2025年年度报告",
        kind="disclosure", published_at=date(2026, 3, 2)))
    reports = []
    for i, (broker, day) in enumerate([("样本机构甲", 1), ("样本机构乙", 4)]):
        original = pdf(root / f"{code}-{i}.pdf", f"Revenue outlook {revenue + 1 + i}")
        reports.append(archive.ingest(original, DocumentMeta(
            company=name, institution=broker, title=f"Revenue outlook {i}",
            kind="report", published_at=date(2026, 3, day))))
    return filing, reports


def _verify_exports(snapshot):
    def render(fmt):
        return export_report(snapshot, fmt, profile="reading")

    assert json.loads(render("json"))["id"] == snapshot["id"]
    assert snapshot["company"]["name"] in render("html").decode("utf-8")
    assert len(list(csv.reader(io.StringIO(render("csv").decode("utf-8-sig"))))) > 1
    for fmt, entry in [("docx", "word/document.xml"), ("xlsx", "xl/worksheets/sheet1.xml")]:
        with zipfile.ZipFile(io.BytesIO(render(fmt))) as archive:
            assert archive.testzip() is None
            assert entry in archive.namelist()
            for name in archive.namelist():
                if name.endswith((".xml", ".rels")):
                    ElementTree.fromstring(archive.read(name))
    with pdfplumber.open(io.BytesIO(render("pdf"))) as report:
        assert report.pages and report.pages[0].chars


def test_two_issuers_three_modes_round_trip(tmp_path):
    """Two opposite revenue deltas, two institutions, one disclosure between report dates."""
    provider = SyntheticProvider()
    config = tmp_path / "financial-workspace.json"
    config.write_bytes((Path(__file__).resolve().parents[1] / config.name).read_bytes())
    root = tmp_path / "archive"
    archive = RunArchive(root, provider, financial_config=config)
    history = {}
    try:
        for name, code, revenue in [("星河样本股份有限公司", "600001", 1130),
                                    ("江海样本股份有限公司", "600002", 860)]:
            filing, reports = _sample_documents(archive, tmp_path, name, code, revenue)
            report_ids = [doc.id for doc in reports]
            for mode in ("financial", "research", "comprehensive"):
                spec = {
                    "mode": mode, "company": {"name": name, "code": code, "exchange": "上交所"},
                    "cutoff": "2026-04-12", "request_id": f"{code}-{mode}",
                    "financial_document_ids": [filing.id] if mode != "research" else [],
                    "report_document_ids": report_ids if mode != "financial" else [],
                    "financial_comparison_type": "range_analysis",
                    "fetch_valuation_market": False, "use_ai_modern_layers": False,
                }
                run_id = archive.submit_analysis(spec)
                assert archive.submit_analysis(spec) == run_id
                result = finish(archive, run_id, timeout=90)
                history[run_id] = result
                assert result["status"] == "completed", result["errors"]
                assert result["company"]["code"] == code
                assert set(result["source_ids"]) == set(spec["financial_document_ids"] + spec["report_document_ids"])
                if mode != "research":
                    report = result["financial_result"]["reports"][0]
                    comparisons = {row["metric"]: row for row in report["analysis"]["comparisons"]}
                    arithmetic = comparisons["revenue"]["arithmetic"]
                    assert Decimal(arithmetic["difference_cny"]) == revenue - 900
                    assert arithmetic["proof"]["pdf_sha256"] == filing.sha256
                    assert arithmetic["proof"]["current"]["kind"] == "native_grid"
                    anchors = list(result["evidence_anchors_index"].values())
                    assert any(a["physical_page"] == 2 and a["source_sha256"] == filing.sha256
                               and a["anchor_kind"] == "table_cell" for a in anchors)
                if mode != "financial":
                    assert result["research_submode"] == "synthesis"
                    findings = {f["new"]["quote"]["document_id"]: f for f in result["findings"]}
                    assert set(findings) == set(report_ids)
                    for doc in reports:
                        quote = findings[doc.id]["new"]["verified_quote"]
                        assert quote["source_sha256"] == doc.sha256
                        assert doc.pages[quote["page"] - 1].text[quote["start"]:quote["end"]] == quote["text"]
                if mode == "comprehensive":
                    assert result["stages"]["cross_validation"] == "completed"
                    before, after = (findings[key]["evidence"] for key in report_ids)
                    assert not any(row["citations"] for row in before)
                    assert any(c["document_id"] == filing.id and c["page"] == 2
                               for row in after for c in row["citations"])
                calls = len(provider.calls)
                exported = archive.export_snapshot(run_id)
                assert exported["export_provenance"]["snapshot_sha256"]
                _verify_exports(exported)
                assert len(provider.calls) == calls
        assert len(history) == 6
    finally:
        archive.close()

    calls = len(provider.calls)
    reopened = RunArchive(root, provider, financial_config=config)
    try:
        for run_id, result in history.items():
            assert reopened.replay(run_id) == result
        assert len(provider.calls) == calls
    finally:
        reopened.close()
