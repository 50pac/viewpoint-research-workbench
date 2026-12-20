"""Tests for CNINFO IR Q&A + strictly isolated industry trend extraction and research PDF profile."""
from __future__ import annotations

import io
from pathlib import Path

import pdfplumber

from viewpoint_archive.industry_ir_insights import (
    IndustryIrInsightsGenerator,
    build_deterministic_industry_ir_insights,
)
from viewpoint_archive.report_exports import export_report


def test_ir_qa_and_industry_snippets_isolate_other_company_forecasts():
    ir_doc = {
        "id": "ir-001",
        "meta": {
            "company": "多氟多新材料股份有限公司",
            "institution": "多氟多新材料股份有限公司",
            "title": "2026年6月25日投资者关系活动记录表",
            "published_at": "2026-06-26",
            "kind": "disclosure",
        },
        "pages": [
            {
                "number": 1,
                "text": (
                    "1、目前六氟磷酸锂市场供需高景气度核心驱动因素是什么？ "
                    "答：本轮六氟磷酸锂涨价始于去年9月底，下游动力电池单车带电量提升叠加储能需求高增长。"
                ),
            },
            {
                "number": 2,
                "text": (
                    "2、电子级氢氟酸目前的产能与价格走势如何？ "
                    "答：公司半导体级氢氟酸现有产能4万吨，利用率维持在较高水平，目前市场价格上涨约20%-30%。"
                ),
            },
        ],
    }
    ind_doc = {
        "id": "ind-001",
        "meta": {
            "company": "多氟多新材料股份有限公司",
            "institution": "中银证券",
            "title": "〔行业研报〕化工行业周报：三代制冷剂集体提价，硫磺价格回落",
            "published_at": "2026-12-15",
            "kind": "report",
        },
        "pages": [
            {
                "number": 1,
                "text": (
                    "本周申万基础化工指数上涨2.55%，主流三代制冷剂大厂集体提价，六氟磷酸锂供需维持紧平衡，上游硫磺价格持续回落。"
                    "预计2026-2028年归母净利润分别为12.52/15.56/18.93亿元，维持买入评级，对应PE分别为54.7/44.0/36.2倍。"
                    "雅克科技(002409)韩国先科实现营收8.62亿元，净利润1.78亿元。"
                ),
            }
        ],
    }
    report = build_deterministic_industry_ir_insights("多氟多", [ir_doc, ind_doc], stock_code="002407")
    assert report.ir_doc_count == 1
    assert report.industry_doc_count == 1
    assert len(report.ir_qa_highlights) == 2
    assert "4万吨" in report.ir_qa_highlights[1].management_answer
    assert "P2" in report.ir_qa_highlights[1].source_label
    assert len(report.industry_trends) == 1
    ind_text = " ".join(t.trend_summary for t in report.industry_trends)
    assert "制冷剂" in ind_text
    # Strictly no cross-company earnings forecast or other-ticker leakage
    assert "12.52" not in ind_text
    assert "韩国先科" not in ind_text
    assert "002409" not in ind_text


def test_research_pdf_profile_renders_toc_ch1_to_ch5_without_note_bloat(tmp_path: Path):
    ir_doc = {
        "id": "ir-001",
        "meta": {
            "company": "多氟多新材料股份有限公司",
            "institution": "多氟多新材料股份有限公司",
            "title": "2026年6月25日投资者关系活动记录表",
            "published_at": "2026-06-26",
            "kind": "disclosure",
        },
        "pages": [
            {
                "number": 1,
                "text": (
                    "1、电子级氢氟酸产能情况如何？ "
                    "答：公司半导体级氢氟酸现有产能4万吨，产能利用率处于较高水平，价格上涨约20%-30%。"
                ),
            }
        ],
    }
    insights = IndustryIrInsightsGenerator().generate("多氟多", [ir_doc], stock_code="002407", use_ai=False)
    snap = {
        "id": "res-pdf-001",
        "mode": "comprehensive",
        "status": "completed",
        "result_version": 1,
        "cutoff": "2026-12-17",
        "company": {"name": "多氟多新材料股份有限公司", "short_name": "多氟多", "code": "002407", "exchange": "深交所"},
        "analysis_spec": {
            "mode": "comprehensive",
            "company": {"name": "多氟多新材料股份有限公司", "short_name": "多氟多", "code": "002407", "exchange": "深交所"},
            "cutoff": "2026-12-17",
            "financial_document_ids": [],
            "report_document_ids": [],
        },
        "sources": {
            "ir-001": {
                "title": "2026年6月25日投资者关系活动记录表",
                "institution": "多氟多",
                "published_at": "2026-06-26",
                "source_url": "https://static.cninfo.com.cn/example.pdf",
            }
        },
        "two_year_financial_review": {
            "company": "多氟多",
            "stock_code": "002407",
            "periods_covered": ["2025FY", "2026Q3"],
            "evidence_depth_reached": "facts_only",
            "headline": "2026Q3 营收与盈利节奏显著变化。",
            "how_it_makes_money": {"summary": "核心盈利主线为新能源材料。"},
            "disclosed_facts": [{"topic": "规模", "statement": "2026Q3累计营收109.27亿元。", "evidence_labels": ["2026三季报 P2"]}],
            "management_explanations": [],
            "ai_inferences": [],
            "uncertainties": ["需跟踪六氟磷酸锂售价与单吨加工费变化。"],
        },
        "industry_ir_insights": insights.model_dump(mode="json"),
        "findings": [],
        "errors": [],
    }
    pdf_bytes = export_report(snap, "pdf", profile="research")
    assert pdf_bytes.startswith(b"%PDF")
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as doc:
        assert len(doc.pages) <= 12
        full_text = "\n".join(p.extract_text() or "" for p in doc.pages)
    assert "阅读导航与分析口径" in full_text
    assert "行业景气趋势与管理层调研核心问答" in full_text
    assert "核心逻辑、关键风险与下季跟踪清单" in full_text
    assert "4万吨" in full_text
    assert "附录 B" not in full_text
    assert "附录 C" not in full_text
