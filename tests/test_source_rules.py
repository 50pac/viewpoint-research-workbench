"""Source-faithfulness and program-owned citation regressions."""

import copy
import hashlib
from datetime import date

import pytest
from pydantic import ValidationError

from viewpoint_archive.domain import (
    EXTRACTION_LIMITS,
    CoverageNote,
    Document,
    DocumentMeta,
    EvidenceAssessment,
    EvidenceHit,
    EvidenceReference,
    Extraction,
    Page,
    Quote,
    VerifiedQuote,
    Viewpoint,
    resolve_evidence,
    text_digest,
    verify_quote,
)
from viewpoint_archive.source_rules import ground_point, is_ambiguous_revenue


def point(*, kind="fact", metric="营收", raw_metric="营收", measure="amount", subject="公司整体",
          text="营收2523.3亿元，同比增长15.7%。", statement=None, rationale="经营稳健", quantity=None):
    return Viewpoint.model_validate({
        "id": "v1", "topic": metric, "statement": statement or text, "stance": "neutral",
        "rationale": rationale, "quote": {"document_id": "report", "page": 1, "text": text},
        "quantity": quantity,
        "claim": {"kind": kind, "subject": subject, "metric": metric, "period": "2025-H1",
                  "raw_metric": raw_metric, "measure": measure},
    })


def quantity(metric="营业收入"):
    return {"company": "公司", "metric": metric, "period": "2025-H1", "period_type": "累计",
            "scope": "合并", "basis": "报告口径", "nature": "actual", "unit": "亿元", "value": "2523.3"}


def document(text, *, page=1):
    pages = [Page(number=i, text=text if i == page else f"其他页 {i}", status="text")
             for i in range(1, page + 1)]
    return Document(id="disclosure", sha256=hashlib.sha256(text.encode()).hexdigest(),
                    text_sha256=text_digest(pages), pages=pages,
                    meta=DocumentMeta(company="公司", institution="公司", title="公告", kind="disclosure",
                                      published_at=date(2025, 1, 1)),
                    acquired_at="2026-10-13T00:00:00+00:00", parser="memory-test")


def test_revenue_keeps_source_term_and_drops_conflicting_quantity_without_mutating_proposal():
    proposal = point(metric="营业收入", quantity=quantity())
    original = proposal.model_dump(mode="json")
    accepted, notes = ground_point(proposal)
    assert accepted.claim.metric == accepted.claim.raw_metric == "营收"
    assert accepted.quantity is None and notes
    assert proposal.model_dump(mode="json") == original
    assert is_ambiguous_revenue(accepted.model_dump(mode="json"))


@pytest.mark.parametrize("field", ["statement", "rationale"])
@pytest.mark.parametrize("expanded", ["营业收入", "营业总收入"])
def test_unproven_revenue_expansion_is_labeled_in_each_model_summary_field(field, expanded):
    arguments = {field: f"{expanded}2523.3亿元，经营稳健。"}
    proposal = point(**arguments)
    accepted, notes = ground_point(proposal)
    assert getattr(accepted, field).startswith("【口径待核，原文用词：营收】")
    assert getattr(accepted, field).endswith(getattr(proposal, field))
    assert notes
    again, _ = ground_point(accepted)
    assert getattr(again, field) == getattr(accepted, field)


@pytest.mark.parametrize("term", ["营业收入", "营业总收入"])
def test_explicit_revenue_account_is_not_downgraded(term):
    proposal = point(metric=term, raw_metric=term, text=f"{term}2523.3亿元。", quantity=quantity(term))
    accepted, notes = ground_point(proposal)
    assert accepted == proposal and notes == []
    assert not is_ambiguous_revenue(accepted.model_dump(mode="json"))


@pytest.mark.parametrize("raw", [None, "不存在的指标"])
def test_unlocated_financial_source_term_remains_unknown(raw):
    accepted, notes = ground_point(point(raw_metric=raw))
    assert accepted.claim.raw_metric is None and accepted.claim.measure == "unknown"
    assert notes


@pytest.mark.parametrize("kind,metric,text", [
    ("business_judgment", "经营韧性", "经营韧性持续改善。"),
    ("rating", "评级", "维持优于大市评级。"),
    ("risk", "需求风险", "需求不及预期的风险。"),
])
def test_legitimate_qualitative_claim_does_not_need_a_numeric_source_term(kind, metric, text):
    proposal = point(kind=kind, metric=metric, raw_metric=None, measure="qualitative", text=text)
    accepted, notes = ground_point(proposal)
    assert accepted == proposal and notes == []


def test_legitimate_parent_profit_alias_is_not_erased_by_source_grounding():
    proposal = point(kind="forecast", metric="归母净利润", raw_metric="净利润",
                     text="预计2026年净利润100亿元。", quantity=None)
    accepted, notes = ground_point(proposal)
    assert accepted == proposal and notes == []


@pytest.mark.parametrize("modifier", ["", "家电", "消费", "市场", "家电市场"])
@pytest.mark.parametrize("subject", ["国内", "海外"])
def test_combined_demand_cannot_be_silently_split_by_region(modifier, subject):
    accepted, notes = ground_point(point(kind="risk", metric="需求风险", raw_metric=None,
                                        measure="qualitative", subject=subject,
                                        text=f"国内外{modifier}需求不及预期。"))
    assert accepted.claim.subject is None and notes


