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


def test_result_brief_page_research_mode_shows_broker_review():
    """断链 1: research mode must also render _show_broker_review & lookback panels."""
    _, lookback = _build_sample_review_and_lookback()
    snapshot = {
        "id": "run-research-ui-001",
        "mode": "research",
        "status": "completed",
        "result_version": 1,
        "cutoff": "2026-04-30",
        "company": {"name": "华工科技", "code": "000988", "exchange": "SZSE"},
        "analysis_spec": {
            "mode": "research",
            "cutoff": "2026-04-30",
            "company": {"name": "华工科技", "code": "000988"},
        },
        "sources": {
            "doc-broker-1": {"title": "华工科技深度报告", "sha256": "c" * 64},
        },
        "findings": [],
        "broker_thesis_lookback": lookback.model_dump(mode="json"),
    }

    def _app(snap):
        from viewpoint_archive.result_brief_page import render_result_brief
        render_result_brief(snap, key_prefix="research-ui-test")

    at = AppTest.from_function(_app, args=(snapshot,)).run(timeout=20)
    assert not at.exception
    subheaders = [sh.value for sh in at.subheader]
    assert any("机构当时怎么判断" in sh for sh in subheaders)
    expander_labels = [exp.label for exp in at.expander]
    assert any("多机构一致预期汇总" in lbl for lbl in expander_labels)
    assert any("核对 PDF 原页高亮证据" in lbl for lbl in expander_labels)


def test_pdf_evidence_viewer_online_sources_fallback(tmp_path: Path):
    """断链 2: _locate_pdf_path resolves both direct sha and sidecar PDFs inside online-sources."""
    import hashlib
    import json

    class _DummyArchive:
        def __init__(self, root: Path):
            self.root = root

    root_a = tmp_path / "arch_direct"
    online_a = root_a / "online-sources"
    online_a.mkdir(parents=True)
    pdf_a = _make_pdf(tmp_path / "direct.pdf", ["合并利润表 单位：元", [["项目", "2025年度"], ["营业收入", "100"]]])
    sha_a = hashlib.sha256(pdf_a.read_bytes()).hexdigest()
    (online_a / f"{sha_a}.pdf").write_bytes(pdf_a.read_bytes())

    target_a = "evidence://doc-online-a#page=1&bbox=40.0,40.0,260.0,110.0"
    snap_a = {
        "sources": {"doc-online-a": {"title": "在线原件A", "sha256": sha_a}},
        "evidence_anchors_index": {
            target_a: {
                "document_id": "doc-online-a",
                "source_sha256": sha_a,
                "title": "在线原件A",
                "physical_page": 1,
                "exact_text": "营业收入 100",
            }
        },
    }
    prev_a = resolve_evidence_preview(target_a, snapshot=snap_a, archive=_DummyArchive(root_a), dpi=100)
    assert prev_a["pdf_available"] is True
    assert prev_a["image_bytes"].startswith(b"\x89PNG\r\n\x1a\n")
    assert "online-sources" in prev_a["pdf_path"]

    # Sidecar format: source-<suffix>.json + source-<suffix>.pdf
    root_b = tmp_path / "arch_sidecar"
    online_b = root_b / "online-sources"
    online_b.mkdir(parents=True)
    (online_b / "source-abc123.pdf").write_bytes(pdf_a.read_bytes())
    (online_b / "source-abc123.json").write_text(
        json.dumps({"sha256": sha_a, "candidate": {"id": "cand-1"}}, ensure_ascii=False),
        encoding="utf-8",
    )
    prev_b = resolve_evidence_preview(target_a, snapshot=snap_a, archive=_DummyArchive(root_b), dpi=100)
    assert prev_b["pdf_available"] is True
    assert prev_b["pdf_path"].endswith("source-abc123.pdf")


