"""A selected range plans comparable originals without silently choosing versions."""

import copy
import hashlib

import pytest

from viewpoint_archive.financial_range_analysis import build_comparison_card, build_range_plan


def report(year, kind="FY", *, document_id=None, sha=None, company="000630", published_at=None):
    identity = f"{company}-{year}{kind}"
    return {"filing_id": identity, "document_id": document_id or identity,
            "source_sha256": sha or hashlib.sha256(identity.encode()).hexdigest(),
            "published_at": published_at or f"{year + (kind == 'FY')}-04-30"}


def test_same_kinds_are_paired_by_nearest_year_and_input_is_not_rewritten():
    reports = [report(2025, "H1"), report(2023), report(2024), report(2026, "H1"), report(2025)]
    before = copy.deepcopy(reports)
    result = build_range_plan(reports)
    assert reports == before
    assert result == build_range_plan(list(reversed(reports)))
    assert result["schema_version"] == "financial-range-v1"
    assert [(p["old_filing_id"], p["new_filing_id"]) for p in result["pairs"]] == [
        ("000630-2025H1", "000630-2026H1"), ("000630-2024FY", "000630-2025FY"),
        ("000630-2023FY", "000630-2024FY")]
    assert result["pairs"][0]["label"] == "2025年半年度与2026年半年度"
    assert not result["version_groups"] and not result["gaps"]


def test_year_end_and_interim_never_become_a_direct_growth_pair():
    result = build_range_plan([report(2025), report(2026, "Q1"), report(2026, "H1"), report(2026, "Q3")])
    assert not result["pairs"]
    assert len(result["gaps"]) == 4
    assert all("逐份阅读" in gap for gap in result["gaps"])


def test_missing_years_are_explicit_and_the_comparison_is_not_year_over_year():
    result = build_range_plan([report(2023), report(2026)])
    assert len(result["pairs"]) == 1
    assert result["pairs"][0]["label"] == "2023年年度与2026年年度"
    assert any("2024年、2025年" in gap and "不称同比" in gap and "不自动年化" in gap
               for gap in result["gaps"])


def test_same_hash_aliases_are_one_original_and_do_not_form_false_version_groups():
    first = report(2025)
    alias = {**first, "document_id": "alias", "published_at": "2026-05-01"}
    result = build_range_plan([report(2024), first, alias])
    assert len(result["pairs"]) == 1 and not result["version_groups"]
    assert result["pairs"][0]["new_document_id"] == min(first["document_id"], "alias")
    assert any("同一原件的重复登记" in gap for gap in result["gaps"])


def test_competing_versions_are_retained_and_that_period_is_not_auto_selected():
    current = report(2025)
    replacement = report(2025, document_id="restated-2025", sha="b" * 64, published_at="2026-09-30")
    result = build_range_plan([report(2024), current, report(2026), replacement])
    assert result["version_groups"] == [{"filing_id": "000630-2025FY",
        "document_ids": sorted([current["document_id"], replacement["document_id"]])}]
    assert [(p["old_filing_id"], p["new_filing_id"]) for p in result["pairs"]] == [
        ("000630-2024FY", "000630-2026FY")]
    assert any("未按发布日期静默择一" in gap for gap in result["gaps"])
    assert not any("2025FY" in p["old_filing_id"] or "2025FY" in p["new_filing_id"] for p in result["pairs"])


def test_same_hash_registered_as_different_periods_is_not_assumed_to_prove_both():
    bad = report(2025, sha="c" * 64)
    wrong = report(2026, sha="c" * 64)
    result = build_range_plan([report(2024), bad, wrong])
    assert not result["pairs"]
    assert any("同一原件被登记为不同报告期间" in gap for gap in result["gaps"])


def test_same_document_id_with_different_originals_is_not_picked_by_order():
    reports = [report(2024), report(2025, document_id="conflict"), report(2025, document_id="conflict", sha="d" * 64)]
    result = build_range_plan(reports)
    assert not result["pairs"] and result == build_range_plan(list(reversed(reports)))
    assert any("同一财报登记编号" in gap for gap in result["gaps"])


