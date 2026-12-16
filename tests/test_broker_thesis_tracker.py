"""Tests for Step 6: Institutional judgment lookback, multi-dimension verdicts, and revision alerts."""
from __future__ import annotations

from decimal import Decimal

from viewpoint_archive.broker_thesis_tracker import (
    BrokerClaimItem,
    BrokerThesisTracker,
    DisclosureEvent,
    broker_claims_from_evidence_bundle,
    broker_claims_from_snapshot,
    build_deterministic_lookback,
    build_lookback_from_snapshot,
    flag_judgments_for_new_disclosure,
)
from viewpoint_archive.clickable_evidence import (
    DoclingFallbackReport,
    DocumentEvidenceBundle,
    OriginalIdentity,
    TableCoordinate,
    TextSpanLocation,
    make_quote_anchor,
    make_table_anchor,
)
from viewpoint_archive.model_optimization import ModelCallCacheStore
from viewpoint_archive.two_year_financial_review import PeriodFinancialSnapshot, SegmentMetricPoint


def _filing_anchor(doc_id: str, period: str, label: str, page: int, row: int, text: str):
    ident = OriginalIdentity(
        document_id=doc_id,
        source_sha256="a" * 64,
        company="华工科技",
        stock_code="000988",
        title=f"{period}报告",
        kind="disclosure",
        report_period=period,
    )
    return make_table_anchor(
        ident,
        label=label,
        table_coord=TableCoordinate(physical_page=page, table_index=0, row=row, col=1, bbox=(10, 10, 200, 30), row_label=label),
        exact_text=text,
        anchor_kind="table_cell",
    )


def _sample_disclosures() -> list[PeriodFinancialSnapshot]:
    a24_rev = _filing_anchor("doc-24fy", "2024FY", "看核心财务指标 · 营业收入", 8, 1, "营业收入：11,709,175,466.84（单位：元）")
    a25_rev = _filing_anchor("doc-25fy", "2025FY", "看核心财务指标 · 营业收入", 8, 1, "营业收入：14,354,760,508.18（单位：元）")
    a25_gm = _filing_anchor("doc-25fy", "2025FY", "看核心财务指标 · 营业成本", 68, 7, "营业成本：11,308,666,370.81（单位：元）")
    a25q1_cf = _filing_anchor("doc-25q1", "2025Q1", "看核心财务指标 · 经营活动产生的现金流量净额", 15, 4, "经营活动产生的现金流量净额：-120,000,000（单位：元）")
    return [
        PeriodFinancialSnapshot(
            period="2024FY",
            published_at="2025-03-26",
            document_id="doc-24fy",
            source_sha256="1" * 64,
            revenue_cny=Decimal("11709175466.84"),
            parent_profit_cny=Decimal("1220749895.79"),
            operating_cash_flow_cny=Decimal("731883872.91"),
            gross_margin_pct=Decimal("21.55"),
            segments=(
                SegmentMetricPoint(period="2024FY", segment_name="光电器件系列产品", revenue_cny=Decimal("3974818104.16"), gross_margin_pct=Decimal("8.41")),
            ),
            evidence_anchors=(a24_rev,),
        ),
        PeriodFinancialSnapshot(
            period="2025Q1",
            published_at="2025-04-30",
            document_id="doc-25q1",
            source_sha256="2" * 64,
            operating_cash_flow_cny=Decimal("-120000000"),
            evidence_anchors=(a25q1_cf,),
        ),
        PeriodFinancialSnapshot(
            period="2025FY",
            published_at="2026-03-26",
            document_id="doc-25fy",
            source_sha256="3" * 64,
            revenue_cny=Decimal("14354760508.18"),
            parent_profit_cny=Decimal("1470794704.16"),
            operating_cash_flow_cny=Decimal("1221020296.46"),
            gross_margin_pct=Decimal("21.22"),
            segments=(
                SegmentMetricPoint(
                    period="2025FY",
                    segment_name="光电器件系列产品",
                    revenue_cny=Decimal("6096823863.78"),
                    gross_margin_pct=Decimal("13.26"),
                    evidence_label="2025年报 P18",
                    click_target="evidence://doc-25fy#page=18&table=1&row=7&col=3",
                ),
            ),
            evidence_anchors=(a25_rev, a25_gm),
        ),
    ]


