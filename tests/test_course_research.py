"""Synthetic, network-free regressions for cross-broker comparison and evidence-aware prose."""
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from viewpoint_archive.broker_thesis_tracker import (
    BrokerClaimItem,
    BrokerThesisLookbackReport,
    BrokerThesisTracker,
    broker_claims_from_snapshot,
    build_deterministic_lookback,
)
from viewpoint_archive.model_optimization import ModelCallCacheStore
from viewpoint_archive.research_notes import cited_note, visible_research_notes
from viewpoint_archive.two_year_financial_review import PeriodFinancialSnapshot


def claim(key, broker, value, **overrides):
    attrs = dict(
        claim_id=key, document_id=key, institution=broker, published_at="2025-08-08",
        dimension="revenue_volume", metric="营业收入", target_period="2025FY",
        statement="预计营业收入增长", quote_text="受订单回升带动，预计营业收入增长。",
        predicted_value=value, measure="amount_cny", evidence_label=f"{broker} 研报 P3",
    )
    return BrokerClaimItem(**{**attrs, **overrides})


class BrokerComparisonTests(TestCase):
    def test_latest_is_one_vote_and_same_day_conflicts_do_not_revert_to_old_values(self):
        claims = [
            claim("a-old", "甲", 80, published_at="2025-05-06"),
            claim("a", "甲", 100),
            claim("a-copy", "甲", 100),
            claim("b", "乙", 120),
        ]
        report = build_deterministic_lookback("示例", claims, [])
        self.assertEqual(report.consensus_estimates[0].mean_value, Decimal("110"))
        self.assertEqual(report.consensus_estimates[0].institution_count, 2)
        self.assertEqual(report.peer_divergences[0].stance, "divergent")
        self.assertIn("100.00元", report.peer_divergences[0].summary)
        claims.append(claim("a-conflict", "甲", 130))
        for ordered in (claims, claims[::-1]):
            report = build_deterministic_lookback("示例", ordered, [])
            self.assertEqual(len(report.verification_pairs), 5)
            self.assertFalse(report.consensus_estimates)
            self.assertFalse(report.peer_divergences)
            self.assertTrue(any("同日预测冲突" in x for x in report.limitations))

    def test_unknown_direction_cannot_supply_a_second_vote(self):
        a = claim("a", "甲", None, measure="qualitative", expected_direction="up")
        b = claim("b", "乙", None, measure="qualitative")
        report = build_deterministic_lookback("示例", [a, b], [])
        self.assertEqual(report.peer_divergences[0].stance, "not_comparable")
        b = b.model_copy(update={"expected_direction": "up"})
        report = build_deterministic_lookback("示例", [a, b], [])
        self.assertEqual(report.peer_divergences[0].stance, "consensus")

    def test_new_broker_requires_refresh_even_when_the_financial_reports_have_not_changed(self):
        tracker = BrokerThesisTracker()
        first_claim = claim("a", "甲", 100)
        original = tracker.generate("示例", [first_claim], [], use_ai=False)
        updated = tracker.update_with_new_disclosure(
            "update", "示例", original, [first_claim, claim("b", "乙", 130)], [], [], use_ai=False,
        )
        self.assertEqual(updated.total_broker_reports, 2)
        self.assertEqual(updated.peer_divergences[0].stance, "divergent")
        self.assertEqual(original.total_broker_reports, 1)
        reused = tracker.update_with_new_disclosure("reuse", "示例", original, [first_claim], [], [], use_ai=False)
        self.assertTrue(reused.cached)

    def test_visible_evidence_keeps_one_complete_divergent_group(self):
        claims = [claim(f"r{i}", "甲", 100, metric=f"分项{i}") for i in range(20)]
        claims.extend([claim("u", "乙", 100), claim("v", "丙", 150)])
        report = build_deterministic_lookback("示例", claims, [])
        short = {p.left_claim.claim_id for p in report.verification_pairs[:6]}
        self.assertTrue({"u", "v"} <= short)

    def test_incompatible_evidence_does_not_enter_peer_pool(self):
        disclosure = PeriodFinancialSnapshot(period="2025FY", published_at="2026-03-18", revenue_cny=100)
        for mismatch in (
            {"subject": "海外"}, {"measure": "growth_pct"}, {"comparison_basis": ("单季",)},
            {"published_at": ""}, {"published_at": "2026-03-19"}, {"date_conflict": True},
            {"predicted_low": 90, "predicted_high": 110}, {"comparison_blocked": True},
        ):
            with self.subTest(mismatch=mismatch):
                claims = [claim("a", "甲", 100), claim("b", "乙", 100, **mismatch)]
                report = build_deterministic_lookback("示例", claims, [disclosure])
                self.assertFalse(report.consensus_estimates)
                self.assertFalse(report.peer_divergences)
                if "subject" in mismatch:
                    pair = next(p for p in report.verification_pairs if p.left_claim.claim_id == "b")
                    self.assertIsNone(pair.right_disclosure.actual_value)

    def test_unlocated_growth_is_not_a_verified_margin(self):
        row = dict(
            institution="甲", period="2025FY", document_id="r", published_at="2025-04-23",
            statement="预计营业收入增长", nature="forecast", metric="营业收入", unit="%",
            value="18", measure="growth_rate", numeric_located=False,
        )
        claims = broker_claims_from_snapshot({"research_synthesis": {"observations": [row]}})
        self.assertEqual(claims[0].measure, "growth_pct")
        report = build_deterministic_lookback("示例", claims, [])
        self.assertEqual(report.verification_pairs[0].status, "not_comparable")
        self.assertIn("口径待核", report.verification_pairs[0].verdict_detail)

    def test_topics_cannot_substitute_for_the_named_metric(self):
        disclosure = PeriodFinancialSnapshot(
            period="2025FY", published_at="2026-03-18", revenue_cny=100, gross_margin_pct=18,
            parent_profit_cny=35, operating_cash_flow_cny=20, capex_cny=15,
        )
        for metric, dimension in (
            ("销量", "revenue_volume"), ("产能", "capex_capacity"), ("应收账款", "cash_flow_collection"),
            ("净利率", "profitability_margin"), ("营业利润", "profitability_margin"),
        ):
            row = claim("a", "甲", 100, metric=metric, dimension=dimension)
            result = build_deterministic_lookback("示例", [row], [disclosure])
            self.assertIsNone(result.verification_pairs[0].right_disclosure.actual_value)

    def test_prose_requires_references_from_a_single_peer_group(self):
        self.assertFalse(cited_note("无依据", 4))
        self.assertFalse(cited_note("未知引文 [E99]", 4))
        self.assertFalse(cited_note("新增数字 42% [E1]", 4))
        self.assertFalse(cited_note("错误跨组 [E1][E3]", 4, peer_groups=[{1, 2}, {3, 4}]))
        self.assertFalse(cited_note("仅一家 [E1][E1]", 4, peer_groups=[{1, 2}]))
        self.assertTrue(cited_note("可比 [E1][E2]", 4, peer_groups=[{1, 2}]))
        self.assertFalse(BrokerThesisLookbackReport(company="示例", headline="旧记录").dimension_notes)

    def test_router_keeps_cited_notes_and_reuses_exact_cache(self):
        class FakeProvider:
            model = "offline-test"
            calls = 0

            def propose(self, task, payload, schema, output_dir, deadline, cancelled, *, reasoning_effort=None):
                self.calls += 1
                self.payload = payload
                return dict(
                    headline="无依据的标题",
                    dimension_notes=["比较订单与回款是否同步 [E1]", "错误数字 33% [E1]", "越界 [E5]"],
                    divergence_note="甲乙预测存在差距，需核实收入确认假设 [E1][E2]",
                    limitations=[],
                )

        with TemporaryDirectory() as temp:
            provider = FakeProvider()
            cache = ModelCallCacheStore(Path(temp) / "model.sqlite")
            tracker = BrokerThesisTracker(cache=cache, provider=provider)
            claims = [claim("a", "甲", 100), claim("b", "乙", 120)]
            first = tracker.generate("示例", claims, [])
            second = tracker.generate("示例", claims, [])
            self.assertEqual(provider.calls, 1)
            self.assertEqual(provider.payload["peer_divergences"][0]["references"], ["[E1]", "[E2]"])
            self.assertIn("P3", provider.payload["verification_pairs"][0]["source"])
            self.assertNotEqual(first.headline, "无依据的标题")
            self.assertEqual(second.dimension_notes, ("比较订单与回款是否同步 [E1]",))
            self.assertTrue(second.divergence_note)
            self.assertTrue(second.cached)
            self.assertEqual(first.consensus_estimates[0].mean_value, Decimal("110"))

    def test_outputs_have_matching_citations_and_no_dangling_short_version_references(self):
        from viewpoint_archive.report_document_templates import _docx_broker_lookback, _html_broker_lookback
        from viewpoint_archive.report_pdf_template import _broker_lookback_flowables, _styles

        rows = [claim(str(i), f"机构{i}", 100 + i) for i in range(7)]
        data = build_deterministic_lookback("示例", rows, []).model_dump(mode="json")
        data["dimension_notes"] = ["核对回款 [E1]", "检查成本 [E7]"]
        self.assertEqual(visible_research_notes(data, 6), ("核对回款 [E1]",))
        for compact in (True, False):
            html = _html_broker_lookback(data, compact=compact)
            docx = "".join(_docx_broker_lookback(data, compact=compact))
            pdf = _broker_lookback_flowables(data, _styles(), compact=compact)
            for output in (html, docx, " ".join(getattr(p, "text", "") for p in pdf)):
                self.assertIn("核对回款 [E1]", output)
                self.assertEqual("检查成本 [E7]" in output, not compact)
            for output in (html, docx):
                self.assertIn("[E1] 机构", output)
