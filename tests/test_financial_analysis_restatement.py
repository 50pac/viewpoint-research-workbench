"""The normal financial workflow must preserve proven adjusted comparative arithmetic."""
import copy
import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_financial_interpretation_restatement import source

from viewpoint_archive._financial_values import Arithmetic, compare_values
from viewpoint_archive.analysis_workflow import _analyze_prepared_dimensions
from viewpoint_archive.financial_analysis import (
    FinancialAnalysis,
    _compare_disclosed_values,
    _metric,
    analyze_filing,
    financial_insights,
)


def prepared(result):
    row = {"filing_id": result.filing_id, "dimensions": result.model_dump(mode="json"),
           "intake_id": "isolated-fixture", "reading": {"source_sha256": result.pdf_sha256}}
    document = SimpleNamespace(id="test-original", sha256=result.pdf_sha256)
    return FinancialAnalysis.model_validate(_analyze_prepared_dimensions(row, document))


@pytest.mark.parametrize("halfyear", [False, True])
def test_prepared_workflow_reuses_adjusted_comparative_proof_without_rewriting_originals(tmp_path, halfyear):
    result = source(tmp_path, halfyear=halfyear)
    before = result.model_dump_json()
    report = prepared(result)
    assert result.model_dump_json() == before
    by = {c.metric: c for c in report.comparisons}
    for metric in ("revenue", "parent_profit", "parent_profit_ex_nonrecurring", "operating_cash_flow"):
        row = by[metric]
        assert row.result.status == "calculated"
        assert row.prior.adjustment == "restated" and row.current.adjustment == "not_stated"
        assert not isinstance(compare_values(row.prior, row.current), Arithmetic)
        assert "按本报告调整后的上期比较列" in row.result.conclusion
        assert "内生增长已独立证明" in row.result.basis
        assert row.arithmetic.difference_cny == row.current.amount_cny - row.prior.amount_cny
    assert by["parent_profit"].arithmetic.ratio.display_percent == "28.57"
    assert by["parent_profit_ex_nonrecurring"].arithmetic.ratio.display_percent == "33.33"
    assert all(insight.status == "calculated" for insight in report.insights)
    assert all(any("上期比较列" in text for text in row.limitations) for row in report.insights)
    replayed = FinancialAnalysis.model_validate_json(report.model_dump_json())
    assert financial_insights(replayed.comparisons, replayed.dimensions) == report.insights
    assert json.loads(before) == result.model_dump(mode="json")


def test_ordinary_unknown_flags_and_legacy_record_shapes_are_unchanged(tmp_path):
    report = prepared(source(tmp_path, restated=False))
    assert all("调整后的上期" not in c.result.basis for c in report.comparisons)
    assert FinancialAnalysis.model_validate_json(report.model_dump_json()) == report


def test_flag_difference_alone_or_missing_complete_source_proof_is_not_a_bridge(tmp_path):
    report = prepared(source(tmp_path))
    row = next(c for c in report.comparisons if c.metric == "revenue")
    assert not isinstance(_compare_disclosed_values(row.prior, row.current), Arithmetic)
    dimensions = report.dimensions.model_copy(update={"values": tuple(
        v.model_copy(update={"statement": "bound_bundle", "relative_proof": None})
        if v.observation_id == row.prior.observation_id else v for v in report.dimensions.values)})
    assert not isinstance(_compare_disclosed_values(row.prior, row.current, dimensions), Arithmetic)


@pytest.mark.parametrize("mutation", ["different_source", "different_row", "scale", "interval", "proof", "foreign_anchors"])
def test_incomplete_or_nonmatching_bridge_cannot_overrule_frozen_source_row_unit_or_period_checks(tmp_path, mutation):
    report = prepared(source(tmp_path))
    row = next(c for c in report.comparisons if c.metric == "parent_profit")
    prior, dimensions = row.prior, report.dimensions
    if mutation == "different_source":
        prior = prior.model_copy(update={"pdf_sha256": "f" * 64})
    elif mutation == "different_row":
        prior = prior.model_copy(update={"row": prior.row.model_copy(update={"row_id": "unrelated-note"})})
    elif mutation == "scale":
        prior = prior.model_copy(update={"scale": "万元", "amount_cny": prior.amount_cny * Decimal(10000)})
    elif mutation == "interval":
        prior = prior.model_copy(update={"interval": prior.interval.model_copy(update={"end": date(2025, 9, 30)})})
    else:
        originals = list(dimensions.values)
        index = next(i for i, value in enumerate(originals) if value.observation_id == prior.observation_id)
        proof = copy.deepcopy(originals[index].relative_proof)
        if mutation == "proof":
            proof["restatement_answer"]["exact_text"] = "追溯调整或重述：否"
        else:
            proof["report"]["exact_text"] = "另一家公司2026年半年度报告"
        originals[index] = originals[index].model_copy(update={"relative_proof": proof})
        dimensions = dimensions.model_copy(update={"values": tuple(originals)})
    assert not isinstance(_compare_disclosed_values(prior, row.current, dimensions), Arithmetic)


def test_competing_unadjusted_amount_does_not_disappear_when_adjusted_pair_is_available(tmp_path):
    report = prepared(source(tmp_path))
    row = next(c for c in report.comparisons if c.metric == "revenue")
    competing = row.prior.model_copy(update={"adjustment": "not_stated", "observation_id": "unadjusted-competitor",
                                           "amount_cny": Decimal(901), "original_decimal": Decimal(901), "raw_value": "901"})
    comparison = _metric((row.prior, row.current, competing), report.filing_id, "revenue", report.dimensions)
    assert comparison.result.status == "not_comparable"
    assert comparison.arithmetic is None


def test_old_originals_are_not_merged_with_new_report_adjusted_comparatives(tmp_path):
    current = prepared(source(tmp_path))
    old = prepared(source(tmp_path, year=2025, restated=False))
    pair = next(c for c in current.comparisons if c.metric == "parent_profit")
    foreign = next(c for c in old.comparisons if c.metric == "parent_profit").current
    result = analyze_filing((pair.current, foreign), current.filing_id, "receipt", dimensions=current.dimensions)
    assert next(c for c in result.comparisons if c.metric == "parent_profit").arithmetic is None