def test_multi_dimension_fulfillment_verdicts_and_left_right_pairing():
    claims = [
        # 1. Segment growth forecast 25%-30%, actual +53.39% -> fully_fulfilled
        BrokerClaimItem(
            claim_id="c-seg-growth",
            institution="中信证券",
            published_at="2025-05-12",
            document_id="rpt-1",
            target_period="2025FY",
            dimension="revenue_volume",
            metric="营业收入增速",
            subject="光电器件系列产品",
            measure="growth_pct",
            predicted_value=Decimal("28"),
            predicted_low=Decimal("25"),
            predicted_high=Decimal("30"),
            expected_direction="up",
            statement="预计2025年光电器件收入同比增速达25%-30%",
            quote_text="受益于AI算力及数通800G需求爆发，预计2025年光电器件系列产品收入同比增长28%。",
            evidence_label="中信证券 · 2025-05-12 · 研报原文 P6",
            click_target="evidence://rpt-1#page=6&span=10-50",
        ),
        # 2. Consolidated revenue forecast 180亿元 vs actual 143.55亿元 (prior 117.09亿元) -> direction_met_magnitude_missed
        BrokerClaimItem(
            claim_id="c-rev-amt",
            institution="华泰证券",
            published_at="2025-06-20",
            document_id="rpt-2",
            target_period="2025FY",
            dimension="revenue_volume",
            metric="营业收入",
            measure="amount_cny",
            predicted_value=Decimal("18000000000"),
            expected_direction="up",
            statement="预计2025年营业收入180亿元",
            quote_text="预计公司2025年实现营业收入180亿元。",
            evidence_label="华泰证券 · 2025-06-20 · 研报原文 P3",
            click_target="evidence://rpt-2#page=3&span=0-25",
        ),
        # 3. Gross margin forecast 23.5% vs actual 21.22% (down from 21.55%) -> direction_missed + needs_revision
        BrokerClaimItem(
            claim_id="c-gm",
            institution="长江证券",
            published_at="2025-08-25",
            document_id="rpt-3",
            target_period="2025FY",
            dimension="profitability_margin",
            metric="综合毛利率",
            measure="margin_pct",
            predicted_value=Decimal("23.5"),
            expected_direction="up",
            statement="预计2025年综合毛利率稳步提升至23.5%",
            quote_text="随着高毛利800G数通光模块批量交付，预计2025年综合毛利率稳步提升至23.5%。",
            evidence_label="长江证券 · 2025-08-25 · 研报原文 P14",
            click_target="evidence://rpt-3#page=14&span=0-45",
        ),
        # 4. 2025H1 OCF improvement with only 2025Q1 disclosed -> pending_observation showing 2025Q1 on right!
        BrokerClaimItem(
            claim_id="c-cf-h1",
            institution="华泰证券",
            published_at="2025-01-15",
            document_id="rpt-4",
            target_period="2025H1",
            dimension="cash_flow_collection",
            metric="经营现金流",
            measure="qualitative",
            expected_direction="up",
            statement="预计2025H1经营性现金流显著改善",
            quote_text="重点客户回款周期缩短，预计2025年上半年经营现金流净额大幅好转。",
            evidence_label="华泰证券 · 2025-01-15 · 研报原文 P9",
            click_target="evidence://rpt-4#page=9&span=0-38",
        ),
    ]

    report = build_deterministic_lookback("华工科技", claims, _sample_disclosures(), stock_code="000988", cutoff="2026-04-30")
    by_id = {p.left_claim.claim_id: p for p in report.verification_pairs}

    assert by_id["c-seg-growth"].status == "fully_fulfilled"
    assert by_id["c-seg-growth"].right_disclosure is not None
    assert by_id["c-seg-growth"].right_disclosure.evidence_targets == ("evidence://doc-25fy#page=18&table=1&row=7&col=3",)

    assert by_id["c-rev-amt"].status == "direction_met_magnitude_missed"
    assert by_id["c-rev-amt"].needs_revision is True

    assert by_id["c-gm"].status == "direction_missed"
    assert by_id["c-gm"].needs_revision is True

    assert by_id["c-cf-h1"].status == "pending_observation"
    assert by_id["c-cf-h1"].right_disclosure is not None
    assert by_id["c-cf-h1"].right_disclosure.period == "2025Q1"

    dim_map = {d.dimension: d for d in report.dimension_summaries}
    assert dim_map["profitability_margin"].overall_status == "direction_missed"
    assert dim_map["cash_flow_collection"].overall_status == "pending_observation"
    assert dim_map["revenue_volume"].fully_fulfilled == 1
    assert dim_map["revenue_volume"].direction_met_magnitude_missed == 1


