"""One publication window and scoped multi-material selection, without live calls."""
from datetime import date

import pytest
import test_online_analysis_ui as online_test
from test_archive import finish
from test_online_analysis_ui import COMPANY, OTHER, app, assert_clean, selected_materials, set_materials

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


@pytest.mark.parametrize("mode", ["financial", "research", "comprehensive"])
def test_all_modes_have_only_one_publication_window_and_no_comparison_selector(period_ui, mode):
    owner, manager, store, _ = period_ui
    store.save("global", mode=mode)
    key = scope_key(mode, COMPANY)
    ui = app(owner)
    assert ui.date_input(key=key + "-material-start")
    assert ui.date_input(key=key + "-material-end")
    assert not any(element.label == "财报对比类型" for element in ui.selectbox)
    assert not any(element.label == "本次分析截止日" for element in ui.date_input)
    assert not any(element.label == "限定本次材料的公开日期范围" for element in ui.checkbox)
    assert not any(element.label == "按综合经营分析继续" for element in ui.button)
    ui.date_input(key=key + "-material-start").set_value(date(2023, 1, 1)).run()
    ui.date_input(key=key + "-material-end").set_value(date(2026, 7, 1)).run()
    online_test.start_online(ui, store, key, mode)
    selected = manager.submissions[0]
    assert selected["material_start"] == "2023-01-01"
    assert selected["material_end"] == selected["cutoff"] == "2026-07-01"
    assert selected["financial_comparison_type"] == "range_analysis"
    assert selected["mode"] == mode


def test_publication_range_and_choices_survive_mode_company_switch_and_refresh(period_ui):
    owner, _, store, tmp_path = period_ui
    document = _filing(owner, tmp_path, "2024年年度报告", "2025-03-20")
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    ui.date_input(key=key + "-material-start").set_value(date(2023, 1, 1)).run()
    ui.date_input(key=key + "-material-end").set_value(date(2026, 7, 1)).run()
    set_materials(ui, key, [document.id])
    ui.radio(key="workflow-mode").set_value("research").run()
    research_key = scope_key("research", COMPANY)
    ui.date_input(key=research_key + "-material-start").set_value(date(2025, 1, 1)).run()
    ui.radio(key="workflow-mode").set_value("financial").run()
    ui.selectbox(key="workflow-company").set_value(OTHER["code"]).run()
    ui.selectbox(key="workflow-company").set_value(COMPANY["code"]).run()
    assert_clean(ui)
    assert ui.date_input(key=key + "-material-start").value == date(2023, 1, 1)
    assert selected_materials(ui, key) == [document.id]
    fresh = app(owner)
    assert fresh.date_input(key=key + "-material-end").value == date(2026, 7, 1)
    assert selected_materials(fresh, key) == [document.id]
    assert fresh.checkbox(key=key + "-financial_ids-check-" + document.id).value
    assert store.read(research_key)["material_start"] == "2025-01-01"


def test_date_narrowing_keeps_selected_material_and_requires_explicit_resolution(period_ui):
    owner, _, store, tmp_path = period_ui
    old = _filing(owner, tmp_path, "2023年年度报告", "2024-03-20")
    latest = _filing(owner, tmp_path, "2024年年度报告", "2025-03-20")
    key = scope_key("financial", COMPANY)
    store.save(key, financial_ids=[latest.id, old.id], cutoff="2026-10-20")
    ui = app(owner)
    ui.date_input(key=key + "-material-start").set_value(date(2025, 1, 1)).run()
    assert_clean(ui)
    assert selected_materials(ui, key) == [latest.id, old.id]
    assert store.read(key)["financial_ids"] == [latest.id, old.id]
    assert ui.button(key=key + "-start").disabled
    assert any("原选择已保留" in item.value for item in ui.warning)
    ui.date_input(key=key + "-material-start").set_value(date(2023, 1, 1)).run()
    assert_clean(ui)
    assert not ui.button(key=key + "-start").disabled


