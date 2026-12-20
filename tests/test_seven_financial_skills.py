"""Tests verifying real execution & honest ledger auditing for all 7 financial research skills."""
from __future__ import annotations

import io
from decimal import Decimal as D

import pdfplumber

from viewpoint_archive.financial_skills_engine import build_financial_skills_execution_report
from viewpoint_archive.industry_ir_insights import build_deterministic_industry_ir_insights
from viewpoint_archive.report_exports import export_report


def test_seven_skills_all_execute_and_render_into_research_pdf():
    ir_doc = {
        "id": "ir-1",
        "meta": {
            "company": "多氟多新材料股份有限公司",
            "institution": "多氟多新材料股份有限公司",
            "title": "2026年4月16日投资者关系活动记录表",
            "published_at": "2026-04-17",
            "kind": "disclosure",
        },
        "pages": [
            {
                "number": 2,
                "text": (
                    "1、2026年六氟磷酸锂新增产能何时投产？ "
                    "答：2026年公司计划出货6万吨左右，将择机启动新产线建设，预计6-12个月左右可投产。"
                ),
            }
        ],
    }
    insights = build_deterministic_industry_ir_insights("多氟多", [ir_doc], stock_code="002407")
    snap = {
        "id": "seven-skills-001",
        "mode": "comprehensive",
        "status": "completed",
        "result_version": 1,
        "cutoff": "2026-12-17",
        "company": {"name": "多氟多新材料股份有限公司", "short_name": "多氟多", "code": "002407", "exchange": "深交所"},
        "analysis_spec": {
            "mode": "comprehensive",
            "company": {"name": "多氟多新材料股份有限公司", "short_name": "多氟多", "code": "002407", "exchange": "深交所"},
            "cutoff": "2026-12-17",
            "financial_document_ids": ["f1"],
            "report_document_ids": ["r1"],
        },
        "sources": {
            "f1": {"title": "2026年三季度报告", "institution": "多氟多", "published_at": "2026-10-22"},
            "r1": {"title": "多氟多点评", "institution": "华安证券", "published_at": "2026-10-28"},
        },
        "two_year_financial_review": {
            "company": "多氟多",
            "stock_code": "002407",
            "periods_covered": ["2025FY", "2026Q3"],
            "evidence_depth_reached": "facts_only",
            "headline": "2026Q3 营收与盈利节奏显著变化。",
            "how_it_makes_money": {"summary": "新能源材料占收入 36.84%，贡献 60.35% 毛利。"},
            "period_metrics": [
                {
                    "period": "2026Q3",
                    "published_at": "2026-10-22",
                    "document_id": "f1",
                    "revenue_cny": "10926780793.04",
                    "cost_of_sales_cny": "8898115486.00",
                    "parent_profit_cny": "592216671.35",
                    "parent_profit_ex_nonrecurring_cny": "560000000.00",
                    "operating_cash_flow_cny": "1578078033.41",
                    "capex_cny": "786660000.00",
                    "gross_margin_pct": "18.57",
                    "segments": [{"period": "2026H1", "segment_name": "新能源材料", "revenue_cny": "2592000000", "cost_cny": "1676000000"}],
                }
            ],
            "quarterly_metrics": [
                {"period": "2026Q2", "revenue_cny": "3820339567.05", "gross_margin_pct": "16.49", "parent_profit_cny": "136332686.63"},
                {"period": "2026Q3", "revenue_cny": "3890940150.32", "gross_margin_pct": "13.16", "parent_profit_cny": "80355049.44"},
            ],
            "disclosed_facts": [],
            "management_explanations": [],
            "ai_inferences": [],
            "uncertainties": [],
        },
        "valuation_context": {
            "calculation_version": "pit-v2",
            "stock_code": "002407",
            "latest_snapshot": {
                "trade_date": "2026-12-17",
                "visible_period": "2026Q3",
                "close_price": "20.07",
                "market_cap_cny": "23891981659.83",
                "ttm_parent_profit_cny": "726946880.94",
                "pe_ttm": "32.87",
                "ttm_basis": "2025FY + 2026Q3 - 2025Q3",
            },
            "peer_comparison": {
                "target": {"company": "多氟多", "pe_ttm": "32.87"},
                "peers": [{"company": "万华化学", "pe_ttm": "11.35"}],
            },
            "scenario_cases": [
                {"label": "当前基准", "earnings_growth_pct": "0", "target_pe": "32.87", "implied_price": "20.07", "upside_downside_pct": "0", "assumption_note": "基准"}
            ],
        },
        "broker_thesis_lookback": {
            "company": "多氟多",
            "scope_audit": {"input_count": 1, "other_count": 0, "uncertain_count": 0, "duplicate_count": 0, "assessed_count": 0, "pending_count": 1},
            "verification_pairs": [
                {
                    "pair_id": "p1",
                    "dimension": "profitability_margin",
                    "dimension_label": "盈利能力",
                    "status": "pending_observation",
                    "status_label": "仍待观察",
                    "verdict_detail": "待年报验证",
                    "left_claim": {
                        "claim_id": "c1",
                        "institution": "华安证券",
                        "published_at": "2026-10-28",
                        "document_id": "r1",
                        "target_period": "2026FY",
                        "metric": "归母净利润",
                        "measure": "amount_cny",
                        "nature": "forecast",
                        "predicted_value": "732000000",
                        "statement": "预计2026年归母净利润7.32亿元",
                        "quote_text": "预计2026年归母净利润7.32亿元",
                    },
                }
            ],
        },
        "industry_ir_insights": insights.model_dump(mode="json"),
        "findings": [],
        "errors": [],
    }

    report = build_financial_skills_execution_report(snap)
    assert report.executed_count == 7 and report.total_skills == 7
    assert report.three_statement_audit is not None
    chk = report.three_statement_audit.period_checks[0]
    assert chk.gm_tie_out == "一致"
    assert D(chk.ocf_to_ni_ratio.rstrip("x")) > D("2.5")
    assert report.earnings_preview is not None
    assert "1.35亿" in report.earnings_preview.baseline_hurdle
    assert "1.40亿" in report.earnings_preview.broker_implied_hurdle
    assert len(report.catalyst_calendar) >= 3

    pdf_bytes = export_report(snap, "pdf", profile="research")
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as doc:
        txt = "\n".join(p.extract_text() or "" for p in doc.pages)
    assert "7 大金融投研技能真实执行审计（已完整激活 7/7 项）" in txt
    assert "三表联动勾稽与盈利质量体检（3-statement-model）" in txt
    assert "下一季度业绩前瞻框架" in txt
    assert "未来 1-2 季核心催化事件日历（catalyst-calendar）" in txt