def test_different_companies_do_not_create_any_automatic_comparisons():
    result = build_range_plan([report(2024), report(2025), report(2026, company="600001")])
    assert not result["pairs"]
    assert any("不同证券代码" in gap for gap in result["gaps"])


@pytest.mark.parametrize("field,value,expected", [
    ("filing_id", None, "尚未唯一识别"), ("filing_id", "2025年报", "尚未唯一识别"),
    ("filing_id", "000630-2025Q2", "尚未唯一识别"), ("document_id", "", "登记编号"),
    ("source_sha256", None, "指纹"), ("source_sha256", "not-a-hash", "指纹"),
])
def test_unidentified_or_unfingerprinted_materials_are_gaps_not_guessed(field, value, expected):
    current = report(2025)
    current[field] = value
    result = build_range_plan([report(2024), current])
    assert not result["pairs"]
    assert any(expected in gap for gap in result["gaps"])


def test_each_supported_report_kind_stays_distinct():
    reports = [report(year, kind) for kind in ("FY", "Q1", "H1", "Q3") for year in (2024, 2025)]
    result = build_range_plan(reports)
    assert {pair["period_kind"] for pair in result["pairs"]} == {"FY", "H1", "Q1", "Q3"}
    assert len(result["pairs"]) == 4
    assert all(pair["old_filing_id"][-2:] == pair["new_filing_id"][-2:] for pair in result["pairs"])


def test_limit_is_on_selected_records_and_does_not_silently_truncate_duplicates():
    with pytest.raises(ValueError, match="未静默截取"):
        build_range_plan([report(2025)] * 15)
    assert len(build_range_plan([report(2025)] * 14)["gaps"]) == 2


def test_empty_and_invalid_record_structure_is_explicit():
    empty = build_range_plan([])
    assert empty == {"schema_version": "financial-range-v1", "rules_sha256": empty["rules_sha256"],
                     "pairs": [], "gaps": [], "version_groups": [], "material_groups": []}
    assert len(empty["rules_sha256"]) == 64
    assert build_range_plan([None, "unknown"])["gaps"]
    with pytest.raises(ValueError, match="记录列表"):
        build_range_plan({"filing_id": "000630-2025FY"})


def test_unknown_source_in_a_period_prevents_picking_a_known_version_as_if_unambiguous():
    unknown = {**report(2025), "document_id": "unknown-source", "source_sha256": None}
    result = build_range_plan([report(2024), report(2025), unknown])
    assert not result["pairs"]
    assert any("指纹" in gap for gap in result["gaps"])


def test_material_groups_sort_annual_and_all_interim_periods_before_analysis():
    reports = [report(2026, "Q3"), report(2025), report(2026, "H1"), report(2024),
               report(2026, "Q1"), report(2025, "Q3")]
    before = copy.deepcopy(reports)
    result = build_range_plan(reports)
    assert result == build_range_plan(list(reversed(reports)))
    assert reports == before
    assert result["material_groups"] == [
        {"key": "annual", "label": "年报", "document_ids": ["000630-2024FY", "000630-2025FY"]},
        {"key": "interim", "label": "季度及中期财报", "document_ids": [
            "000630-2025Q3", "000630-2026Q1", "000630-2026H1", "000630-2026Q3"]}]


def test_material_groups_keep_competing_versions_in_publication_order_then_identifier():
    versions = [report(2025, "H1", document_id="later", sha="b" * 64, published_at="2025-09-30"),
                report(2025, "H1", document_id="beta", sha="c" * 64, published_at="2025-08-30"),
                report(2025, "H1", document_id="alpha", sha="d" * 64, published_at="2025-08-30")]
    result = build_range_plan(versions)
    assert result == build_range_plan(list(reversed(versions)))
    assert result["material_groups"] == [{"key": "interim", "label": "季度及中期财报",
        "document_ids": ["alpha", "beta", "later"]}]
    assert not result["pairs"] and len(result["version_groups"]) == 1


