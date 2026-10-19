from copy import deepcopy

import pytest
from pydantic import ValidationError

from viewpoint_archive.domain import Alignment, ChangeProposal, Extraction, Revision, Viewpoint
from viewpoint_archive.pairing import check_alignment


def point(id="v1", doc="old", *, kind="forecast", subject="公司整体", metric="归母净利润",
          period="2026", quantity=None, text="2026年归母净利润预计10亿，维持优于大市评级。", start=0,
          raw_metric="default", measure="default"):
    if raw_metric == "default":
        raw_metric = metric if kind in {"fact", "forecast"} else None
    if measure == "default":
        measure = ("ratio" if metric and "率" in metric else "amount") if kind in {
            "fact", "forecast"} else "qualitative"
    quote = {"document_id": doc, "page": 1, "text": text}
    return {"id": id, "topic": metric or "未知", "statement": text, "stance": "观点",
            "rationale": "原文所述理由", "quote": quote, "quantity": quantity,
            "claim": {"kind": kind, "subject": subject, "metric": metric, "period": period,
                      "raw_metric": raw_metric, "measure": measure},
            "verified_quote": {**quote, "start": start, "end": start + len(text),
                               "source_sha256": doc, "text_sha256": doc}}


def quantity(**updates):
    result = {"company": "甲公司", "metric": "归母净利润", "period": "2026年", "period_type": "全年",
              "scope": "合并", "basis": "归母", "nature": "forecast", "unit": "亿", "value": "10"}
    result.update(updates)
    return result


def proposal(old="v1", new="v1", kind="changed"):
    return ChangeProposal(old_id=old, new_id=new, kind=kind, explanation="模型候选", questions=[])


def check(old=None, new=None, changes=None, **kwargs):
    return check_alignment(changes or [proposal()], [old or point()], [new or point(doc="new")],
                           {"old": {"complete": False}, "new": {"complete": False}}, **kwargs)


def codes(result):
    return {r.code for r in result.rejections}


def test_new_models_require_claim_and_do_not_silently_upgrade_legacy():
    old = point()
    old.pop("claim")
    old.pop("verified_quote")
    with pytest.raises(ValidationError, match="claim"):
        Viewpoint.model_validate(old)
    with pytest.raises(ValidationError, match="claim"):
        Revision.model_validate({"old": old, "new": None, "kind": "uncertain",
                                 "explanation": "", "questions": []})


def test_schema_bounds_prevent_unbounded_model_output():
    item = point()
    item.pop("verified_quote")
    with pytest.raises(ValidationError):
        Extraction(narrative=[item] * 25, financial=[], outlook=[], risks=[], coverage=[], limitations=[])
    with pytest.raises(ValidationError):
        Alignment(changes=[proposal()] * 81)


def test_h02_business_and_forecast_are_not_a_pair():
    result = check(old=point(kind="business_judgment", subject="国内", metric="经营韧性", period=None))
    assert "kind_mismatch" in codes(result)
    assert {(p.old_id, p.new_id, p.kind) for p in result.pairs} == {
        ("v1", None, "uncertain"), (None, "v1", "uncertain")}


def test_h05_net_margin_and_gross_margin_never_alias():
    result = check(old=point(kind="fact", metric="归母净利率", period="2025-Q3"),
                   new=point(doc="new", kind="fact", metric="毛利率", period="2025-Q4"))
    assert "metric_mismatch" in codes(result)
    assert all(p.kind == "uncertain" for p in result.pairs)


@pytest.mark.parametrize("old_subject,new_subject", [("北美", "美洲"), ("欧洲暖通", "欧洲整体")])
def test_different_regional_scopes_are_not_synonyms(old_subject, new_subject):
    result = check(old=point(subject=old_subject), new=point(doc="new", subject=new_subject))
    assert "subject_mismatch" in codes(result)


def test_conservative_domestic_and_profit_aliases_can_match():
    result = check(old=point(subject="国内", metric="归母利润"),
                   new=point(doc="new", subject="中国区", metric="归母净利润"))
    assert [p.kind for p in result.pairs] == ["changed"]


def test_same_target_year_is_required_for_forecast_revision():
    result = check(old=point(period="2025"), new=point(doc="new", period="2026"))
    assert "forecast_period_mismatch" in codes(result)
    assert len(result.pairs) == 2


