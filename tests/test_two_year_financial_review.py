"""Tests for Step 5: Two-year financial operating review across multiple companies & evidence ceilings."""
from __future__ import annotations

from decimal import Decimal

from viewpoint_archive.clickable_evidence import (
    OriginalIdentity,
    TextSpanLocation,
    make_quote_anchor,
)
from viewpoint_archive.model_optimization import ModelCallCacheStore
from viewpoint_archive.two_year_financial_review import (
    PeriodFinancialSnapshot,
    SegmentMetricPoint,
    TwoYearFinancialReviewGenerator,
    period_snapshot_from_evidence_bundle,
    period_snapshots_from_financial_result,
)


def _quote_anchor(doc_id: str, company: str, period: str, page: int, text: str):
    identity = OriginalIdentity(
        document_id=doc_id,
        source_sha256="a" * 64,
        company=company,
        title=f"{period}年度报告",
        kind="disclosure",
        report_period=period,
        verifiable_published_at="2026-03-26",
    )
    return make_quote_anchor(
        identity,
        label="看管理层解释",
        text_span=TextSpanLocation(physical_page=page, start=0, end=len(text)),
        exact_text=text,
        anchor_kind="management_explanation",
    )


def _hgtech_snapshots():
    q_rev = _quote_anchor("hg-25fy", "华工科技", "2025FY", 16, "报告期内，光电器件系列产品营业收入同比增长53.39%，主要系AI算力需求带动海外800G光模块放量。")
    q_cf = _quote_anchor("hg-25fy", "华工科技", "2025FY", 19, "经营活动现金流改善主要系重点客户回款加快与存货周转效率提升。")
    return [
        PeriodFinancialSnapshot(
            period="2024FY",
            published_at="2025-04-12",
            document_id="hg-24fy",
            source_sha256="1" * 64,
            revenue_cny=Decimal("11709000000"),
            parent_profit_cny=Decimal("1221000000"),
            operating_cash_flow_cny=Decimal("920000000"),
            capex_cny=Decimal("1100000000"),
            gross_margin_pct=Decimal("21.10"),
            segments=(
                SegmentMetricPoint(period="2024FY", segment_name="光电器件系列产品", category="分产品", revenue_cny=Decimal("3975000000"), gross_margin_pct=Decimal("8.41"), click_target="evidence://hg-24fy#page=18&table=1&row=7&col=3"),
                SegmentMetricPoint(period="2024FY", segment_name="敏感元器件", category="分产品", revenue_cny=Decimal("3668000000"), gross_margin_pct=Decimal("25.70")),
                SegmentMetricPoint(period="2024FY", segment_name="激光加工装备及智能制造产线", category="分产品", revenue_cny=Decimal("3492000000"), gross_margin_pct=Decimal("30.96")),
            ),
        ),
        PeriodFinancialSnapshot(
            period="2025FY",
            published_at="2026-03-26",
            document_id="hg-25fy",
            source_sha256="2" * 64,
            revenue_cny=Decimal("14355000000"),
            parent_profit_cny=Decimal("1471000000"),
            operating_cash_flow_cny=Decimal("1620000000"),
            capex_cny=Decimal("980000000"),
            gross_margin_pct=Decimal("21.14"),
            segments=(
                SegmentMetricPoint(period="2025FY", segment_name="光电器件系列产品", category="分产品", revenue_cny=Decimal("6097000000"), gross_margin_pct=Decimal("13.26"), evidence_label="看分业务毛利 · 光电器件（2025FY P18）", click_target="evidence://hg-25fy#page=18&table=1&row=7&col=3"),
                SegmentMetricPoint(period="2025FY", segment_name="敏感元器件", category="分产品", revenue_cny=Decimal("4027000000"), gross_margin_pct=Decimal("24.46"), evidence_label="看分业务毛利 · 敏感元器件（2025FY P18）", click_target="evidence://hg-25fy#page=18&table=1&row=8&col=3"),
                SegmentMetricPoint(period="2025FY", segment_name="激光加工装备及智能制造产线", category="分产品", revenue_cny=Decimal("3636000000"), gross_margin_pct=Decimal("29.40")),
            ),
            management_quotes=(q_rev, q_cf),
            evidence_anchors=(q_rev, q_cf),
        ),
    ]