def test_adopting_range_materials_is_explicit_and_keeps_mixed_report_periods(period_ui):
    owner, _, store, tmp_path = period_ui
    filings = [_filing(owner, tmp_path, title, published) for title, published in (
        ("2023年年度报告", "2024-03-20"), ("2024年年度报告", "2025-03-20"),
        ("2025年第一季度报告", "2025-04-20"), ("2024年第一季度报告", "2024-04-20"))]
    key = scope_key("financial", COMPANY)
    store.save(key, financial_ids=[filings[0].id], material_start="2024-01-01", cutoff="2026-10-20")
    ui = app(owner)
    assert selected_materials(ui, key) == [filings[0].id]
    ui.button(key=key + "-recommend-financial_ids").click().run()
    assert_clean(ui)
    assert set(selected_materials(ui, key)) == {document.id for document in filings}
    assert any("期间：2025年第一季度" in element.value for element in ui.caption)
    assert all(ui.checkbox(key=key + "-financial_ids-check-" + document.id).value for document in filings)


def test_old_main_and_auxiliary_draft_is_preserved_in_one_financial_selection(period_ui):
    owner, manager, store, tmp_path = period_ui
    annual = _filing(owner, tmp_path, "2024年年度报告", "2025-03-20")
    quarter = _filing(owner, tmp_path, "2025年第一季度报告", "2025-04-20")
    key = scope_key("financial", COMPANY)
    store.save(key, financial_ids=[annual.id], supporting_ids=[quarter.id], cutoff="2026-10-20",
        financial_comparison_type="annual_interim", selected_run="prior-history-result")
    ui = app(owner)
    assert_clean(ui)
    assert ui.radio(key="workflow-mode").value == "financial"
    assert selected_materials(ui, key) == [annual.id, quarter.id]
    assert not ui.button(key=key + "-start").disabled
    assert not any(element.label == "按综合经营分析继续" for element in ui.button)
    ui.button(key=key + "-search-materials").click().run()
    assert_clean(ui)
    assert not manager.submissions
    assert selected_materials(ui, key) == [annual.id, quarter.id]
    assert store.read(key)["selected_run"] == "prior-history-result"
    assert store.read(key)["financial_comparison_type"] == "annual_interim"


def test_fourteen_financial_materials_submit_in_one_task_without_main_auxiliary_split(period_ui):
    owner, _, store, tmp_path = period_ui
    documents = [_filing(owner, tmp_path, f"2024年年度报告（原件{index}）", "2025-03-20") for index in range(14)]
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    set_materials(ui, key, [document.id for document in documents])
    assert_clean(ui)
    assert not ui.button(key=key + "-start").disabled
    ui.button(key=key + "-start").click().run()
    assert_clean(ui)
    identifier = store.read(key)["selected_run"]
    result = finish(owner, identifier)
    selected = result["analysis_spec"]
    assert selected["financial_document_ids"] == [document.id for document in documents]
    assert selected["supporting_document_ids"] == []
    assert selected["financial_comparison_type"] == "range_analysis"
    assert result["mode"] == "financial" and len(owner.analysis_runs(mode="financial")) == 1
    assert not owner.provider.calls


