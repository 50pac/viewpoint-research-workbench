"""Period preferences remain explicit and scoped; tests never use live sources."""
from datetime import date

import pytest
import test_online_analysis_ui as online_test
from test_online_analysis_ui import COMPANY, OTHER, app, assert_clean

from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.workflow_state import scope_key


@pytest.fixture
def period_ui(tmp_path, monkeypatch):
    yield from online_test.online_ui.__wrapped__(tmp_path, monkeypatch)


def _filing(owner, tmp_path, title, published, *, company=COMPANY):
    source = tmp_path / (title + ".txt")
    source.write_text(company["name"] + "\n" + title + "\n营业收入为100万元。", encoding="utf-8")
    return owner.ingest(source, DocumentMeta(company=company["short_name"], institution=company["name"],
        kind="disclosure", title=title, published_at=date.fromisoformat(published)))


def test_material_date_range_and_type_reach_online_job_and_survive_scopes(period_ui):
    owner, manager, store, _ = period_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    ui.checkbox(key=key + "-material-range").check().run()
    ui.date_input(key=key + "-material-start").set_value(date(2023, 1, 1)).run()
    ui.date_input(key=key + "-material-end").set_value(date(2026, 7, 1)).run()
    ui.selectbox(key=key + "-financial-comparison-type").set_value("same_annual").run()
    ui.button(key=key + "-online-auto-start").click().run()
    assert_clean(ui)
    assert manager.submissions[0]["material_start"] == "2023-01-01"
    assert manager.submissions[0]["material_end"] == "2026-07-01"
    assert manager.submissions[0]["financial_comparison_type"] == "same_annual"
    ui.radio(key="workflow-mode").set_value("research").run()
    research_key = scope_key("research", COMPANY)
    assert not ui.checkbox(key=research_key + "-material-range").value
    ui.radio(key="workflow-mode").set_value("financial").run()
    ui.selectbox(key="workflow-company").set_value(OTHER["code"]).run()
    assert not ui.checkbox(key=scope_key("financial", OTHER) + "-material-range").value
    ui.selectbox(key="workflow-company").set_value(COMPANY["code"]).run()
    assert_clean(ui)
    assert ui.selectbox(key=key + "-financial-comparison-type").value == "same_annual"
    fresh = app(owner)
    assert fresh.date_input(key=key + "-material-start").value == date(2023, 1, 1)
    assert fresh.date_input(key=key + "-material-end").value == date(2026, 7, 1)
    assert store.read(research_key)["material_start"] is None


def test_date_narrowing_keeps_selected_material_and_requires_explicit_resolution(period_ui):
    owner, _, store, tmp_path = period_ui
    old = _filing(owner, tmp_path, "2023年年度报告", "2024-03-20")
    latest = _filing(owner, tmp_path, "2024年年度报告", "2025-03-20")
    key = scope_key("financial", COMPANY)
    store.save(key, financial_ids=[latest.id, old.id], cutoff="2026-10-20")
    ui = app(owner)
    ui.checkbox(key=key + "-material-range").check().run()
    ui.date_input(key=key + "-material-start").set_value(date(2025, 1, 1)).run()
    assert_clean(ui)
    assert ui.multiselect(key=key + "-financial_ids").value == [latest.id, old.id]
    assert store.read(key)["financial_ids"] == [latest.id, old.id]
    assert ui.button(key=key + "-start").disabled
    assert any("原选择已保留" in item.value for item in ui.warning)
    ui.checkbox(key=key + "-material-range").uncheck().run()
    assert_clean(ui)
    assert ui.multiselect(key=key + "-financial_ids").value == [latest.id, old.id]
    assert not ui.button(key=key + "-start").disabled


