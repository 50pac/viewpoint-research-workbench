"""Exercise the actual workflow cutpoint and synthesis observer selection."""
from copy import deepcopy

import pytest
from test_research_synthesis import _doc

from viewpoint_archive.analysis_workflow import collection_research, single_research
from viewpoint_archive.critical_topics import (
    CONTENT_SCOPE_POLICY,
    _build_critical_disclosure_review,
    build_critical_disclosure_review,
)
from viewpoint_archive.research_synthesis import _topic_points, build_research_synthesis

TEXT = ("相关研究报告 <<目标公司2024年年报点评：中期 "
        "手续费收入398.55亿元。分红落地，静待零售回暖>>--2025-03-30。"
        "风险提示：市场波动影响投资收益；零售资产质量承压。 ◼ 盈利预测和财务指标2026E。")


class ExtractionCutpoint(Exception):
    pass


class ArchiveCutpoint:
    """Stop before extraction, model, financial or shared-evidence operations."""
    provider = object()

    def _save(self, snapshot):
        pass

    def _checkpoint(self, snapshot, deadline):
        pass

    def _extract(self, *args):
        raise ExtractionCutpoint


@pytest.mark.parametrize("collection", [False, True])
def test_workflow_important_topics_match_new_scope_before_any_model_call(collection):
    docs = {"a": _doc("a", text=TEXT)}
    if collection:
        docs["b"] = _doc("b", "乙机构", text=TEXT)
    snapshot = {"findings": [], "errors": []}
    entry = collection_research if collection else single_research
    with pytest.raises(ExtractionCutpoint):
        entry(ArchiveCutpoint(), snapshot, {"report_document_ids": list(docs)}, docs, 0)
    assert snapshot["critical_topic_review"]["content_scope_policy"] == CONTENT_SCOPE_POLICY
    container = snapshot["research_collection_result" if collection else "single_report_result"]
    observed = list(container["important_topics"].values()) if collection else [container["important_topics"]]
    for found in observed:
        assert found["dividends"] == []
        risk = next(r for r in found["risks"] if r["metric"] == "disclosed_risk_list")
        assert risk["risk_items"] == ["市场波动影响投资收益", "零售资产质量承压"]
        assert not any(r.get("value") == "◼" for r in found["risks"])
    assert not snapshot["findings"]  # These are source topics, not fabricated model claims.


def test_synthesis_does_not_restore_symbol_risk_and_absent_policy_keeps_legacy_view():
    doc = _doc("a", text=TEXT)
    docs = {doc.id: doc}
    legacy_review = _build_critical_disclosure_review([doc])
    legacy_snapshot = {"findings": [], "critical_topic_review": legacy_review}
    frozen = deepcopy(legacy_snapshot)
    legacy = build_research_synthesis(legacy_snapshot, docs)
    assert any(o["statement"] == "◼" for o in legacy["observations"])
    assert "content_scope_policy" not in legacy and legacy_snapshot == frozen
    current_snapshot = {"findings": [], "critical_topic_review": build_critical_disclosure_review([doc])}
    current = build_research_synthesis(current_snapshot, docs)
    assert current["content_scope_policy"] == CONTENT_SCOPE_POLICY
    assert not any(o["statement"] == "◼" for o in current["observations"])
    risk_observations = [o for o in current["observations"] if o["metric"] == "风险事项"]
    assert len(risk_observations) == 2
    assert {o["statement"] for o in risk_observations} == {"市场波动影响投资收益", "零售资产质量承压"}
    assert build_research_synthesis(legacy_snapshot, docs) == legacy


@pytest.mark.parametrize("unknown", ["future", "", [], {}])
def test_unknown_policy_is_rejected_even_when_no_document_would_generate_topics(unknown):
    with pytest.raises(ValueError, match="内容范围策略"):
        build_research_synthesis({"critical_topic_review": {"content_scope_policy": unknown}}, {})
    with pytest.raises(ValueError, match="内容范围策略"):
        list(_topic_points(_doc("a", text=TEXT), content_scope_policy=unknown))