def test_forecast_rating_and_each_year_can_legitimately_share_one_quote():
    old = [point("f26"), point("f27", period="2027"),
           point("r", kind="rating", metric="评级", period=None)]
    new = [point("f26", "new"), point("f27", "new", period="2027"),
           point("r", "new", kind="rating", metric="评级", period=None)]
    result = check_alignment([proposal("f26", "f26"), proposal("f27", "f27"),
                              proposal("r", "r", "maintained")], old, new, {})
    assert [(p.old_id, p.kind) for p in result.pairs] == [
        ("f26", "changed"), ("f27", "changed"), ("r", "maintained")]
    assert result.rejections == []


def test_duplicate_consumption_rejects_every_conflicting_proposal():
    old = [point()]
    new = [point("n1", "new"), point("n2", "new", text="另处不同原文", start=100)]
    result = check_alignment([proposal("v1", "n1"), proposal("v1", "n2")], old, new, {})
    assert sum(r.code == "duplicate_atom" for r in result.rejections) == 2
    assert len(result.pairs) == 3
    assert all(p.kind == "uncertain" and (p.old_id is None or p.new_id is None) for p in result.pairs)


def test_duplicate_atom_cannot_bypass_detection_by_changing_id():
    old = [point("v1"), point("renamed")]
    new = [point("n1", "new"), point("n2", "new", text="另一段", start=100)]
    result = check_alignment([proposal("v1", "n1"), proposal("renamed", "n2")], old, new, {})
    assert sum(r.code == "duplicate_atom" for r in result.rejections) == 2
    assert all(p.kind == "uncertain" for p in result.pairs)


def test_revision_occupied_source_atom_blocks_new_id_and_overlapping_quote():
    existing = point("existing")
    changed = point("changed", text="归母净利润预计10亿", start=5)
    result = check(old=changed, changes=[proposal("changed", "v1")], occupied={"old": [existing]})
    assert "occupied_atom" in codes(result)
    assert all(p.kind == "uncertain" for p in result.pairs)


def test_revision_occupied_forecast_does_not_block_rating_in_same_quote():
    old = point("rating", kind="rating", metric="评级", period=None)
    new = point("rating", "new", kind="rating", metric="评级", period=None)
    result = check(old, new, [proposal("rating", "rating", "maintained")], occupied={"old": [point()]})
    assert [p.kind for p in result.pairs] == ["maintained"]


@pytest.mark.parametrize("old_period,new_period", [
    ("2025-Q2", "2025-Q3"), ("2025年第三季度", "2025年"), ("2025-H1", "2025-9M")])
def test_cross_period_facts_are_updates_not_forecast_revisions(old_period, new_period):
    result = check(old=point(kind="fact", period=old_period),
                   new=point(doc="new", kind="fact", period=new_period))
    assert len(result.pairs) == 1
    assert result.pairs[0].kind == "fact_update"
    assert result.rejections[0].disposition == "normalized"


def test_correct_fact_update_has_no_rejection_diagnostic():
    result = check(old=point(kind="fact", period="2025-Q2"),
                   new=point(doc="new", kind="fact", period="2025-Q3"),
                   changes=[proposal(kind="fact_update")])
    assert result.pairs[0].kind == "fact_update"
    assert result.rejections == []


@pytest.mark.parametrize("period", ["2025-Q3", "2025年Q3", "2025年第三季度", "2025年3季度"])
def test_same_quarter_text_formats_do_not_create_false_fact_update(period):
    result = check(old=point(kind="fact", period=period),
                   new=point(doc="new", kind="fact", period="2025-Q3"),
                   changes=[proposal(kind="maintained")])
    assert [p.kind for p in result.pairs] == ["maintained"]


def test_claim_unknown_is_retained_as_uncertain():
    result = check(old=point(kind="unknown", metric=None, period=None))
    assert [p.kind for p in result.pairs] == ["uncertain"]
    assert "unknown_key" in codes(result)
    assert result.rejections[0].disposition == "downgraded"


@pytest.mark.parametrize("field,value", [("scope", "母公司"), ("basis", "扣非"),
                                         ("unit", "百万元"), ("company", "乙公司"),
                                         ("period_type", "单季"), ("nature", "actual")])
def test_known_financial_basis_conflicts_remain_uncertain(field, value):
    result = check(old=point(quantity=quantity()),
                   new=point(doc="new", quantity=quantity(**{field: value})))
    assert result.pairs[0].kind == "uncertain"
    assert "quantity_conflict" in codes(result)


@pytest.mark.parametrize("field,value", [("period", "2027"), ("metric", "毛利率")])
def test_claim_and_numeric_metadata_conflict_is_not_silently_ignored(field, value):
    result = check(old=point(quantity=quantity()),
                   new=point(doc="new", quantity=quantity(**{field: value})))
    assert result.pairs[0].kind == "uncertain"


