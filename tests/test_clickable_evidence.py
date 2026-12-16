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
    resolve_clickable_anchor,
)
from viewpoint_archive.domain import DocumentMeta, Quote, verify_quote
from viewpoint_archive.pdf_evidence_pipeline import (
    DoclingPageFallback,
    build_document_evidence_bundle,
    detect_unclear_amounts,
    inspect_accounting_basis,
    locate_headline_financial_metrics,
    locate_management_explanations,
    locate_segment_margin_tables,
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
        use_review_subagent=False,
    )
    assert bundle.review is not None
    assert bundle.review["replay_passed_anchors"] == bundle.review["checked_anchors"]
    assert bundle.review["arithmetic_checked_rows"] >= 2
    assert bundle.review["arithmetic_mismatches"] == 0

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

    optical_cell = next(a for a in bundle.anchors if a.label == "看分业务毛利 · 分产品 / 光联接业务")
    assert optical_cell.table_coord is not None
    assert optical_cell.table_coord.row == 1
    assert optical_cell.table_coord.col == 3
    assert "21.40%" in optical_cell.exact_text
    resolved_cell = resolve_clickable_anchor(optical_cell, document, reading_dir=tmp_path / "reading", receipt=receipt)
    assert resolved_cell["kind"] == "table"
    assert resolved_cell["cell_value"] == "21.40%"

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
    resolved_mda = resolve_clickable_anchor(top_mda, document)
    assert resolved_mda["kind"] == "quote"
    assert "800G高速光模块" in resolved_mda["matched_text"]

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