@pytest.mark.parametrize("mode,field,maximum,kind", [
    ("financial", "financial_ids", 14, "disclosure"),
    ("research", "report_ids", 6, "report"),
    ("research", "supporting", 12, "disclosure"),
])
def test_visible_checkboxes_enforce_capacity_and_allow_replacing_a_selection(period_ui, mode, field, maximum, kind):
    owner, manager, store, tmp_path = period_ui
    documents = []
    for index in range(maximum + 1):
        source = tmp_path / f"{field}-{index}.txt"
        source.write_text(f"示例公司第{index}份资料。", encoding="utf-8")
        documents.append(owner.ingest(source, DocumentMeta(company=COMPANY["short_name"], institution="示例证券",
            kind=kind, title=f"2024年年度资料{index}", published_at=date(2025, 3, 20))))
    store.save("global", mode=mode)
    key = scope_key(mode, COMPANY)
    draft_field = "supporting_ids" if field == "supporting" else field
    store.save(key, **{draft_field: [document.id for document in documents[:maximum]]}, range_financial_selection=True,
        material_start="2025-01-01", material_end="2026-10-20")
    ui = app(owner)
    first = key + "-" + field + "-check-" + documents[0].id
    last = key + "-" + field + "-check-" + documents[-1].id
    assert ui.checkbox(key=first).value and not ui.checkbox(key=first).disabled
    assert ui.checkbox(key=last).disabled and not ui.checkbox(key=last).value
    ui.checkbox(key=first).uncheck().run()
    assert_clean(ui)
    assert not ui.checkbox(key=last).disabled
    ui.checkbox(key=last).check().run()
    assert_clean(ui)
    assert len(store.read(key)[draft_field]) == maximum
    assert documents[-1].id in store.read(key)[draft_field] and documents[0].id not in store.read(key)[draft_field]
    fresh = app(owner)
    assert fresh.checkbox(key=last).value and not fresh.checkbox(key=first).value
    assert fresh.checkbox(key=first).disabled
    assert not manager.submissions and not owner.analysis_runs()


def test_comprehensive_requires_research_and_cannot_restore_old_zero_report_choice(period_ui):
    owner, _, store, tmp_path = period_ui
    document = _filing(owner, tmp_path, "2024年年度报告", "2025-03-20")
    store.save("global", mode="comprehensive")
    key = scope_key("comprehensive", COMPANY)
    store.save(key, financial_ids=[document.id], financial_comparison_type="annual_interim", online_report_count=0)
    ui = app(owner)
    assert ui.button(key=key + "-start").disabled
    assert not any(element.label in {"自动获取研报数量", "自动获取财报数量上限"} for element in ui.selectbox)
    assert not any("一键联网取材并开始" in element.label for element in ui.button)



def test_invalid_range_blocks_online_and_local_start_without_dropping_choices(period_ui):
    owner, manager, store, tmp_path = period_ui
    annual = _filing(owner, tmp_path, "2024年年度报告", "2025-03-20")
    key = scope_key("financial", COMPANY)
    store.save(key, financial_ids=[annual.id], cutoff="2026-10-20")
    ui = app(owner)
    ui.date_input(key=key + "-material-start").set_value(date(2026, 10, 1)).run()
    ui.date_input(key=key + "-material-end").set_value(date(2025, 1, 1)).run()
    assert_clean(ui)
    assert ui.button(key=key + "-start").disabled
    assert ui.button(key=key + "-search-materials").disabled
    assert not manager.submissions
    assert store.read(key)["financial_ids"] == [annual.id]


def test_selected_financials_preview_annual_and_interim_groups_in_period_order(period_ui):
    owner, manager, store, tmp_path = period_ui
    filings = [_filing(owner, tmp_path, title, published) for title, published in (
        ("2025年第三季度报告", "2025-10-30"), ("2024年年度报告", "2025-03-20"),
        ("2025年半年度报告", "2025-08-20"), ("2023年年度报告", "2024-03-20"),
        ("2025年第一季度报告", "2025-04-20"))]
    key = scope_key("financial", COMPANY)
    store.save(key, financial_ids=[document.id for document in filings])
    ui = app(owner)
    preview = next(element for element in ui.expander if element.label == "本次财报分组预览")
    text = "\n".join(element.value for element in preview.markdown)
    assert text.index("**年报**") < text.index("**季度及中期财报**")
    assert text.index("2023年年度报告") < text.index("2024年年度报告")
    assert text.index("2025年第一季度报告") < text.index("2025年半年度报告") < text.index("2025年第三季度报告")
    assert not manager.submissions and not owner.analysis_runs()