def test_temporal_compliance_same_broker_omission_and_peer_divergence():
    claims = [
        # Post-earnings commentary published AFTER 2025FY filing (2026-03-26) -> MUST NOT be treated as pre-earnings forecast!
        BrokerClaimItem(
            claim_id="c-after-filing",
            institution="中邮证券",
            published_at="2026-04-02",
            document_id="rpt-post",
            target_period="2025FY",
            dimension="revenue_volume",
            metric="营业收入",
            measure="amount_cny",
            predicted_value=Decimal("14355000000"),
            statement="2025年报点评",
            quote_text="公司2025年实现营业收入143.55亿元。",
        ),
        # Same broker longitudinal update + omission of margin claim in later report -> '未再提及不等于撤回'
        BrokerClaimItem(
            claim_id="c-a1",
            institution="中信证券",
            published_at="2025-05-01",
            document_id="rpt-a1",
            target_period="2025FY",
            dimension="revenue_volume",
            metric="营业收入",
            measure="amount_cny",
            predicted_value=Decimal("13500000000"),
            statement="预计2025年营收135亿元",
            quote_text="预计2025年营收135亿元。",
        ),
        BrokerClaimItem(
            claim_id="c-a1-gm",
            institution="中信证券",
            published_at="2025-05-01",
            document_id="rpt-a1",
            target_period="2025FY",
            dimension="profitability_margin",
            metric="综合毛利率",
            measure="margin_pct",
            predicted_value=Decimal("22.0"),
            statement="预计2025年毛利率22%",
            quote_text="预计2025年毛利率22%。",
        ),
        BrokerClaimItem(
            claim_id="c-a2",
            institution="中信证券",
            published_at="2025-11-01",
            document_id="rpt-a2",
            target_period="2025FY",
            dimension="revenue_volume",
            metric="营业收入",
            measure="amount_cny",
            predicted_value=Decimal("14500000000"),
            statement="上调2025年营收预测至145亿元",
            quote_text="上调2025年营收预测至145亿元。",
        ),
        # Second broker with much higher forecast -> peer divergence (NOT company operating change!)
        BrokerClaimItem(
            claim_id="c-b1",
            institution="招商证券",
            published_at="2025-11-05",
            document_id="rpt-b1",
            target_period="2025FY",
            dimension="revenue_volume",
            metric="营业收入",
            measure="amount_cny",
            predicted_value=Decimal("17500000000"),
            statement="预计2025年营收175亿元",
            quote_text="预计2025年营收175亿元。",
        ),
    ]

    report = build_deterministic_lookback("华工科技", claims, _sample_disclosures(), stock_code="000988")
    by_id = {p.left_claim.claim_id: p for p in report.verification_pairs}
    assert by_id["c-after-filing"].status == "not_comparable"
    assert "不晚于" in by_id["c-after-filing"].verdict_detail

    # Same-institution revision + omission note
    rev_rev = next(t for t in report.institution_revisions if t.institution == "中信证券" and t.metric == "营业收入")
    assert "上调" in rev_rev.revision_summary
    gm_track = next(t for t in report.institution_revisions if t.institution == "中信证券" and t.metric == "综合毛利率")
    assert "未再提及不等于撤回" in gm_track.omission_note

    # Peer divergence explicitly separated from company operating change
    div = next(d for d in report.peer_divergences if d.metric == "营业收入" and d.target_period == "2025FY")
    assert div.stance == "divergent"
    assert "机构预测分歧不等于公司实际经营变化" in div.summary