def test_unclassified_materials_and_missing_fingerprints_are_still_visible_for_individual_reading():
    unknown = [{"document_id": "unknown-b", "filing_id": None, "source_sha256": "e" * 64,
                "published_at": "2025-08-30"},
               {"document_id": "unknown-a", "filing_id": "unrecognised", "source_sha256": "f" * 64,
                "published_at": "2025-08-20"}]
    missing_hash = {**report(2026, "Q1", document_id="missing-hash"), "source_sha256": None}
    result = build_range_plan([*unknown, missing_hash])
    assert result["material_groups"] == [
        {"key": "interim", "label": "季度及中期财报", "document_ids": ["missing-hash"]},
        {"key": "unclassified", "label": "待识别期间的财报", "document_ids": ["unknown-a", "unknown-b"]}]
    assert result == build_range_plan([missing_hash, *reversed(unknown)])


def test_material_group_duplicates_are_one_original_but_period_identity_conflict_is_not_guessed():
    original = report(2025, document_id="original")
    duplicate = {**original, "document_id": "duplicate"}
    result = build_range_plan([original, duplicate])
    assert result["material_groups"] == [{"key": "annual", "label": "年报", "document_ids": ["duplicate"]}]
    conflicting = {**original, "filing_id": "000630-2026FY", "document_id": "other-period"}
    result = build_range_plan([original, conflicting])
    assert result["material_groups"] == [{"key": "unclassified", "label": "待识别期间的财报",
        "document_ids": ["original"]}]
    assert not result["pairs"]


@pytest.mark.parametrize("status,difference,category", [
    ("calculated", "50", "confirmed_change"), ("calculated", "0", "unchanged"),
    ("not_comparable", None, "possible_change"), ("calculated", "NaN", "possible_change"),
    ("calculated", None, "possible_change"),
])
def test_comparison_card_is_a_stable_complete_projection_of_the_verified_row(status, difference, category):
    pair = {"old_document_id": "old", "new_document_id": "new", "old_filing_id": "000630-2024H1",
            "new_filing_id": "000630-2025H1", "period_kind": "H1", "label": "2024年半年度与2025年半年度"}
    row = {"metric": "revenue", "status": status, "difference_cny": difference, "change_pct": "50",
           "formula": "150 - 100", "conclusion": "同口径列示revenue由100元变为150元，差额50元。",
           "economic_comparability": "仅对照来源列示金额。", "gaps": [],
           "old": {"amount_cny": "100", "observation_id": "one"},
           "new": {"amount_cny": "150", "observation_id": "two"}}
    comparison = {"scope": "保留原件与重述边界。", "comparisons": [row]}
    before = copy.deepcopy((pair, comparison, row))
    actual = build_comparison_card(pair, comparison, row, 2, 3, source_sha256="a" * 64, cutoff="2025-09-30")
    assert (pair, comparison, row) == before
    assert actual == build_comparison_card(pair, comparison, row, 2, 3, source_sha256="a" * 64, cutoff="2025-09-30")
    assert actual == {"id": "range-comparison-2-3", "title": pair["label"] + "：营业收入", "category": category,
        "conclusion": "同口径列示营业收入由100元变为150元，差额50元。",
        "business_meaning": row["economic_comparability"], "comparison": row,
        "fact_type": "selected_financial_comparison", "status": status, "filing_id": "000630-2025H1",
        "document_id": "new", "comparison_document_ids": ["old", "new"], "cutoff": "2025-09-30",
        "pdf_sha256": "a" * 64, "scope": pair["label"] + "；" + comparison["scope"],
        "values": [row["old"], row["new"]], "calculations": [{"formula": "150 - 100",
            "difference_cny": difference, "change_pct": "50"}], "limitations": [row["economic_comparability"]]}
    # Presentation corrections cannot mutate the stored comparison input.
    actual["comparison"]["old"]["amount_cny"] = "999999999"
    assert (pair, comparison, row) == before