def _yili_snapshots():
    return [
        PeriodFinancialSnapshot(
            period="2024FY",
            published_at="2025-04-30",
            document_id="yl-24fy",
            source_sha256="3" * 64,
            revenue_cny=Decimal("115780000000"),
            parent_profit_cny=Decimal("8453000000"),
            operating_cash_flow_cny=Decimal("21740000000"),
            capex_cny=Decimal("4800000000"),
            gross_margin_pct=Decimal("33.88"),
            segments=(
                SegmentMetricPoint(period="2024FY", segment_name="液体乳", category="分产品", revenue_cny=Decimal("75000000000"), gross_margin_pct=Decimal("30.90")),
                SegmentMetricPoint(period="2024FY", segment_name="奶粉及奶制品", category="分产品", revenue_cny=Decimal("29680000000"), gross_margin_pct=Decimal("40.10")),
                SegmentMetricPoint(period="2024FY", segment_name="冷饮产品", category="分产品", revenue_cny=Decimal("8720000000"), gross_margin_pct=Decimal("37.20")),
            ),
        ),
        PeriodFinancialSnapshot(
            period="2025FY",
            published_at="2026-04-30",
            document_id="yl-25fy",
            source_sha256="4" * 64,
            revenue_cny=Decimal("115636000000"),
            parent_profit_cny=Decimal("10820000000"),
            operating_cash_flow_cny=Decimal("22400000000"),
            capex_cny=Decimal("4100000000"),
            gross_margin_pct=Decimal("34.93"),
            segments=(
                SegmentMetricPoint(period="2025FY", segment_name="液体乳", category="分产品", revenue_cny=Decimal("73100000000"), gross_margin_pct=Decimal("31.43")),
                SegmentMetricPoint(period="2025FY", segment_name="奶粉及奶制品", category="分产品", revenue_cny=Decimal("32769000000"), gross_margin_pct=Decimal("41.58")),
                SegmentMetricPoint(period="2025FY", segment_name="冷饮产品", category="分产品", revenue_cny=Decimal("9010000000"), gross_margin_pct=Decimal("37.89")),
            ),
        ),
    ]


def test_cross_company_dynamic_mainlines_and_strict_three_layer_separation():
    gen = TwoYearFinancialReviewGenerator()

    # 1. HGTech -> automatically identifies 光电器件 / 敏感元器件 / 激光装备 + all 4 inflection dimensions + 3 layers
    hg = gen.generate("华工科技", _hgtech_snapshots(), stock_code="000988", use_ai=False)
    assert hg.how_it_makes_money.primary_engines[:2] == ("光电器件系列产品", "敏感元器件")
    assert {item.dimension for item in hg.what_changed} == {"business_mix", "profitability", "cash_flow", "capital_allocation"}
    assert hg.evidence_depth_reached == "full_three_layers"
    assert hg.disclosed_facts and hg.management_explanations and hg.ai_inferences
    assert any("evidence://hg-25fy#page=18" in t for t in hg.how_it_makes_money.evidence_targets)
    assert any("800G光模块" in m.statement for m in hg.management_explanations)

    # 2. Switch company to Yili (zero code/prompt changes!) -> dynamically picks 液体乳 / 奶粉及奶制品 / 冷饮产品
    yl = gen.generate("伊利股份", _yili_snapshots(), stock_code="600887", use_ai=False)
    assert yl.how_it_makes_money.primary_engines == ("液体乳", "奶粉及奶制品", "冷饮产品")
    assert "光电器件" not in yl.headline and "液体乳" in yl.headline
    # Profit (+28%) significantly outpaces flat revenue -> profitability divergence detected!
    prof = next(item for item in yl.what_changed if item.dimension == "profitability")
    assert prof.direction == "diverging"
    # No MD&A quotes provided for Yili -> Layer 2 stays empty & depth honestly reports facts_and_inference!
    assert yl.management_explanations == ()
    assert yl.evidence_depth_reached == "facts_and_inference"
    assert any("未绑定管理层" in u for u in yl.uncertainties)


