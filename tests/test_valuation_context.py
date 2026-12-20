"""Comprehensive tests for Step 7: Point-in-time valuation, return decomposition, peer comps & exports."""
from __future__ import annotations

import io
import zipfile
from decimal import Decimal
from pathlib import Path

import pdfplumber
from streamlit.testing.v1 import AppTest

from viewpoint_archive.analysis_workflow import attach_modern_research_layers
from viewpoint_archive.model_optimization import ModelCallCacheStore
from viewpoint_archive.report_exports import (
    export_report_docx,
    export_report_html,
    export_report_pdf,
)
from viewpoint_archive.valuation_context import (
    DailyMarketPoint,
    PeerValuationSnapshot,
    PointInTimeFinancialRecord,
    ValuationContextGenerator,
    build_deterministic_valuation_context,
    compute_pit_valuation_series,
    decompose_valuation_return,
    parse_market_history_csv,
)


def _sample_pit_financials() -> list[PointInTimeFinancialRecord]:
    return [
        PointInTimeFinancialRecord(
            period="2024FY",
            published_at="2025-03-25",
            document_id="doc-2024fy",
            revenue_cny=Decimal("11709000000"),
            parent_profit_cny=Decimal("1200000000"),
            parent_profit_ex_nonrecurring_cny=Decimal("900000000"),
            operating_cash_flow_cny=Decimal("1000000000"),
            capex_cny=Decimal("600000000"),
            shareholders_equity_cny=Decimal("10000000000"),
            total_debt_cny=Decimal("2000000000"),
            cash_and_equivalents_cny=Decimal("3000000000"),
            total_shares=Decimal("1000000000"),
            gross_margin_pct=Decimal("21.50"),
        ),
        PointInTimeFinancialRecord(
            period="2025H1",
            published_at="2025-08-20",
            document_id="doc-2025h1",
            revenue_cny=Decimal("6500000000"),
            parent_profit_cny=Decimal("700000000"),
            operating_cash_flow_cny=Decimal("600000000"),
            capex_cny=Decimal("300000000"),
            shareholders_equity_cny=Decimal("10500000000"),
            total_shares=Decimal("1000000000"),
            gross_margin_pct=Decimal("21.80"),
        ),
        PointInTimeFinancialRecord(
            period="2025FY",
            published_at="2026-03-31",
            document_id="doc-2025fy",
            revenue_cny=Decimal("14355000000"),
            parent_profit_cny=Decimal("1500000000"),
            parent_profit_ex_nonrecurring_cny=Decimal("1200000000"),
            operating_cash_flow_cny=Decimal("1400000000"),
            capex_cny=Decimal("800000000"),
            shareholders_equity_cny=Decimal("11500000000"),
            total_debt_cny=Decimal("2200000000"),
            cash_and_equivalents_cny=Decimal("3500000000"),
            total_shares=Decimal("1000000000"),
            gross_margin_pct=Decimal("22.10"),
        ),
        PointInTimeFinancialRecord(
            period="2026H1",
            published_at="2026-08-27",
            document_id="doc-2026h1",
            revenue_cny=Decimal("8000000000"),
            parent_profit_cny=Decimal("900000000"),
            operating_cash_flow_cny=Decimal("800000000"),
            capex_cny=Decimal("400000000"),
            shareholders_equity_cny=Decimal("12200000000"),
            total_debt_cny=Decimal("2100000000"),
            cash_and_equivalents_cny=Decimal("3600000000"),
            total_shares=Decimal("1000000000"),
            gross_margin_pct=Decimal("22.40"),
        ),
    ]


