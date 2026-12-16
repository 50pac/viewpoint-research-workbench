"""Tests for pipeline snapshot persistence (补 1), PDF highlight viewer (补 2), and report exports (补 3)."""
from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pdfplumber
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from streamlit.testing.v1 import AppTest

from viewpoint_archive.analysis_workflow import attach_modern_research_layers
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.broker_thesis_tracker import (
    BrokerClaimItem,
    build_deterministic_lookback,
)
from viewpoint_archive.clickable_evidence import (
    ClickableEvidenceAnchor,
    OriginalIdentity,
    TextSpanLocation,
)
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.pdf_evidence_viewer import (
    render_evidence_page_highlight,
    resolve_evidence_preview,
)
from viewpoint_archive.report_exports import (
    export_report_docx,
    export_report_html,
    export_report_pdf,
)
from viewpoint_archive.two_year_financial_review import (
    PeriodFinancialSnapshot,
    SegmentMetricPoint,
    TwoYearFinancialReviewGenerator,
)


def _register_cn_font() -> str:
    name = "STSong-Light"
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(name))
    return name


def _make_pdf(path: Path, blocks: list[object]) -> Path:
    font = _register_cn_font()
    style = ParagraphStyle("cn", fontName=font, fontSize=10, leading=14)
    doc = SimpleDocTemplate(str(path), pagesize=A4)
    story = []
    for block in blocks:
        if isinstance(block, str):
            story.append(Paragraph(block, style))
            story.append(Spacer(1, 6))
        elif isinstance(block, list):
            tbl = Table(block)
            tbl.setStyle(
                TableStyle([
                    ("FONTNAME", (0, 0), (-1, -1), font),
                    ("FONTSIZE", (0, 0), (-1, -1), 9),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ])
            )
            story.append(tbl)
            story.append(Spacer(1, 8))
    doc.build(story)
    return path


def _build_sample_review_and_lookback():
    mda_quote = "算力中心建设加速带动400G/800G高速光模块出货大幅增长，海外客户批量交付。"
    mda_anchor = ClickableEvidenceAnchor(
        anchor_id="anc-mda-2025",
        original=OriginalIdentity(
            document_id="doc-2025fy",
            source_sha256="b" * 64,
            company="华工科技",
            stock_code="000988",
            title="华工科技2025年年度报告",
            kind="disclosure",
            report_period="2025FY",
            verifiable_published_at="2026-03-31",
        ),
        anchor_kind="management_explanation",
        physical_page=15,
        label="看管理层解释 · 光模块出货增长",
        exact_text=mda_quote,
        text_span=TextSpanLocation(physical_page=15, start=0, end=len(mda_quote)),
        click_target="evidence://doc-2025fy#page=15&start=0&end=40",
    )
    periods = [
        PeriodFinancialSnapshot(
            period="2024FY",
            published_at="2025-03-25",
            document_id="doc-2024fy",
            source_sha256="a" * 64,
            revenue_cny=Decimal("11709000000"),
            parent_profit_cny=Decimal("1221000000"),
            parent_profit_ex_nonrecurring_cny=Decimal("897000000"),
            operating_cash_flow_cny=Decimal("732000000"),
            capex_cny=Decimal("710000000"),
            gross_margin_pct=Decimal("21.55"),
            segments=(
                SegmentMetricPoint(
                    period="2024FY",
                    segment_name="联接业务",
                    revenue_cny=Decimal("3975000000"),
                    gross_margin_pct=Decimal("14.50"),
                ),
            ),
        ),
        PeriodFinancialSnapshot(
            period="2025FY",
            published_at="2026-03-31",
            document_id="doc-2025fy",
            source_sha256="b" * 64,
            revenue_cny=Decimal("14355000000"),
            parent_profit_cny=Decimal("1471000000"),
            parent_profit_ex_nonrecurring_cny=Decimal("1187000000"),
            operating_cash_flow_cny=Decimal("1221000000"),
            capex_cny=Decimal("1014000000"),
            gross_margin_pct=Decimal("21.22"),
            segments=(
                SegmentMetricPoint(
                    period="2025FY",
                    segment_name="联接业务",
                    revenue_cny=Decimal("5680000000"),
                    gross_margin_pct=Decimal("16.80"),
                ),
            ),
            management_quotes=(mda_anchor,),
        ),
    ]
    review = TwoYearFinancialReviewGenerator().generate(
        "华工科技", periods, stock_code="000988", use_ai=False
    )
    claims = [
        BrokerClaimItem(
            claim_id="c-aj-2025-rev",
            institution="爱建证券",
            document_id="doc-broker-1",
            source_sha256="c" * 64,
            title="华工科技深度报告",
            published_at="2025-12-30",
            dimension="revenue_volume",
            metric="营业收入",
            measure="amount_cny",
            target_period="2025FY",
            expected_direction="up",
            predicted_value=Decimal("14500000000"),
            statement="预计2025年营业收入145.00亿元",
            quote_text="预计2025年实现营业收入145.00亿元，受益于800G光模块放量。",
            evidence_label="爱建证券 · 2025-12-30 · P1",
            click_target="evidence://doc-broker-1#page=1&table=0&row=1&col=2",
        ),
        BrokerClaimItem(
            claim_id="c-aj-2026-rev",
            institution="爱建证券",
            document_id="doc-broker-1",
            source_sha256="c" * 64,
            title="华工科技深度报告",
            published_at="2025-12-30",
            dimension="revenue_volume",
            metric="营业收入",
            measure="amount_cny",
            target_period="2026FY",
            expected_direction="up",
            predicted_value=Decimal("21000000000"),
            statement="预计2026年营业收入210.00亿元",
            quote_text="预计2026年实现营业收入210.00亿元。",
            evidence_label="爱建证券 · 2025-12-30 · P1",
            click_target="evidence://doc-broker-1#page=1&table=0&row=1&col=3",
        ),
        BrokerClaimItem(
            claim_id="c-zy-2026-rev",
            institution="中邮证券",
            document_id="doc-broker-2",
            source_sha256="d" * 64,
            title="华工科技跟踪报告",
            published_at="2026-04-10",
            dimension="revenue_volume",
            metric="营业收入",
            measure="amount_cny",
            target_period="2026FY",
            expected_direction="up",
            predicted_value=Decimal("22500000000"),
            statement="预计2026年营业收入225.00亿元",
            quote_text="预计2026年实现营业收入225.00亿元。",
            evidence_label="中邮证券 · 2026-04-10 · P1",
            click_target="evidence://doc-broker-2#page=1&table=0&row=1&col=3",
        ),
    ]
    lookback = build_deterministic_lookback(
        "华工科技",
        claims,
        periods,
        stock_code="000988",
        cutoff="2026-04-30",
        broker_risks=[
            ("爱建证券", "北美云厂商资本开支不及预期"),
            ("中邮证券", "云厂商资本开支不及预期与行业竞争加剧"),
        ],
    )
    return review, lookback