def test_single_period_enforces_evidence_depth_ceiling():
    gen = TwoYearFinancialReviewGenerator()
    only_one = gen.generate("华工科技", [_hgtech_snapshots()[0]], stock_code="000988", use_ai=False)
    assert only_one.evidence_depth_reached == "facts_only"
    assert only_one.what_changed == ()
    assert only_one.ai_inferences == ()
    assert any("缺少至少两个同类型报告期" in u for u in only_one.uncertainties)


def test_grounded_ai_synthesis_filters_fabricated_targets_caches_and_updates_incrementally(tmp_path):
    class _FakeAiProvider:
        model = "gpt-6-astra"

        def __init__(self):
            self.calls = 0

        def propose(self, task, payload, schema, output_dir, deadline, cancelled, *, reasoning_effort="medium"):
            self.calls += 1
            valid_first = next(iter(payload["valid_evidence_targets"]))
            return {
                "headline": "2024FY→2025FY，华工科技由传统激光向AI高速光联接升级，收入与现金流同步改善。",
                "revenue_driver_summary": "公司核心收入引擎为光电器件与敏感元器件，激光装备提供高毛利底座。",
                "inflections": [
                    {
                        "dimension": "business_mix",
                        "title": "光联接跃升为第一引擎",
                        "period_span": "2024FY → 2025FY",
                        "direction": "accelerating",
                        "disclosed_fact": "光电器件收入由39.75亿元增至60.97亿元（+53.39%）。",
                        "management_explanation": "管理层指出海外800G光模块放量带动结构升级。",
                        "ai_inference": "公司正从低毛利传统加工向高附加值AI光联接转型。",
                        "cited_targets": [valid_first, "evidence://fabricated#page=999"],
                    }
                ],
                "disclosed_facts": [
                    {"topic": "光电器件放量", "statement": "光电器件毛利率由8.41%升至13.26%。", "cited_targets": [valid_first]}
                ],
                "management_explanations": [
                    {"topic": "海外放量", "statement": "海外800G光模块批量交付。", "cited_targets": [valid_first]}
                ],
                "ai_inferences": [
                    {"topic": "转型拐点", "statement": "高带宽光模块放量改善盈利弹性。", "cited_targets": [valid_first]}
                ],
                "uncertainties": ["北美大客户1.6T订单交付节奏仍待跟踪。"],
            }

    cache = ModelCallCacheStore(tmp_path / "cache.sqlite3")
    provider = _FakeAiProvider()
    gen = TwoYearFinancialReviewGenerator(cache=cache, provider=provider)
    snaps = _hgtech_snapshots()

    # 1. First AI generation -> 1 strong-tier call, fabricated evidence target stripped!
    rev1 = gen.generate("华工科技", snaps, stock_code="000988", use_ai=True, output_dir=tmp_path / "calls")
    assert rev1.generation_mode == "ai_synthesized"
    assert rev1.model_calls == 1 and rev1.cached is False
    assert rev1.reasoning_effort == "medium"
    assert provider.calls == 1
    assert "evidence://fabricated#page=999" not in rev1.what_changed[0].evidence_targets
    assert len(rev1.what_changed[0].evidence_targets) >= 1

    # 2. Reopen exact same review -> 0 model calls (SQLite cache hit)!
    rev_reopen = gen.generate("华工科技", snaps, stock_code="000988", use_ai=True, output_dir=tmp_path / "calls")
    assert rev_reopen.cached is True and rev_reopen.model_calls == 0
    assert provider.calls == 1

    # 3. Incremental update with NO new quarter -> 0 model calls!
    rev_same = gen.update_with_new_quarter("inc-0", "华工科技", snaps, snaps, rev1, stock_code="000988", use_ai=True)
    assert rev_same.model_calls == 0 and rev_same.cached is True

    # 4. Incremental update adding 2026Q3 -> reuses prior docs and refreshes final prose!
    snaps_with_q3 = [
        *snaps,
        PeriodFinancialSnapshot(
            period="2026Q3",
            published_at="2026-10-30",
            document_id="hg-26q3",
            source_sha256="9" * 64,
            revenue_cny=Decimal("11800000000"),
            parent_profit_cny=Decimal("1320000000"),
        ),
    ]
    rev_q3 = gen.update_with_new_quarter(
        "inc-q3", "华工科技", snaps, snaps_with_q3, rev1, stock_code="000988", use_ai=True, output_dir=tmp_path / "calls2"
    )
    assert "2026Q3" in rev_q3.periods_covered
    assert rev_q3.incremental_report is not None
    assert "hg-26q3" in rev_q3.incremental_report["plan"]["new_or_changed_doc_ids"]
    assert set(rev_q3.incremental_report["plan"]["reused_doc_ids"]) == {"hg-24fy", "hg-25fy"}