def test_recommendation_is_explicit_latest_and_same_period(period_ui):
    owner, _, store, tmp_path = period_ui
    old = _filing(owner, tmp_path, "2023年年度报告", "2024-03-20")
    annual = _filing(owner, tmp_path, "2024年年度报告", "2025-03-20")
    quarter = _filing(owner, tmp_path, "2025年第一季度报告", "2025-04-20")
    prior_quarter = _filing(owner, tmp_path, "2024年第一季度报告", "2024-04-20")
    key = scope_key("financial", COMPANY)
    store.save(key, financial_ids=[old.id], cutoff="2026-10-20")
    ui = app(owner)
    assert ui.multiselect(key=key + "-financial_ids").value == [old.id]
    ui.button(key=key + "-recommend-financial_ids").click().run()
    assert_clean(ui)
    assert ui.multiselect(key=key + "-financial_ids").value == [quarter.id, prior_quarter.id]
    ui.selectbox(key=key + "-financial-comparison-type").set_value("same_annual").run()
    assert ui.multiselect(key=key + "-financial_ids").value == [quarter.id, prior_quarter.id]
    ui.button(key=key + "-recommend-financial_ids").click().run()
    assert_clean(ui)
    assert ui.multiselect(key=key + "-financial_ids").value == [annual.id, old.id]


def test_annual_interim_explicitly_enters_comprehensive_with_zero_reports(period_ui):
    owner, manager, store, tmp_path = period_ui
    annual = _filing(owner, tmp_path, "2024年年度报告", "2025-03-20")
    quarter = _filing(owner, tmp_path, "2025年第一季度报告", "2025-04-20")
    key = scope_key("financial", COMPANY)
    target = scope_key("comprehensive", COMPANY)
    store.save(key, financial_ids=[quarter.id, annual.id], cutoff="2026-10-20")
    store.save(target, selected_run="prior-history-result")
    ui = app(owner)
    ui.selectbox(key=key + "-financial-comparison-type").set_value("annual_interim").run()
    assert_clean(ui)
    assert ui.button(key=key + "-start").disabled
    assert ui.button(key=key + "-online-auto-start").disabled
    ui.button(key=key + "-continue-operating").click().run()
    assert_clean(ui)
    assert ui.radio(key="workflow-mode").value == "comprehensive"
    assert ui.selectbox(key=target + "-financial-comparison-type").value == "annual_interim"
    assert ui.multiselect(key=target + "-financial_ids").value == [quarter.id, annual.id]
    assert not ui.button(key=target + "-start").disabled
    assert ui.selectbox(key=target + "-online-report-count").value == 0
    assert store.read(target)["selected_run"] == "prior-history-result"
    assert store.read(key)["financial_ids"] == [quarter.id, annual.id]
    ui.button(key=target + "-online-auto-start").click().run()
    assert_clean(ui)
    assert manager.submissions[0]["mode"] == "comprehensive"
    assert manager.submissions[0]["report_count"] == 0
    assert manager.submissions[0]["financial_comparison_type"] == "annual_interim"
    assert store.read(target)["selected_online_job"] == manager.submissions[0]["request_id"]
    assert "selected_online_job" not in store.read(key)


def test_invalid_range_blocks_online_and_local_start_without_dropping_choices(period_ui):
    owner, manager, store, tmp_path = period_ui
    annual = _filing(owner, tmp_path, "2024年年度报告", "2025-03-20")
    key = scope_key("financial", COMPANY)
    store.save(key, financial_ids=[annual.id], cutoff="2026-10-20")
    ui = app(owner)
    ui.checkbox(key=key + "-material-range").check().run()
    ui.date_input(key=key + "-material-start").set_value(date(2026, 10, 1)).run()
    ui.date_input(key=key + "-material-end").set_value(date(2025, 1, 1)).run()
    assert_clean(ui)
    assert ui.button(key=key + "-start").disabled
    assert ui.button(key=key + "-online-auto-start").disabled
    assert ui.button(key=key + "-search-online").disabled
    assert not manager.submissions
    assert store.read(key)["financial_ids"] == [annual.id]
