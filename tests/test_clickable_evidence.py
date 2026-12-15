"""Tests for Step 3: Pydantic clickable evidence, pdfplumber tables/quotes, basis checks, and Docling fallback."""
from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from viewpoint_archive.clickable_evidence import (
    AccountingBasisCheck,
    ClickableEvidenceAnchor,
    OriginalIdentity,
    TableCoordinate,
    TextSpanLocation,
    anchor_from_financial_region,
    anchor_from_verified_quote,
    build_click_target,
    format_clickable_anchor,
    parse_click_target,
)
from viewpoint_archive.domain import DocumentMeta, Quote, verify_quote
from viewpoint_archive.pdf_evidence_pipeline import (
    DoclingPageFallback,
    build_document_evidence_bundle,
    inspect_accounting_basis,
)

pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))


def _make_sample_annual_pdf(path: Path) -> Path:
    """Create a real 3-page Chinese PDF with native MD&A, ruled segment table + garbled cell, and scanned page."""
    style = ParagraphStyle("cn", fontName="STSong-Light", fontSize=11, leading=16)
    doc = SimpleDocTemplate(str(path), pagesize=A4)
    story = [
        # Page 1: Cover + Management explanation
        Paragraph("华工科技产业股份有限公司 2025年年度报告", style),
        Paragraph("证券代码：000988  披露日期：2026-03-26", style),
        Spacer(1, 14),
        Paragraph("第三节 管理层讨论与分析", style),
        Paragraph(
            "报告期内，光联接业务毛利率提升主要系海外800G高速光模块批量交付带动产品结构优化所致。",
            style,
        ),
        Paragraph(
            "经营活动现金流改善主要系重点客户回款加快及存货周转效率提升。",
            style,
        ),
        PageBreak(),
        # Page 2: Segment gross margin table (ruled) with one unclear cell
        Paragraph("主营业务分产品情况（2025年1-12月）", style),
        Paragraph("单位：人民币元  合并口径  2025年年度报告", style),
        Spacer(1, 8),
        Table(
            [
                ["分产品", "营业收入", "营业成本", "毛利率"],
                ["光联接业务", "5,860,000,000.00", "4,605,960,000.00", "21.40%"],
                ["激光智能装备", "4,120,000,000.00", "2,884,000,000.00", "30.00%"],
                ["传感器", "1,23?4.56", "890,000,000.00", "27.64%"],
            ],
            style=TableStyle([
                ("FONTNAME", (0, 0), (-1, -1), "STSong-Light"),
                ("FONTSIZE", (0, 0), (-1, -1), 10),
                ("GRID", (0, 0), (-1, -1), 0.7, colors.black),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
            ]),
        ),
        PageBreak(),
        # Page 3: Empty / scanned page (no text layer -> triggers needs_ocr & Docling fallback)
        Spacer(1, 400),
    ]
    doc.build(story)
    return path


