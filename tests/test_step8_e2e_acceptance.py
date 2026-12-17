"""Step 8: Multi-company end-to-end acceptance tests (3 archetypes, Step 3->7, incremental reuse, exports & UI)."""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pdfplumber
import pytest
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from streamlit.testing.v1 import AppTest

from viewpoint_archive.analysis_workflow import attach_modern_research_layers
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.report_exports import (
    export_report_docx,
    export_report_html,
    export_report_pdf,
)
from viewpoint_archive.valuation_context import DailyMarketPoint, PeerValuationSnapshot


def _cn_font() -> str:
    name = "STSong-Light"
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(name))
    return name


def _make_pdf(path: Path, blocks: list[object]) -> Path:
    font = _cn_font()
    style = ParagraphStyle("cn", fontName=font, fontSize=10, leading=14)
    doc = SimpleDocTemplate(str(path), pagesize=A4)
    story = []
    for block in blocks:
        if isinstance(block, str):
            story.append(Paragraph(block, style))
            story.append(Spacer(1, 6))
        elif isinstance(block, list):
            tbl = Table(block)
            tbl.setStyle(TableStyle([
                ("FONTNAME", (0, 0), (-1, -1), font),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]))
            story.append(tbl)
            story.append(Spacer(1, 8))
    doc.build(story)
    return path


def _save_snapshot_in_sqlite(archive: RunArchive, snap: dict, req_id: str) -> None:
    encoded = json.dumps(snap, ensure_ascii=False, sort_keys=True)
    with archive._db() as db:
        db.execute(
            "INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
            (snap["id"], req_id, json.dumps(snap["analysis_spec"], ensure_ascii=False), snap["id"], "completed"),
        )
        db.execute(
            "INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
            (snap["id"], encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest()),
        )