def _sample_market_points() -> list[DailyMarketPoint]:
    return [
        DailyMarketPoint(trade_date="2025-03-24", close_price=Decimal("24.00"), total_shares=Decimal("1000000000"), source="测试行情"),
        DailyMarketPoint(trade_date="2025-03-25", close_price=Decimal("24.00"), total_shares=Decimal("1000000000"), source="测试行情"),
        DailyMarketPoint(trade_date="2025-08-20", close_price=Decimal("30.00"), total_shares=Decimal("1000000000"), source="测试行情"),
        DailyMarketPoint(trade_date="2026-03-30", close_price=Decimal("36.00"), total_shares=Decimal("1000000000"), source="测试行情"),
        DailyMarketPoint(trade_date="2026-03-31", close_price=Decimal("36.00"), total_shares=Decimal("1000000000"), source="测试行情"),
        DailyMarketPoint(trade_date="2026-08-26", close_price=Decimal("45.00"), total_shares=Decimal("1000000000"), source="测试行情"),
        DailyMarketPoint(trade_date="2026-08-27", close_price=Decimal("45.00"), total_shares=Decimal("1000000000"), source="测试行情"),
        DailyMarketPoint(trade_date="2026-10-15", close_price=Decimal("51.00"), total_shares=Decimal("1000000000"), source="测试行情"),
    ]


def _sample_peers() -> list[PeerValuationSnapshot]:
    return [
        PeerValuationSnapshot(
            company="可比同行A",
            stock_code="300308",
            pe_ttm=Decimal("25.00"),
            pb=Decimal("3.80"),
            ps_ttm=Decimal("3.10"),
            revenue_growth_pct=Decimal("15.00"),
            roe_pct=Decimal("12.00"),
            gross_margin_pct=Decimal("24.00"),
            source="测试同行",
        ),
        PeerValuationSnapshot(
            company="可比同行B",
            stock_code="300502",
            pe_ttm=Decimal("29.00"),
            pb=Decimal("4.20"),
            ps_ttm=Decimal("3.50"),
            revenue_growth_pct=Decimal("19.00"),
            roe_pct=Decimal("14.00"),
            gross_margin_pct=Decimal("26.00"),
            source="测试同行",
        ),
    ]


def test_point_in_time_zero_lookahead_and_exact_ttm():
    """Strict PIT: filings never leak before published_at; interim TTM = Cum(Y) + FY(Y-1) - Cum(Y-1)."""
    series, markers, _ = compute_pit_valuation_series(_sample_market_points(), _sample_pit_financials())
    by_date = {pt.trade_date: pt for pt in series}

    # 2025-03-24 is 1 day BEFORE 2024FY disclosure (2025-03-25) -> zero filings visible
    assert by_date["2025-03-24"].visible_period == ""
    assert by_date["2025-03-24"].pe_ttm is None

    # 2025-03-25: 2024FY visible -> MC 24B / 1.2B = 20.00x
    assert by_date["2025-03-25"].visible_period == "2024FY"
    assert by_date["2025-03-25"].pe_ttm == Decimal("20.00")
    assert by_date["2025-03-25"].pb == Decimal("2.40")

    # Missing comparative data cannot be replaced by an old FY or annualised interim.
    for day in ("2025-08-20", "2026-03-30"):
        assert by_date[day].ttm_parent_profit_cny is None
        assert "缺2024H1" in by_date[day].ttm_basis
        assert by_date[day].pe_ttm is None
        assert by_date[day].ps_ttm is None
        assert by_date[day].pb is not None

    # 2026-03-31 (2025FY published): switches cleanly to 2025FY (1.5B) -> 36B / 1.5B = 24.00x
    assert by_date["2026-03-31"].visible_period == "2025FY"
    assert by_date["2026-03-31"].ttm_parent_profit_cny == Decimal("1500000000")
    assert by_date["2026-03-31"].pe_ttm == Decimal("24.00")
    assert "2025年报披露" in by_date["2026-03-31"].filing_event_label

    # 2026-08-27 (2026H1 published, both 2025FY & 2025H1 visible):
    # Exact TTM profit = 0.9B + 1.5B - 0.7B = 1.7B -> 45B / 1.7B = 26.47x
    assert by_date["2026-08-27"].ttm_parent_profit_cny == Decimal("1700000000")
    assert by_date["2026-08-27"].ttm_basis == "TTM(2026H1+2025FY-2025H1)"
    assert by_date["2026-08-27"].pe_ttm == Decimal("26.47")

    # 2026-10-15: 51B / 1.7B = 30.00x
    assert by_date["2026-10-15"].pe_ttm == Decimal("30.00")
    assert len(markers) == 4