@pytest.mark.parametrize("subject", ["国内外", "国内及海外", "国内和海外", "国内与海外"])
def test_combined_demand_aliases_preserve_the_complete_risk_scope(subject):
    accepted, notes = ground_point(point(kind="risk", metric="需求风险", raw_metric=None,
                                        measure="qualitative", subject=subject,
                                        text="国内外家电需求不及预期。"))
    assert accepted.claim.subject == "国内与海外"
    assert notes == []


def test_shared_risk_list_does_not_contaminate_an_unrelated_material_cost_risk():
    proposal = point(kind="risk", metric="原材料价格", raw_metric=None, measure="qualitative",
                     text="行业竞争加剧；原材料价格大幅上涨；国内外家电需求不及预期。",
                     statement="原材料价格大幅上涨风险。")
    accepted, notes = ground_point(proposal)
    assert accepted == proposal and notes == []


@pytest.mark.parametrize("group,limit", list(EXTRACTION_LIMITS.items()))
def test_each_extraction_group_has_an_independent_hard_limit(group, limit):
    groups = {key: [] for key in EXTRACTION_LIMITS}
    groups[group] = [point()] * (limit + 1)
    with pytest.raises(ValidationError):
        Extraction(**groups, coverage=[], limitations=[])


def test_all_group_slots_and_coverage_are_retained_in_original_order():
    groups = {key: [point().model_copy(update={"id": f"{key}-{i}"}) for i in range(limit)]
              for key, limit in EXTRACTION_LIMITS.items()}
    notes = [CoverageNote(category="narrative", state="omitted_budget", clue="本土化机制仍待核对")]
    batch = Extraction(**groups, coverage=notes, limitations=["有限抽取"])
    assert len(batch.viewpoints) == sum(EXTRACTION_LIMITS.values())
    assert [item.id for item in batch.viewpoints] == [item.id for key in EXTRACTION_LIMITS for item in groups[key]]
    copied = batch.viewpoints
    copied.clear()
    assert len(batch.viewpoints) == sum(EXTRACTION_LIMITS.values()) and batch.coverage == notes
    assert "viewpoints" not in batch.model_dump()  # The model wire format cannot bypass the groups.
    with pytest.raises(ValidationError):
        CoverageNote(category="everything", state="retained", clue="not a declared group")


def test_program_binds_evidence_reference_to_page_47_instead_of_accepting_model_page_fields():
    doc = document("建立以股票激励为主的多层次长期激励机制。", page=47)
    hit = EvidenceHit(quote=Quote(document_id=doc.id, page=47, text=doc.pages[46].text),
                      title=doc.meta.title, published_at=doc.meta.published_at, score=1)
    pool = {"e1": hit.model_dump(mode="json")}
    original = copy.deepcopy(pool)
    citations = resolve_evidence([EvidenceReference(evidence_id="e1", text="以股票激励为主")],
                                 {"e1"}, pool, {doc.id: doc})
    assert citations[0].document_id == doc.id and citations[0].page == 47
    assert pool == original
    with pytest.raises(ValidationError):
        EvidenceAssessment(finding_id="f1", side="old", status="supports", explanation="候选",
                           citations=[{"evidence_id": "e1", "text": "以股票激励为主", "page": 32}], follow_up=[])


@pytest.mark.parametrize("reference,allowed", [
    (EvidenceReference(evidence_id="missing", text="营业收入"), {"missing"}),
    (EvidenceReference(evidence_id="e1", text="营业收入"), set()),
    (EvidenceReference(evidence_id="e1", text="营业总收入"), {"e1"}),
    (EvidenceReference(evidence_id="e1", text="其他信息"), {"e1"}),
])
def test_unknown_cross_side_and_outside_excerpt_evidence_is_rejected(reference, allowed):
    doc = document("营业收入100亿元。其他信息。")
    pool = {"e1": {"quote": {"document_id": doc.id, "page": 1, "text": "营业收入100亿元。"}}}
    with pytest.raises(ValueError, match="引用不在本次时点过滤后的检索片段内"):
        resolve_evidence([reference], allowed, pool, {doc.id: doc})


def test_evidence_substring_uses_the_allowed_q2_offset_and_survives_replay_validation():
    text = "Q1 revenue100 Q2 revenue100"
    doc = document(text)
    pool = {"e2": {"quote": {"document_id": doc.id, "page": 1, "text": "Q2 revenue100"}}}
    citation = resolve_evidence([EvidenceReference(evidence_id="e2", text="revenue100")],
                                {"e2"}, pool, {doc.id: doc})[0]
    assert citation.start == text.rindex("revenue100")
    assert citation.end == citation.start + len("revenue100")
    assert verify_quote(VerifiedQuote.model_validate(citation.model_dump()), {doc.id: doc}) == citation
    assert verify_quote(Quote(document_id=doc.id, page=1, text="revenue100"), {doc.id: doc}).start < citation.start


@pytest.mark.parametrize("updates", [
    {"start": -1}, {"end": 1000}, {"start": 1, "end": 4}, {"source_sha256": "wrong"},
    {"text_sha256": "wrong"},
])
def test_verified_reference_rejects_tampered_offsets_or_source_hashes(updates):
    doc = document("营业收入100亿元。")
    citation = verify_quote(Quote(document_id=doc.id, page=1, text="营业收入"), {doc.id: doc})
    with pytest.raises(ValueError):
        verify_quote(citation.model_copy(update=updates), {doc.id: doc})