def test_skills_ledger_honestly_marks_missing_skills_as_skipped():
    report = build_financial_skills_execution_report({"id": "empty", "sources": {}, "findings": []})
    assert report.executed_count == 0
    assert all(rec.status == "skipped" for rec in report.skill_ledger)


def test_eastmoney_peer_snapshots_use_real_exchange_trade_date(monkeypatch):
    """周末/休市/盘前拉取东财同行快照时必须使用真实交易日 f297/f124，避免同日 PIT 误剔除导致 comps-analysis 失活。"""
    from decimal import Decimal as D

    from viewpoint_archive import valuation_context as vc

    fake_rows = {
        "002709": {
            "f12": "002709",
            "f14": "天赐材料",
            "f20": 45000000000,
            "f23": 3.5,
            "f37": 9.8,
            "f41": 12.1,
            "f46": 18.5,
            "f49": 21.4,
            "f115": 28.6,
            "f297": 20261218,
            "f124": 1797579276,
        },
        "002409": {
            "f12": "002409",
            "f14": "雅克科技",
            "f20": 32000000000,
            "f23": 4.1,
            "f37": 13.2,
            "f41": 24.0,
            "f46": 29.0,
            "f49": 31.2,
            "f115": 35.4,
            "f124": 1797579285,
        },
    }
    monkeypatch.setattr(vc, "_eastmoney_batch_quotes", lambda secids, timeout=12.0: fake_rows)
    snaps, warns = vc.fetch_eastmoney_peer_snapshots(["002709", "002409"])
    assert not warns
    assert len(snaps) == 2
    assert all(p.as_of_date == "2026-12-18" for p in snaps)

    target = vc.PeerValuationSnapshot(
        company="多氟多",
        stock_code="002407",
        as_of_date="2026-12-18",
        market_cap_cny=D("23800000000"),
        pe_ttm=D("32.87"),
        pb=D("2.75"),
    )
    comp = vc.build_peer_comparison(target, snaps)
    assert len(comp.peers) == 2

