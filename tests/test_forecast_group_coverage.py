"""Uncertain model alignment must not hide an independently proved forecast row."""

import copy
from decimal import Decimal

import pytest

from viewpoint_archive.conclusion_groups import group_results


def quote(document, text):
    return {"document_id": document, "page": 1, "text": text, "start": 0,
            "end": len(text), "source_sha256": "a" * 64, "text_sha256": "b" * 64}


def forecast_row(year="2026", old="237", new="206"):
    before, after = quote("old", "预计归母利润" + old + "亿元"), quote("new", "预计归母利润" + new + "亿元")
    return {"year": year, "metric": "归母净利润", "status": "reported_comparison",
            "old": {"value": old, "unit": "亿", "quote": before, "comparable_as_point": True},
            "new": {"value": new, "unit": "亿", "quote": after, "comparable_as_point": True},
            "difference": str(Decimal(new) - Decimal(old)), "conclusion": "同目标年列示预测变化",
            "basis": "仅证明原文列示修订", "candidates": {"old": [{"quote": before}], "new": [{"quote": after}]}}


def point(row, side, subject="公司整体"):
    return {"claim": {"kind": "forecast", "subject": subject, "metric": row["metric"],
                      "period": row["year"], "measure": "amount", "raw_metric": "归母利润"},
            "verified_quote": row[side]["quote"]}


def finding(identifier, old=None, new=None, row=None):
    result = {"id": identifier, "kind": "uncertain", "old": old, "new": new}
    if row is not None:
        result["reported_forecast_comparison"] = row
    return result


def test_one_sided_context_does_not_consume_valid_independent_forecast_rows():
    rows = [forecast_row(), forecast_row("2027", "263", "226")]
    snapshot = {"forecast_comparisons": rows,
                "findings": [finding("old-" + row["year"], old=point(row, "old")) for row in rows]}
    groups = group_results(snapshot)
    assert [(item["type"], item["row"]["year"]) for item in groups["confirmed_change"]] == [
        ("forecast", "2026"), ("forecast", "2027")]
    assert len(groups["possible_change"]) == 2


def test_alias_mismatch_does_not_hide_source_bound_forecast_revision():
    row = forecast_row()
    snapshot = {"forecast_comparisons": [row], "findings": [
        finding("old-only", old=point(row, "old")),
        finding("new-only", new=point(row, "new", "海尔智家"))]}
    groups = group_results(snapshot)
    assert [item["type"] for item in groups["confirmed_change"]] == ["forecast"]
    assert len(groups["possible_change"]) == 2


@pytest.mark.parametrize("new, category", [("206", "confirmed_change"), ("237", "unchanged")])
def test_confirmed_two_sided_finding_avoids_duplicate_forecast_row(new, category):
    row = forecast_row(new=new)
    snapshot = {"forecast_comparisons": [row], "findings": [
        finding("paired", point(row, "old"), point(row, "new"), row)]}
    groups = group_results(snapshot)
    assert [(item["type"], item["id"]) for item in groups[category]] == [("finding", "paired")]
    assert not groups["possible_change"]


def test_invalid_forecast_proof_is_not_promoted_when_alignment_is_uncertain():
    row = forecast_row()
    row["new"]["quote"] = {"text": "未定位原文"}
    groups = group_results({"forecast_comparisons": [row], "findings": []})
    assert not groups["confirmed_change"]
    assert [item["type"] for item in groups["possible_change"]] == ["forecast"]


def test_regrouping_does_not_mutate_immutable_snapshot():
    row = forecast_row()
    snapshot = {"forecast_comparisons": [row], "findings": [finding("one-side", old=point(row, "old"))]}
    previous = copy.deepcopy(snapshot)
    group_results(snapshot)
    assert snapshot == previous