def test_bridge_from_existing_financial_result_snapshot():
    snapshot = {
        "financial_result": {
            "reports": [
                {
                    "filing_id": "000988-2024FY",
                    "document_id": "d1",
                    "source_sha256": "a" * 64,
                    "published_at": "2025-04-12",
                    "dimensions": {
                        "values": [
                            {"metric": "revenue", "scope": "consolidated", "amount_cny": "11709000000"},
                            {"metric": "parent_profit", "scope": "consolidated", "amount_cny": "1221000000"},
                            {"metric": "operating_cash_flow", "scope": "consolidated", "amount_cny": "920000000"},
                        ]
                    },
                },
                {
                    "filing_id": "000988-2025FY",
                    "document_id": "d2",
                    "source_sha256": "b" * 64,
                    "published_at": "2026-03-26",
                    "dimensions": {
                        "values": [
                            {"metric": "revenue", "scope": "consolidated", "amount_cny": "14355000000"},
                            {"metric": "parent_profit", "scope": "consolidated", "amount_cny": "1471000000"},
                            {"metric": "operating_cash_flow", "scope": "consolidated", "amount_cny": "1620000000"},
                        ]
                    },
                },
            ]
        }
    }
    snaps = period_snapshots_from_financial_result(snapshot)
    assert [s.period for s in snaps] == ["2024FY", "2025FY"]
    review = TwoYearFinancialReviewGenerator().generate("华工科技", snaps, stock_code="000988", use_ai=False)
    assert len(review.what_changed) == 3  # business_mix, profitability, cash_flow
    assert any("资本开支" in u for u in review.uncertainties)


def test_loss_turnaround_prior_year_filtering_and_empty_metrics_honesty():
    # 1. Negative-to-positive turnaround handled cleanly without dividing by negative base
    gen = TwoYearFinancialReviewGenerator()
    snaps = [
        PeriodFinancialSnapshot(
            period="2024FY",
            revenue_cny=Decimal("5000000000"),
            parent_profit_cny=Decimal("-200000000"),
        ),
        PeriodFinancialSnapshot(
            period="2025FY",
            revenue_cny=Decimal("6500000000"),
            parent_profit_cny=Decimal("350000000"),
        ),
    ]
    turn = gen.generate("示例反转公司", snaps, use_ai=False)
    prof = next(i for i in turn.what_changed if i.dimension == "profitability")
    assert "扭亏为盈" in prof.disclosed_fact
    assert "扭亏为盈" in turn.headline
    assert prof.direction == "improving"

    # 2. dimensions.values containing prior-year column first MUST still pick current-year end date!
    mixed_snapshot = {
        "financial_result": {
            "reports": [
                {
                    "filing_id": "000988-2025FY",
                    "document_id": "d25",
                    "source_sha256": "b" * 64,
                    "dimensions": {
                        "values": [
                            {"metric": "revenue", "scope": "consolidated", "end": "2024-12-31", "amount_cny": "11709000000"},
                            {"metric": "revenue", "scope": "consolidated", "end": "2025-12-31", "amount_cny": "14355000000"},
                        ]
                    },
                    "business_segments": {
                        "rows": [
                            {"name": "光电器件系列产品", "category": "分产品", "revenue_cny": "6097000000", "gross_margin_pct": "13.26"}
                        ]
                    },
                }
            ]
        }
    }
    extracted = period_snapshots_from_financial_result(mixed_snapshot)
    assert extracted[0].revenue_cny == Decimal("14355000000")
    assert extracted[0].segments[0].segment_name == "光电器件系列产品"

    # 3. Two periods with empty metrics MUST NOT produce fake cross-period comparison
    empty_pair = [
        PeriodFinancialSnapshot(period="2024FY"),
        PeriodFinancialSnapshot(period="2025FY"),
    ]
    honest = gen.generate("缺数据公司", empty_pair, use_ai=False)
    assert honest.what_changed == ()
    assert honest.evidence_depth_reached == "facts_only"


