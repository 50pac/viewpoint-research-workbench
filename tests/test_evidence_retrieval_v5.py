"""Bounded, exact retrieval of complete historical metric/subject/period context."""
from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from viewpoint_archive.corpus import MAX_PASSAGE_LENGTH, search, search_for_claim
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest, verify_quote


def document(identifier, text, *, title="2025年年度报告", published=date(2026, 3, 27),
             company="海尔智家", kind="disclosure", conflict=False):
    pages = [Page(number=i, text=value, status="text")
             for i, value in enumerate(text if isinstance(text, list) else [text], 1)]
    return Document(id=identifier, sha256=identifier, text_sha256=text_digest(pages),
                    pages=pages, acquired_at="fixture", parser="fixture",
                    meta=DocumentMeta(company=company, institution="公司", title=title, kind=kind,
                                      published_at=published, date_conflict=conflict))


def point(*, subject="国内", period="2025", metric="收入", quote="2025年国内收入增长3.1%"):
    return {"claim": {"subject": subject, "period": period, "metric": metric,
                      "raw_metric": metric, "measure": "growth_rate", "kind": "fact"},
            "quote": {"text": quote}}


def checked(hits, docs):
    sources = {doc.id: doc for doc in docs}
    for hit in hits:
        verify_quote(hit.quote, sources)


def test_complete_sentence_crossing_soft_budget_is_not_cut_at_650_characters():
    text = "前文说明。" * 105 + "2025年中国区收入累计增长9.5%；三季度单季度中国区收入同比增长10.8%。"
    doc = document("quarter", text, title="2025年第三季度报告", published=date(2025, 10, 31))
    hits = search_for_claim([doc], point(subject="中国区", period="2025Q3"),
                            "海尔智家", date(2025, 11, 3))
    assert any("三季度单季度中国区收入同比增长10.8%。" in h.quote.text for h in hits)
    assert all(h.quote.text.endswith("。") for h in hits)
    checked(hits, [doc])


def test_one_long_complete_sentence_can_exceed_soft_target_but_stays_bounded():
    sentence = "2025年国内收入增长的经营背景包括" + "完整上下文，" * 120 + "全年增长3.1%。"
    doc = document("long-sentence", sentence)
    hits = search([doc], "国内收入", "海尔智家", date(2026, 4, 4))
    assert len(hits) == 1 and hits[0].quote.text == sentence
    assert 650 < len(hits[0].quote.text) <= MAX_PASSAGE_LENGTH


def test_same_page_distinct_relevant_passages_survive_without_heavy_overlap():
    first = "中国区收入三季度单季度同比增长10.8%。"
    second = "中国区收入前三季度累计同比增长9.5%。"
    doc = document("two-clues", first + "独立经营背景和实施步骤。" * 80 + second)
    hits = search([doc], "中国区收入", "海尔智家", date(2026, 4, 4), limit=6)
    assert len(hits) == 2
    assert any(first in h.quote.text for h in hits) and any(second in h.quote.text for h in hits)
    locations = [verify_quote(h.quote, {doc.id: doc}) for h in hits]
    a, b = locations
    overlap = max(0, min(a.end, b.end) - max(a.start, b.start))
    assert overlap / min(a.end - a.start, b.end - b.start) <= 0.55
    assert len(search([doc], "中国区收入", "海尔智家", date(2026, 4, 4), max_per_page=1)) == 1


def test_claim_keeps_distinct_same_page_sources_instead_of_deduplicating_by_page():
    first = "2025年中国市场收入逆势增长3.1%。"
    second = "2025年国内收入的产品结构改善和渠道变化另有完整说明。"
    doc = document("claim-two-clues", first + "经营实施步骤。" * 140 + second)
    hits = search_for_claim([doc], point(), "海尔智家", date(2026, 4, 4))
    assert len(hits) == 2
    assert all(h.quote.page == 1 for h in hits)
    checked(hits, [doc])


def test_annual_subject_alias_outranks_half_year_even_when_claimed_number_occurs_there():
    annual = document("annual", "中国市场收入在2025年逆势增长3.1%。")
    half = document("half", "2025年上半年国内收入增长8.8%，其他信息3.1%。",
                    title="2025年半年度报告", published=date(2025, 8, 29))
    hits = search_for_claim([half, annual], point(), "海尔智家", date(2026, 4, 4), limit=1)
    assert hits[0].quote.document_id == annual.id
    checked(hits, [half, annual])


def test_retrieval_has_no_support_verdict_and_claimed_digits_do_not_choose_sources():
    doc = document("numbers", ["公司其他业务收入3.1%，与国内无关。",
                               "中国市场收入在2025年增长2.9%。"])
    original = search_for_claim([doc], point(), "海尔智家", date(2026, 4, 4))
    changed = search_for_claim([doc], point(quote="2025年国内收入增长999.9%"),
                               "海尔智家", date(2026, 4, 4))
    assert original == changed
    assert original[0].quote.page == 2
    assert "status" not in original[0].model_dump()


