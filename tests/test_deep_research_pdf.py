"""Tests for unified Deep Research PDF report (with vector valuation charts & live valuation overlay)."""
from __future__ import annotations

import io
from decimal import Decimal

import pdfplumber
from streamlit.testing.v1 import AppTest

from viewpoint_archive.report_exports import export_report
from viewpoint_archive.report_pdf_template import (
    _return_decomp_bar_drawing,
    _valuation_history_chart_drawing,
)
from viewpoint_archive.valuation_context import (
    DailyMarketPoint,
    PeerValuationSnapshot,
    PointInTimeFinancialRecord,
    build_deterministic_valuation_context,
)


def _sample_valuation_dict() -> dict:
    financials = [
        PointInTimeFinancialRecord(
            period="2024FY",
            published_at="2025-03-25",
            revenue_cny=Decimal("11709000000"),
            parent_profit_cny=Decimal("1221000000"),
            shareholders_equity_cny=Decimal("10000000000"),
            total_shares=Decimal("1005502707"),
            gross_margin_pct=Decimal("21.5"),
        ),
        PointInTimeFinancialRecord(
            period="2025FY",
            published_at="2026-03-25",
            revenue_cny=Decimal("14355000000"),
            parent_profit_cny=Decimal("1471000000"),
            shareholders_equity_cny=Decimal("11200000000"),
            total_shares=Decimal("1005502707"),
            gross_margin_pct=Decimal("22.8"),
        ),
    ]
    market = [
        DailyMarketPoint(trade_date="2025-04-01", close_price=Decimal("32.0"), total_shares=Decimal("1005502707")),
        DailyMarketPoint(trade_date="2025-07-01", close_price=Decimal("36.5"), total_shares=Decimal("1005502707")),
        DailyMarketPoint(trade_date="2025-10-08", close_price=Decimal("41.0"), total_shares=Decimal("1005502707")),
        DailyMarketPoint(trade_date="2026-01-05", close_price=Decimal("46.0"), total_shares=Decimal("1005502707")),
        DailyMarketPoint(trade_date="2026-03-26", close_price=Decimal("52.0"), total_shares=Decimal("1005502707")),
        DailyMarketPoint(trade_date="2026-06-01", close_price=Decimal("56.0"), total_shares=Decimal("1005502707")),
    ]
    peers = [
        PeerValuationSnapshot(
            company="中际旭创",
            stock_code="300308",
            pe_ttm=Decimal("30.0"),
            pb=Decimal("4.8"),
            revenue_growth_pct=Decimal("25.0"),
            roe_pct=Decimal("16.0"),
            gross_margin_pct=Decimal("32.0"),
        ),
    ]
    report = build_deterministic_valuation_context(
        "华工科技",
        financials,
        market,
        stock_code="000988",
        peers=peers,
        consensus_profit_cny=Decimal("1800000000"),
        consensus_label="2026E 一致预期",
    )
    return report.model_dump(mode="json")


