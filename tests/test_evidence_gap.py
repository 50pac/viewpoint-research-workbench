"""Evidence-gap fill: decomposition, point-in-time suggestions, reasons, confirmation."""
import pytest

from viewpoint_archive.evidence_gap import (
    apply_confirmation,
    decompose_claims,
    filing_versions,
    parse_claim_period,
    suggest_gaps,
    summarize,
    tag_claim,
)


def row(finding, status, metric="营业收入", period="2026Q3", cutoff="2026-11-05", kind="fact"):
    return {"finding_id": finding, "side": "new", "status": status, "report_document_id": "r1",
            "claim_metric": metric, "claim_period": period, "claim_measure": "amount", "claim_kind": kind,
            "statement": f"{metric}{period}", "report_cutoff": cutoff}


FILINGS = [
    {"id": "fy25", "kind": "disclosure", "title": "铜陵有色2025年年度报告", "published_at": "2026-03-28"},
    {"id": "q3", "kind": "disclosure", "title": "铜陵有色2026年第三季度报告", "published_at": "2026-10-28"},
    {"id": "h1", "kind": "disclosure", "title": "铜陵有色2026年半年度报告", "published_at": "2026-08-20"},
    {"id": "q1-late", "kind": "disclosure", "title": "铜陵有色2026年第一季度报告", "published_at": "2026-12-01"},
]


def claims(*rows):
    return decompose_claims({"rows": list(rows)}, company="铜陵有色")


@pytest.mark.parametrize(("value", "expected"), [
    ("2026Q3", ((2026, "Q3"),)), ("20269M", ((2026, "Q3"),)), ("2026H1", ((2026, "H1"),)),
    ("2026", ((2026, "FY"),)), ("2026Q2", ((2026, "H1"), (2026, "Q1"))), ("2026年前三季度", ((2026, "Q3"),)),
    ("", ()), ("近期", ()),
])
def test_claim_periods_keep_single_quarter_and_cumulative_requirements(value, expected):
    assert parse_claim_period(value) == expected


def test_decomposition_carries_company_metric_period_caliber_and_cutoff():
    (claim,) = claims(row("f1", "insufficient"))
    assert (claim.company, claim.metric, claim.period, claim.caliber) == ("铜陵有色", "营业收入", "2026Q3", "amount")
    assert claim.report_published_at == "2026-11-05" and claim.required == ((2026, "Q3"),)


def test_missing_filing_is_suggested_with_unlock_count_and_never_selected():
    versions = filing_versions(FILINGS, selected_ids=["fy25"])
    found = suggest_gaps(claims(row("f1", "insufficient"), row("f2", "insufficient", "毛利率")), versions)
    assert [(g.filing_id, g.unlock_count) for g in found] == [("q3", 2)]
    assert found[0].first_announced_at < found[0].earliest_report_published_at


def test_point_in_time_never_suggests_filing_announced_on_or_after_report_date():
    versions = filing_versions(FILINGS, selected_ids=[])
    # Q3 report published 2026-10-28; a report dated the same day must not use it.
    assert suggest_gaps(claims(row("f1", "insufficient", cutoff="2026-10-28")), versions) == []
    tags = tag_claim(claims(row("f1", "insufficient", cutoff="2026-10-28"))[0], versions)
    assert tags["insufficient_reason"] == "missing_filing" and not tags["needs_retrieval"]
    assert suggest_gaps(claims(row("f2", "insufficient", period="2026Q1", cutoff="2026-11-05")), versions) == []


def test_revision_is_used_only_when_its_own_text_preceded_the_report():
    rows = FILINGS[:2] + [{"id": "q3-rev", "kind": "disclosure", "title": "铜陵有色2026年第三季度报告（更新后）",
                           "published_at": "2026-11-20"}]
    versions = {v.filing_id: v for v in filing_versions(rows)}
    from datetime import date
    assert versions["q3-rev"].first_announced_at == date(2026, 10, 28) and versions["q3-rev"].is_revision
    assert versions["q3"].corrected_at == date(2026, 11, 20)
    early = suggest_gaps(claims(row("a", "insufficient", cutoff="2026-11-05")), list(versions.values()))
    assert [(g.filing_id, "晚于研报发布" in g.note) for g in early] == [("q3", True)]
    late = suggest_gaps(claims(row("b", "insufficient", cutoff="2026-12-01")), list(versions.values()))
    assert late[0].filing_id == "q3-rev" and late[0].available_at == "2026-11-20"
    assert late[0].first_announced_at == "2026-10-28"