def test_real_pdf_clickable_anchors_segment_margin_mda_and_unclear_amount(tmp_path):
    pdf_path = _make_sample_annual_pdf(tmp_path / "hgtech_2025_fy.pdf")
    meta = DocumentMeta(
        company="华工科技产业股份有限公司",
        institution="华工科技产业股份有限公司",
        title="2025年年度报告",
        kind="disclosure",
        published_at=date(2026, 3, 26),
        source_url="https://www.cninfo.com.cn/new/disclosure/detail?stockCode=000988&announcementId=a1",
        date_note="巨潮官方披露日期",
    )

    docling_calls: list[tuple[int, int]] = []

    class _FakeConverter:
        def convert(self, src, *, page_range):
            docling_calls.append(page_range)
            page_no = page_range[0]
            if page_no == 3:
                return SimpleNamespace(
                    document=SimpleNamespace(
                        export_to_markdown=lambda: "主营业务分地区情况 单位：人民币元 合并口径 2025年1-12月",
                        tables=[
                            {
                                "bbox": [40.0, 80.0, 520.0, 220.0],
                                "cells": [
                                    ["分地区", "营业收入", "毛利率"],
                                    ["海外地区", "4,180,000,000.00", "28.50%"],
                                ],
                            }
                        ],
                    )
                )
            return SimpleNamespace(document=SimpleNamespace(export_to_markdown=lambda: "", tables=[]))

    fallback = DoclingPageFallback(converter_factory=_FakeConverter)
    document, receipt, bundle = build_document_evidence_bundle(
        pdf_path,
        meta,
        reading_dir=tmp_path / "reading",
        stock_code="000988",
        explanation_query="毛利率 光模块",
        use_docling=True,
        docling_fallback=fallback,
    )

    # 1. Original identity records SHA256, period, verifiable publish date, version
    assert bundle.original.source_sha256 == document.sha256
    assert bundle.original.report_period == "2025FY"
    assert bundle.original.verifiable_published_at == "2026-03-26"
    assert bundle.original.file_version == "initial"
    assert receipt.pages == 3

    # 2. Clicking "看分业务毛利" locates the exact original table + cell coordinates
    seg_tables = [a for a in bundle.anchors if a.label == "看分业务毛利" and a.physical_page == 2]
    assert len(seg_tables) == 1
    seg_anchor = seg_tables[0]
    assert seg_anchor.table_coord is not None
    assert seg_anchor.table_coord.physical_page == 2
    assert seg_anchor.basis is not None and seg_anchor.basis.currency == "CNY"
    assert seg_anchor.basis.unit_scale == "元"
    parsed_seg = parse_click_target(seg_anchor.click_target)
    assert parsed_seg["document_id"] == document.id
    assert parsed_seg["physical_page"] == 2
    assert "bbox" in parsed_seg
    assert "看分业务毛利" in format_clickable_anchor(seg_anchor)

    optical_cell = next(a for a in bundle.anchors if a.label == "看分业务毛利 · 光联接业务")
    assert optical_cell.table_coord is not None
    assert optical_cell.table_coord.row == 1
    assert optical_cell.table_coord.col == 3
    assert "21.40%" in optical_cell.exact_text

    # 3. Clicking "看管理层解释" locates the exact verified sentence on page 1
    mda_anchors = [a for a in bundle.anchors if a.label == "看管理层解释"]
    assert mda_anchors
    top_mda = mda_anchors[0]
    assert top_mda.physical_page == 1
    assert top_mda.text_span is not None
    assert "800G高速光模块" in top_mda.exact_text
    parsed_mda = parse_click_target(top_mda.click_target)
    assert parsed_mda["physical_page"] == 1
    assert parsed_mda["start"] == top_mda.text_span.start
    assert parsed_mda["end"] == top_mda.text_span.end

    # 4. Unclear amounts point out exact page & field name ("传感器 / 营业收入" on page 2 + scanned page 3)
    garbled = [u for u in bundle.unclear_amounts if u.physical_page == 2 and "传感器" in u.field_name]
    assert len(garbled) == 1
    assert garbled[0].raw_text == "1,23?4.56"
    assert garbled[0].row == 3 and garbled[0].col == 1
    assert any(u.physical_page == 3 and u.needs_docling_fallback for u in bundle.unclear_amounts)

    # 5. Docling ran ONLY on difficult pages (2 and 3), NEVER on clean native page 1
    assert (1, 1) not in docling_calls
    assert (3, 3) in docling_calls
    assert 3 in bundle.docling_report.recovered_pages
    docling_anchors = [a for a in bundle.anchors if a.parser_engine == "docling_fallback"]
    assert any(a.physical_page == 3 and "海外地区" in a.exact_text for a in docling_anchors)

    # 6. Bridge existing VerifiedQuote and _financial_pdf.Region into ClickableEvidenceAnchor
    vq = verify_quote(Quote(document_id=document.id, page=1, text="海外800G高速光模块"), {document.id: document})
    bridged_quote = anchor_from_verified_quote(vq, document, label="看研报原句", stock_code="000988")
    assert bridged_quote.parser_engine == "existing_proof"
    assert bridged_quote.physical_page == 1

    fake_region = SimpleNamespace(
        id="region-1",
        physical_page=2,
        bbox=(50.0, 100.0, 200.0, 120.0),
        table_id="table-1",
        exact_text="5,860,000,000.00",
    )
    bridged_cell = anchor_from_financial_region(
        fake_region, document, label="看光联接收入", row=1, col=1, stock_code="000988"
    )
    assert bridged_cell.parser_engine == "existing_proof"
    assert bridged_cell.table_coord is not None and bridged_cell.table_coord.row == 1