def test_return_decomposition_identity_and_loss_making_fallback():
    """Verify exact multiplicative & log attribution identities, plus PS fallback for loss-making firms."""
    series, _, _ = compute_pit_valuation_series(_sample_market_points(), _sample_pit_financials())
    decomp = decompose_valuation_return(series)
    assert decomp is not None
    assert decomp.metric_used == "pe_ttm"
    assert decomp.start_date == "2025-03-25"
    assert decomp.end_date == "2026-10-15"
    # MC: 24B -> 51B (+112.50%), Profit: 1.2B -> 1.7B (+41.67%), PE: 20x -> 30x (+50.00%)
    assert decomp.market_cap_change_pct == Decimal("112.50")
    assert decomp.fundamental_change_pct == Decimal("41.67")
    assert decomp.multiple_change_pct == Decimal("50.00")
    assert decomp.fundamental_change_pct + decomp.multiple_change_pct + decomp.interaction_pct == decomp.market_cap_change_pct
    assert decomp.log_fundamental_share_pct is not None and decomp.log_multiple_share_pct is not None
    assert decomp.log_fundamental_share_pct + decomp.log_multiple_share_pct == Decimal("100.00")

    # Loss-making firm: PE must be None (no negative PE) and decomposition must fall back to PS-TTM
    loss_fin = [
        PointInTimeFinancialRecord(
            period="2024FY",
            published_at="2025-03-25",
            revenue_cny=Decimal("5000000000"),
            parent_profit_cny=Decimal("-300000000"),
            shareholders_equity_cny=Decimal("4000000000"),
            total_shares=Decimal("500000000"),
        ),
        PointInTimeFinancialRecord(
            period="2025FY",
            published_at="2026-03-25",
            revenue_cny=Decimal("7500000000"),
            parent_profit_cny=Decimal("-100000000"),
            shareholders_equity_cny=Decimal("3900000000"),
            total_shares=Decimal("500000000"),
        ),
    ]
    loss_mkt = [
        DailyMarketPoint(trade_date="2025-04-01", close_price=Decimal("20.00"), total_shares=Decimal("500000000")),
        DailyMarketPoint(trade_date="2026-04-01", close_price=Decimal("30.00"), total_shares=Decimal("500000000")),
    ]
    loss_series, _, loss_notes = compute_pit_valuation_series(loss_mkt, loss_fin)
    assert all(pt.pe_ttm is None for pt in loss_series)
    assert any("负" in n for n in loss_notes)
    loss_decomp = decompose_valuation_return(loss_series)
    assert loss_decomp is not None
    assert loss_decomp.metric_used == "ps_ttm"
    assert loss_decomp.fundamental_change_pct == Decimal("50.00")
    assert loss_decomp.multiple_change_pct == Decimal("0.00")
    assert loss_decomp.dominant_driver == "earnings_driven"