def test_listing_correction_without_revision_file_is_flagged():
    rows = [{**FILINGS[1], "corrected_at": "2026-11-01"}]
    (gap,) = suggest_gaps(claims(row("a", "insufficient", cutoff="2026-11-05")), filing_versions(rows))
    assert gap.filing_id == "q3" and "候选中未列出" in gap.note


def test_reports_with_different_dates_get_a_version_each():
    rows = [FILINGS[0], {"id": "fy25-rev", "kind": "disclosure", "title": "铜陵有色2025年年度报告（修订版）",
                         "published_at": "2026-05-10"}]
    found = suggest_gaps(claims(row("early", "insufficient", period="2025", cutoff="2026-04-30"),
                                row("late", "insufficient", period="2025", cutoff="2026-06-01")), filing_versions(rows))
    assert sorted((g.filing_id, g.earliest_report_published_at) for g in found) == [
        ("fy25", "2026-04-30"), ("fy25-rev", "2026-06-01")]
    assert {g.gap_id for g in found} == {"gap-2025FY", "gap-2025FY-2"}
    assert all(g.available_at < g.earliest_report_published_at for g in found)


def test_abstracts_undated_and_unknown_report_dates_are_never_usable():
    rows = [{"id": "abs", "kind": "disclosure", "title": "铜陵有色2026年第三季度报告摘要", "published_at": "2026-10-28"},
            {"id": "nodate", "kind": "disclosure", "title": "铜陵有色2026年第三季度报告", "published_at": ""}]
    assert filing_versions(rows) == []
    (claim,) = claims(row("x", "insufficient", cutoff="未记录"))
    assert claim.report_published_at == ""
    assert suggest_gaps([claim], filing_versions(FILINGS)) == []


def test_bank_and_insurer_filing_titles_parse_like_other_issuers():
    rows = [{"id": "bank", "kind": "disclosure", "title": "招商银行股份有限公司2026年第三季度报告", "published_at": "2026-10-29"},
            {"id": "h", "kind": "disclosure", "title": "中国平安2026年第三季度报告（H股公告）", "published_at": "2026-10-29"}]
    assert [v.filing_id for v in filing_versions(rows)] == ["bank"]
    (gap,) = suggest_gaps(claims(row("npl", "insufficient", metric="不良贷款率")), filing_versions(rows))
    assert gap.filing_id == "bank"


def test_nearest_same_type_version_and_ranking_by_unlocks():
    rows = FILINGS + [{"id": "q3-old", "kind": "disclosure", "title": "铜陵有色2025年第三季度报告", "published_at": "2025-10-27"}]
    versions = filing_versions(rows, selected_ids=["fy25"])
    found = suggest_gaps(claims(row("a", "insufficient"), row("b", "insufficient", "净利润"),
                                row("c", "insufficient", period="2026H1")), versions)
    assert [g.period for g in found] == ["2026Q3", "2026H1"]
    assert found[0].filing_id == "q3"


def test_self_rag_tags_and_three_way_reasons():
    versions = filing_versions(FILINGS, selected_ids=["fy25", "h1"])
    built = claims(row("ok", "consistent"), row("bad", "conflict"), row("gap", "insufficient"),
                   row("vague", "insufficient", metric="", period=""),
                   row("absent", "insufficient", period="2026H1"),
                   row("future", "insufficient", period="2027", kind="forecast"))
    tags = {t["claim_id"].split(":")[0]: t for t in (tag_claim(c, versions) for c in built)}
    assert tags["ok"]["evidence_support"] == "supported" and tags["ok"]["insufficient_reason"] is None
    assert tags["bad"]["evidence_support"] == "contradicted"
    assert tags["gap"]["insufficient_reason"] == "missing_filing" and tags["gap"]["needs_retrieval"]
    assert tags["vague"]["insufficient_reason"] == "too_vague"
    assert tags["absent"]["insufficient_reason"] == "not_in_filing"
    assert tags["future"]["insufficient_reason"] == "not_in_filing" and not tags["future"]["needs_retrieval"]