def test_new_disclosure_auto_flags_revision_alerts_and_caches_ai(tmp_path):
    discs = _sample_disclosures()
    only_2024 = [discs[0]]
    claims = [
        BrokerClaimItem(
            claim_id="c-rev25",
            institution="中信证券",
            published_at="2025-05-12",
            document_id="rpt-1",
            target_period="2025FY",
            dimension="revenue_volume",
            metric="营业收入",
            measure="amount_cny",
            predicted_value=Decimal("14500000000"),
            expected_direction="up",
            statement="预计2025年营收145亿元",
            quote_text="预计2025年营收145亿元。",
        ),
        BrokerClaimItem(
            claim_id="c-gm25",
            institution="长江证券",
            published_at="2025-08-25",
            document_id="rpt-2",
            target_period="2025FY",
            dimension="profitability_margin",
            metric="综合毛利率",
            measure="margin_pct",
            predicted_value=Decimal("23.5"),
            expected_direction="up",
            statement="预计2025年毛利率23.5%",
            quote_text="预计2025年毛利率23.5%。",
        ),
    ]

    class _FakeProvider:
        model = "gpt-6-astra"
        reasoning_effort = "high"

        def __init__(self):
            self.calls = 0

        def propose(self, task, payload, schema, output_dir, deadline, cancelled, *, reasoning_effort=None):
            self.calls += 1
            return {
                "headline": "华工科技机构判断回看：营收方向与幅度基本兑现，毛利率预期需下修。",
                "dimension_notes": ["营收与销量：已兑现", "盈利与毛利率：未兑现"],
                "divergence_note": "机构分歧不代表公司经营变化。",
                "limitations": [],
            }

    cache = ModelCallCacheStore(tmp_path / "cache.sqlite3")
    provider = _FakeProvider()
    tracker = BrokerThesisTracker(cache=cache, provider=provider)

    # 1. Before 2025FY is published: both claims are pending_observation
    prior = tracker.generate("华工科技", claims, only_2024, stock_code="000988", use_ai=True, output_dir=tmp_path / "c1")
    assert all(p.status == "pending_observation" for p in prior.verification_pairs)
    assert prior.model_calls == 1 and provider.calls == 1

    # 2. Repeat generate hits SQLite exact cache (0 new calls)
    cached_prior = tracker.generate("华工科技", claims, only_2024, stock_code="000988", use_ai=True, output_dir=tmp_path / "c1b")
    assert cached_prior.cached is True and cached_prior.model_calls == 0 and provider.calls == 1

    # 3. 2025FY annual report arrives -> automatically flags revision alerts!
    refreshed = tracker.update_with_new_disclosure(
        "run-add-2025fy",
        "华工科技",
        prior,
        claims,
        only_2024,
        [discs[0], discs[2]],
        stock_code="000988",
        use_ai=True,
        output_dir=tmp_path / "c2",
    )
    alerts_by_claim = {a.claim_id: a for a in refreshed.revision_alerts}
    assert alerts_by_claim["c-rev25"].action == "newly_verified"
    assert alerts_by_claim["c-rev25"].new_status == "fully_fulfilled"
    assert alerts_by_claim["c-gm25"].action == "needs_revision"
    assert alerts_by_claim["c-gm25"].new_status == "direction_missed"

    # 4. Ad-hoc earnings warning announcement contradicting upward claim -> needs_revision
    warning_event = DisclosureEvent(
        event_id="ev-warn-2026",
        period="2025FY",
        published_at="2026-01-20",
        title="2025年度业绩预告修正公告",
        summary="因传统光器件降价竞争加剧，综合毛利率同比承压下滑。",
        dimension="profitability_margin",
        direction="down",
        click_target="evidence://ev-warn#page=1",
    )
    ev_alerts = flag_judgments_for_new_disclosure(prior, new_events=[warning_event])
    assert len(ev_alerts) == 1
    assert ev_alerts[0].claim_id == "c-gm25" and ev_alerts[0].action == "needs_revision"


