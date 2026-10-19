"""Synthetic institution fixtures: never relabel archived real-world sources."""
from __future__ import annotations

import copy
import hashlib
from datetime import date

import pytest

from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest
from viewpoint_archive.research_synthesis import build_research_synthesis, rules_digest


def _doc(identifier, institution="甲机构", published="2025-03-01", text="2025年营业收入为100亿元。",
         company="样本公司", **meta):
    pages = [Page(number=1, text=text, status="text")]
    return Document(id=identifier, sha256=hashlib.sha256(identifier.encode()).hexdigest(),
                    text_sha256=text_digest(pages), meta=DocumentMeta(company=company, institution=institution,
                    title=institution + "公司研究", kind="report", published_at=date.fromisoformat(published)
                    if published else None, **meta), pages=pages, acquired_at="2025-05-01", parser="synthetic")


def _point(doc, value="100", *, period="2025", nature="actual", kind=None, metric="营业收入", **changes):
    kind = kind or ("fact" if nature == "actual" else "forecast")
    point = {"id": "v1", "topic": metric, "statement": doc.pages[0].text, "stance": "未单独判断",
             "rationale": "", "quote": {"document_id": doc.id, "page": 1, "text": doc.pages[0].text},
             "claim": {"kind": kind, "subject": "公司整体", "metric": metric, "raw_metric": metric,
                       "period": period, "measure": "amount"},
             "quantity": {"company": doc.meta.company, "metric": metric, "period": period,
                          "period_type": "annual", "scope": "公司整体", "basis": "unadjusted",
                          "nature": nature, "unit": "亿元", "value": value}}
    point.update(changes)
    return point


def _snapshot(*points):
    return {"findings": [{"id": f"f{i}", "old": None, "new": point, "evidence": [
        {"side": "new", "status": "supports", "explanation": "已取得对应直接证据。"}]} for i, point in enumerate(points)]}


def _result(points, docs):
    return build_research_synthesis(_snapshot(*points), {d.id: d for d in docs})


def test_fact_numeric_consensus_is_not_truth_or_market_consensus():
    a, b = _doc("a"), _doc("b", "乙机构")
    result = _result([_point(a), _point(b)], [a, b])
    assert result["mode"] == "cross_institution"
    assert len(result["consensus"]) == 1 and not result["disagreements"]
    assert "不证明" in result["consensus"][0]["conclusion"]
    assert "整个市场共识" in result["notes"][0]
    assert result["consensus"][0]["source_ids"] == ["a", "b"]
    assert all(row["quote"]["start"] == 0 for row in result["consensus"][0]["observations"])


def test_same_basis_numeric_gap_uses_range_not_revision_or_votes():
    a, b, c = _doc("a"), _doc("b", "乙机构"), _doc("c", "丙机构", text="2025年营业收入为120亿元。")
    result = _result([_point(a), _point(b), _point(c, "120")], [a, b, c])
    row = result["disagreements"][0]
    assert row["numeric_range"] == {"low": "100", "high": "120", "gap": "20", "unit": "亿元",
                                     "formula": "最高列示值－最低列示值"}
    assert "不是同机构前后修订" in row["conclusion"]
    assert "待验证解释" in row["inferred_causes"][0]


@pytest.mark.parametrize("field,value", [("period", "2026"), ("nature", "forecast"),
                         ("unit", "百万元"), ("scope", "中国区"), ("basis", "adjusted"),
                         ("period_type", "cumulative")])
def test_known_basis_differences_do_not_become_conflicts(field, value):
    a, b = _doc("a"), _doc("b", "乙机构")
    left, right = _point(a), _point(b, "120")
    right["quantity"][field] = value
    if field == "nature":
        right["claim"]["kind"] = "forecast"
    result = _result([left, right], [a, b])
    assert not result["disagreements"] and not result["consensus"]
    assert result["not_comparable"]
    assert any(row["institution_count"] == 2 for row in result["not_comparable"])


def test_latest_per_institution_same_key_keeps_history_not_duplicate_votes():
    a = _doc("a", published="2025-02-01", text="2025年营业收入为90亿元。")
    later = _doc("later", published="2025-03-01")
    b = _doc("b", "乙机构")
    result = _result([_point(a, "90"), _point(later), _point(b)], [a, later, b])
    assert len(result["history"]) == 1 and result["history"][0]["document_id"] == "a"
    assert result["consensus"][0]["institution_count"] == 2
    assert result["consensus"][0]["source_ids"] == ["later", "b"]


def test_unknown_or_conflicting_date_cannot_silently_supersede():
    a, later, b = _doc("a", published=None, text="2025年营业收入为90亿元。"), _doc("later"), _doc("b", "乙机构")
    result = _result([_point(a, "90"), _point(later), _point(b)], [a, later, b])
    assert not result["history"] and not result["consensus"]
    assert any("多个不同值" in row["conclusion"] for row in result["not_comparable"])


