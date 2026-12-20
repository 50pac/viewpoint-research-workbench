"""Regression checks for incomplete interim histories and asymmetric prices."""
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import patch

from viewpoint_archive.valuation_context import (
    DailyMarketPoint,
    PeerValuationSnapshot,
    PointInTimeFinancialRecord as Filing,
    ValuationContextReport,
    _extract_consensus_profit_from_snapshot,
    build_deterministic_valuation_context as build,
    compute_pit_valuation_series,
)


def day(trade_date, price=20):
    return DailyMarketPoint(trade_date=trade_date, close_price=price, total_shares=100)


class BuySideValuationTests(TestCase):
    def setUp(self):
        self.fy = Filing(
            period="2025FY", published_at="2026-03-30",
            revenue_cny=1000, parent_profit_cny=20, parent_profit_ex_nonrecurring_cny=15,
            shareholders_equity_cny=600, operating_cash_flow_cny=30, capex_cny=90,
            total_debt_cny=300, cash_and_equivalents_cny=150, gross_margin_pct=12,
        )
        self.q3 = Filing(
            period="2026Q3", published_at="2026-10-28",
            revenue_cny=900, parent_profit_cny=60, shareholders_equity_cny=800,
            operating_cash_flow_cny=160, gross_margin_pct=17,
        )
        self.prior = Filing(
            period="2025Q3", published_at="2026-10-28", comparison_only=True,
            revenue_cny=750, parent_profit_cny=10, operating_cash_flow_cny=20, capex_cny=50,
        )
        self.market = [day("2026-04-01", 30), day("2026-10-27", 29), day("2026-10-28")]
        self.peer = PeerValuationSnapshot(company="同行", pe_ttm=10, pb=2, ps_ttm=3)

    def test_no_false_ttm_premium_cash_flow_or_projection(self):
        result = build("甲", [self.fy, self.q3], self.market, peers=[self.peer], consensus_profit_cny=D(500))
        latest = result.latest_snapshot
        self.assertEqual(result.calculation_version, "pit-v2")
        self.assertEqual(result.data_status, "partial")
        self.assertIn("缺2025Q3", latest.ttm_basis)
        self.assertIsNone(latest.pe_ttm)
        self.assertIsNone(latest.ps_ttm)
        self.assertIsNone(latest.pe_ex_ttm)
        self.assertIsNone(latest.ttm_fcf_cny)
        self.assertIsNone(latest.fcf_yield_pct)
        self.assertIsNone(result.peer_comparison.pe_premium_discount_pct)
        self.assertIsNone(result.peer_comparison.ps_premium_discount_pct)
        self.assertFalse(result.scenario_cases)
        self.assertIsNone(result.pe_sensitivity)
        self.assertIsNone(result.dcf_sensitivity)
        self.assertNotIn("自由现金流为负", "".join(result.limitations))
        self.assertEqual(latest.pb, D("2.50"))
        self.assertEqual(result.peer_comparison.pb_premium_discount_pct, D(25))
        self.assertEqual(result.return_decomposition.metric_used, "pb")
        pe = next(s for s in result.multiple_stats if s.metric == "pe_ttm")
        self.assertEqual((pe.sample_start, pe.sample_end, pe.sample_days), ("2026-04-01", "2026-10-27", 2))
        self.assertIsNone(pe.current_percentile)
        self.assertIsNone(pe.latest)
        self.assertNotIn("两年", result.headline)
        archived = result.model_dump(mode="json", exclude={"calculation_version"})
        self.assertFalse(ValuationContextReport.model_validate(archived).calculation_version)

    def test_comparative_column_is_visible_only_on_disclosure_and_never_an_event(self):
        q3 = self.q3.model_copy(update={"capex_cny": D(-60)})
        series, markers, _ = compute_pit_valuation_series(self.market, [self.fy, self.prior, q3])
        self.assertEqual([m.period for m in markers], ["2026Q3"])
        self.assertEqual(series[-2].ttm_parent_profit_cny, 20)
        latest = series[-1]
        self.assertEqual(latest.ttm_parent_profit_cny, 70)
        self.assertEqual(latest.ttm_revenue_cny, 1150)
        self.assertEqual(latest.ttm_fcf_cny, 70)
        self.assertIsNone(latest.ttm_ex_profit_cny)
        self.assertIsNone(latest.net_debt_cny)
        self.assertEqual(latest.ttm_basis, "TTM(2026Q3+2025FY-2025Q3)")
        late = self.prior.model_copy(update={"published_at": "2026-10-29"})
        series, _, _ = compute_pit_valuation_series(self.market + [day("2026-10-29")], [self.fy, late, q3])
        self.assertIsNone(series[-2].pe_ttm)
        self.assertEqual(series[-1].ttm_parent_profit_cny, 70)

    def test_missing_current_field_is_never_carried_forward(self):
        q3 = self.q3.model_copy(update={"parent_profit_cny": None, "shareholders_equity_cny": None})
        result = build("甲", [self.fy, self.prior, q3], self.market)
        self.assertIsNone(result.latest_snapshot.pb)
        self.assertIsNone(result.latest_snapshot.pe_ttm)
        self.assertIsNotNone(result.latest_snapshot.ps_ttm)
        self.assertEqual(result.return_decomposition.metric_used, "ps_ttm")
        self.assertFalse(result.scenario_cases)

    def test_no_decomposition_for_frozen_filing_or_last_day_gap(self):
        self.assertIsNone(build("甲", [self.fy], self.market).return_decomposition)
        q3 = self.q3.model_copy(update={"shareholders_equity_cny": None})
        result = build("甲", [self.fy, q3], self.market)
        self.assertIsNone(result.return_decomposition)
        self.assertIsNone(result.latest_snapshot.net_debt_cny)

    def test_historical_high_multiples_cannot_turn_downside_positive(self):
        points = [day(f"2026-04-{d:02d}", 100 + d) for d in range(1, 10)] + [self.market[-1]]
        result = build("甲", [self.fy, self.prior, self.q3], points, consensus_profit_cny=D(9000))
        self.assertEqual([s.upside_downside_pct for s in result.scenario_cases], [-19, 0, 21])
        self.assertEqual(result.scenario_cases[1].projected_profit_cny, 70)
        self.assertEqual(result.pe_sensitivity.upside_pct[2][2], D(0))
        self.assertTrue(all("压力测试" in s.assumption_note for s in result.scenario_cases))
        self.assertIsNone(result.latest_snapshot.ttm_fcf_cny)
        self.assertIsNone(result.dcf_sensitivity)

    def test_window_restricts_market_data_financials_and_peer_dates(self):
        future = self.fy.model_copy(update={
            "period": "2026FY", "published_at": "2027-03-31",
            "revenue_cny": D(9000), "gross_margin_pct": D(80),
        })
        later_peer = self.peer.model_copy(update={"company": "未来同行", "as_of_date": "2026-11-01"})
        result = build(
            "甲", [self.fy, self.prior, self.q3, future],
            self.market + [day("2027-03-31")], peers=[self.peer, self.peer, later_peer],
            window_start="2026-10-01", window_end="2026-10-29",
        )
        self.assertEqual(len(result.history_series), 2)
        self.assertEqual((result.window_start, result.window_end), ("2026-10-27", "2026-10-28"))
        self.assertEqual(result.peer_comparison.peers, (self.peer,))
        self.assertEqual(result.peer_comparison.target.gross_margin_pct, 17)
        self.assertEqual(result.peer_comparison.target.revenue_growth_pct, 20)
        self.assertTrue(all(s.current_percentile is None for s in result.multiple_stats))

    def test_latest_shares_and_adjusted_prices_do_not_backfill_market_cap(self):
        points = [
            self.market[0].model_copy(update={"shares_basis": "latest_approx"}),
            self.market[1].model_copy(update={"price_basis": "adjusted"}),
        ]
        result = build("甲", [self.fy], points)
        self.assertTrue(all(p.market_cap_cny is None for p in result.history_series))

    def test_consensus_from_screened_annual_amount_only(self):
        item = dict(target_period="2026FY", measure="amount_cny", metric="归母净利润",
                    median_value="75", institution_count=2)
        screened = {"consensus_estimates": [
            dict(item, target_period="2025FY"), dict(item, target_period="2026H1"),
            dict(item, institution_count=1), dict(item, measure="growth_pct"),
            dict(item, target_period="2027FY", median_value="100"), item,
        ]}
        snapshot = {"cutoff": "2026-10-28", "broker_thesis_lookback": {
            "consensus_estimates": [dict(item, median_value="9000")]}}
        with patch("viewpoint_archive.broker_thesis_tracker.screen_archived_lookback", return_value=screened):
            self.assertEqual(_extract_consensus_profit_from_snapshot(snapshot), (75, "2026FY机构一致预期（2家）"))