def test_attach_modern_research_layers_persists_all_three_layers(tmp_path: Path):
    """补 1: Main pipeline persists evidence_anchors_index, two_year_financial_review, and broker_thesis_lookback."""
    archive = RunArchive(tmp_path / "archive")
    filing_2025 = _make_pdf(
        tmp_path / "2025fy.pdf",
        [
            "合并利润表 单位：元",
            [
                ["项目", "2025年度", "2024年度"],
                ["营业收入", "14,355,000,000.00", "11,709,000,000.00"],
                ["营业成本", "11,309,000,000.00", "9,185,000,000.00"],
                ["归属于上市公司股东的净利润", "1,471,000,000.00", "1,221,000,000.00"],
                ["归属于上市公司股东的扣除非经常性损益的净利润", "1,187,000,000.00", "897,000,000.00"],
            ],
            "合并现金流量表 单位：元",
            [
                ["项目", "2025年度", "2024年度"],
                ["经营活动产生的现金流量净额", "1,221,000,000.00", "732,000,000.00"],
                ["购建固定资产、无形资产和其他长期资产支付的现金", "1,014,000,000.00", "710,000,000.00"],
            ],
            "分产品情况 单位：元",
            [
                ["分产品", "营业收入", "营业成本", "毛利率"],
                ["联接业务", "5,680,000,000.00", "4,725,000,000.00", "16.81%"],
                ["感知业务", "4,210,000,000.00", "3,120,000,000.00", "25.89%"],
            ],
            "管理层讨论与分析：报告期内算力中心高速光模块订单同比大幅增长，带动联接业务收入与毛利率稳步提升。",
        ],
    )
    broker_old = _make_pdf(
        tmp_path / "broker_old.pdf",
        [
            "盈利预测与估值 单位：百万元",
            [
                ["会计年度", "2024A", "2025E", "2026E"],
                ["营业收入(百万元)", "11709", "14500", "20500"],
                ["归母净利润(百万元)", "1221", "1500", "2200"],
            ],
            "风险提示：下游云厂商资本开支不及预期；新产品研发与客户认证进展不及预期。",
        ],
    )
    broker_new = _make_pdf(
        tmp_path / "broker_new.pdf",
        [
            "盈利预测与估值 单位：百万元",
            [
                ["会计年度", "2024A", "2025A", "2026E"],
                ["营业收入(百万元)", "11709", "14355", "22000"],
                ["归母净利润(百万元)", "1221", "1471", "2400"],
            ],
            "风险提示：下游云厂商资本开支不及预期；海外贸易摩擦加剧。",
        ],
    )

    doc_f = archive.ingest(
        filing_2025,
        DocumentMeta(
            company="华工科技",
            institution="华工科技",
            title="华工科技2025年年度报告",
            published_at=date(2026, 3, 31),
            kind="disclosure",
        ),
    )
    doc_b1 = archive.ingest(
        broker_old,
        DocumentMeta(
            company="华工科技",
            institution="国信证券",
            title="华工科技深度跟踪报告",
            published_at=date(2025, 11, 3),
            kind="report",
        ),
    )
    doc_b2 = archive.ingest(
        broker_new,
        DocumentMeta(
            company="华工科技",
            institution="国信证券",
            title="华工科技年报点评报告",
            published_at=date(2026, 4, 4),
            kind="report",
        ),
    )

    snapshot = {
        "id": "run-modern-001",
        "mode": "comprehensive",
        "status": "completed",
        "cutoff": "2026-04-30",
        "company": {"name": "华工科技", "code": "000988", "exchange": "SZSE"},
        "analysis_spec": {
            "mode": "comprehensive",
            "cutoff": "2026-04-30",
            "company": {"name": "华工科技", "code": "000988"},
            "financial_document_ids": [doc_f.id],
            "supporting_document_ids": [],
            "report_document_ids": [doc_b1.id, doc_b2.id],
        },
        "sources": {
            doc_f.id: {"title": doc_f.meta.title, "sha256": doc_f.sha256, "published_at": "2026-03-31"},
            doc_b1.id: {"title": doc_b1.meta.title, "sha256": doc_b1.sha256, "published_at": "2025-11-03"},
            doc_b2.id: {"title": doc_b2.meta.title, "sha256": doc_b2.sha256, "published_at": "2026-04-04"},
        },
        "financial_result": {"reports": []},
    }
    docs = {doc_f.id: doc_f, doc_b1.id: doc_b1, doc_b2.id: doc_b2}

    attach_modern_research_layers(archive, snapshot, docs)

    assert snapshot.get("evidence_anchors_index"), "Step 3 anchor index must be persisted"
    assert snapshot.get("two_year_financial_review"), "Step 5 two-year review must be persisted"
    assert snapshot.get("broker_thesis_lookback"), "Step 6 broker lookback must be persisted"

    review = snapshot["two_year_financial_review"]
    assert "2025FY" in review["periods_covered"]
    assert review["disclosed_facts"], "Expected disclosed facts from 2025FY filing"

    lookback = snapshot["broker_thesis_lookback"]
    assert lookback["verification_pairs"], "Expected broker verification pairs"
    # Same institution across 2025-11-03 and 2026-04-04 must NOT be collapsed into one report
    guosen_dates = {
        p["left_claim"]["published_at"]
        for p in lookback["verification_pairs"]
        if p["left_claim"]["institution"] == "国信证券"
    }
    assert {"2025-11-03", "2026-04-04"}.issubset(guosen_dates)
    assert lookback["institution_revisions"], "Longitudinal revision between 2025-11-03 and 2026-04-04 expected"
    assert lookback["shared_risk_factors"], "Risk factors should be extracted from broker PDFs"


