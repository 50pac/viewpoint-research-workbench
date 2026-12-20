"""Offline regressions for issuer attribution, peer votes and historical exports."""
from copy import deepcopy
from decimal import Decimal
from unittest import TestCase

from viewpoint_archive.broker_thesis_tracker import (
    BrokerClaimItem,
    build_deterministic_lookback,
    classify_snapshot_observation,
    screen_archived_lookback,
)
from viewpoint_archive.company_claim_scope import classify_claim_scope
from viewpoint_archive.two_year_financial_review import PeriodFinancialSnapshot


def forecast(key, broker="甲证券", value=100, **kwargs):
    data = dict(
        claim_id=key, institution=broker, document_id=broker, title="多氟多（002407）年报点评",
        published_at="2026-03-01", target_period="2026FY", metric="归母净利润",
        dimension="profitability_margin", predicted_value=Decimal(value), measure="amount_cny",
        statement="公司盈利预测", quote_text=f"预计公司全年归母净利润为{value}元。",
    )
    return BrokerClaimItem(**{**data, **kwargs})


def report(claims, disclosures=(), cutoff="2026-12-20"):
    return build_deterministic_lookback(
        "多氟多", claims, disclosures, stock_code="002407", cutoff=cutoff,
    )


class BuySideScopeTests(TestCase):
    def test_industry_reports_need_direct_attribution(self):
        title = "〔行业研报〕基础化工行业周报 · 多氟多"
        rows = [
            "公司电子材料板块稳健发展，预计 2026-2028 年归母净利润分别为 12/15/18 亿元，每股收益分别为 2/3/4 元。"
        ] * 3 + [
            "中长期油价有望上行。", "行业盈利有望修复。", "能源央企预计受益。", "硫磺价格有望回升。",
            "卫星化学预计新项目投产。", "卫星化学预计新项目投产。", "万华化学改造项目有望完成。",
        ]
        claims = [forecast(str(i), title=title, quote_text=t) for i, t in enumerate(rows)]
        result = report(claims)
        self.assertEqual(result.scope_audit["excluded_count"], 10)
        self.assertEqual(result.scope_audit["uncertain_count"], 3)
        self.assertEqual(result.scope_audit["other_count"], 7)
        self.assertFalse(result.verification_pairs)
        self.assertFalse(result.consensus_estimates)
        direct = forecast("direct", title=title, quote_text="预计多氟多新产能释放将改善公司盈利。")
        self.assertEqual(report([*claims, direct]).verification_pairs[0].left_claim.claim_id, "direct")

    def test_dedicated_report_or_cover_can_resolve_a_pronoun_but_not_a_named_peer(self):
        quote = "预计公司 2026-2028 年归母净利润分别为 12/15/18 亿元。"
        scope = lambda **kw: classify_claim_scope("多氟多", "002407", **kw)[0]
        self.assertEqual(scope(quote_text=quote), "uncertain")
        self.assertEqual(scope(quote_text=quote, cover_text="多氟多（002407）公司研究"), "target")
        self.assertEqual(scope(quote_text=quote, title="多氟多首次覆盖"), "target")
        self.assertEqual(scope(quote_text="预计卫星化学归母净利润增加。", title="多氟多点评"), "other")
        self.assertEqual(scope(quote_text="万华化学和多氟多的订单分别增长。", title="化工周报"), "uncertain")
        self.assertEqual(scope(quote_text="建议关注多氟多。", title="行业周报"), "uncertain")
        self.assertEqual(scope(quote_text="油价上行带动公司成本提升。", title="多氟多点评"), "target")
        self.assertEqual(classify_claim_scope(
            "卫星化学", "002648", title="行业周报", quote_text="预计卫星化学归母净利润增加。",
        )[0], "target")

    def test_assigned_company_and_generated_summary_are_not_source_evidence(self):
        snapshot = {
            "company": {"name": "多氟多新材料股份有限公司", "short_name": "多氟多", "code": "002407"},
            "research_synthesis": {"reports": [{"document_id": "r", "title": "化工行业研报"}]},
        }
        obs = {"document_id": "r", "statement": "多氟多盈利增长", "company": "多氟多",
               "quote": {"page": 6, "text": "预计公司盈利增长。"}}
        self.assertEqual(classify_snapshot_observation(snapshot, obs)[0], "uncertain")
        obs["quote"]["text"] = "预计多氟多盈利增长。"
        self.assertEqual(classify_snapshot_observation(snapshot, obs)[0], "target")
        snapshot["research_source_identity_review"] = {
            "reports": [{"document_id": "r", "anomalies": [{"page": 6}]}],
        }
        self.assertEqual(classify_snapshot_observation(snapshot, obs)[0], "uncertain")

    def test_dedup_keeps_real_broker_disagreement_and_different_forecast_years(self):
        quote = "预计公司2026至2027年归母净利润为100、110元。"
        result = report([
            forecast("a", quote_text=quote),
            forecast("dup", quote_text=quote.replace("公司", "公司 ")),
            forecast("later", value=110, target_period="2027FY", quote_text=quote),
            forecast("b", "乙证券", 130),
        ])
        self.assertEqual(result.scope_audit["duplicate_count"], 1)
        self.assertEqual(result.scope_audit["distinct_quotes"], 2)
        self.assertEqual(result.scope_audit["assessed_count"], 0)
        self.assertEqual(result.scope_audit["pending_count"], 3)
        # The institution sort order may place another broker's quote first.
        pairs = {p.left_claim.claim_id: (i, p) for i, p in enumerate(result.verification_pairs, 1)}
        first, original = pairs["a"]
        self.assertEqual(original.quote_reference, "")
        self.assertEqual(pairs["later"][1].quote_reference, f"[E{first}]")
        self.assertEqual(result.peer_divergences[0].stance, "divergent")
        self.assertEqual(result.consensus_estimates[0].mean_value, Decimal(115))

    def test_undated_or_late_filing_cannot_validate_a_prediction(self):
        for published_at in ("", "2027-04-01"):
            filing = PeriodFinancialSnapshot(period="2026FY", published_at=published_at, parent_profit_cny=100)
            result = report([forecast("a")], [filing])
            self.assertEqual(result.scope_audit["assessed_count"], 0)
            self.assertFalse(result.dimension_summaries[0].fully_fulfilled)
        result = report([forecast("a")], [filing], cutoff="2027-04-02")
        self.assertEqual(result.scope_audit["assessed_count"], 1)
        self.assertEqual(result.dimension_summaries[0].fully_fulfilled, 1)

    def test_archive_projection_drops_stale_notes_consensus_and_unsupported_hits(self):
        saved = report([forecast("a"), forecast("b", "乙证券", 130)]).model_dump(mode="json")
        saved.pop("scope_audit")
        saved["dimension_notes"] = ["过时引用 [E2]"]
        saved["verification_pairs"][1]["left_claim"]["quote_text"] = "预计万华化学盈利增长。"
        saved["verification_pairs"][0].update(status="fully_fulfilled", status_label="已兑现")
        snapshot = {"broker_thesis_lookback": saved}
        before = deepcopy(snapshot)
        cleaned = screen_archived_lookback(snapshot)
        self.assertEqual(snapshot, before)
        self.assertEqual(cleaned["scope_audit"]["other_count"], 1)
        self.assertEqual(cleaned["total_claims_tracked"], 1)
        self.assertEqual(cleaned["verification_pairs"][0]["status"], "pending_observation")
        for key in ("peer_divergences", "consensus_estimates", "dimension_notes"):
            self.assertFalse(cleaned[key])
        self.assertEqual(screen_archived_lookback({"broker_thesis_lookback": cleaned}), cleaned)