def test_accounting_basis_audit_checks_currency_scope_period_and_restatement():
    clean = inspect_accounting_basis(
        "合并利润表 单位：人民币万元 2025年1-12月 年度报告",
        ["项目", "2025年度"],
        title="2025年年度报告",
        report_period="2025FY",
    )
    assert clean.verified is True
    assert clean.currency == "CNY"
    assert clean.unit_scale == "万元"
    assert clean.entity_scope == "consolidated"
    assert clean.period_basis == "annual"
    assert clean.restatement_status == "not_stated"

    parent_q3_restated = inspect_accounting_basis(
        "母公司利润表 单位：人民币元 本报告期（7-9月） 上年同期（追溯调整）",
        ["项目", "本报告期", "上年同期（重述）"],
        title="2025年第三季度报告（更正后）",
        report_period="2025Q3",
    )
    assert parent_q3_restated.entity_scope == "parent_company"
    assert parent_q3_restated.period_basis == "single_quarter"
    assert parent_q3_restated.restatement_status == "restated"

    usd_table = inspect_accounting_basis(
        "合并利润表 币种：USD 单位：万元 2025年1-6月",
        ["项目", "2025年1-6月（USD）"],
    )
    assert usd_table.currency == "USD"
    assert usd_table.verified is False
    assert any("USD" in issue for issue in usd_table.issues)


def test_pydantic_validation_enforces_fingerprint_coordinates_and_click_target():
    valid_sha = "a" * 64
    identity = OriginalIdentity(
        document_id="doc-1",
        source_sha256=valid_sha,
        company="华工科技",
        title="2025年年度报告",
        kind="disclosure",
        verifiable_published_at="2026-03-26",
    )

    with pytest.raises(ValidationError):
        OriginalIdentity(
            document_id="doc-1",
            source_sha256="not-a-sha256",
            company="华工科技",
            title="2025年年度报告",
            kind="disclosure",
        )

    with pytest.raises(ValidationError):
        TableCoordinate(physical_page=2, table_index=0, bbox=(200.0, 100.0, 100.0, 150.0))

    with pytest.raises(ValidationError):
        TextSpanLocation(physical_page=1, start=50, end=20)

    with pytest.raises(ValidationError):
        AccountingBasisCheck(currency="USD", unit_scale="万元", verified=True)

    coord = TableCoordinate(physical_page=2, table_index=0, bbox=(10.0, 20.0, 300.0, 200.0))
    with pytest.raises(ValidationError):
        # Mismatched physical_page vs table_coord.physical_page
        ClickableEvidenceAnchor(
            anchor_id="a1",
            label="看分业务毛利",
            anchor_kind="segment_margin_table",
            original=identity,
            physical_page=3,
            table_coord=coord,
            exact_text="分产品",
            click_target=build_click_target("doc-1", 3, table_coord=coord),
        )


def test_docling_fallback_degrades_explicitly_when_package_not_installed(tmp_path):
    fallback = DoclingPageFallback(converter_factory=lambda: None)
    recovered, report = fallback.recover_pages(tmp_path / "missing.pdf", [3, 5])
    assert recovered == {}
    assert report.available is False
    assert report.pending_pages == (3, 5)
    assert "docling" in report.detail.lower()