def test_evidence_bundle_unit_scaling_headline_metrics_and_layer_citation_hygiene():
    from viewpoint_archive.clickable_evidence import (
        AccountingBasisCheck,
        DoclingFallbackReport,
        DocumentEvidenceBundle,
        OriginalIdentity,
        TableCoordinate,
        TextSpanLocation,
        make_quote_anchor,
        make_table_anchor,
    )

    def _make_bundle(period: str, rev_wan: str, cost_wan: str, prof_wan: str, ocf_wan: str, capex_wan: str, seg_wan: str, seg_gm: str):
        ident = OriginalIdentity(
            document_id=f"doc-{period}",
            source_sha256=("1" if period == "2024FY" else "2") * 64,
            company="示例万元公司",
            stock_code="600001",
            title=f"{period[:4]}年年度报告",
            kind="disclosure",
            report_period=period,
        )
        wan_basis = AccountingBasisCheck(
            currency="CNY", unit_scale="万元", entity_scope="consolidated", period_basis="annual", verified=True
        )
        unknown_basis = AccountingBasisCheck(currency="unknown", unit_scale="unknown")
        anchors = (
            make_table_anchor(
                ident, label="看核心财务指标 · 营业收入",
                table_coord=TableCoordinate(physical_page=8, table_index=0, row=1, col=1, bbox=(10, 10, 100, 30), row_label="营业收入"),
                exact_text=f"营业收入：{rev_wan}（单位：万元）", anchor_kind="table_cell", basis=wan_basis,
            ),
            make_table_anchor(
                ident, label="看核心财务指标 · 营业成本",
                table_coord=TableCoordinate(physical_page=68, table_index=0, row=2, col=1, bbox=(10, 10, 100, 30), row_label="营业成本"),
                exact_text=f"营业成本：{cost_wan}（单位：万元）", anchor_kind="table_cell", basis=wan_basis,
            ),
            make_table_anchor(
                ident, label="看核心财务指标 · 归属于上市公司股东的净利润",
                table_coord=TableCoordinate(physical_page=8, table_index=0, row=2, col=1, bbox=(10, 30, 100, 50), row_label="归属于上市公司股东的净利润"),
                exact_text=f"归属于上市公司股东的净利润：{prof_wan}（单位：万元）", anchor_kind="table_cell", basis=wan_basis,
            ),
            make_table_anchor(
                ident, label="看核心财务指标 · 经营活动产生的现金流量净额",
                table_coord=TableCoordinate(physical_page=8, table_index=0, row=3, col=1, bbox=(10, 50, 100, 70), row_label="经营活动产生的现金流量净额"),
                exact_text=f"经营活动产生的现金流量净额：{ocf_wan}（单位：万元）", anchor_kind="table_cell", basis=wan_basis,
            ),
            make_table_anchor(
                ident, label="看核心财务指标 · 购建长期资产资本开支",
                table_coord=TableCoordinate(physical_page=72, table_index=0, row=1, col=1, bbox=(10, 10, 100, 30), row_label="购建长期资产资本开支"),
                exact_text=f"购建长期资产资本开支：{capex_wan}（单位：万元）", anchor_kind="table_cell", basis=wan_basis,
            ),
            make_table_anchor(
                ident, label="看分业务毛利 · 分产品 / 核心产品A",
                table_coord=TableCoordinate(physical_page=18, table_index=0, row=2, col=3, bbox=(10, 10, 100, 30), row_label="分产品 / 核心产品A"),
                exact_text=f"分产品 / 核心产品A 毛利率：{seg_gm}%；营业收入：{seg_wan}", anchor_kind="table_cell", basis=wan_basis,
            ),
            # Unknown-unit segment must NOT be silently scaled as 元
            make_table_anchor(
                ident, label="看分业务毛利 · 分产品 / 缺单位产品B",
                table_coord=TableCoordinate(physical_page=18, table_index=0, row=3, col=3, bbox=(10, 30, 100, 50), row_label="分产品 / 缺单位产品B"),
                exact_text="分产品 / 缺单位产品B 毛利率：15.00%；营业收入：999,999", anchor_kind="table_cell", basis=unknown_basis,
            ),
            make_quote_anchor(
                ident, label="看管理层解释",
                text_span=TextSpanLocation(physical_page=16, start=0, end=30),
                exact_text="报告期内核心产品A高毛利新品放量带动利润率与现金流显著改善。",
                anchor_kind="management_explanation",
            ),
        )
        return DocumentEvidenceBundle(
            original=ident,
            anchors=anchors,
            docling_report=DoclingFallbackReport(available=False),
        )

    s24 = period_snapshot_from_evidence_bundle(_make_bundle("2024FY", "100,000", "75,000", "10,000", "9,000", "5,000", "60,000", "25.00"))
    s25 = period_snapshot_from_evidence_bundle(_make_bundle("2025FY", "130,000", "91,000", "16,000", "18,000", "6,000", "90,000", "30.00"))

    # Verify 万元 -> CNY 元 scaling (× 10,000) and unknown unit stays None
    assert s25.revenue_cny == Decimal("1300000000")
    assert s25.gross_margin_pct == Decimal("30.00")
    assert s25.capex_cny == Decimal("60000000")
    seg_a = next(s for s in s25.segments if s.segment_name == "核心产品A")
    seg_b = next(s for s in s25.segments if s.segment_name == "缺单位产品B")
    assert seg_a.revenue_cny == Decimal("900000000")
    assert seg_b.revenue_cny is None

    review = TwoYearFinancialReviewGenerator().generate("示例万元公司", [s24, s25], stock_code="600001", use_ai=False)
    assert review.evidence_depth_reached == "full_three_layers"
    assert review.window_start == "2024FY" and review.window_end == "2025FY"
    assert len(review.what_changed) == 4
    # Layer 1 disclosed_facts must NEVER attach management_explanation quote anchors
    for fact in review.disclosed_facts:
        assert all("看管理层解释" not in lbl for lbl in fact.evidence_labels)
        assert len(fact.evidence_targets) >= 1
    assert any("核心产品A收入+50.00%（毛利率+5.00pct）" in f.statement for f in review.disclosed_facts)