def test_summary_projection_is_labelled_upper_bound_and_respects_partial_acceptance():
    versions = filing_versions(FILINGS, selected_ids=["fy25"])
    built = claims(row("a", "consistent"), row("b", "insufficient"), row("c", "insufficient", period="2026H1"),
                   row("d", "insufficient", metric=""))
    full = summarize(built, versions)
    assert full["before"]["insufficient"] == 3 and full["before"]["insufficient_ratio"] == 0.75
    assert full["after_projection"]["pending"] == 2 and full["after_projection"]["insufficient"] == 1
    partial = summarize(built, versions, accepted_gap_ids=["gap-2026Q3"])
    assert partial["after_projection"]["insufficient"] == 2
    assert "上限" in full["scope"]


def test_confirmation_adds_only_accepted_items_and_rejects_unknown():
    versions = filing_versions(FILINGS, selected_ids=["fy25"])
    gaps = summarize(claims(row("b", "insufficient"), row("c", "insufficient", period="2026H1")), versions)["gaps"]
    assert apply_confirmation(["fy25"], gaps, []) == (["fy25"], [])
    selected, audit = apply_confirmation(["fy25"], gaps, ["gap-2026H1"], decided_at="t")
    assert selected == ["fy25", "h1"] and audit[0]["source"] == "补齐建议（用户确认）"
    with pytest.raises(ValueError):
        apply_confirmation(["fy25"], gaps, ["gap-2030FY"])
    tampered = [{**gaps[0], "pit_ok": False}]
    with pytest.raises(ValueError):
        apply_confirmation(["fy25"], tampered, [tampered[0]["gap_id"]])


def test_filing_added_after_the_verdict_is_pending_not_absent():
    """Confirmed additions must not be reported as 材料本身无此数据 before re-verification."""
    built = claims(row("b", "insufficient"))
    versions = filing_versions(FILINGS, selected_ids=["fy25", "q3"], verified_ids=["fy25"])
    (tags,) = summarize(built, versions)["tags"]
    assert tags["evidence_support"] == "pending" and tags["insufficient_reason"] is None
    versions = filing_versions(FILINGS, selected_ids=["fy25", "q3"], verified_ids=["fy25", "q3"])
    assert tag_claim(built[0], versions)["insufficient_reason"] == "not_in_filing"


def test_precheck_claims_count_as_unverified_until_covered():
    from viewpoint_archive.evidence_gap import AtomicClaim
    claim = AtomicClaim("r:2026Q3", "r", "2026-11-05", "铜陵有色", "研报引用的财务数据", "2026Q3", "待核",
                        "fact", "", "unverified", ((2026, "Q3"),))
    open_summary = summarize([claim], filing_versions(FILINGS, selected_ids=[], verified_ids=[]))
    assert open_summary["precheck"] and open_summary["before"]["reasons"]["missing_filing"] == 1
    assert open_summary["before"]["insufficient"] == 0 and open_summary["after_projection"]["pending"] == 1
    covered = summarize([claim], filing_versions(FILINGS, selected_ids=["q3"], verified_ids=[]))
    assert covered["tags"][0]["evidence_support"] == "pending" and covered["gaps"] == []


def test_single_second_quarter_needs_both_half_year_and_first_quarter():
    rows = FILINGS + [{"id": "q1", "kind": "disclosure", "title": "铜陵有色2026年第一季度报告", "published_at": "2026-04-28"}]
    versions = filing_versions(rows, selected_ids=["fy25"])
    built = claims(row("q2", "insufficient", period="2026Q2"))
    assert {g["period"] for g in summarize(built, versions)["gaps"]} == {"2026H1", "2026Q1"}
    assert summarize(built, versions, accepted_gap_ids=["gap-2026H1"])["after_projection"]["insufficient"] == 1
    assert summarize(built, versions)["after_projection"]["pending"] == 1


def test_demo_fixture_numbers_are_reproducible():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from demo_evidence_gap import demo_summary
    result = demo_summary()
    assert (result["before"]["insufficient"], result["before"]["total"]) == (14, 18)
    assert result["before"]["reasons"] == {"missing_filing": 9, "not_in_filing": 3, "too_vague": 2}
    assert result["after_projection"]["insufficient"] == 5 and result["after_projection"]["pending"] == 9
    assert [g["label"] for g in result["gaps"]] == ["2025年第三季度报告", "2025年年度报告", "2026年第一季度报告"]
    assert all(g["first_announced_at"] < g["earliest_report_published_at"] for g in result["gaps"])