def test_real_ashare_edge_cases_boilerplate_restate_sse_units_pct_tables_and_subheaders():
    # 1. Boilerplate '是否追溯调整或重述 □是 ☑否' must NOT flag as restated
    q3_no_restate = inspect_accounting_basis(
        "公司是否因会计政策变更及会计差错更正等追溯调整或重述以前年度会计数据 □是 ☑否\n"
        "合并利润表 单位：元 币种：人民币 2026年1-9月",
        ["项目", "2026年1-9月"],
        title="2026年三季度报告",
        report_period="2026Q3",
    )
    assert q3_no_restate.currency == "CNY"
    assert q3_no_restate.unit_scale == "元"
    assert q3_no_restate.restatement_status == "not_stated"
    assert q3_no_restate.verified is True

    # 2. Broker table '亿元人民币' recognized as CNY 亿元; percentage-only table does NOT alert missing unit
    broker_basis = inspect_accounting_basis("盈利预测表", ["亿元人民币", "2024", "2025E"])
    assert broker_basis.currency == "CNY" and broker_basis.unit_scale == "亿元"

    pct_only_alerts = detect_unclear_amounts(
        "doc-pct",
        5,
        [{"table_id": "t1", "bbox": [0, 0, 100, 50], "cells": [["同比", "2024", "2025E"], ["增速", "-3.5%", "-2.8%"]]}],
        page_text="毛利率同比变动",
        basis=AccountingBasisCheck(currency="unknown", unit_scale="unknown"),
    )
    assert pct_only_alerts == []

    # 3. SZSE segment table with subheaders ('分行业', '分产品') and two '毛利率' columns picks primary 毛利率
    identity = OriginalIdentity(
        document_id="doc-szse",
        source_sha256="b" * 64,
        company="华工科技",
        stock_code="000988",
        title="2025年年度报告",
        kind="disclosure",
        report_period="2025FY",
        verifiable_published_at="2026-03-26",
    )
    pages_data = {
        18: {
            "text": "（2）占公司营业收入或营业利润 10%以上的行业、产品、地区、销售模式的情况\n单位：元",
            "tables": [
                {
                    "table_id": "p18-t1",
                    "bbox": [36.0, 120.0, 560.0, 420.0],
                    "cells": [
                        ["", "营业收入", "营业成本", "毛利率", "营业收入比上年同期增减", "毛利率比上年同期增减"],
                        ["分产品", None, None, None, None, None],
                        ["光电器件系列产品", "6,096,823,863.78", "5,288,612,499.47", "13.26%", "53.39%", "4.85%"],
                    ],
                    "cell_bboxes": [],
                    "parser_engine": "pdfplumber",
                }
            ],
        }
    }
    anchors, _ = locate_segment_margin_tables(identity, pages_data, document_declares_rmb=True)
    cell = next(a for a in anchors if "光电器件系列产品" in a.label)
    assert cell.label == "看分业务毛利 · 分产品 / 光电器件系列产品"
    assert cell.table_coord is not None and cell.table_coord.col == 3
    assert "13.26%" in cell.exact_text
    assert cell.basis is not None and cell.basis.currency == "CNY" and cell.basis.unit_scale == "元"

    # 4. URLs/IPv4 addresses must NOT trigger unclear-amount alerts
    url_alerts = detect_unclear_amounts(
        "doc-url",
        31,
        [{"table_id": "t1", "bbox": [0, 0, 200, 80], "cells": [["序号", "名称", "环保公示网址"], ["1", "工厂A", "https://39.145.37.16:8081/zh"]]}],
        page_text="环保信息公示",
    )
    assert url_alerts == []

    # 5. Goodwill impairment table must NOT match as segment margin; SSE H1 revenue+cost & segment matrix DO match
    sse_identity = OriginalIdentity(
        document_id="doc-sse-h1",
        source_sha256="c" * 64,
        company="伊利股份",
        stock_code="600887",
        title="2026年半年度报告",
        kind="disclosure",
        report_period="2026H1",
        verifiable_published_at="2026-08-27",
    )
    sse_pages = {
        144: {
            "text": "商誉减值测试 单位：万元 币种：人民币",
            "tables": [{
                "table_id": "p144-t1",
                "bbox": [0, 0, 500, 150],
                "cells": [
                    ["项目", "账面价值", "可收回金额", "减值金额", "关键参数"],
                    ["子公司A", "952,773.14", "691,400.00", "261,373.14", "增长率5%、毛利率37.53%、折现率10.27%"],
                ],
                "cell_bboxes": [],
                "parser_engine": "pdfplumber",
            }],
        },
        162: {
            "text": "营业收入和营业成本 单位：元 币种：人民币",
            "tables": [{
                "table_id": "p162-t2",
                "bbox": [0, 0, 500, 150],
                "cells": [
                    ["合同分类", "合计", None],
                    [None, "营业收入", "营业成本"],
                    ["商品类型", "", ""],
                    ["液体乳", "36,590,165,256.23", "24,094,164,863.58"],
                ],
                "cell_bboxes": [],
                "parser_engine": "pdfplumber",
            }],
        },
        202: {
            "text": "分部报告 单位：元 币种：人民币",
            "tables": [{
                "table_id": "p202-t1",
                "bbox": [0, 0, 500, 150],
                "cells": [
                    ["项目", "液体乳", "奶粉及奶制品", "分部间抵销", "合计"],
                    ["主营业务收入", "36,590,165,256.23", "17,053,271,850.01", "", "53,643,437,106.24"],
                    ["主营业务成本", "24,094,164,863.58", "9,999,008,882.36", "", "34,093,173,745.94"],
                ],
                "cell_bboxes": [],
                "parser_engine": "pdfplumber",
            }],
        },
    }
    sse_anchors, _ = locate_segment_margin_tables(sse_identity, sse_pages, document_declares_rmb=True)
    assert not any(a.physical_page == 144 for a in sse_anchors)
    assert any(a.physical_page == 162 and "液体乳" in a.label for a in sse_anchors)
    assert any(a.physical_page == 202 and "分部 / 奶粉及奶制品" in a.label for a in sse_anchors)


