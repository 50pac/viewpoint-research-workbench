"""Generated native PDF fixtures, not audited company filings."""

from __future__ import annotations

import hashlib
import io

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive._financial_pdf import capture_pdf
from viewpoint_archive._financial_periods import (
    PeriodCoverage,
    PeriodFiling,
    PeriodPagePlan,
    derive_period_projection,
)
from viewpoint_archive._financial_table_facts import TableFiling, derive_word_projection
from viewpoint_archive._financial_words import capture_words, recovery_pages
from viewpoint_archive.financial_facts import Source


def sample_filing(tmp_path, *, notes=False, shift=0, prefix="", body="", suffix="",
                  first_label="分保费用", last_label="保单红利支出", missing=False,
                  source_unit="单位：元 币种：人民币", header_year="2025年1-9月", third_page=False,
                  pretitle="", boxed_note=False):
    stream = io.BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(stream, pagesize=(600, 840), invariant=1)
    edges = (84, 280, 330, 434, 537) if notes else (84, 309, 423, 537)

    def line(top, text):
        pdf.setFont("STSong-Light", 9)
        pdf.drawString(84, 840 - top, text)

    def grid(top, rows, *, offset=0):
        for index in range(len(rows) + 1):
            pdf.line(edges[0] + offset, 840 - top - index * 40,
                     edges[-1] + offset, 840 - top - index * 40)
        for x in edges:
            pdf.line(x + offset, 840 - top, x + offset, 840 - top - len(rows) * 40)
        for row_index, row in enumerate(rows):
            for col, text in enumerate(row):
                pdf.setFont("STSong-Light", 9)
                pdf.drawString(edges[col] + offset + 4, 840 - top - row_index * 40 - 24, text)

    report_header = "测试股份有限公司2025年第三季度报告"
    total = 3 if third_page else 2
    for page in range(1, total + 1):
        line(50, report_header)
        if page == 1:
            if boxed_note:
                grid(250, [["以下数据为预算，不代表实际经营结果", "", ""],
                           ["统计口径尚待确认", "", ""]])
            if pretitle:
                line(300, pretitle)
            line(500, "合并利润表")
            line(525, "2025年1—9月")
            line(550, source_unit)
            header = ["项目", header_year, "2024年1-9月"]
            rows = [["一、营业总收入", "1,200.00", "1,000.00"],
                    ["其中：营业收入", "1,200.00", "1,000.00"], [last_label, "", ""]]
            if notes:
                header.insert(1, "附注")
                rows = [[row[0], "七、1" if i < 2 else "", *row[1:]] for i, row in enumerate(rows)]
            grid(600, [header, *rows])
            if suffix:
                line(785, suffix)
        else:
            if prefix:
                line(70, prefix)
            rows = [[first_label, "", ""], ["管理费用", "30.00", "20.00"],
                    ["五、净利润（净亏损以“-”号填列）", "125.00", "95.00"],
                    ["（二）按所有权归属分类", "", ""],
                    ["归属于母公司股东的净利润", "" if missing else "120.00", "90.00"]]
            if notes:
                rows = [[row[0], "七、2" if i else "", *row[1:]] for i, row in enumerate(rows)]
            grid(90, rows, offset=shift)
            if body:
                line(350, body)
        line(820, f"{page}/{total}")
        pdf.showPage()
    pdf.save()
    path = tmp_path / "native-continuation.pdf"
    path.write_bytes(stream.getvalue())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    pages = tuple(range(1, total + 1))
    evidence = capture_pdf(path, expected_sha256=digest, pages=pages)
    plan = PeriodPagePlan(attempted=pages, discovered=pages, omitted=(),
                          definition_candidates=(), omitted_definitions=())
    source = Source(filing_id="test-native", company_from_catalog="测试股份有限公司",
                    snapshot_object="test-snapshot", snapshot_sha256="0" * 64,
                    manifest_object="test-manifest", receipt_object="test-receipt",
                    pdf_object=path.name, pdf_sha256=digest, text_object="test-text")
    baseline = PeriodFiling(filing_id=source.filing_id, source=source, evidence=evidence,
                            observations=derive_period_projection(evidence, plan), failure=None,
                            coverage=PeriodCoverage(plan=plan,
                                detected_tables=sum(len(p.tables) for p in evidence.pages),
                                needs_ocr_pages=()))
    words = capture_words(path, expected_sha256=digest, pages=recovery_pages(evidence))
    recovery, observations = derive_word_projection(evidence, words, plan)
    return path, TableFiling(baseline=baseline, words=words, recovery=recovery,
                            recovered_observations=observations)
