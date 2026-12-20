"""Regression cases for cumulative-vs-standalone financial reviews."""
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from viewpoint_archive.clickable_evidence import (
    AccountingBasisCheck, DoclingFallbackReport, DocumentEvidenceBundle,
    OriginalIdentity, TableCoordinate, TextSpanLocation, make_quote_anchor, make_table_anchor,
)
from viewpoint_archive.model_optimization import ModelCallCacheStore
from viewpoint_archive.two_year_financial_review import (
    PeriodFinancialSnapshot, TwoYearFinancialReview, TwoYearFinancialReviewGenerator,
    build_quarterly_metrics, period_snapshot_from_evidence_bundle, period_snapshots_from_financial_result,
)


def source(period, values, header="年初至报告期末", quotes=()):
    doc = OriginalIdentity(document_id=period, report_period=period, title=period,
                           company="示例股份", kind="disclosure", source_sha256="a" * 64)
    basis = AccountingBasisCheck(currency="CNY", unit_scale="元", entity_scope="consolidated",
                                 period_basis="cumulative", verified=True)
    names = ("营业收入", "营业成本", "归属于上市公司股东的净利润", "经营活动产生的现金流量净额", "购建长期资产资本开支")
    anchors = [
        make_table_anchor(
            doc, label=f"看核心财务指标 · {label}", anchor_kind="table_cell",
            exact_text=f"{label}：{value}", basis=basis,
            table_coord=TableCoordinate(physical_page=2, table_index=0, row=i, col=1,
                                        row_label=label, column_header=header, bbox=(2, 2, 30, 10)),
        ) for i, (label, value) in enumerate(zip(names, values)) if value is not None
    ]
    for i, quote in enumerate(quotes):
        anchors.append(make_quote_anchor(
            doc, label="看管理层解释", anchor_kind="management_explanation", exact_text=quote,
            text_span=TextSpanLocation(physical_page=5 + i, start=0, end=len(quote)),
        ))
    return period_snapshot_from_evidence_bundle(DocumentEvidenceBundle(
        original=doc, anchors=tuple(anchors), docling_report=DoclingFallbackReport(available=False),
    ))