def test_pdf_evidence_viewer_highlight_and_fallback(tmp_path: Path):
    """补 2: pypdfium2 + PIL renders real highlighted PNG crop, full page, and degrades gracefully if PDF missing."""
    pdf_path = _make_pdf(
        tmp_path / "viewer_sample.pdf",
        [
            "合并利润表 单位：元",
            [
                ["项目", "2025年度", "2024年度"],
                ["营业收入", "14,355,000,000.00", "11,709,000,000.00"],
            ],
        ],
    )
    bbox = (72.0, 90.0, 320.0, 125.0)
    cropped_bytes, cropped_meta = render_evidence_page_highlight(
        pdf_path, 1, bbox=bbox, dpi=120, crop_around_bbox=True
    )
    full_bytes, full_meta = render_evidence_page_highlight(
        pdf_path, 1, bbox=bbox, dpi=120, crop_around_bbox=False
    )

    assert cropped_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert full_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert cropped_meta["cropped"] is True
    assert full_meta["cropped"] is False
    assert cropped_meta["highlight_px"] is not None
    assert cropped_meta["image_size_px"][1] < full_meta["image_size_px"][1]

    click_target = "evidence://doc-demo#page=1&table=0&row=1&col=1&bbox=72.0,90.0,320.0,125.0"
    snapshot = {
        "sources": {"doc-demo": {"title": "2025年报", "sha256": "e" * 64}},
        "evidence_anchors_index": {
            click_target: {
                "document_id": "doc-demo",
                "source_sha256": "e" * 64,
                "title": "2025年报",
                "physical_page": 1,
                "label": "2025年报 P1 · 营业收入",
                "exact_text": "14,355,000,000.00",
                "bbox": list(bbox),
            }
        },
    }
    preview = resolve_evidence_preview(
        click_target,
        snapshot=snapshot,
        source_paths={"doc-demo": pdf_path},
        dpi=120,
    )
    assert preview["pdf_available"] is True
    assert preview["image_bytes"].startswith(b"\x89PNG\r\n\x1a\n")
    assert preview["exact_text"] == "14,355,000,000.00"
    assert preview["physical_page"] == 1

    # Missing PDF fallback must not raise
    fallback = resolve_evidence_preview(click_target, snapshot=snapshot)
    assert fallback["pdf_available"] is False
    assert fallback["exact_text"] == "14,355,000,000.00"
    assert fallback["source_sha256"] == "e" * 64