def test_annual_geographic_table_retains_header_units_and_alternative_scope():
    table = ("2025年年度报告 分部信息 单位：元 币种：人民币 对外交易收入 项目 本期发生额 上期发生额\n"
             + "无关地区 100,000,000.00 90,000,000.00\n" * 20
             + "其他国家/地区 155,792,205,647.37 143,813,971,691.99\n")
    doc = document("geography", table)
    hits = search_for_claim([doc], point(subject="海外"), "海尔智家", date(2026, 4, 4))
    assert hits and "其他国家/地区" in hits[0].quote.text
    assert "本期发生额 上期发生额" in hits[0].quote.text
    assert "单位：元" in hits[0].quote.text
    assert "155,792,205,647.37 143,813,971,691.99" in hits[0].quote.text
    checked(hits, [doc])


def test_claim_search_preserves_date_company_kind_conflict_and_integrity_boundaries():
    cutoff = date(2026, 4, 4)
    good = document("eligible", "2025年国内收入增长3.1%。")
    excluded = [document("same-day", good.pages[0].text, published=cutoff),
                document("future", good.pages[0].text, published=date(2026, 4, 5)),
                document("undated", good.pages[0].text, published=None),
                document("conflict", good.pages[0].text, conflict=True),
                document("other-company", good.pages[0].text, company="另一公司"),
                document("report", good.pages[0].text, kind="report")]
    hits = search_for_claim(excluded + [good], point(), "海尔智家", cutoff)
    assert [h.quote.document_id for h in hits] == [good.id]
    corrupted = good.model_copy(update={"pages": [Page(number=1, text="伪造收入", status="text")]})
    with pytest.raises(ValueError, match="冻结文本校验失败"):
        search_for_claim([corrupted], point(), "海尔智家", cutoff)


@pytest.mark.parametrize("options", [{"max_characters": 0}, {"max_characters": 100001},
                                    {"max_per_page": 0}, {"max_per_page": 7}, {"limit": -1}])
def test_retrieval_rejects_unbounded_or_negative_budgets(options):
    with pytest.raises(ValueError):
        search_for_claim([], point(), "海尔智家", date(2026, 4, 4), **options)


def test_small_character_budget_does_not_silently_truncate_a_complete_source():
    doc = document("budget", "2025年国内收入增长3.1%。")
    assert search_for_claim([doc], point(), "海尔智家", date(2026, 4, 4), max_characters=5) == []


@pytest.fixture(scope="module")
def archived_run():
    database = Path(__file__).resolve().parents[1] / "data/archive/archive.sqlite3"
    if not database.exists():
        pytest.skip("Local immutable research archive not included in this checkout")
    with sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True) as connection:
        row = connection.execute("SELECT value FROM snapshots WHERE run_id=? ORDER BY seq DESC LIMIT 1",
                                 ("80e12478eadb40cf8f572f3538919db4",)).fetchone()
        if row is None:
            pytest.skip("The audited immutable run is not present")
        snapshot = json.loads(row[0])
        documents = {identifier: Document.model_validate_json(value)
                     for identifier, value in connection.execute("SELECT id,value FROM documents")}
    return snapshot, documents


@pytest.mark.parametrize("finding,side,page,fragment", [
    ("f9", "old", 4, "三季度单季度中国区收入同比增长 10.8%"),
    ("f20", "new", 25, "推动公司中国市场收入在 2025 年逆势增长 3.1%。"),
])
def test_real_archive_known_missing_evidence_is_recalled(archived_run, finding, side, page, fragment):
    snapshot, docs = archived_run
    claim = next(f for f in snapshot["findings"] if f["id"] == finding)[side]
    sources = [docs[i] for i in snapshot["source_ids"]]
    cutoff = docs[snapshot[f"{side}_document_id"]].meta.published_at
    hits = search_for_claim(sources, claim, "海尔智家", cutoff)
    assert hits[0].quote.page == page and fragment in hits[0].quote.text
    checked(hits, sources)
    assert all(h.published_at < cutoff for h in hits)


def test_real_archive_overseas_claim_recalls_geographic_tables_without_creating_chart_values(archived_run):
    snapshot, docs = archived_run
    claim = next(f for f in snapshot["findings"] if f["id"] == "f6")["new"]
    cutoff = docs[snapshot["new_document_id"]].meta.published_at
    sources = [docs[i] for i in snapshot["source_ids"]]
    hits = search_for_claim(sources, claim, "海尔智家", cutoff)
    assert {42, 225}.issubset({h.quote.page for h in hits})
    table = next(h.quote.text for h in hits if h.quote.page == 225)
    assert "155,792,205,647.37 143,813,971,691.99" in table
    checked(hits, sources)


def test_all_fourteen_original_gaps_retrieve_only_exact_eligible_context(archived_run):
    snapshot, docs = archived_run
    sources = [docs[i] for i in snapshot["source_ids"]]
    count = 0
    for finding in snapshot["findings"]:
        for evidence in finding.get("evidence", []):
            if evidence["status"] != "insufficient":
                continue
            count += 1
            side = evidence["side"]
            cutoff = docs[snapshot[f"{side}_document_id"]].meta.published_at
            hits = search_for_claim(sources, finding[side], "海尔智家", cutoff)
            assert len(hits) <= 3 and sum(len(h.quote.text) for h in hits) <= 6000
            assert all(h.published_at < cutoff and docs[h.quote.document_id].meta.kind == "disclosure"
                       for h in hits)
            checked(hits, sources)
    assert count == 14