class TestBuySideFacts(unittest.TestCase):
    def test_rounded_filing_sample_keeps_ytd_and_quarterly_margins_separate(self):
        # Rounded examples in 100 million CNY, treated as unitless inputs to check ratios.
        data = [
            PeriodFinancialSnapshot(period="2025FY", revenue_cny="94.34", parent_profit_cny="2.13"),
            PeriodFinancialSnapshot(period="2026Q1", revenue_cny="32.16", parent_profit_cny="3.76",
                                    operating_cash_flow_cny="-6.88", gross_margin_pct="27.61"),
            PeriodFinancialSnapshot(period="2026H1", revenue_cny="70.36", parent_profit_cny="5.12",
                                    operating_cash_flow_cny="3.36"),
            PeriodFinancialSnapshot(period="2026Q3", revenue_cny="109.27", parent_profit_cny="5.92",
                                    operating_cash_flow_cny="15.78", gross_margin_pct="18.57"),
        ]
        review = TwoYearFinancialReviewGenerator().generate("示例股份", data, use_ai=False)
        rows = review.quarterly_metrics
        self.assertEqual([q.period for q in rows], ["2026Q1", "2026Q2", "2026Q3"])
        self.assertEqual([q.operating_cash_flow_cny for q in rows], list(map(Decimal, ["-6.88", "10.24", "12.42"])))
        self.assertEqual(rows[2].parent_profit_cny, Decimal("0.80"))
        self.assertEqual(rows[2].revenue_cny, Decimal("38.91"))
        self.assertIsNone(rows[2].gross_margin_pct)
        self.assertIn("2.06%", review.headline)
        self.assertNotIn("已核验", review.headline)
        self.assertNotIn("连续回落", review.model_dump_json())
        self.assertIn("缺少营业成本", "".join(review.uncertainties))
        self.assertEqual(review.evidence_depth_reached, "facts_and_inference")
        self.assertEqual(TwoYearFinancialReview.model_validate_json(review.model_dump_json()).period_metrics, tuple(data))

    def test_amounts_before_ratios_no_skipping_gaps_or_double_counting_q3(self):
        q1 = source("2025Q1", (100, 60, 10, -4, 3))
        h1 = source("2025H1", (300, 240, 15, 4, 5))
        q3 = source("2025Q3", (400, 310, 17, 14, 9))
        fy = source("2025FY", (600, 420, 17, 16, 11), "2025年度")
        rows = build_quarterly_metrics([fy, q3, h1, q1])
        self.assertEqual([q.gross_margin_pct for q in rows], [40, 10, 30, 45])
        self.assertEqual(rows[-1].parent_margin_pct, 0)
        self.assertEqual(rows[-1].source_periods, ("2025Q3", "2025FY"))
        self.assertEqual([q.period for q in build_quarterly_metrics([q1, q3])], ["2025Q1"])
        self.assertIsNone(source("2025Q3", (100, 70, 2), "本报告期").parent_profit_cny)
        self.assertIsNone(source("2025Q3", (100, 70, 2), "上年同期").revenue_cny)

    def test_evidence_follows_metric_amount_and_issuer(self):
        data = [
            source("2025Q1", (100, 60, 10, 4)),
            source("2025H1", (220, 140, 15, 30), quotes=(
                "据行业机构测算，全球市场规模预计增长20%。",
                "报告期内，公司生产效率改善，单位成本下降。",
            )),
        ]
        review = TwoYearFinancialReviewGenerator().generate("示例股份", data, use_ai=False)
        self.assertEqual(len(review.management_explanations), 1)
        self.assertIn("公司生产效率", review.management_explanations[0].statement)
        cash = next(item for item in review.what_changed if item.dimension == "cash_flow")
        self.assertTrue(all("经营活动产生的现金流量净额" in label for label in cash.evidence_labels[:2]))
        self.assertFalse(any("营业收入" in label for label in cash.evidence_labels))
        self.assertEqual(len(cash.evidence_targets), 4)
        mismatch = data[1].model_copy(update={"parent_profit_cny": Decimal("18")})
        rows = build_quarterly_metrics([data[0], mismatch])
        self.assertFalse(any("2025H1#page=2&table=0&row=2" in t for t in rows[-1].evidence_targets))

    def test_financial_dimensions_exclude_wrong_period_and_unbound_observations(self):
        raw = {"financial_result": {"reports": [{
            "filing_id": "000001-2026Q3",
            "dimensions": {"values": [
                {"metric": "revenue", "amount_cny": "90", "start": "2026-07-01", "end": "2026-09-30"},
                {"metric": "revenue", "amount_cny": "200", "start": "2026-01-01", "end": "2026-09-30"},
                {"metric": "cost_of_sales", "amount_cny": "180", "end": "2026-09-30"},
                {"metric": "parent_profit", "amount_cny": "20", "end": "2026-06-30"},
            ]},
            "observations": [{"metric_candidate": "parent_profit", "amount_cny": "25", "binding": "unresolved"}],
        }]}}
        period = period_snapshots_from_financial_result(raw)[0]
        self.assertEqual(period.revenue_cny, 200)
        self.assertEqual(period.cost_of_sales_cny, 180)
        self.assertIsNone(period.parent_profit_cny)

    def test_model_cannot_overwrite_calculations_or_promote_industry_quotes(self):
        class Fake:
            model = "test-grounding"

            def propose(self, task, payload, schema, output_dir, deadline, cancelled, *, reasoning_effort="medium"):
                assert not payload["verified_management_quotes"]
                bad = {"topic": "未核验", "statement": "单季毛利率连续回落至99%", "cited_targets": []}
                return dict(headline="已核验财报，单季毛利率连续回落至99%", revenue_driver_summary="待核",
                            inflections=[], disclosed_facts=[bad], management_explanations=[bad],
                            ai_inferences=[bad], uncertainties=[])

        data = [source("2025Q1", (100, 60, 10, 4)), source("2025H1", (200, 140, 15, 30),
                quotes=("公司预计行业整体产能增长。",))]
        with TemporaryDirectory() as tmp:
            cache = ModelCallCacheStore(Path(tmp) / "cache.sqlite3")
            gen = TwoYearFinancialReviewGenerator(cache=cache, provider=Fake())
            actual = gen.generate("示例股份", data)
            expected = gen.generate("示例股份", data, use_ai=False)
            self.assertEqual(actual.disclosed_facts, expected.disclosed_facts)
            self.assertEqual(actual.headline, expected.headline)
            self.assertEqual(actual.management_explanations, ())
            self.assertNotIn("99%", actual.model_dump_json())


if __name__ == "__main__":
    unittest.main()