def test_rating_labels_without_definitions_are_not_ranked():
    a, b = _doc("a", text="维持买入评级。"), _doc("b", "乙机构", text="维持增持评级。")
    points = [_point(d, kind="rating", quantity=None, period=None,
                     claim={"kind": "rating", "subject": "公司整体", "metric": "投资评级",
                            "period": None, "measure": "qualitative"}) for d in (a, b)]
    result = _result(points, [a, b])
    assert not result["disagreements"]
    assert any(any(d["type"] == "rating_system" for d in row["differences"]) for row in result["not_comparable"])


def test_single_and_same_institution_pair_never_claim_cross_institution_change():
    a, b = _doc("a"), _doc("b", published="2025-04-01")
    assert _result([_point(a)], [a])["mode"] == "single"
    result = _result([_point(a), _point(b, "120")], [a, b])
    assert result["mode"] == "temporal_comparison"
    assert not result["disagreements"] and not result["consensus"]


def test_company_boundary_and_unknown_institution_not_merged():
    a, b = _doc("a"), _doc("b", "乙机构", company="另一家公司")
    result = _result([_point(a), _point(b)], [a, b])
    assert not result["consensus"] and not result["disagreements"]
    assert any("不同公司" in note for note in result["notes"])
    unknown = _doc("unknown", institution="")
    result = _result([_point(a), _point(unknown)], [a, unknown])
    assert not result["consensus"] and not result["disagreements"]


def test_frozen_quotes_and_historical_cutoff_are_hard_boundaries():
    a, b = _doc("a"), _doc("b", "乙机构", published="2025-06-01")
    point = _point(a)
    point["quote"]["text"] = "不存在的原文"
    snapshot = _snapshot(point, _point(b))
    snapshot["analysis_spec"] = {"cutoff_date": "2025-04-01", "report_document_ids": ["a", "b"]}
    result = build_research_synthesis(snapshot, {a.id: a, b.id: b})
    assert not result["observations"]
    assert len(result["exclusions"]) == 2


def test_selected_documents_only_and_no_input_mutation():
    a, b = _doc("a"), _doc("b", "乙机构")
    snapshot = _snapshot(_point(a), _point(b))
    snapshot["analysis_spec"] = {"report_document_ids": ["a"]}
    original = copy.deepcopy(snapshot)
    result = build_research_synthesis(snapshot, {a.id: a, b.id: b})
    assert snapshot == original
    assert {r["document_id"] for r in result["observations"]} == {"a"}


def test_conflicts_and_unproven_components_not_hidden_by_numeric_consensus():
    a, b = _doc("a"), _doc("b", "乙机构")
    snapshot = _snapshot(_point(a), _point(b))
    snapshot["findings"][0]["evidence"][0]["status"] = "conflicts"
    snapshot["findings"][1]["evidence"][0]["fact_reuse"] = {"unproven_components": ["经营原因"]}
    row = build_research_synthesis(snapshot, {a.id: a, b.id: b})["consensus"][0]
    assert {s["evidence_status"] for s in row["observations"]} == {"conflicts", "insufficient"}
    assert "尚未闭合" in row["scope"]


def test_same_quote_in_findings_and_extractions_is_not_counted_twice():
    a, b = _doc("a"), _doc("b", "乙机构")
    pa, pb = _point(a), _point(b)
    snapshot = _snapshot(pa, pb)
    snapshot["extractions"] = {a.id: [pa], b.id: {"financial": [pb]}}
    result = build_research_synthesis(snapshot, {a.id: a, b.id: b})
    assert len(result["observations"]) == 2


def test_zero_and_negative_forecast_values_have_no_misleading_percent():
    a, b = _doc("a", text="预计2025年营业收入为-5亿元。"), _doc("b", "乙机构", text="预计2025年营业收入为0亿元。")
    row = _result([_point(a, "-5", nature="forecast"), _point(b, "0", nature="forecast")], [a, b])["disagreements"][0]
    assert row["numeric_range"]["gap"] == "5"
    assert "percent" not in row["numeric_range"]


def test_quantity_none_annual_forecast_vectors_create_valuable_listed_disagreement():
    a = _doc("a", text="预计公司2025-2027年归母净利润分别为100/110/120亿元。")
    b = _doc("b", "乙机构", published="2025-04-01",
             text="预计公司2025-2027年归母净利润分别为105/115/125亿元。")
    result = _result([], [a, b])
    assert len(result["disagreements"]) == 3
    row = result["disagreements"][0]
    assert row["numeric_range"]["gap"] == "5"
    assert row["differences"][0]["type"] == "reported_numeric"
    assert "调整项目" in row["economic_comparability"]
    assert "发布于" in row["scope"] and "时点" in row["inferred_causes"][0]
    assert row["observations"][0]["quote"]["text"] == a.pages[0].text