def test_snapshot_and_bundle_adapters_filter_noise_and_actuals():
    snapshot = {
        "analysis_spec": {"mode": "comprehensive", "company": {"name": "华工科技", "code": "000988"}, "cutoff": "2026-10-01"},
        "research_synthesis": {
            "reports": [{"document_id": "rpt-z", "title": "中邮证券研报"}],
            "observations": [
                # Historical printed actual -> MUST be ignored as broker prediction
                {"institution": "中邮证券", "published_at": "2026-09-18", "period": "2025FY", "metric": "营业收入", "subject": "公司整体", "nature": "actual", "measure": "amount", "value": "143.55", "unit": "亿元", "statement": "2025年营业收入：14355百万元"},
                # Degenerate noise -> MUST be filtered
                {"institution": "中邮证券", "published_at": "2026-09-18", "period": "", "metric": "风险事项", "nature": "risk", "statement": "n"},
                # Valid 2026FY forecast -> retained & marked pending_observation
                {"institution": "中邮证券", "published_at": "2026-09-18", "document_id": "rpt-z", "period": "2026FY", "metric": "营业收入", "subject": "公司整体", "nature": "forecast", "measure": "amount", "value": "207.35", "unit": "亿元", "statement": "预计2026年营业收入207.35亿元", "quote": {"document_id": "rpt-z", "page": 1, "start": 0, "end": 20, "text": "预计2026年营业收入207.35亿元"}},
            ],
        },
        "financial_result": {"reports": []},
    }
    claims = broker_claims_from_snapshot(snapshot)
    assert len(claims) == 1
    assert claims[0].target_period == "2026FY"
    assert claims[0].predicted_value == Decimal("20735000000")
    assert claims[0].click_target == "evidence://rpt-z#page=1&span=0-20"

    lookback = build_lookback_from_snapshot(snapshot)
    assert lookback.total_claims_tracked == 1
    assert lookback.verification_pairs[0].status == "pending_observation"

    # Step-3 broker PDF evidence bundle adapter
    broker_ident = OriginalIdentity(
        document_id="doc-broker-1",
        source_sha256="b" * 64,
        company="华工科技",
        stock_code="000988",
        title="华工科技深度报告",
        kind="report",
        verifiable_published_at="2025-06-01",
    )
    bundle = DocumentEvidenceBundle(
        original=broker_ident,
        anchors=(
            make_quote_anchor(
                broker_ident,
                label="看研报原句",
                text_span=TextSpanLocation(physical_page=4, start=10, end=52),
                exact_text="预计2025年公司营业收入同比增长25%-30%，高速光模块放量显著。",
                anchor_kind="quote_sentence",
            ),
            # Retrospective quarter recap without forward cue must NOT become a fabricated next-year forecast
            make_quote_anchor(
                broker_ident,
                label="看研报原句",
                text_span=TextSpanLocation(physical_page=2, start=0, end=22),
                exact_text="Q4毛利率拖累明显，一次性费用影响盈利。",
                anchor_kind="quote_sentence",
            ),
        ),
        docling_report=DoclingFallbackReport(available=False),
    )
    b_claims = broker_claims_from_evidence_bundle(bundle, institution="中信证券")
    assert len(b_claims) == 1
    assert b_claims[0].measure == "growth_pct"
    assert b_claims[0].predicted_low == Decimal("25") and b_claims[0].predicted_high == Decimal("30")
    assert b_claims[0].target_period == "2025FY"