def test_vector_valuation_charts_and_complete_deep_research_pdf():
    val_dict = _sample_valuation_dict()
    curve = _valuation_history_chart_drawing(val_dict)
    assert curve is not None and curve.width > 300 and curve.height > 120
    bar = _return_decomp_bar_drawing(val_dict["return_decomposition"])
    assert bar is not None and bar.width > 300

    snapshot = {
        "id": "deep-pdf-run-001",
        "mode": "comprehensive",
        "status": "completed",
        "result_version": 1,
        "cutoff": "2026-06-01",
        "company": {"name": "华工科技产业股份有限公司", "short_name": "华工科技", "code": "000988", "exchange": "深交所"},
        "analysis_spec": {
            "mode": "comprehensive",
            "company": {"name": "华工科技产业股份有限公司", "short_name": "华工科技", "code": "000988", "exchange": "深交所"},
            "cutoff": "2026-06-01",
            "financial_document_ids": [],
            "report_document_ids": [],
        },
        "sources": {},
        "two_year_financial_review": {
            "company": "华工科技",
            "stock_code": "000988",
            "periods_covered": ["2024FY", "2025FY"],
            "evidence_depth_reached": "full_three_layers",
            "headline": "两年内联接业务光模块放量带动营收与归母净利润双增长。",
            "how_it_makes_money": {"summary": "核心盈利来自高速光联接与传感器业务。"},
            "disclosed_facts": [{"topic": "收入增长", "statement": "2025年营业收入143.55亿元，同比增长22.6%。", "evidence_labels": ["2025年报 P12"]}],
            "management_explanations": [],
            "ai_inferences": [],
            "uncertainties": ["海外算力需求节奏仍待跟踪。"],
        },
        "broker_thesis_lookback": {
            "company": "华工科技",
            "headline": "机构对光联接放量方向判断基本兑现，盈利预测节奏略偏乐观。",
            "verification_pairs": [
                {
                    "pair_id": issuer, "dimension": "profitability_margin", "dimension_label": "盈利能力",
                    "status": "pending_observation", "status_label": "待观察", "verdict_detail": "年度尚未结束",
                    "left_claim": {
                        "claim_id": issuer, "institution": issuer, "published_at": "2026-04-01",
                        "document_id": issuer, "title": "华工科技 000988 年报点评",
                        "target_period": "2026FY", "metric": "归母净利润", "measure": "amount_cny",
                        "dimension": "profitability_margin", "predicted_value": "1800000000",
                        "statement": "预计全年归母净利润18亿元", "quote_text": "华工科技预计2026年归母净利润18亿元",
                    },
                } for issuer in ("机构甲", "机构乙")
            ],
            "consensus_estimates": [{"target_period": "2026FY", "metric": "归母净利润", "institution_count": 3, "summary": "中位数18.00亿元"}],
            "shared_risk_factors": ["下游云厂商资本开支不及预期"],
        },
        "valuation_context": val_dict,
        "findings": [],
        "errors": [],
    }
    pdf_bytes = export_report(snapshot, "pdf", profile="full")
    assert pdf_bytes.startswith(b"%PDF")
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as doc:
        full_text = "\n".join(page.extract_text() or "" for page in doc.pages)
    assert "完整深度研究报告" in full_text
    assert "深度研究总研判" in full_text
    assert "第 1 章" in full_text and "两年经营复盘" in full_text
    assert "第 2 章" in full_text and "两年历史估值拆解与同行对标" in full_text
    assert "第 3 章" in full_text and "多机构观点追踪" in full_text
    assert "历史曲线" in full_text
    assert "区间总市值变动拆解" in full_text
    assert "中际旭创" in full_text
    assert "情景假设与估值敏感性参考" in full_text


def test_report_center_one_click_deep_pdf_includes_live_valuation_overlay():
    from viewpoint_archive.report_center import _CACHE_KEY

    val_dict = _sample_valuation_dict()
    base_snapshot = {
        "id": "live-val-run-001",
        "mode": "financial",
        "status": "completed",
        "result_version": 1,
        "cutoff": "2026-06-01",
        "company": {"name": "华工科技", "code": "000988", "exchange": "深交所"},
        "analysis_spec": {
            "mode": "financial",
            "company": {"name": "华工科技", "code": "000988", "exchange": "深交所"},
            "cutoff": "2026-06-01",
            "financial_document_ids": [],
            "report_document_ids": [],
        },
        "sources": {},
        "findings": [],
        "errors": [],
    }

    class _FakeArchive:
        def export_snapshot(self, run_id):
            assert run_id == "live-val-run-001"
            return dict(base_snapshot)

    def _page(arch, snap, live_val):
        import streamlit as st

        from viewpoint_archive.report_center import render_report_center

        st.session_state["live-val-run-001-valuation-live"] = live_val
        render_report_center(arch, snap, key_prefix="deep-test")

    at = AppTest.from_function(_page, args=(_FakeArchive(), base_snapshot, val_dict)).run(timeout=30)
    assert not at.exception and not at.error
    btn = next(b for b in at.button if "一键生成完整深度研究报告 PDF" in b.label)
    btn.click().run(timeout=30)
    assert not at.exception and not at.error
    downloads = at.get("download_button")
    assert any("完整深度研究报告 PDF" in d.label for d in downloads)
    cache = at.session_state[_CACHE_KEY]
    pdf_record = next(rec for k, rec in cache.items() if k.endswith("-oneclick-generated-pdf"))
    with pdfplumber.open(io.BytesIO(pdf_record["data"])) as doc:
        text = "\n".join(page.extract_text() or "" for page in doc.pages)
    assert "中际旭创" in text
    assert "历史曲线" in text
    # Archived snapshot must remain untouched
    assert "valuation_context" not in base_snapshot
