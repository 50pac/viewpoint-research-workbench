"""Only an issuer's source-proven restated comparative may bridge adjustment flags."""
import copy
import json
from datetime import date

import pytest
from test_financial_dimensions_halfyear import halfyear_pdf
from test_financial_dimensions_quarter import quarter_pdf
from test_financial_interpretation import bundle, by_key

from viewpoint_archive.financial_dimensions import analyze_dimension_evidence
from viewpoint_archive.financial_interpretation import _Report, _Unavailable, build_financial_interpretation


def source(tmp_path, *, halfyear=True, year=2026, restated=True):
    if halfyear:
        evidence = halfyear_pdf(tmp_path / f"half-{year}-{restated}.pdf", year=year, restated=restated)
        identity = f"600001-{year}H1"
    else:
        evidence = quarter_pdf(tmp_path / "quarter.pdf", restated=restated)
        identity = "600001-2025Q1"
    return analyze_dimension_evidence(evidence, identity)


@pytest.mark.parametrize("halfyear", [False, True])
def test_same_report_current_and_restated_comparatives_produce_gross_and_profit_readings(tmp_path, halfyear):
    result = source(tmp_path, halfyear=halfyear)
    data = bundle(result)
    before = json.dumps(data, ensure_ascii=False, sort_keys=True)
    interpreted = build_financial_interpretation(data)
    assert json.dumps(data, ensure_ascii=False, sort_keys=True) == before
    findings = by_key(interpreted)
    for key in ("gross_margin_relationship", "profit_relationship", "parent_profit_quality"):
        finding = findings[key]
        assert finding["status"] == "calculated"
        assert {v["adjustment"] for v in finding["inputs"]} == {"not_stated", "restated"}
        assert {v["pdf_sha256"] for v in finding["inputs"]} == {result.pdf_sha256}
        assert any("采用本份报告已重述" in text and "跨版本冲突已解除" in text for text in finding["limitations"])
        assert finding["conclusion"].startswith("按本报告重述后的比较口径，")
    assert "44.44%" in findings["gross_margin_relationship"]["conclusion"]
    assert "40.00%" in findings["gross_margin_relationship"]["conclusion"]
    quality = findings["parent_profit_quality"]
    assert any(v["metric"] == "parent_profit_ex_nonrecurring" and v["statement"] == "key_accounting"
               for v in quality["inputs"])
    assert "70.00元" in quality["conclusion"] and "60.00元" in quality["conclusion"]
    assert not any("跨版本冲突" in text for text in findings["cash_profit_support"]["limitations"])


def test_old_original_is_not_substituted_for_the_new_reports_restated_comparative(tmp_path):
    current = _Report(bundle(source(tmp_path))["reports"][0])
    old = _Report(bundle(source(tmp_path, year=2025, restated=False))["reports"][0])
    current.values = [value for value in current.values
                      if value.temporal != "duration" or value.end.year != 2025] + [
        value for value in old.values if value.temporal == "duration" and value.end.year == 2025]
    with pytest.raises(_Unavailable, match="原件来源不一致"):
        current.join([("revenue", "current"), ("revenue", "prior")])


@pytest.mark.parametrize("mutation", ["wrong_period", "unknown_adjustment", "no_relative_proof", "wrong_filing",
                                      "wrong_currency", "wrong_scope", "instant", "reversed_flags"])
def test_same_disclosure_bridge_refuses_noncomparable_or_unproven_inputs(tmp_path, mutation):
    report = _Report(bundle(source(tmp_path))["reports"][0])
    values = [report.pick("revenue", "current"), report.pick("revenue", "prior")]
    changes = {
        "wrong_period": {"end": date(2025, 9, 30)},
        "unknown_adjustment": {"adjustment": "adjusted"},
        "no_relative_proof": {"statement": "bound_bundle", "relative_proof": None},
        "wrong_filing": {"filing_id": "600001-2025H1"},
        "wrong_currency": {"currency": "USD"},
        "wrong_scope": {"scope": "parent"},
        "instant": {"temporal": "instant", "start": date(2025, 6, 30)},
        "reversed_flags": {"adjustment": "not_stated"},
    }
    values[1] = values[1].model_copy(update=changes[mutation])
    if mutation == "reversed_flags":
        values[0] = values[0].model_copy(update={"adjustment": "restated"})
    assert not report._same_disclosure_restated_comparison(values)


@pytest.mark.parametrize("mutation", ["different_declaration", "missing_anchor", "altered_anchor", "unknown_proof"])
def test_source_declaration_and_six_summary_anchors_cannot_be_mutated_after_validation(tmp_path, mutation):
    report = _Report(bundle(source(tmp_path))["reports"][0])
    values = [report.pick("parent_profit_ex_nonrecurring", "current"),
              report.pick("parent_profit_ex_nonrecurring", "prior")]
    proof = copy.deepcopy(values[1].relative_proof)
    if mutation == "missing_anchor":
        proof["anchors"] = proof["anchors"][:-1]
    elif mutation == "altered_anchor":
        proof["anchors"][0]["amount_cny"] = "999999999"
    elif mutation == "unknown_proof":
        proof["version"] = "invented"
    else:
        # Even if a caller rewrites a nested mutable object, this bridge must
        # re-run original coordinate/fingerprint validation before accepting it.
        from viewpoint_archive.financial_proof_codec import decode_relative_proof

        nested = decode_relative_proof(proof["anchors"][0]["relative_proof"])
        nested["restatement_answer"]["exact_text"] = "追溯调整或重述：否"
        proof["anchors"][0]["relative_proof"] = nested
    values[1] = values[1].model_copy(update={"relative_proof": proof})
    assert not report._same_disclosure_restated_comparison(values)


def test_competing_adjustment_candidate_stays_rejected_instead_of_using_the_exception(tmp_path):
    report = _Report(bundle(source(tmp_path))["reports"][0])
    prior = report.pick("revenue", "prior")
    report.values.append(prior.model_copy(update={"statement": "bound_bundle", "relative_proof": None,
                                                 "adjustment": "not_stated", "observation_id": "competing"}))
    with pytest.raises(_Unavailable, match="竞争金额或调整口径"):
        report.join([("revenue", "current"), ("revenue", "prior")])


def test_unrestated_reports_keep_their_existing_limitation_shape(tmp_path):
    result = build_financial_interpretation(bundle(source(tmp_path, year=2025, restated=False)))
    assert "gross_margin_relationship" in by_key(result)
    assert all(not any("跨版本冲突" in note for note in row["limitations"]) for row in result["conclusions"])


def test_restatement_exception_does_not_bridge_unpaired_cross_metric_periods(tmp_path):
    report = _Report(bundle(source(tmp_path))["reports"][0])
    with pytest.raises(_Unavailable, match="调整状态"):
        report.join([("revenue", "current"), ("cost_of_sales", "prior")])