def test_peer_comparison_scenarios_sensitivity_and_csv_parser():
    """Verify data-driven peer attribution, scenarios, PE/DCF matrices, negative-FCF guard & CSV parsing."""
    report = build_deterministic_valuation_context(
        "华工科技",
        _sample_pit_financials(),
        _sample_market_points(),
        stock_code="000988",
        peers=_sample_peers(),
    )
    assert report.data_status == "complete"
    assert report.peer_comparison is not None
    # Peers PE median = median(25, 29) = 27.00; Target PE = 30.00 -> +11.11% premium
    assert report.peer_comparison.peer_median_pe_ttm == Decimal("27.00")
    assert report.peer_comparison.pe_premium_discount_pct == Decimal("11.11")
    assert len(report.peer_comparison.attribution_factors) == 3

    # Scenarios ordered bear <= base <= bull
    assert len(report.scenario_cases) == 3
    assert report.scenario_cases[0].target_pe <= report.scenario_cases[1].target_pe <= report.scenario_cases[2].target_pe
    assert report.pe_sensitivity is not None
    assert len(report.pe_sensitivity.values) == 5
    assert report.dcf_sensitivity is not None
    # DCF value must decrease monotonically as WACC increases (same terminal g)
    col0 = [row[0] for row in report.dcf_sensitivity.values]
    assert all(col0[i] is not None and col0[i + 1] is not None and col0[i] > col0[i + 1] for i in range(len(col0) - 1))

    # Negative FCF must suppress DCF sensitivity cleanly rather than fabricating negative equity value
    neg_fcf_fin = [
        f.model_copy(update={"operating_cash_flow_cny": Decimal("100000000"), "capex_cny": Decimal("900000000")})
        for f in _sample_pit_financials()
    ]
    neg_report = build_deterministic_valuation_context(
        "重资产公司", neg_fcf_fin, _sample_market_points(), stock_code="000001"
    )
    assert neg_report.dcf_sensitivity is None
    assert any("自由现金流为负" in lim for lim in neg_report.limitations)

    # CSV parser handles Chinese headers
    csv_text = "日期,未复权收盘价,总股本\n2025-03-25,24.00,1000000000\n2026-03-31,36.00,1000000000\n"
    parsed = parse_market_history_csv(csv_text)
    assert len(parsed) == 2
    assert parsed[0].close_price == Decimal("24.00")
    assert parsed[1].total_shares == Decimal("1000000000")


def test_valuation_generator_sqlite_cache_and_ai_polish(tmp_path: Path):
    """Verify Step 4 SQLite cache integration: 1st call hits provider, 2nd call hits cache (0 calls)."""
    class _StubValProvider:
        model = "stub-val-v1"

        def __init__(self):
            self.calls = 0

        def propose(self, task, payload, schema, output_dir, deadline, cancelled, **kwargs):
            assert task == "valuation_context"
            self.calls += 1
            return {
                "headline": "AI润色：估值处于近两年高位区，涨幅由盈利与估值共振驱动",
                "decomposition_note": "区间总市值增长112.50%，盈利与倍数双轮驱动。",
                "peer_note": "相对同行中位数溢价11.11%，与高营收增速相呼应。",
                "limitations": ["历史估值分位不构成未来收益保证"],
            }

    cache = ModelCallCacheStore(tmp_path / "val_cache.sqlite3")
    provider = _StubValProvider()
    gen = ValuationContextGenerator(cache=cache, provider=provider)

    r1 = gen.generate(
        "华工科技",
        _sample_pit_financials(),
        _sample_market_points(),
        stock_code="000988",
        peers=_sample_peers(),
        use_ai=True,
    )
    assert r1.generation_mode == "ai_synthesized"
    assert r1.model_calls == 1
    assert r1.cached is False
    # An unsupported two-year ranking must not overwrite the actual 5-day sample.
    assert "近两年" not in r1.headline
    assert "5 个有效交易日" in r1.headline
    assert "2025-03-25" in r1.return_decomposition.summary
    assert provider.calls == 1

    r2 = gen.generate(
        "华工科技",
        _sample_pit_financials(),
        _sample_market_points(),
        stock_code="000988",
        peers=_sample_peers(),
        use_ai=True,
    )
    assert r2.cached is True
    assert r2.model_calls == 0
    assert provider.calls == 1


