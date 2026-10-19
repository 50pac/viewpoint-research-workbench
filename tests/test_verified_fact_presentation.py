import io
import json
import zipfile
from copy import deepcopy
from xml.etree import ElementTree as ET

import pdfplumber
import pytest

from viewpoint_archive.report_exports import export_report, report_rows
from viewpoint_archive.result_editorial import build_result_editorial, verified_fact_statement


@pytest.mark.parametrize("collection", [False, True])
def test_verified_ratio_does_not_certify_the_other_amount_or_causal_story(collection):
    cases = [
        ("产能利用率", "2026Q1", "26Q1新增近9千片产能，利用率93.1%，主要受人工智能虹吸影响。",
         "表格直接列示2026年第一季度产能利用率93.1%，与本项比率一致。", "人工智能虹吸"),
        ("收入占比", "2025", "2025年公司665.8亿收入中85.6%来自中国区。",
         "公告直接列示2025年中国区占比85.6%，对应主营业务收入口径。", "665.8亿"),
    ]
    findings = []
    for index, (metric, period, statement, explanation, _) in enumerate(cases):
        findings.append({"id": f"r{index}-f1", "category": "verified_fact", "new": {"topic": metric,
            "statement": statement, "claim": {"kind": "fact", "measure": "ratio", "metric": metric, "period": period},
            "quote": {"document_id": "report", "page": 1, "text": statement}},
            "evidence": [{"side": "new", "status": "supports", "evaluated_as": "历史事实", "explanation": explanation,
                          "citations": [{"document_id": "announcement", "page": 4, "text": explanation}]}]})
    sample = {"id": "mixed-verified-facts", "mode": "research", "status": "completed",
              "company": {"name": "测试公司"}, "sources": {"report": {"title": "研报", "format": "pdf"},
              "announcement": {"title": "公司公告", "format": "pdf"}},
              "research_collection_result" if collection else "single_report_result": {"findings": findings}}
    before = deepcopy(sample)
    rows = report_rows(sample, presentation=True)
    editorial = build_result_editorial(sample)
    full = export_report(sample, "html").decode()
    reading = export_report(sample, "html", profile="reading").decode()
    for row, finding, (_, _, statement, explanation, unsupported) in zip(rows, findings, cases, strict=True):
        assert explanation in row["_primary_text"]
        assert unsupported not in row["_primary_text"]
        assert "非整句认证" in row["结论与原文"]
        assert statement in row["结论与原文"] and statement in full
        assert explanation in reading and unsupported not in reading
        assert unsupported not in verified_fact_statement(finding)["text"]
    assert all("原因不随之获得核实" in item["text"] for item in editorial["conclusions"])
    assert json.loads(export_report(sample, "json")) == before and sample == before


@pytest.mark.parametrize("comparison", [False, True])
def test_short_literal_source_keeps_english_identifier_and_exponent_in_visual_reports(comparison):
    quote = "拟回购cash为7.3E+3元，预计后续改善；仍须满足产能条件。"
    point = {"topic": "回购金额", "statement": quote, "claim": {"kind": "forecast", "metric": "cash", "period": "2026FY"},
             "quote": {"document_id": "report", "page": 1, "text": quote}}
    sample = {"id": "verbatim-short", "status": "completed", "mode": "research", "company": {"name": "测试公司"},
              "sources": {"report": {"title": "研报", "format": "pdf"}}}
    if comparison:
        sample["findings"] = [{"id": "f1", "kind": "uncertain", "explanation": "生成说明cash需核对。", "old": point, "new": deepcopy(point)}]
    else:
        sample["single_report_result"] = {"findings": [{"id": "f1", "category": "possible_judgment", "new": point}]}
    for extension in ("html", "docx", "pdf"):
        data = export_report(sample, extension)
        if extension == "html":
            text = data.decode()
        elif extension == "docx":
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                text = "".join(ET.fromstring(archive.read("word/document.xml")).itertext())
        else:
            with pdfplumber.open(io.BytesIO(data)) as document:
                text = "".join(page.extract_text() or "" for page in document.pages)
        assert quote in text
        assert "cash为7,300" not in text
    if not comparison:
        assert build_result_editorial(sample)["conclusions"][0]["text"] == quote
        assert quote in export_report(sample, "html", profile="reading").decode()