def test_broker_forecast_table_margin_contraction_empty_interim_and_early_warning():
    from viewpoint_archive.pdf_evidence_pipeline import locate_broker_forecast_tables

    # 1. Broker forecast table extraction skips historical columns (2023/2024/2025A) and scales 百万元 cleanly
    broker_ident = OriginalIdentity(
        document_id="doc-aj-2025",
        source_sha256="c" * 64,
        company="华工科技",
        stock_code="000988",
        title="爱建证券首次覆盖报告",
        kind="report",
        verifiable_published_at="2025-12-30",
    )
    pages_data = {
        1: {
            "text": "盈利预测与估值 单位：百万元",
            "tables": [{
                "table_id": "p1-t2",
                "bbox": [30.0, 500.0, 560.0, 740.0],
                "cells": [
                    ["报告期", "2024", "2025E", "2026E"],
                    ["营业总收入（百万元）", "11,709", "16,325", "22,142"],
                    ["归母净利润（百万元）", "1,221", "1,862", "2,296"],
                    ["毛利率（%）", "21.5%", "22.9%", "22.7%"],
                    ["市盈率", "66.5", "43.6", "35.3"],
                ],
                "cell_bboxes": [],
            }],
        }
    }
    f_anchors, _ = locate_broker_forecast_tables(broker_ident, pages_data, document_declares_rmb=True)
    # 3 metrics x 2 forecast years (2025E, 2026E) = 6 anchors; 2024 historical & 市盈率 skipped
    assert len(f_anchors) == 6
    bundle = DocumentEvidenceBundle(
        original=broker_ident,
        anchors=tuple(f_anchors),
        docling_report=DoclingFallbackReport(available=False),
    )
    claims = broker_claims_from_evidence_bundle(bundle, institution="爱建证券")
    assert len(claims) == 6
    c25_rev = next(c for c in claims if c.target_period == "2025FY" and c.metric == "营业收入")
    assert c25_rev.predicted_value == Decimal("16325000000")

    # 2. Margin contraction guard: predicted expansion 21.55% -> 22.0%, actual fell to 21.30% MUST be direction_missed!
    narrow_gm_claim = BrokerClaimItem(
        claim_id="c-narrow-gm",
        institution="示例证券",
        published_at="2025-06-01",
        document_id="rpt-gm",
        target_period="2025FY",
        dimension="profitability_margin",
        metric="综合毛利率",
        measure="margin_pct",
        predicted_value=Decimal("22.0"),
        expected_direction="up",
        statement="预计2025年毛利率升至22.0%",
        quote_text="预计2025年毛利率稳步升至22.0%。",
    )
    discs = _sample_disclosures()
    # Add an empty 2026Q3 stub (partial run) -> MUST NOT match as interim progress for 2026FY!
    empty_26q3 = PeriodFinancialSnapshot(period="2026Q3", published_at="2026-10-30")
    rep = build_deterministic_lookback("华工科技", [*claims, narrow_gm_claim], [*discs, empty_26q3], stock_code="000988")
    by_id = {p.left_claim.claim_id: p for p in rep.verification_pairs}
    assert by_id["c-narrow-gm"].status == "direction_missed"
    assert by_id["c-narrow-gm"].needs_revision is True
    # Verified/missed pairs sorted FIRST before pending_observation pairs
    assert rep.verification_pairs[0].status != "pending_observation"
    c26_rev = next(p for p in rep.verification_pairs if p.left_claim.target_period == "2026FY" and p.left_claim.metric == "营业收入")
    assert c26_rev.right_disclosure is None  # empty 2026Q3 stub ignored!

    # 3. Early-warning watch_closely alert when new Q3 interim disclosure drops >5% YoY against full-year bullish claim
    bull_26 = BrokerClaimItem(
        claim_id="c-bull-26",
        institution="中信证券",
        published_at="2026-01-10",
        document_id="rpt-26",
        target_period="2026FY",
        dimension="revenue_volume",
        metric="营业收入",
        measure="amount_cny",
        predicted_value=Decimal("18000000000"),
        expected_direction="up",
        statement="预计2026年营收高增至180亿元",
        quote_text="预计2026年营收高增至180亿元。",
    )
    d25q3 = PeriodFinancialSnapshot(period="2025Q3", published_at="2025-10-30", revenue_cny=Decimal("10000000000"))
    d26q3_weak = PeriodFinancialSnapshot(period="2026Q3", published_at="2026-10-30", revenue_cny=Decimal("8800000000"))
    prior_26 = build_deterministic_lookback("华工科技", [bull_26], [d25q3], stock_code="000988")
    early_alerts = flag_judgments_for_new_disclosure(prior_26, new_disclosures=[d26q3_weak], all_disclosures=[d25q3, d26q3_weak])
    assert len(early_alerts) == 1
    assert early_alerts[0].action == "watch_closely"
    assert "背离" in early_alerts[0].reason