@pytest.mark.parametrize(
    "case",
    [
        {
            "company": "华工科技",
            "code": "000988",
            "exchange": "SZSE",
            "seg_a": "光电器件系列产品",
            "seg_b": "激光加工装备",
            "rev_24": "11,709,000,000.00",
            "rev_25": "14,355,000,000.00",
            "prof_24": "1,221,000,000.00",
            "prof_25": "1,471,000,000.00",
            "eq_24": "10,100,000,000.00",
            "eq_25": "11,500,000,000.00",
            "expected_decomp_metric": "pe_ttm",
        },
        {
            "company": "海尔智家",
            "code": "600690",
            "exchange": "SSE",
            "seg_a": "电冰箱",
            "seg_b": "洗衣机",
            "rev_24": "285,981,000,000.00",
            "rev_25": "302,340,000,000.00",
            "prof_24": "18,741,000,000.00",
            "prof_25": "19,552,000,000.00",
            "eq_24": "111,200,000,000.00",
            "eq_25": "120,400,000,000.00",
            "expected_decomp_metric": "pe_ttm",
        },
        {
            "company": "周期反转科技",
            "code": "300999",
            "exchange": "SZSE",
            "seg_a": "特种材料",
            "seg_b": "储能电芯",
            "rev_24": "5,000,000,000.00",
            "rev_25": "7,500,000,000.00",
            "prof_24": "-320,000,000.00",
            "prof_25": "280,000,000.00",
            "eq_24": "4,200,000,000.00",
            "eq_25": "4,500,000,000.00",
            "expected_decomp_metric": "ps_ttm",
        },
    ],
)
def test_step8_multi_company_e2e_no_hardcoding_and_exports(tmp_path: Path, case: dict):
    """Verify full Step 3->5->6->7 pipeline + incremental +1 quarter reuse + PDF/HTML/DOCX exports across 3 distinct archetypes."""
    archive = RunArchive(tmp_path / f"arch_{case['code']}")
    try:
        p_24 = _make_pdf(
            tmp_path / f"{case['code']}_2024fy.pdf",
            [
                "合并利润表 单位：元",
                [
                    ["项目", "2024年度", "2023年度"],
                    ["营业收入", case["rev_24"], case["rev_24"]],
                    ["归属于上市公司股东的净利润", case["prof_24"], case["prof_24"]],
                ],
                "合并资产负债表 单位：元",
                [
                    ["项目", "2024年12月31日", "2023年12月31日"],
                    ["股本", "1,000,000,000.00", "1,000,000,000.00"],
                    ["归属于母公司所有者权益合计", case["eq_24"], case["eq_24"]],
                ],
                "分产品情况 单位：元",
                [
                    ["分产品", "营业收入", "营业成本", "毛利率"],
                    [case["seg_a"], "3,000,000,000.00", "2,100,000,000.00", "30.00%"],
                    [case["seg_b"], "1,500,000,000.00", "1,125,000,000.00", "25.00%"],
                ],
            ],
        )
        p_25 = _make_pdf(
            tmp_path / f"{case['code']}_2025fy.pdf",
            [
                "合并利润表 单位：元",
                [
                    ["项目", "2025年度", "2024年度"],
                    ["营业收入", case["rev_25"], case["rev_24"]],
                    ["归属于上市公司股东的净利润", case["prof_25"], case["prof_24"]],
                ],
                "合并资产负债表 单位：元",
                [
                    ["项目", "2025年12月31日", "2024年12月31日"],
                    ["股本", "1,000,000,000.00", "1,000,000,000.00"],
                    ["归属于母公司所有者权益合计", case["eq_25"], case["eq_24"]],
                ],
                "分产品情况 单位：元",
                [
                    ["分产品", "营业收入", "营业成本", "毛利率"],
                    [case["seg_a"], "4,500,000,000.00", "3,060,000,000.00", "32.00%"],
                    [case["seg_b"], "2,000,000,000.00", "1,480,000,000.00", "26.00%"],
                ],
                f"管理层讨论与分析：报告期内{case['seg_a']}客户需求放量，推动整体收入规模与毛利同步提升。",
            ],
        )
        p_broker = _make_pdf(
            tmp_path / f"{case['code']}_broker.pdf",
            [
                "盈利预测与估值 单位：百万元",
                [
                    ["会计年度", "2024A", "2025E", "2026E"],
                    ["营业收入(百万元)", "10000", "14500", "18000"],
                    ["归母净利润(百万元)", "1000", "1500", "2000"],
                ],
                "风险提示：下游需求波动风险；原材料价格上行风险。",
            ],
        )

        doc_24 = archive.ingest(
            p_24,
            DocumentMeta(
                company=case["company"], institution=case["company"],
                title=f"{case['company']}2024年年度报告", published_at=date(2025, 3, 28), kind="disclosure",
            ),
        )
        doc_25 = archive.ingest(
            p_25,
            DocumentMeta(
                company=case["company"], institution=case["company"],
                title=f"{case['company']}2025年年度报告", published_at=date(2026, 3, 28), kind="disclosure",
            ),
        )
        doc_b = archive.ingest(
            p_broker,
            DocumentMeta(
                company=case["company"], institution="国信证券",
                title=f"{case['company']}深度跟踪报告", published_at=date(2025, 11, 10), kind="report",
            ),
        )

        market_points = [
            DailyMarketPoint(trade_date="2025-03-28", close_price=Decimal("20.00"), total_shares=Decimal("1000000000"), source="测试行情").model_dump(mode="json"),
            DailyMarketPoint(trade_date="2025-11-10", close_price=Decimal("26.00"), total_shares=Decimal("1000000000"), source="测试行情").model_dump(mode="json"),
            DailyMarketPoint(trade_date="2026-03-28", close_price=Decimal("32.00"), total_shares=Decimal("1000000000"), source="测试行情").model_dump(mode="json"),
            DailyMarketPoint(trade_date="2026-04-30", close_price=Decimal("34.00"), total_shares=Decimal("1000000000"), source="测试行情").model_dump(mode="json"),
        ]
        peers = [
            PeerValuationSnapshot(
                company="同行代表A", stock_code="000001", pe_ttm=Decimal("22.00"), pb=Decimal("2.80"),
                ps_ttm=Decimal("2.50"), revenue_growth_pct=Decimal("12.00"), roe_pct=Decimal("13.00"),
                gross_margin_pct=Decimal("28.00"), source="测试同行",
            ).model_dump(mode="json"),
        ]

        # 1. Parent run (2024FY only)
        parent_snap = {
            "id": f"run-parent-{case['code']}",
            "mode": "comprehensive",
            "status": "completed",
            "result_version": 1,
            "cutoff": "2026-04-30",
            "company": {"name": case["company"], "short_name": case["company"], "code": case["code"], "exchange": case["exchange"]},
            "analysis_spec": {
                "mode": "comprehensive",
                "cutoff": "2026-04-30",
                "company": {"name": case["company"], "code": case["code"]},
                "financial_document_ids": [doc_24.id],
                "supporting_document_ids": [],
                "report_document_ids": [doc_b.id],
            },
            "sources": {
                doc_24.id: {"title": doc_24.meta.title, "sha256": doc_24.sha256, "published_at": "2025-03-28"},
                doc_b.id: {"title": doc_b.meta.title, "sha256": doc_b.sha256, "published_at": "2025-11-10"},
            },
            "financial_result": {"reports": []},
            "findings": [],
        }
        attach_modern_research_layers(archive, parent_snap, {doc_24.id: doc_24, doc_b.id: doc_b}, use_ai=False)
        _save_snapshot_in_sqlite(archive, parent_snap, f"req-parent-{case['code']}")

        # 2. Child run (+2025FY incremental update + Step 7 valuation)
        child_snap = {
            "id": f"run-child-{case['code']}",
            "mode": "comprehensive",
            "status": "completed",
            "result_version": 2,
            "parent": parent_snap["id"],
            "cutoff": "2026-04-30",
            "company": parent_snap["company"],
            "analysis_spec": {
                **parent_snap["analysis_spec"],
                "parent": parent_snap["id"],
                "financial_document_ids": [doc_24.id, doc_25.id],
            },
            "sources": {
                **parent_snap["sources"],
                doc_25.id: {"title": doc_25.meta.title, "sha256": doc_25.sha256, "published_at": "2026-03-28"},
            },
            "financial_result": {"reports": []},
            "findings": [],
            "valuation_market_points": market_points,
            "valuation_peer_snapshots": peers,
        }
        attach_modern_research_layers(
            archive, child_snap, {doc_24.id: doc_24, doc_25.id: doc_25, doc_b.id: doc_b}, use_ai=False
        )

        # Verify Step 3, Step 4 incremental reuse, Step 5 dynamic business driver, Step 6 lookback, Step 7 valuation
        assert child_snap.get("evidence_anchors_index")
        rev = child_snap["two_year_financial_review"]
        assert set(rev["periods_covered"]) == {"2024FY", "2025FY"}
        assert case["seg_a"] in rev["how_it_makes_money"]["summary"]
        assert rev["incremental_report"] is not None
        assert doc_24.id in (rev["incremental_report"]["plan"]["reused_doc_ids"])
        assert doc_25.id in (rev["incremental_report"]["plan"]["new_or_changed_doc_ids"])

        lb = child_snap["broker_thesis_lookback"]
        assert lb["verification_pairs"]
        assert lb["shared_risk_factors"]

        val = child_snap["valuation_context"]
        assert val["data_status"] == "complete"
        assert val["return_decomposition"]["metric_used"] == case["expected_decomp_metric"]
        assert val["peer_comparison"] is not None

        # Verify PDF, HTML, DOCX exports all render all 3 modern layers without error
        pdf_b = export_report_pdf(child_snap, profile="reading")
        assert pdf_b.startswith(b"%PDF-")
        with pdfplumber.open(io.BytesIO(pdf_b)) as pdf:
            txt = "\n".join(p.extract_text() or "" for p in pdf.pages)
        assert case["seg_a"] in txt
        assert "两年历史估值拆解与同行对标" in txt
        assert "国信证券" in txt

        html_t = export_report_html(child_snap, profile="reading").decode("utf-8")
        assert case["seg_a"] in html_t and "两年历史估值拆解与同行对标" in html_t and "国信证券" in html_t

        docx_b = export_report_docx(child_snap, profile="reading")
        with zipfile.ZipFile(io.BytesIO(docx_b)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8")
        assert case["seg_a"] in xml and "两年历史估值拆解与同行对标" in xml and "国信证券" in xml

        # Verify Streamlit result brief page renders cleanly for the first archetype (keep test fast)
        if case["code"] == "000988":
            def _app(snap):
                from viewpoint_archive.result_brief_page import render_result_brief

                render_result_brief(snap, key_prefix="step8-ui")

            at = AppTest.from_function(_app, args=(child_snap,)).run(timeout=20)
            assert not at.exception
            subheaders = [sh.value for sh in at.subheader]
            assert any("两年经营复盘" in s for s in subheaders)
            assert any("两年历史估值拆解" in s for s in subheaders)
            assert any("机构当时怎么判断" in s for s in subheaders)
    finally:
        archive.close()