def test_ex_nonrecurring_earnings_quality_and_industry_vs_product_separation():
    s24 = PeriodFinancialSnapshot(
        period="2024FY",
        revenue_cny=Decimal("11709000000"),
        parent_profit_cny=Decimal("1221000000"),
        parent_profit_ex_nonrecurring_cny=Decimal("897000000"),
        gross_margin_pct=Decimal("21.55"),
    )
    s25 = PeriodFinancialSnapshot(
        period="2025FY",
        revenue_cny=Decimal("14355000000"),
        parent_profit_cny=Decimal("1471000000"),
        parent_profit_ex_nonrecurring_cny=Decimal("1187000000"),
        gross_margin_pct=Decimal("21.22"),
        segments=(
            SegmentMetricPoint(period="2025FY", segment_name="电气机械及器材制造业", category="分行业", revenue_cny=Decimal("14000000000"), gross_margin_pct=Decimal("21.5")),
            SegmentMetricPoint(period="2025FY", segment_name="光电器件系列产品", category="分产品", revenue_cny=Decimal("6097000000"), gross_margin_pct=Decimal("13.26")),
            SegmentMetricPoint(period="2025FY", segment_name="敏感元器件", category="分产品", revenue_cny=Decimal("4027000000"), gross_margin_pct=Decimal("24.46")),
        ),
    )
    review = TwoYearFinancialReviewGenerator().generate("华工科技", [s24, s25], stock_code="000988", use_ai=False)
    # Industry row MUST NOT mix into primary product engines
    assert "电气机械及器材制造业" not in review.how_it_makes_money.primary_engines
    assert review.how_it_makes_money.primary_engines == ("光电器件系列产品", "敏感元器件")
    prof = next(i for i in review.what_changed if i.dimension == "profitability")
    assert "扣非归母净利润" in prof.disclosed_fact
    assert "核心主业盈利质量实质改善" in prof.ai_inference
