"""Report publication time is separate from an unbound claim's period."""
import io
import zipfile
from copy import deepcopy
from xml.etree import ElementTree as ET

import pytest
from test_report_exports import report_fixture

from viewpoint_archive.report_exports import export_report, report_rows
from viewpoint_archive.report_presentation import build_report_model


@pytest.mark.parametrize("claim_period,expected", [(None,"期间未明确"),("","期间未明确"),
    ("2026H1","2026H1"),("2025FY","2025FY")])
def test_cross_validation_period_uses_only_saved_claim_period(claim_period, expected):
    snapshot = report_fixture("comprehensive")
    source = snapshot["cross_validation"]["rows"][0]
    source.update(topic="财富管理手续费同比", claim_period=claim_period, report_cutoff="2026-09-22",
        report_title="中报点评", institution="样本券商",
        # An H1 citation is evidence; it is not authority to fill this claim's period.
        citations=[{"document_id":"d1","page":1,"period":"2026H1","text":"2026年上半年增速26.53%。"}])
    before = deepcopy(snapshot)
    row = next(r for r in report_rows(snapshot,presentation=True) if r["模块"] == "综合交叉验证")
    assert row["期间"] == expected
    assert row["_fact"]["period"] == expected
    assert "2026-09-22" not in row["期间"]
    assert "研报日期：2026-09-22（资料时点，不代表业绩期间）" in row["适用范围与缺口"]
    assert "研报来源：样本券商《中报点评》" in row["适用范围与缺口"]
    assert row["结论分类"] == "证据不足"
    model = build_report_model(snapshot)
    projected = next(r for section in model["sections"] for r in section["rows"] if r["module"] == "综合交叉验证")
    assert projected["period"] == ("2026年上半年" if claim_period == "2026H1" else
        "2025年全年" if claim_period == "2025FY" else expected)
    assert snapshot == before


@pytest.mark.parametrize("extension", ["html","docx","pdf"])
def test_visual_reports_keep_unknown_period_and_separate_report_date(extension):
    snapshot = report_fixture("comprehensive")
    row = snapshot["cross_validation"]["rows"][0]
    row.update(claim_period=None, report_cutoff="2026-09-22", topic="财富管理手续费同比")
    before = deepcopy(snapshot)
    data = export_report(snapshot,extension)
    if extension == "html":
        text = data.decode("utf8")
    elif extension == "docx":
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            root = ET.fromstring(archive.read("word/document.xml"))
            text = "".join(root.itertext())
    else:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            text = "".join(page.extract_text() or "" for page in pdf.pages)
    assert "期间未明确" in text
    assert "研报日期" in text and "2026-09-22" in text
    assert "不代表业绩期间" in text
    assert snapshot == before
