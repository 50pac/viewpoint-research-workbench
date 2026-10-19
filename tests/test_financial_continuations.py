"""Actual generated-PDF behavior for one-hop native continuation proofs."""

from decimal import Decimal

import pytest
from continuation_fixtures import sample_filing

from viewpoint_archive._financial_continuations import (
    ContinuationBatch,
    ContinuationView,
    derive_continuations,
)
from viewpoint_archive.financial_facts import load_fact_bundle, save_fact_bundle


def views(filing):
    return [o for o in filing.observations if isinstance(o, ContinuationView)]


@pytest.mark.parametrize("notes", [False, True])
def test_original_values_are_replaced_once_without_changing_baseline(tmp_path, notes):
    _, original = sample_filing(tmp_path, notes=notes)
    before = original.model_dump_json()
    derived = derive_continuations(original)
    assert len(derived.segments) == 1 and not derived.refusals
    assert derived.baseline.model_dump_json() == before
    assert len(derived.observations) == len(original.observations) == (9 if notes else 6)
    assert {o.amount_cny for o in views(derived)} == {Decimal("120.00"), Decimal("90.00")}
    assert len({o.id for o in derived.observations}) == len(original.observations)
    for projected in views(derived):
        assert projected.id != projected.original_observation_id
        assert projected.original.meaning.state == "unresolved"
        assert projected.original.base.human_confirmation == "pending"
        assert projected.meaning.state == "mechanically_bound"
        assert projected.meaning.interval.start.month == 1
        assert projected.meaning.interval.end.month == 9
        assert not hasattr(projected, "base")
    assert len(derived.segments[0].lanes) == (4 if notes else 3)


def test_inherited_scale_uses_original_decimal_without_borrowing_amount(tmp_path):
    _, original = sample_filing(tmp_path, source_unit="单位：千元 币种：人民币")
    derived = derive_continuations(original)
    assert {o.amount_cny for o in views(derived)} == {Decimal("120000"), Decimal("90000")}
    assert {o.original.base.original_decimal for o in views(derived)} == {Decimal("120"), Decimal("90")}


def test_blank_current_slot_stays_blank_and_prior_value_does_not_shift(tmp_path):
    _, original = sample_filing(tmp_path, notes=True, missing=True)
    derived = derive_continuations(original)
    projected = views(derived)
    assert len(projected) == 1 and projected[0].amount_cny == Decimal("90")
    assert projected[0].meaning.interval.start.year == 2024
    page = original.evidence.pages[1]
    regions = {r.id: r for r in page.regions}
    blank_id = page.tables[0].grid[-1][2]
    assert regions[blank_id].exact_text == ""
    assert all(o.original.base.value_evidence != blank_id for o in projected)
    assert derived.baseline == original


@pytest.mark.parametrize("change", [
    {"shift": 2},
    {"prefix": "母公司利润表"},
    {"prefix": "合并现金流量表"},
    {"prefix": "单位：万元 币种：人民币"},
    {"prefix": "2026年度"},
    {"prefix": "本表仅适用于子公司"},
    {"prefix": "以下为预测结果"},
    {"suffix": "公司负责人：测试"},
    {"suffix": "其他无法解释的说明"},
    {"body": "本表为模拟示例"},
    {"body": "本表仅限特殊业务"},
    {"first_label": "现金及现金等价物"},
    {"last_label": "投资活动现金流出小计"},
    {"source_unit": "单位：美元"},
    {"header_year": "2025年1-9月 调整前 调整后"},
    {"header_year": "2025年1-9月限于母公司"},
    {"header_year": "2025年1-9月某口径"},
    {"pretitle": "本表统计口径尚待确认"},
    {"pretitle": "以下数据为预算，不代表实际经营结果"},
    {"pretitle": "以下表格为备考数据，不代表实际经营结果"},
    {"boxed_note": True},
])
def test_unknown_or_conflicting_context_refuses_inheritance(tmp_path, change):
    _, original = sample_filing(tmp_path, **change)
    derived = derive_continuations(original)
    assert not views(derived) and not derived.segments
    assert len(derived.refusals) == 2
    assert all(refusal.reasons for refusal in derived.refusals)
    assert derived.baseline == original


def test_a_continuation_never_becomes_an_anchor_for_the_next_page(tmp_path):
    _, original = sample_filing(tmp_path, third_page=True)
    derived = derive_continuations(original)
    assert len(views(derived)) == 2
    regions = {r.id: r for page in original.evidence.pages for r in page.regions}
    assert {regions[o.original.base.value_evidence].physical_page for o in views(derived)} == {2}
    assert len(derived.refusals) == 2


def test_save_load_rederives_the_same_proofs_and_rejects_tampering(tmp_path):
    _, original = sample_filing(tmp_path)
    filing = derive_continuations(original)
    batch = ContinuationBatch(filings=(filing,))
    path = save_fact_bundle(batch, tmp_path / "result")
    restored = load_fact_bundle(path)
    assert restored == batch
    assert save_fact_bundle(restored, path.parent).read_bytes() == path.read_bytes()
    bad_segment = filing.segments[0].model_copy(update={"id": "invented-proof"})
    bad_filing = filing.model_copy(update={"segments": (bad_segment,)})
    with pytest.raises(ValueError):
        save_fact_bundle(batch.model_copy(update={"filings": (bad_filing,)}), tmp_path / "bad")