def test_single_metric_binding_does_not_take_other_metric_value_or_mixed_years():
    a = _doc("a", text="预计2025年营业收入为100亿元，归母净利润为10亿元。")
    b = _doc("b", "乙机构", text="预计2025年营业收入为120亿元，归母净利润为12亿元。")
    points = [_point(d, nature="forecast", quantity=None) for d in (a, b)]
    result = _result(points, [a, b])
    assert result["disagreements"][0]["numeric_range"]["gap"] == "20"
    mixed = _doc("mixed", "丙机构", text="预计2025年营业收入100亿元，2026年营业收入120亿元。")
    result = _result([points[0], _point(mixed, nature="forecast", quantity=None)], [a, mixed])
    assert not result["disagreements"]


def test_constrained_forecast_vectors_keep_limits_and_never_form_point_gap():
    a = _doc("a", text="预计公司2025-2027年归母净利润至少100/110/120亿元。")
    b = _doc("b", "乙机构", text="预计公司2025-2027年归母净利润分别为105/115/125亿元。")
    result = _result([], [a, b])
    assert not result["disagreements"]
    assert any("预测限定条件" in "".join(row["comparability_reasons"]) for row in result["not_comparable"])


def test_explicit_qualitative_direction_disagreement_and_reason_wording_are_separate():
    a, b = _doc("a", text="2025年经营判断积极。"), _doc("b", "乙机构", text="2025年经营判断谨慎。")
    points = []
    for doc, stance in ((a, "积极"), (b, "谨慎")):
        p = _point(doc, kind="business_judgment", stance=stance)
        p["claim"]["measure"] = "qualitative"
        points.append(p)
    row = _result(points, [a, b])["disagreements"][0]
    assert row["differences"][0]["type"] == "direction"


def test_metric_local_literal_direction_does_not_need_model_stance_or_quantity():
    a = _doc("a", text="预计2025年营业收入持续上升。")
    b = _doc("b", "乙机构", text="预计2025年营业收入下降。")
    points = [_point(d, kind="business_judgment", quantity=None) for d in (a, b)]
    for p in points:
        p["claim"]["measure"] = "qualitative"
    result = _result(points, [a, b])
    assert len(result["disagreements"]) == 1
    assert {s["direction"] for s in result["disagreements"][0]["observations"]} == {"上升", "下降"}
    deceleration = _doc("slow", "丙机构", text="预计2025年营业收入增速下降。")
    p = _point(deceleration, kind="business_judgment", quantity=None)
    p["claim"]["measure"] = "qualitative"
    result = _result([points[0], p], [a, deceleration])
    assert not result["disagreements"]


def test_nonlocated_numeric_record_is_not_rehabilitated_by_valid_quote():
    a, b = _doc("a"), _doc("b", "乙机构")
    result = _result([_point(a, "100", nature="forecast"), _point(b, "120", nature="forecast")], [a, b])
    assert not result["disagreements"]
    assert any("数值记录未在" in "".join(row["comparability_reasons"]) for row in result["not_comparable"])


def test_literal_direction_does_not_jump_to_a_different_indicator_after_but():
    a = _doc("a", text="2025年营业收入上升但净利润下降。")
    b = _doc("b", "乙机构", text="2025年营业收入上升。")
    points = [_point(d, kind="business_judgment", quantity=None) for d in (a, b)]
    for point in points:
        point["claim"]["measure"] = "qualitative"
    result = _result(points, [a, b])
    assert len(result["consensus"]) == 1 and not result["disagreements"]
    assert {o["direction"] for o in result["consensus"][0]["observations"]} == {"上升"}


def test_corrected_finding_overrides_source_extraction_even_when_quote_and_claim_change():
    a = _doc("a", text="2025年营业收入为100亿元。2025年净利润为10亿元。")
    b = _doc("b", "乙机构", text="2025年净利润为10亿元。")
    old = _point(a)
    old["quote"]["text"] = "2025年营业收入为100亿元。"
    current = _point(a, "10", metric="净利润")
    current["quote"]["text"] = "2025年净利润为10亿元。"
    snapshot = _snapshot(current, _point(b, "10", metric="净利润"))
    snapshot["extractions"] = {a.id: [old]}
    result = build_research_synthesis(snapshot, {a.id: a, b.id: b})
    assert len(result["observations"]) == 2
    assert {row["metric"] for row in result["observations"]} == {"净利润"}
    assert result["rules_sha256"] == rules_digest()
    assert len(result["rules_sha256"]) == 64


@pytest.mark.parametrize("container", ("research_collection_result", "single_report_result"))
def test_nested_current_findings_fallback_preserves_top_level_authority(container):
    a, b = _doc("a"), _doc("b", "乙机构")
    findings = _snapshot(_point(a), _point(b))["findings"]
    result = build_research_synthesis({container: {"findings": findings}}, {a.id: a, b.id: b})
    assert len(result["consensus"]) == 1
    # A current top-level correction wins over a historical nested mirror.
    current = _snapshot(_point(a))
    current[container] = {"findings": findings}
    result = build_research_synthesis(current, {a.id: a, b.id: b})
    assert not result["consensus"]
    assert {row["document_id"] for row in result["observations"]} == {a.id}
