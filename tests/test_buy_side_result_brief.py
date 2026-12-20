"""Archived brief must not silently revive out-of-scope claims or pre-PIT ratios."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from viewpoint_archive import broker_thesis_tracker, result_brief_page as page


def _report(**changes):
    return dict({
        "company": "标的股份", "stock_code": "600001",
        "calculation_version": "pit-v2", "outline_prompt_version": "test",
        "data_status": "partial", "headline": "当前结论",
    }, **changes)


def test_brief_rejects_legacy_session_cache_and_off_target_valuations():
    old = _report(headline="过期结论")
    old.pop("calculation_version")
    snapshot = {"company": {"code": "600001"}, "cutoff": "2026-04-01", "valuation_context": old}
    cache = {"valuation_context": old}
    assert page._valuation_for_view(snapshot, old, cache) is None
    assert page._valuation_for_view(snapshot, _report(stock_code="600002"), cache) is None
    future = _report(latest_snapshot={"trade_date": "2026-04-02", "close_price": "1"})
    assert page._valuation_for_view(snapshot, future, cache) is None
    snapshot["valuation_context"] = _report()
    assert page._valuation_for_view(snapshot, old, cache).headline == "当前结论"
    live = page._valuation_for_view(snapshot, _report(headline="会话重算"), cache)
    assert page._valuation_for_view(snapshot, live, cache).headline == "会话重算"
    assert snapshot["valuation_context"]["headline"] == "当前结论"


def test_legacy_recalculation_remains_reachable_without_any_market_data():
    old = {"headline": "过期结论"}
    snap = {"valuation_context": old}
    ui = SimpleNamespace(session_state={}, warning=Mock(), subheader=Mock())
    with patch.object(page, "st", ui), patch.object(page, "_show_valuation_inputs") as inputs:
        page._show_valuation_context(snap, "test", {})
        assert "重新" in ui.warning.call_args.args[0]
        inputs.assert_called_once()
    assert snap == {"valuation_context": old}


def test_brief_member_removal_also_invalidates_derived_group_conclusions():
    keep, drop = {"document_id": "keep"}, {"document_id": "drop"}
    rows = [keep, drop]
    group = {"conclusion": "混合主体旧结论", "observations": rows}
    raw = {
        "company": {"name": "标的股份"},
        "research_synthesis": {"observations": rows, "consensus": [group],
                               "unique_views": [{"observations": [keep]}]},
        "broker_thesis_lookback": {"headline": "过期结论"},
    }
    saved = deepcopy(raw)

    def classify(_, row):
        return ("target" if row == keep else "other", "")

    with patch.object(broker_thesis_tracker, "classify_snapshot_observation", classify), \
            patch.object(broker_thesis_tracker, "screen_archived_lookback", return_value={"headline": "已筛查"}):
        filtered = page._screen_brief_snapshot(raw)
    assert filtered["broker_thesis_lookback"]["headline"] == "已筛查"
    assert filtered["research_synthesis"]["consensus"] == []
    assert filtered["research_synthesis"]["observations"] == [keep]
    assert len(filtered["research_synthesis"]["unique_views"]) == 1
    assert raw == saved


def test_ui_displays_observed_period_and_nonsynthetic_latest_multiple():
    report = _report(multiple_stats=[{
        "metric": "pe_ttm", "metric_label": "市盈率", "sample_days": 2,
        "sample_start": "2026-08-20", "sample_end": "2026-08-21", "latest": None,
    }])
    col = Mock()
    ui = SimpleNamespace(session_state={}, info=Mock(), subheader=Mock(), columns=Mock(return_value=[col]))
    with patch.object(page, "st", ui), patch.object(page, "_show_valuation_inputs"):
        page._show_valuation_context({"valuation_context": report}, "test", {})
    assert col.metric.call_args.args[1] == "暂缺"
    col.caption.assert_called_once_with("2026-08-20 至 2026-08-21 · 2 个有效交易日")