def test_unknown_numeric_basis_does_not_create_confirmed_computation():
    result = check(old=point(quantity=quantity(scope="unknown")),
                   new=point(doc="new", quantity=quantity(scope="unknown")))
    assert result.pairs[0].kind == "changed"
    assert "number" not in result.model_dump()


def test_bare_net_profit_is_only_a_parent_profit_alias_with_explicit_basis():
    result = check(old=point(quantity=quantity(metric="净利润", basis="归母")),
                   new=point(doc="new", quantity=quantity()))
    assert result.pairs[0].kind == "changed"
    uncertain = check(old=point(quantity=quantity(metric="净利润", basis="unknown")),
                      new=point(doc="new", quantity=quantity()))
    assert uncertain.pairs[0].kind == "uncertain"


def test_claim_metric_alias_uses_explicit_quantity_basis_not_string_similarity():
    result = check(old=point(metric="净利润", quantity=quantity(metric="净利润", basis="归母")),
                   new=point(doc="new", metric="归母净利润", quantity=quantity()))
    assert result.pairs[0].kind == "changed"
    refused = check(old=point(metric="净利润", quantity=quantity(metric="净利润", basis="unknown")),
                    new=point(doc="new", metric="归母净利润", quantity=quantity()))
    assert "metric_mismatch" in codes(refused)


def test_page_coverage_alone_cannot_confirm_new_claim():
    result = check_alignment([proposal(None, "v1", "new")], [], [point(doc="new")],
                             {"old": {"complete": True}, "new": {"complete": True}})
    assert [p.kind for p in result.pairs] == ["uncertain"]
    assert "coverage_incomplete" in codes(result)


def test_omitted_atoms_and_unknown_ids_remain_visible_without_mutating_inputs():
    old, new = [point()], [point(doc="new")]
    original = deepcopy((old, new))
    result = check_alignment([proposal("does-not-exist", "v1")], old, new, {})
    assert "missing_id" in codes(result)
    assert result.rejections[0].disposition == "rejected"
    assert len(result.pairs) == 2
    assert (old, new) == original


def test_invalid_fact_update_cannot_relabel_a_forecast_as_observed_fact():
    result = check(changes=[proposal(kind="fact_update")])
    assert result.pairs[0].kind == "uncertain"
    assert "invalid_fact_update" in codes(result)


def test_revenue_amount_and_growth_rate_cannot_be_paired():
    result = check(old=point(kind="fact", metric="营收", measure="amount"),
                   new=point(doc="new", kind="fact", metric="营收", measure="growth_rate"))
    assert "measure_mismatch" in codes(result)
    assert all(item.kind == "uncertain" for item in result.pairs)


def test_amount_and_growth_atoms_can_legitimately_share_the_same_source_excerpt():
    text = "营收100亿元，同比增长10%。"
    old = [point("amount", kind="fact", metric="营收", measure="amount", text=text),
           point("growth", kind="fact", metric="营收", measure="growth_rate", text=text)]
    new = [point("amount", "new", kind="fact", metric="营收", measure="amount", text=text),
           point("growth", "new", kind="fact", metric="营收", measure="growth_rate", text=text)]
    result = check_alignment([proposal("amount", "amount", "maintained"),
                              proposal("growth", "growth", "maintained")], old, new, {})
    assert [item.kind for item in result.pairs] == ["maintained", "maintained"]
    assert "duplicate_atom" not in codes(result)


def test_revenue_source_accounts_do_not_merge_through_the_same_generic_metric():
    result = check(old=point(kind="fact", metric="收入", raw_metric="营收"),
                   new=point(doc="new", kind="fact", metric="收入", raw_metric="营业收入"))
    assert "metric_mismatch" in codes(result)


@pytest.mark.parametrize("raw,measure", [(None, "amount"), ("归母净利润", "unknown")])
def test_financial_claim_with_unknown_source_term_or_measure_remains_uncertain(raw, measure):
    result = check(old=point(raw_metric=raw, measure=measure), new=point(doc="new"))
    assert result.pairs[0].kind == "uncertain"
    assert "unknown_measure" in codes(result)


def test_combined_demand_scope_aliases_match_without_splitting_the_risk():
    old = point(kind="risk", metric="需求风险", subject="国内外", period=None,
                text="国内外家电需求不及预期。")
    new = point(doc="new", kind="risk", metric="需求风险", subject="国内及海外", period=None,
                text="国内及海外家电需求不及预期。")
    result = check(old, new, [proposal(kind="maintained")])
    assert [item.kind for item in result.pairs] == ["maintained"]
    assert result.rejections == []