def test_valuation_ui_exports_and_pipeline_wiring():
    """Verify Step 7 renders in Streamlit result_brief_page, PDF/HTML/DOCX exports, and pipeline persistence."""
    report = build_deterministic_valuation_context(
        "华工科技",
        _sample_pit_financials(),
        _sample_market_points(),
        stock_code="000988",
        peers=_sample_peers(),
    )
    snapshot = {
        "id": "run-val-001",
        "mode": "financial",
        "status": "completed",
        "result_version": 1,
        "cutoff": "2026-10-15",
        "company": {"name": "华工科技", "code": "000988", "exchange": "SZSE"},
        "analysis_spec": {
            "mode": "financial",
            "cutoff": "2026-10-15",
            "company": {"name": "华工科技", "code": "000988"},
        },
        "sources": {},
        "findings": [],
        "valuation_context": report.model_dump(mode="json"),
    }

    # 1. Streamlit result_brief_page renders valuation section + collapsed sensitivity expander
    def _app(snap):
        from viewpoint_archive.result_brief_page import render_result_brief

        render_result_brief(snap, key_prefix="val-ui")

    at = AppTest.from_function(_app, args=(snapshot,)).run(timeout=20)
    assert not at.exception
    subheaders = [sh.value for sh in at.subheader]
    assert any("估值" in sh for sh in subheaders)
    exp_labels = [e.label for e in at.expander]
    assert any("情景" in lbl or "敏感性" in lbl or "同行" in lbl for lbl in exp_labels)

    # 2. PDF, HTML, DOCX exports (both full & reading profiles)
    for profile in ("full", "reading"):
        pdf_bytes = export_report_pdf(snapshot, profile=profile)
        assert pdf_bytes.startswith(b"%PDF-")
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages)
        assert "两年历史估值拆解与同行对标" in text
        assert "盈利变化与估值倍数变化拆解" in text
        assert "可比同行A" in text

        html_text = export_report_html(snapshot, profile=profile).decode("utf-8")
        assert "两年历史估值拆解与同行对标" in html_text
        assert "<details>" in html_text and "展开情景假设与敏感性矩阵" in html_text
        assert "可比同行A" in html_text

        docx_bytes = export_report_docx(snapshot, profile=profile)
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            xml_text = zf.read("word/document.xml").decode("utf-8")
        assert "两年历史估值拆解与同行对标" in xml_text
        assert "盈利变化与估值倍数变化拆解" in xml_text
        assert "可比同行A" in xml_text

    # 3. Pipeline attach_modern_research_layers persists valuation_context when market points supplied
    pipe_snap = {
        "id": "run-val-pipe",
        "mode": "financial",
        "status": "completed",
        "cutoff": "2026-10-15",
        "company": {"name": "华工科技", "code": "000988", "exchange": "SZSE"},
        "analysis_spec": {
            "mode": "financial",
            "cutoff": "2026-10-15",
            "company": {"name": "华工科技", "code": "000988"},
        },
        "sources": {
            "doc-2024fy": {"published_at": "2025-03-25"},
            "doc-2025fy": {"published_at": "2026-03-31"},
        },
        "financial_result": {
            "reports": [
                {
                    "document_id": "doc-2024fy",
                    "filing_id": "000988-2024FY",
                    "published_at": "2025-03-25",
                    "dimensions": {
                        "values": [
                            {"scope": "consolidated", "metric": "revenue", "amount_cny": "11709000000", "end": "2024-12-31"},
                            {"scope": "consolidated", "metric": "parent_profit", "amount_cny": "1200000000", "end": "2024-12-31"},
                            {"scope": "consolidated", "metric": "parent_equity", "amount_cny": "10000000000", "end": "2024-12-31"},
                        ]
                    },
                },
                {
                    "document_id": "doc-2025fy",
                    "filing_id": "000988-2025FY",
                    "published_at": "2026-03-31",
                    "dimensions": {
                        "values": [
                            {"scope": "consolidated", "metric": "revenue", "amount_cny": "14355000000", "end": "2025-12-31"},
                            {"scope": "consolidated", "metric": "parent_profit", "amount_cny": "1500000000", "end": "2025-12-31"},
                            {"scope": "consolidated", "metric": "parent_equity", "amount_cny": "11500000000", "end": "2025-12-31"},
                        ]
                    },
                },
            ]
        },
        "valuation_market_points": [p.model_dump(mode="json") for p in _sample_market_points()],
        "valuation_peer_snapshots": [p.model_dump(mode="json") for p in _sample_peers()],
    }
    attach_modern_research_layers(None, pipe_snap, {})
    assert pipe_snap.get("valuation_context")
    assert pipe_snap["valuation_context"]["data_status"] == "complete"
    assert pipe_snap["valuation_context"]["return_decomposition"]["metric_used"] == "pe_ttm"


