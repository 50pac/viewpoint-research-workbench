"""Regression tests for comparative columns and the modern research bridge."""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from viewpoint_archive.analysis_workflow import attach_modern_research_layers
from viewpoint_archive.buy_side_bridge import dated_for_valuation
from viewpoint_archive.two_year_financial_review import period_snapshots_from_financial_result
from viewpoint_archive.valuation_context import (
    DailyMarketPoint,
    ValuationContextGenerator,
    compute_pit_valuation_series,
    pit_financials_from_periods,
)


def _cell(metric, year, amount, end="09-30", **kw):
    return {
        "metric": metric, "scope": "consolidated", "currency": "CNY", "temporal": "duration",
        "start": f"{year}-01-01", "end": f"{year}-{end}", "amount_cny": amount,
        "adjustment": "not_stated", "evidence": [{"role": "value", "physical_page": 7}],
        **kw,
    }


def _snapshot():
    return {
        "analysis_spec": {
            "company": {"code": "600001", "name": "甲样本"}, "mode": "financial", "cutoff": "2026-11-01",
        },
        "financial_result": {
            "reports": [{
                "filing_id": "600001-2025FY", "document_id": "fy", "published_at": "2026-03-31",
                "dimensions": {"values": [
                    _cell("parent_profit", 2025, "120", "12-31"),
                    _cell("revenue", 2025, "1000", "12-31"),
                ]},
            }],
            "supporting_reports": [{
                "filing_id": "600001-2026Q3", "document_id": "q3", "published_at": "2026-10-28",
                "source_sha256": "a" * 64,
                "dimensions": {"values": [
                    _cell("parent_profit", 2026, "100"),
                    _cell("parent_profit", 2025, "-20"),
                    _cell("revenue", 2026, "800"),
                    _cell("revenue", 2025, "700"),
                ]},
            }],
        },
        "valuation_market_points": [
            {"trade_date": t, "close_price": "24", "total_shares": "100"}
            for t in ("2026-10-27", "2026-10-28", "2026-10-29")
        ],
    }


def _records(snapshot):
    return pit_financials_from_periods(period_snapshots_from_financial_result(snapshot), snapshot=snapshot)


def test_comparison_only_becomes_visible_on_actual_disclosure_and_adds_no_history():
    s = _snapshot()
    records = _records(s)
    [comp] = [r for r in records if r.comparison_only]
    assert comp.period == "2025Q3" and comp.published_at == "2026-10-28"
    assert comp.document_id == "q3" and comp.source_sha256 == "a" * 64
    assert comp.click_target == "evidence://q3#page=7"
    assert comp.parent_profit_cny == -20 and comp.shareholders_equity_cny is None
    prices = [DailyMarketPoint.model_validate(p) for p in s["valuation_market_points"]]
    series, markers, _ = compute_pit_valuation_series(prices, records)
    assert [p.ttm_parent_profit_cny for p in series] == [120, 240, 240]
    assert [p.ttm_revenue_cny for p in series] == [1000, 1100, 1100]
    assert [p.pe_ttm for p in series] == [Decimal("20"), Decimal("10"), Decimal("10")]
    assert [m.period for m in markers] == ["2026Q3"]


def test_wrong_basis_is_rejected_per_metric_even_if_the_period_end_matches():
    for invalid in (
        {"scope": "parent"}, {"currency": "USD"}, {"start": "2025-07-01"},
        {"adjustment": "restated"}, {"end": "2025-06-30"}, {"pdf_sha256": "b" * 64},
        {"amount_cny": "NaN"}, {"amount_cny": "bad"}, {"temporal": "instant"},
        {"filing_id": "600002-2026Q3"}, {"start": ""},
    ):
        s = _snapshot()
        values = s["financial_result"]["supporting_reports"][0]["dimensions"]["values"]
        values[1].update(invalid)
        [comp] = [r for r in _records(s) if r.comparison_only]
        assert comp.parent_profit_cny is None and comp.revenue_cny == 700, invalid
    values[1] = _cell("parent_profit", 2025, "0")
    assert next(r for r in _records(s) if r.comparison_only).parent_profit_cny == 0
    values.append(_cell("parent_profit", 2025, "5"))
    assert next(r for r in _records(s) if r.comparison_only).parent_profit_cny is None


def test_public_listing_can_delay_but_never_advance_the_basis():
    s = _snapshot()
    docs = {"q3": SimpleNamespace(id="q3", meta=SimpleNamespace(
        published_at=date(2026, 10, 28), date_note="目录原标示日期2026-10-29", date_conflict=False,
    ))}
    periods = period_snapshots_from_financial_result(s)
    dated = dated_for_valuation(periods, None, docs)
    assert periods[-1].published_at == "2026-10-28"
    assert dated[-1].published_at == "2026-10-29"
    s["analysis_spec"]["cutoff"] = "2026-10-28"
    assert not any(r.comparison_only for r in pit_financials_from_periods(dated, snapshot=s))
    s["analysis_spec"]["company"]["code"] = "600002"
    assert not any(r.comparison_only for r in _records(s))


def test_modern_workflow_feeds_valuation_facts_without_creating_extra_review_periods():
    s = _snapshot()
    review = {
        "headline": "样本", "how_it_makes_money": {"summary": "主业"},
        "what_changed": [{"title": "利润", "disclosed_fact": "归母净利润为100元", "period_span": "2026Q3",
                          "direction": "improving"}],
    }
    # Only replace the review writer, so the actual valuation calculation runs.
    with patch("viewpoint_archive.two_year_financial_review.TwoYearFinancialReviewGenerator.generate") as writer:
        writer.return_value.model_dump.return_value = review
        with patch.object(ValuationContextGenerator, "generate", autospec=True,
                          side_effect=ValuationContextGenerator.generate) as generate:
            attach_modern_research_layers(None, s, {}, use_ai=False)
    assert {p.period for p in writer.call_args.args[1]} == {"2025FY", "2026Q3"}
    summary = generate.call_args.kwargs["operational_review_summary"]
    assert summary["what_changed"][0]["summary"] == "归母净利润为100元"
    assert summary["what_changed"][0]["direction"] == "improving"
    assert Decimal(s["valuation_context"]["latest_snapshot"]["ttm_parent_profit_cny"]) == 240


def test_risks_use_the_selected_report_cover_and_target_filter():
    obs = {
        "nature": "risk", "metric": "风险事项", "statement": "下游需求低于预期",
        "institution": "甲机构", "published_at": "2026-01-01", "document_id": "a",
    }
    s = {
        "analysis_spec": {
            "mode": "research", "company": {"name": "甲样本", "code": "600001", "short_name": "样本"},
            "report_document_ids": ["a"], "cutoff": "2026-02-01",
        },
        "research_synthesis": {"observations": [
            obs, {**obs, "document_id": "b"}, {**obs, "published_at": "2026-03-01"},
        ]},
    }
    docs = {"a": SimpleNamespace(pages=[SimpleNamespace(text="行业研究" + "甲" * 300)])}
    with patch("viewpoint_archive.company_claim_scope.classify_claim_scope", return_value=("other", "其他公司")) as scope:
        attach_modern_research_layers(None, s, docs, use_ai=False)
    assert scope.call_count == 1
    assert len(scope.call_args.kwargs["cover_text"]) == 250
    assert scope.call_args.kwargs["aliases"] == ("样本",)
    assert "broker_thesis_lookback" not in s