def test_attach_modern_research_layers_optional_ai_and_parent_reuse(tmp_path: Path):
    """断链 3: attach_modern_research_layers supports optional use_ai and incremental parent reuse."""
    import json

    class _StubProvider:
        model = "stub-modern-v1"

        def __init__(self):
            self.calls: list[str] = []

        def propose(self, task, payload, schema, output_dir, deadline, cancelled, **kwargs):
            self.calls.append(task)
            if task == "financial_two_year_review":
                targets = list((payload.get("valid_evidence_targets") or {}).keys())[:1]
                return {
                    "headline": "AI润色：2025年联接业务放量带动收入与现金流双增",
                    "revenue_driver_summary": "公司核心收入由联接业务和感知业务构成。",
                    "inflections": [
                        {
                            "dimension": "business_mix",
                            "title": "收入与产品结构提速",
                            "period_span": "2024FY→2025FY",
                            "direction": "improving",
                            "disclosed_fact": "2025年营业收入143.55亿元。",
                            "management_explanation": "算力中心高速光模块订单同比大幅增长。",
                            "ai_inference": "高端产品占比提升改善综合盈利质量。",
                            "cited_targets": targets,
                        }
                    ],
                    "disclosed_facts": [
                        {"topic": "营收规模", "statement": "2025年营收143.55亿元。", "cited_targets": targets}
                    ],
                    "management_explanations": [
                        {"topic": "需求驱动", "statement": "管理层归因于光模块订单增长。", "cited_targets": targets}
                    ],
                    "ai_inferences": [
                        {"topic": "后续观察", "statement": "需跟踪现金流回款转化。", "cited_targets": targets}
                    ],
                    "uncertainties": ["后续海外交付节奏仍需跟踪"],
                }
            if task == "broker_thesis_tracker":
                return {
                    "headline": "AI润色：国信证券2025年预测方向兑现，2026年持续上修",
                    "dimension_notes": ["营收与销量：2025年方向兑现"],
                    "divergence_note": "单机构跟踪，暂无横向机构分歧。",
                    "limitations": ["机构预测不代表实际业绩兑现"],
                }
            raise AssertionError(f"Unexpected task {task}")

    provider = _StubProvider()
    archive = RunArchive(tmp_path / "archive_ai", provider=provider)
    try:
        filing_2025 = _make_pdf(
            tmp_path / "2025fy_ai.pdf",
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
                "管理层讨论与分析：报告期内算力中心高速光模块订单同比大幅增长，带动联接业务收入与毛利率稳步提升。",
            ],
        )
        broker_pdf = _make_pdf(
            tmp_path / "broker_ai.pdf",
            [
                "盈利预测与估值 单位：百万元",
                [
                    ["会计年度", "2024A", "2025E", "2026E"],
                    ["营业收入(百万元)", "11709", "14500", "20500"],
                    ["归母净利润(百万元)", "1221", "1500", "2200"],
                ],
            ],
        )
        filing_2024 = _make_pdf(
            tmp_path / "2024fy_ai.pdf",
            [
                "合并利润表 单位：元",
                [
                    ["项目", "2024年度", "2023年度"],
                    ["营业收入", "11,709,000,000.00", "10,208,000,000.00"],
                    ["营业成本", "9,185,000,000.00", "8,012,000,000.00"],
                    ["归属于上市公司股东的净利润", "1,221,000,000.00", "1,007,000,000.00"],
                    ["归属于上市公司股东的扣除非经常性损益的净利润", "897,000,000.00", "823,000,000.00"],
                ],
                "合并现金流量表 单位：元",
                [
                    ["项目", "2024年度", "2023年度"],
                    ["经营活动产生的现金流量净额", "732,000,000.00", "620,000,000.00"],
                    ["购建固定资产、无形资产和其他长期资产支付的现金", "710,000,000.00", "510,000,000.00"],
                ],
            ],
        )
        doc_f24 = archive.ingest(
            filing_2024,
            DocumentMeta(
                company="华工科技",
                institution="华工科技",
                title="华工科技2024年年度报告",
                published_at=date(2025, 3, 25),
                kind="disclosure",
            ),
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
        doc_b = archive.ingest(
            broker_pdf,
            DocumentMeta(
                company="华工科技",
                institution="国信证券",
                title="华工科技深度跟踪报告",
                published_at=date(2025, 11, 3),
                kind="report",
            ),
        )
        parent_snap = {
            "id": "run-parent-ai-1",
            "mode": "comprehensive",
            "status": "completed",
            "cutoff": "2026-04-30",
            "company": {"name": "华工科技", "code": "000988", "exchange": "SZSE"},
            "analysis_spec": {
                "mode": "comprehensive",
                "cutoff": "2026-04-30",
                "company": {"name": "华工科技", "code": "000988"},
                "financial_document_ids": [doc_f24.id, doc_f.id],
                "supporting_document_ids": [],
                "report_document_ids": [doc_b.id],
                "use_ai_modern_layers": True,
            },
            "sources": {
                doc_f24.id: {"title": doc_f24.meta.title, "sha256": doc_f24.sha256, "published_at": "2025-03-25"},
                doc_f.id: {"title": doc_f.meta.title, "sha256": doc_f.sha256, "published_at": "2026-03-31"},
                doc_b.id: {"title": doc_b.meta.title, "sha256": doc_b.sha256, "published_at": "2025-11-03"},
            },
            "financial_result": {"reports": []},
        }
        docs = {doc_f24.id: doc_f24, doc_f.id: doc_f, doc_b.id: doc_b}
        attach_modern_research_layers(archive, parent_snap, docs)

        assert parent_snap["two_year_financial_review"]["generation_mode"] == "ai_synthesized"
        assert "AI润色" in parent_snap["two_year_financial_review"]["headline"]
        assert parent_snap["broker_thesis_lookback"]["generation_mode"] == "ai_synthesized"
        assert len(provider.calls) == 2

        # Save parent snapshot in SQLite with valid sha256 so child loads it via archive.read(parent_id)
        import hashlib

        with archive._db() as db:
            encoded = json.dumps(parent_snap, ensure_ascii=False, sort_keys=True)
            db.execute(
                "INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
                (parent_snap["id"], "req-parent-1", json.dumps(parent_snap["analysis_spec"]), parent_snap["id"], "completed"),
            )
            db.execute(
                "INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                (parent_snap["id"], encoded, hashlib.sha256(encoded.encode()).hexdigest()),
            )

        # Child with identical documents must reuse parent with 0 extra model calls
        child_snap = {
            **parent_snap,
            "id": "run-child-reuse-1",
            "parent": parent_snap["id"],
            "analysis_spec": {**parent_snap["analysis_spec"], "parent": parent_snap["id"]},
        }
        child_snap.pop("two_year_financial_review", None)
        child_snap.pop("broker_thesis_lookback", None)
        child_snap.pop("evidence_anchors_index", None)

        calls_before = len(provider.calls)
        attach_modern_research_layers(archive, child_snap, docs)
        assert len(provider.calls) == calls_before, "Unchanged child run must reuse parent with 0 new model calls"
        assert child_snap["two_year_financial_review"]["cached"] is True
        assert set(child_snap["two_year_financial_review"]["incremental_report"]["reused_doc_ids"]) == {doc_f24.id, doc_f.id}
        assert child_snap["broker_thesis_lookback"]["cached"] is True
    finally:
        archive.close()


def test_workflow_page_wind_catalog_import_entry(tmp_path: Path):
    """断链 4: workflow_page exposes Wind catalog import UI and merges entries into draft candidates."""
    from viewpoint_archive.workflow_page import _merge_wind_catalog_import
    from viewpoint_archive.workflow_state import DraftStore

    archive = RunArchive(tmp_path / "archive_wind")
    try:
        store = DraftStore(archive)
        company = {"name": "华工科技产业股份有限公司", "short_name": "华工科技", "code": "000988", "exchange": "SZSE"}
        key = "comprehensive:000988"
        store.save(key, material_start="2025-01-01", material_end="2026-12-31")
        csv_bytes = (
            "股票代码,标题,发布日期,机构,类型\n"
            "000988.SZ,华工科技2026年一季报点评：光模块放量,2026-04-28,国金证券,研报\n"
            "000988.SZ,华工科技2026年一季度报告,2026-04-25,华工科技,财报\n"
            "600519.SH,无关公司研报,2026-04-20,某券商,研报\n"
        ).encode("utf-8-sig")

        added, parsed_total, warnings = _merge_wind_catalog_import(
            company, store, key, csv_bytes, "wind_export.csv"
        )
        assert parsed_total == 2
        assert added == 2
        assert any("000988" in w for w in warnings)
        draft = store.read(key)
        titles = {row["title"] for row in draft.get("online_candidates", [])}
        assert "华工科技2026年一季报点评：光模块放量" in titles
        assert "华工科技2026年一季度报告" in titles
        assert "无关公司研报" not in titles
        # Re-importing the same file should not create duplicate candidates
        added_again, parsed_again, _ = _merge_wind_catalog_import(
            company, store, key, csv_bytes, "wind_export.csv"
        )
        assert parsed_again == 2
        assert added_again == 0

        # Verify _online renders the Wind import expander cleanly
        def _app(arch_root, comp):
            from pathlib import Path

            from viewpoint_archive.archive import ArchiveReader
            from viewpoint_archive.workflow_page import _online
            arch = ArchiveReader(Path(arch_root))
            _online(arch, comp, "comprehensive", "comprehensive:000988")

        at = AppTest.from_function(_app, args=(str(archive.root), company)).run(timeout=20)
        assert not at.exception
        expander_labels = [exp.label for exp in at.expander]
        assert any("Wind" in lbl for lbl in expander_labels)
    finally:
        archive.close()


def test_workflow_page_valuation_peer_options_and_online_spec_passthrough(tmp_path: Path):
    """New-analysis advanced options parse peer codes cleanly and online_analysis._normalize forwards them."""
    from viewpoint_archive.online_analysis import _normalize as normalize_online_spec
    from viewpoint_archive.workflow_page import _parse_peer_codes_input

    valid, invalid = _parse_peer_codes_input("300308.SZ, 300502，300394 300308 badcode")
    assert valid == ["300308", "300502", "300394"]
    assert invalid == ["badcode"]

    norm = normalize_online_spec({
        "request_id": "req-val-opt-1",
        "mode": "comprehensive",
        "company": {"name": "华工科技产业股份有限公司", "short_name": "华工科技", "code": "000988", "exchange": "深交所"},
        "cutoff": "2026-12-09",
        "model_provider": "codex",
        "fetch_valuation_market": True,
        "valuation_peer_codes": ["300308", "300502"],
        "use_ai_modern_layers": True,
    })
    assert norm["model_provider"] == "codex"
    assert norm["fetch_valuation_market"] is True
    assert norm["valuation_peer_codes"] == ["300308", "300502"]
    assert norm["use_ai_modern_layers"] is True

    def _app():
        from viewpoint_archive.workflow_page import _modern_layer_options

        class _MemStore:
            def __init__(self):
                self._data = {}

            def read(self, k):
                return dict(self._data.get(k, {}))

            def save(self, k, **kwargs):
                self._data.setdefault(k, {}).update(kwargs)

        store = _MemStore()
        extras, invalid_flag = _modern_layer_options("comprehensive", store, "comprehensive:000988")
        assert not invalid_flag
        assert extras["model_provider"] == "antigravity"
        assert extras["fetch_valuation_market"] is True
        assert extras["use_ai_modern_layers"] is True

    at = AppTest.from_function(_app).run(timeout=20)
    assert not at.exception
    expander_labels = [exp.label for exp in at.expander]
    assert any("历史估值联网" in lbl for lbl in expander_labels)