def test_debug_regressions_markers_shares_precedence_and_stale_equity():
    """Guard real-data debug fixes: no pre-window marker pileup, PIT shares > latest_approx, stale equity & period-end balance filter."""
    from viewpoint_archive.two_year_financial_review import PeriodFinancialSnapshot
    from viewpoint_archive.valuation_context import (
        compute_multiple_stats,
        pit_financials_from_periods,
    )

    # 1. Pre-window filing (published 2024-03-28 before market window 2025-01-02) is visible for PIT TTM,
    #    but must NOT be stamped as a FilingDisclosureMarker on 2025-01-02!
    fins = [
        PointInTimeFinancialRecord(
            period="2023FY",
            published_at="2024-03-28",
            revenue_cny=Decimal("10000000000"),
            parent_profit_cny=Decimal("1000000000"),
            shareholders_equity_cny=Decimal("8000000000"),
            total_shares=Decimal("800000000"),  # historical shares before a later share issuance
        ),
        PointInTimeFinancialRecord(
            period="2025FY",
            published_at="2026-03-26",
            revenue_cny=Decimal("14000000000"),
            parent_profit_cny=Decimal("1400000000"),
            shareholders_equity_cny=None,  # missing equity in 2025FY -> >1yr gap from 2023FY!
            total_shares=Decimal("1000000000"),
        ),
    ]
    mkts = [
        DailyMarketPoint(
            trade_date="2025-01-02",
            close_price=Decimal("25.00"),
            total_shares=Decimal("1000000000"),
            shares_basis="latest_approx",
        ),
        DailyMarketPoint(
            trade_date="2026-03-26",
            close_price=Decimal("35.00"),
            total_shares=Decimal("1000000000"),
            shares_basis="latest_approx",
        ),
    ]
    series, markers, _ = compute_pit_valuation_series(mkts, fins)
    # Only 2025FY was disclosed within [2025-01-02, 2026-03-26]
    assert [m.period for m in markers] == ["2025FY"]
    assert series[0].filing_event_label == ""
    assert series[1].filing_event_label == "2025年报披露"

    # On 2025-01-02, PIT filing shares (800M) must override latest_approx (1000M): MC = 25 * 800M = 20B -> PE = 20.00x
    assert series[0].total_shares == Decimal("800000000")
    assert series[0].pe_ttm == Decimal("20.00")
    assert series[0].pb == Decimal("2.50")

    # On 2026-03-26, 2023FY equity is 2 years stale relative to 2025FY -> PB must be None (no stale distortion!)
    assert series[1].pb is None
    stats = {s.metric: s for s in compute_multiple_stats(series)}
    assert stats["pb"].latest is None
    assert stats["pb"].current_percentile is None

    # 2. pit_financials_from_periods must filter balance-sheet values by period end (never grab opening balance)
    snap_bs = {
        "financial_result": {
            "reports": [
                {
                    "document_id": "d1",
                    "filing_id": "000988-2025FY",
                    "dimensions": {
                        "values": [
                            # Prior-year opening balance listed FIRST!
                            {"scope": "consolidated", "metric": "parent_equity", "amount_cny": "9000000000", "end": "2024-12-31"},
                            {"scope": "consolidated", "metric": "parent_equity", "amount_cny": "12000000000", "end": "2025-12-31"},
                        ]
                    },
                }
            ]
        }
    }
    pit_recs = pit_financials_from_periods(
        [PeriodFinancialSnapshot(period="2025FY", published_at="2026-03-26", document_id="d1")],
        snapshot=snap_bs,
    )
    assert pit_recs[0].shareholders_equity_cny == Decimal("12000000000")

