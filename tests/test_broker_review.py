from datetime import date
from types import SimpleNamespace

from streamlit.testing.v1 import AppTest
from test_financial_dimensions_annual import result as annual_result
from test_research_synthesis import _doc, _point, _result

from viewpoint_archive.broker_review import build_broker_review, subsequent_actuals


def broker_sample():
    a = _doc("old", published="2025-03-01", text="预计2025年营业收入为100亿元。")
    b = _doc("new", published="2025-04-01", text="预计2025年营业收入为120亿元。")
    c = _doc("peer", institution="乙机构", published="2025-04-02", text="预计2025年营业收入为110亿元。")
    points = [_point(report, value, nature="forecast") for report, value in zip((a, b, c), ("100", "120", "110"), strict=True)]
    return {"mode": "comprehensive", "cutoff": "2026-06-01", "research_synthesis": _result(points, [a, b, c])}


def test_same_review_preserves_broker_history_and_current_peer_views():
    snapshot = broker_sample()
    timeline, peers = build_broker_review(snapshot)
    assert [r["document_id"] for r in timeline[0]["observations"]] == ["old", "new"]
    assert "上调 20亿元" in timeline[0]["conclusion"]
    assert {r["document_id"] for r in peers[0]["observations"]} == {"new", "peer"}
    assert peers[0]["numeric_range"]["gap"] == "10"


def test_changed_scope_is_not_reported_as_a_forecast_revision():
    snapshot = broker_sample()
    newer = next(r for r in snapshot["research_synthesis"]["observations"] if r["document_id"] == "new")
    newer["unit"] = "万元"
    timeline, _ = build_broker_review(snapshot)
    assert timeline == []


def test_same_forecast_target_does_not_merge_different_filing_events():
    snapshot = broker_sample()
    docs = {
        "old": SimpleNamespace(meta=SimpleNamespace(kind="report", title="2024年三季报点评")),
        "new": SimpleNamespace(meta=SimpleNamespace(kind="report", title="2024年年报点评")),
        "peer": SimpleNamespace(meta=SimpleNamespace(kind="report", title="2024年年报点评")),
    }
    _, peers = build_broker_review(snapshot, docs)
    assert len(peers) == 1
    assert peers[0]["filing_event"] == "2024FY"
    assert peers[0]["period"] == "2025FY"
    assert {row["document_id"] for row in peers[0]["observations"]} == {"new", "peer"}
    docs["peer"].meta.title = "2025年一季报点评"
    _, peers = build_broker_review(snapshot, docs)
    assert not peers


def test_later_actual_is_bound_to_original_financial_row(tmp_path):
    snapshot = broker_sample()
    report = annual_result(tmp_path)
    _, peers = build_broker_review(snapshot)
    observations = peers[0]["observations"]
    company = observations[0]["company"]
    snapshot["company"] = {"code": "600001", "name": company}
    snapshot["financial_result"] = {"reports": [{
        "document_id": "filing", "filing_id": "600001-2025FY", "source_sha256": report.pdf_sha256,
        "dimensions": report.model_dump(mode="json"),
    }]}
    doc = SimpleNamespace(sha256=report.pdf_sha256, meta=SimpleNamespace(kind="disclosure", company=company,
        date_conflict=False, published_at=date(2026, 4, 25), title="2025年报", source_url=""))
    actual = subsequent_actuals(snapshot, observations, {"filing": doc})
    assert actual[0]["amount"] == "0.00001"
    assert actual[0]["evidence"]["metric"] == "revenue"
    snapshot["cutoff"] = "2026-03-01"
    assert subsequent_actuals(snapshot, observations, {"filing": doc}) == []


def test_comprehensive_result_has_both_comparison_controls():
    snapshot = broker_sample()
    script = "from viewpoint_archive.result_brief_page import render_result_brief\n"
    page = AppTest.from_string(script + f"render_result_brief({snapshot!r}, key_prefix='broker')").run()
    assert not page.exception
    assert "2025" in page.selectbox(key="broker-broker-timeline").options[0]
    assert "2025" in page.selectbox(key="broker-broker-peers").options[0]
    page.session_state["broker-broker-timeline-0"] = True
    page.run()
    assert not page.exception
    assert any("100亿元" in text.value for text in page.text)
