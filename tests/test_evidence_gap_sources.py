"""Listing-level version dates for 更新后 / 修订版 filings (no extra network calls)."""
from viewpoint_archive.company_sources import Candidate, link_filing_versions


def candidate(identifier, title, published):
    return Candidate(identifier, "SZSE:000630", "铜陵有色", "000630", "SZSE", "disclosure", title, "", published,
                     "铜陵有色", "巨潮资讯", "https://www.cninfo.com.cn/x")


def test_revision_inherits_first_announcement_and_original_records_correction():
    items = link_filing_versions([
        candidate("rev", "铜陵有色2025年年度报告（更新后）", "2026-04-10"),
        candidate("orig", "铜陵有色2025年年度报告", "2026-03-28"),
        candidate("abs", "铜陵有色2025年年度报告摘要", "2026-03-28"),
        candidate("q3", "铜陵有色2025年第三季度报告", "2025-10-28")])
    by_id = {item.id: item for item in items}
    assert (by_id["rev"].first_announced_at, by_id["rev"].corrected_at) == ("2026-03-28", "2026-04-10")
    assert (by_id["orig"].first_announced_at, by_id["orig"].corrected_at) == ("2026-03-28", "2026-04-10")
    assert by_id["abs"].corrected_at == "" and by_id["q3"].corrected_at == ""
    assert [item.id for item in items] == ["rev", "orig", "abs", "q3"]


def test_linked_listing_feeds_point_in_time_versions():
    from dataclasses import asdict

    from viewpoint_archive.evidence_gap import filing_versions
    items = link_filing_versions([candidate("orig", "铜陵有色2025年年度报告", "2026-03-28"),
                                  candidate("rev", "铜陵有色2025年年度报告（修订版）", "2026-05-10")])
    versions = {v.filing_id: v for v in filing_versions([asdict(item) for item in items])}
    assert str(versions["orig"].corrected_at) == "2026-05-10" and versions["rev"].is_revision