def test_exports_include_two_year_review_and_broker_lookback():
    """补 3: PDF (full & reading), HTML (full & reading), and DOCX (full & reading) render Step 5 + Step 6."""
    review, lookback = _build_sample_review_and_lookback()
    snapshot = {
        "id": "run-export-001",
        "mode": "comprehensive",
        "status": "completed",
        "result_version": 1,
        "cutoff": "2026-04-30",
        "company": {"name": "华工科技", "code": "000988", "exchange": "SZSE"},
        "analysis_spec": {
            "mode": "comprehensive",
            "cutoff": "2026-04-30",
            "company": {"name": "华工科技", "code": "000988"},
        },
        "sources": {},
        "findings": [],
        "two_year_financial_review": review.model_dump(mode="json"),
        "broker_thesis_lookback": lookback.model_dump(mode="json"),
    }

    for profile in ("full", "reading"):
        pdf_bytes = export_report_pdf(snapshot, profile=profile)
        assert pdf_bytes.startswith(b"%PDF-"), f"Invalid PDF for profile={profile}"
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            full_text = "\n".join(page.extract_text() or "" for page in pdf.pages)
        assert "两年经营复盘" in full_text or "两年里发生了什么变化" in full_text
        assert "披露事实" in full_text
        assert "管理层解释" in full_text
        assert "当时研报原话" in full_text
        assert "后来公开披露验证" in full_text
        assert "爱建证券" in full_text
        assert "一致预期" in full_text

        html_text = export_report_html(snapshot, profile=profile).decode("utf-8")
        assert "这家公司两年里发生了什么变化" in html_text
        assert "机构当时怎么判断，后来哪部分得到验证" in html_text
        assert "当时研报原话" in html_text
        assert "多机构一致预期汇总" in html_text

        docx_bytes = export_report_docx(snapshot, profile=profile)
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            xml_text = zf.read("word/document.xml").decode("utf-8")
        assert "两年里发生了什么变化" in xml_text
        assert "当时研报原话" in xml_text
        assert "爱建证券" in xml_text
        assert "一致预期" in xml_text


def test_result_brief_page_renders_evidence_preview_apptest(tmp_path: Path):
    """补 2 UI: render_result_brief exposes the PDF highlight evidence preview panel without errors."""
    review, lookback = _build_sample_review_and_lookback()
    snapshot = {
        "id": "run-ui-001",
        "mode": "comprehensive",
        "status": "completed",
        "result_version": 1,
        "cutoff": "2026-04-30",
        "company": {"name": "华工科技", "code": "000988", "exchange": "SZSE"},
        "analysis_spec": {
            "mode": "comprehensive",
            "cutoff": "2026-04-30",
            "company": {"name": "华工科技", "code": "000988"},
        },
        "sources": {
            "doc-broker-1": {"title": "华工科技深度报告", "sha256": "c" * 64},
            "doc-2025fy": {"title": "华工科技2025年年度报告", "sha256": "b" * 64},
        },
        "evidence_anchors_index": {
            "evidence://doc-broker-1#page=1&table=0&row=1&col=2": {
                "document_id": "doc-broker-1",
                "source_sha256": "c" * 64,
                "title": "华工科技深度报告",
                "physical_page": 1,
                "label": "爱建证券 · 2025-12-30 · P1",
                "exact_text": "预计2025年实现营业收入145.00亿元",
            }
        },
        "findings": [],
        "two_year_financial_review": review.model_dump(mode="json"),
        "broker_thesis_lookback": lookback.model_dump(mode="json"),
    }

    def _app(snap):
        from viewpoint_archive.result_brief_page import render_result_brief
        render_result_brief(snap, key_prefix="ui-test")

    at = AppTest.from_function(_app, args=(snapshot,)).run(timeout=20)
    assert not at.exception
    expander_labels = [exp.label for exp in at.expander]
    assert any("核对 PDF 原页高亮证据" in lbl for lbl in expander_labels)