def test_borderless_three_line_broker_table_consensus_and_shared_risks():
    from datetime import date

    from viewpoint_archive.broker_thesis_tracker import extract_broker_risks_from_document
    from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest
    from viewpoint_archive.pdf_evidence_pipeline import locate_broker_forecast_tables

    # Simulate Guosen-style borderless 3-line forecast table (pdfplumber tables=[])
    p1_text = (
        "海尔智家2025年三季报点评\n"
        "风险提示：原材料价格上涨；海外需求不及预期；行业竞争加剧。\n"
        "盈利预测和财务指标 2023 2024 2025E 2026E 2027E\n"
        "营业收入(百万元) 261,428 285,981 311,629 330,637 348,453\n"
        "归母净利润(百万元) 16597 18741 21319 23715 26263\n"
    )
    pages1 = (Page(number=1, status="text", text=p1_text),)
    doc1 = Document(
        id="doc-gs-1", sha256="a" * 64, text_sha256=text_digest(pages1),
        acquired_at="2025-11-03T00:00:00Z", parser="pdfplumber",
        meta=DocumentMeta(company="海尔智家", institution="国信证券", title="国信25Q3点评", kind="report", published_at=date(2025, 11, 3)),
        pages=pages1,
    )
    ident1 = OriginalIdentity(
        document_id="doc-gs-1", source_sha256="a" * 64, company="海尔智家", stock_code="600690",
        title="国信25Q3点评", kind="report", verifiable_published_at="2025-11-03",
    )
    anchors1, _ = locate_broker_forecast_tables(ident1, {1: {"text": p1_text, "tables": [], "blocks": []}}, document=doc1)
    # 2 metrics x 3 forecast years (2025E, 2026E, 2027E) = 6; historical 2023/2024 skipped!
    assert len(anchors1) == 6
    b1 = DocumentEvidenceBundle(original=ident1, anchors=tuple(anchors1), docling_report=DoclingFallbackReport(available=False))
    c1 = broker_claims_from_evidence_bundle(b1, institution="国信证券")
    assert len(c1) == 6
    assert next(c for c in c1 if c.target_period == "2026FY" and c.metric == "归母净利润").predicted_value == Decimal("23715000000")

    # Second report by same broker slashing 2026E profit + a peer broker for consensus & shared risks
    p2_text = (
        "海尔智家2025年报点评\n"
        "风险提示：原材料价格上涨；汇率波动风险。\n"
        "盈利预测和财务指标 2024 2025 2026E 2027E 2028E\n"
        "营业收入(百万元) 285,981 302,347 317,169 333,717 350,429\n"
        "归母净利润(百万元) 18741 19553 20601 22571 24634\n"
    )
    pages2 = (Page(number=1, status="text", text=p2_text),)
    doc2 = Document(
        id="doc-gs-2", sha256="b" * 64, text_sha256=text_digest(pages2),
        acquired_at="2026-04-04T00:00:00Z", parser="pdfplumber",
        meta=DocumentMeta(company="海尔智家", institution="国信证券", title="国信25年报点评", kind="report", published_at=date(2026, 4, 4)),
        pages=pages2,
    )
    ident2 = OriginalIdentity(
        document_id="doc-gs-2", source_sha256="b" * 64, company="海尔智家", stock_code="600690",
        title="国信25年报点评", kind="report", verifiable_published_at="2026-04-04",
    )
    anchors2, _ = locate_broker_forecast_tables(ident2, {1: {"text": p2_text, "tables": [], "blocks": []}}, document=doc2)
    b2 = DocumentEvidenceBundle(original=ident2, anchors=tuple(anchors2), docling_report=DoclingFallbackReport(available=False))
    c2 = broker_claims_from_evidence_bundle(b2, institution="国信证券")

    peer_claim = BrokerClaimItem(
        claim_id="c-peer-haier-26",
        institution="中信证券",
        published_at="2026-04-06",
        document_id="doc-zx-1",
        target_period="2026FY",
        dimension="profitability_margin",
        metric="归母净利润",
        measure="amount_cny",
        predicted_value=Decimal("22000000000"),
        statement="预计2026年归母净利润220亿元",
        quote_text="预计2026年归母净利润220亿元。",
    )
    risks = [
        *extract_broker_risks_from_document(doc1, institution="国信证券"),
        ("中信证券", "原材料价格上涨"),
    ]
    rep = build_deterministic_lookback("海尔智家", [*c1, *c2, peer_claim], [], stock_code="600690", broker_risks=risks)
    # Same-broker revision track captures downward revision 237.15亿 -> 206.01亿!
    gs_rev = next(r for r in rep.institution_revisions if r.institution == "国信证券" and r.target_period == "2026FY" and r.metric == "归母净利润")
    assert "下调" in gs_rev.revision_summary
    # Multi-broker consensus summary computed for 2026FY 归母净利润
    ce = next(x for x in rep.consensus_estimates if x.target_period == "2026FY" and x.metric == "归母净利润")
    assert ce.institution_count == 2
    assert ce.min_value == Decimal("20601000000") and ce.max_value == Decimal("22000000000")
    # Shared risk factor ranked #1 across both brokers
    assert any("2家机构提示" in r and "原材料价格上涨" in r for r in rep.shared_risk_factors)