def test_headline_metrics_continuation_tables_and_quote_table_filtering():
    identity = OriginalIdentity(
        document_id="doc-hg24",
        source_sha256="d" * 64,
        company="华工科技",
        stock_code="000988",
        title="2024年年度报告",
        kind="disclosure",
        report_period="2024FY",
        verifiable_published_at="2025-03-26",
    )
    pages_data = {
        8: {
            "text": "六、主要会计数据和财务指标",
            "blocks": [{"text": "六、主要会计数据和财务指标", "bbox": [36.0, 50.0, 300.0, 68.0]}],
            "tables": [{
                "table_id": "p8-t1",
                "bbox": [36.0, 80.0, 560.0, 260.0],
                "cells": [
                    ["", "2024年", "2023年", "本年比上年增减"],
                    ["营业收入（元）", "11,709,175,466.84", "10,309,733,003.52", "13.57%"],
                    ["归属于上市公司股东的净利润（元）", "1,220,749,895.79", "1,007,476,049.74", "21.17%"],
                    ["归属于上市公司股东的扣除非经常性\n损益的净利润（元）", "897,428,904.58", "819,223,995.03", "9.55%"],
                    ["经营活动产生的现金流量净额（元）", "731,883,872.91", "1,488,189,306.18", "-50.82%"],
                    ["每股经营活动产生的现金流量净额（元/股）", "0.73", "1.48", "-50.68%"],
                ],
                "cell_bboxes": [],
            }],
        },
        9: {
            "text": "八、分季度主要财务指标\n单位：元",
            "blocks": [{"text": "八、分季度主要财务指标", "bbox": [36.0, 50.0, 300.0, 68.0]}],
            "tables": [{
                "table_id": "p9-t1",
                "bbox": [36.0, 80.0, 560.0, 200.0],
                "cells": [
                    ["", "第一季度", "第二季度", "第三季度", "第四季度"],
                    ["营业收入", "2,170,165,169.07", "3,029,944,895.82", "3,801,593,831.22", "2,707,471,570.73"],
                ],
                "cell_bboxes": [],
            }],
        },
        18: {
            "text": "主营业务分行业、分产品情况\n单位：元",
            "blocks": [],
            "tables": [{
                "table_id": "p18-t2",
                "bbox": [36.0, 300.0, 560.0, 480.0],
                "cells": [
                    ["", None, "营业收入", "营业成本", "毛利率"],
                    ["", "分行业", "", "", ""],
                    ["电子设备制造", "", "7,466,497,379.21", "6,050,936,276.23", "18.96%"],
                ],
                "cell_bboxes": [],
            }],
        },
        19: {
            "text": "华工科技2024年年度报告",
            "blocks": [],
            "tables": [{
                "table_id": "p19-t1",
                "bbox": [36.0, 60.0, 560.0, 240.0],
                "cells": [
                    ["分产品", None, None, None, None, None, None],
                    ["光电器件系列产品", "", "3,974,818,104.16", "", "3,640,538,927.97", "", "8.41%"],
                ],
                "cell_bboxes": [],
            }],
        },
        78: {
            "text": "3、合并利润表\n单位：元",
            "blocks": [{"text": "3、合并利润表", "bbox": [36.0, 400.0, 200.0, 415.0]}],
            "tables": [{
                "table_id": "p78-t2",
                "bbox": [36.0, 430.0, 560.0, 720.0],
                "cells": [
                    ["", "项目", "", "", "2024年度", "", "", "2023年度", ""],
                    ["", "其中：营业收入", "", "11,709,175,466.84", "", "", "10,309,733,003.52", "", ""],
                    ["", "其中：营业成本", "", "9,186,329,479.93", "", "", "7,989,206,271.42", "", ""],
                ],
                "cell_bboxes": [],
            }],
        },
        81: {
            "text": "5、合并现金流量表\n单位：元",
            "blocks": [{"text": "5、合并现金流量表", "bbox": [36.0, 300.0, 220.0, 315.0]}],
            "tables": [{
                "table_id": "p81-t2",
                "bbox": [36.0, 330.0, 560.0, 700.0],
                "cells": [
                    ["", "项目", "", "", "2024年度", "", "", "2023年度", ""],
                    ["", "经营活动产生的现金流量净额", "", "731,883,872.91", "", "", "1,488,189,306.18", "", ""],
                ],
                "cell_bboxes": [],
            }],
        },
        82: {
            "text": "投资活动现金流入小计\n6、母公司现金流量表\n单位：元",
            "blocks": [{"text": "6、母公司现金流量表", "bbox": [36.0, 420.0, 220.0, 435.0]}],
            "tables": [
                {
                    "table_id": "p82-t1",
                    "bbox": [36.0, 60.0, 560.0, 380.0],
                    "cells": [
                        ["", "投资活动现金流入小计", "", "1,264,306,209.24", "", "", "358,220,169.64", "", ""],
                        ["", "购建固定资产、无形资产和其他长期资产支付的现金", "", "709,785,010.98", "", "", "398,526,186.08", "", ""],
                    ],
                    "cell_bboxes": [],
                },
                {
                    "table_id": "p82-t2",
                    "bbox": [36.0, 450.0, 560.0, 740.0],
                    "cells": [
                        ["", "项目", "", "", "2024年度", "", "", "2023年度", ""],
                        ["", "购建固定资产、无形资产和其他长期资产支付的现金", "", "46,329,451.96", "", "", "66,358,124.05", "", ""],
                    ],
                    "cell_bboxes": [],
                },
            ],
        },
    }

    headline_anchors, _ = locate_headline_financial_metrics(identity, pages_data, document_declares_rmb=True)
    by_label = {a.label: a for a in headline_anchors}
    assert "11,709,175,466.84" in by_label["看核心财务指标 · 营业收入"].exact_text
    assert "9,186,329,479.93" in by_label["看核心财务指标 · 营业成本"].exact_text
    assert "1,220,749,895.79" in by_label["看核心财务指标 · 归属于上市公司股东的净利润"].exact_text
    assert "897,428,904.58" in by_label["看核心财务指标 · 扣非归母净利润"].exact_text
    assert "731,883,872.91" in by_label["看核心财务指标 · 经营活动产生的现金流量净额"].exact_text
    # Must pick consolidated continuation table (709.79M), NOT parent cashflow table (46.33M) on same page!
    assert "709,785,010.98" in by_label["看核心财务指标 · 购建长期资产资本开支"].exact_text
    assert by_label["看核心财务指标 · 购建长期资产资本开支"].table_coord.table_index == 0

    seg_anchors, _ = locate_segment_margin_tables(identity, pages_data, document_declares_rmb=True)
    cont_cell = next(a for a in seg_anchors if "分产品 / 光电器件系列产品" in a.label)
    assert cont_cell.physical_page == 19
    assert "8.41%" in cont_cell.exact_text and "3,974,818,104.16" in cont_cell.exact_text

    # Flattened table text & accounting policy boilerplate must be excluded from management explanations
    from datetime import date

    from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest

    pages = (
        Page(
            number=1,
            status="text",
            text=(
                "固定资产按成本并考虑预计弃置费用因素的影响进行初始计量。\n"
                "财务费用 -84,186,970.06 -106,935,731.60 研发费用 877,582,808.65 761,262,850.28 主要系研发投入增加。\n"
                "报告期内，公司光联接业务营业收入大幅增长，主要系全球AI算力基础设施需求放量带动高速光模块出货提升。"
            ),
        ),
    )
    doc = Document(
        id="doc-quote-filter",
        sha256="e" * 64,
        text_sha256=text_digest(pages),
        acquired_at="2025-03-26T00:00:00Z",
        parser="pdfplumber",
        meta=DocumentMeta(company="华工科技", institution="华工科技", title="2024年年度报告", kind="disclosure", published_at=date(2025, 3, 26)),
        pages=pages,
    )
    quotes = locate_management_explanations(doc, stock_code="000988")
    assert len(quotes) == 1
    assert "高速光模块出货提升" in quotes[0].exact_text
