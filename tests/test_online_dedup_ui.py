"""An online catalog copy must not become a second independent original."""
import copy
from dataclasses import asdict
from datetime import date
from types import SimpleNamespace

import pytest
import test_online_analysis_ui as online_helpers
from test_online_analysis_ui import (
    COMPANY,
    app,
    assert_clean,
    online_candidate,
    selected_materials,
    set_materials,
)

from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.workflow_page import _online_original_aliases
from viewpoint_archive.workflow_state import scope_key

online_ui = online_helpers.online_ui


def saved_metadata(candidate, **updates):
    return DocumentMeta(company=COMPANY["short_name"], institution=candidate["institution"],
        title=candidate["title"], kind=candidate["kind"],
        published_at=date.fromisoformat(candidate["published_at"]), source_url=candidate["source_url"],
        **updates)


def test_exact_same_source_is_one_picker_entry_and_old_selection_remains_usable(online_ui, monkeypatch):
    owner, manager, store, tmp_path = online_ui
    candidates = [asdict(online_candidate(index=index)) for index in range(2)]
    documents = []
    for index, candidate in enumerate(candidates):
        path = tmp_path / f"original-{index}.txt"
        path.write_text(COMPANY["name"] + candidate["title"] + f"\n营业收入{100+index}万元。", encoding="utf-8")
        documents.append(owner.ingest(path, saved_metadata(candidate)))
    key = scope_key("financial", COMPANY)
    store.save(key, online_candidates=candidates, financial_ids=[documents[0].id,
        "online:" + candidates[0]["id"], documents[1].id, "online:" + candidates[1]["id"]])
    submissions = []
    monkeypatch.setattr(owner, "submit_analysis", lambda spec: submissions.append(spec) or "test-local-run")
    ui = app(owner)
    assert selected_materials(ui, key) == [document.id for document in documents]
    choices = [item for item in ui.checkbox if "-financial_ids-check-" in str(item.key)]
    assert len(choices) == 2 and all(item.value for item in choices)
    assert any("已合并为一项" in item.value for item in ui.info)
    assert any("清单内推荐 2 份财报" in item.value for item in ui.caption)
    assert any("无需重复勾选或下载" in item.value for item in ui.caption)
    assert store.read(key)["online_candidates"] == candidates
    ui.button(key=key + "-start").click().run()
    assert_clean(ui)
    assert len(submissions) == 1 and not manager.submissions
    assert submissions[0]["financial_document_ids"] == [document.id for document in documents]
    assert len(owner.documents()) == 2
    restored = app(owner)
    assert selected_materials(restored, key) == [document.id for document in documents]


def test_catalog_date_and_earlier_cover_date_can_refer_to_one_original():
    candidate = asdict(online_candidate(kind="report"))
    document = SimpleNamespace(id="stored", meta=saved_metadata(candidate).model_copy(
        update={"published_at": date(2025, 3, 18)}))
    assert _online_original_aliases([document], [candidate], COMPANY) == {}
    assert _online_original_aliases([document], [candidate], COMPANY, {document.id: date(2025, 3, 20)}) == {
        "online:" + candidate["id"]: document.id,
    }


@pytest.mark.parametrize("change", [
    {"source_url": "https://www.cninfo.com.cn/different-original"},
    {"source_url": "", "downloaded": True},
    {"title": "2024年年度报告（更正后）"},
    {"published_at": "2025-03-21"},
    {"period": "2023FY"},
    {"institution": "另一机构"},
    {"kind": "report"},
    {"code": "600124"},
    {"exchange": "深交所"},
])
def test_same_title_or_downloaded_flag_cannot_merge_different_versions(change):
    candidate = asdict(online_candidate())
    document = SimpleNamespace(id="local-original", meta=saved_metadata(candidate))
    assert _online_original_aliases([document], [candidate], COMPANY) == {
        "online:" + candidate["id"]: document.id}
    assert _online_original_aliases([document], [{**candidate, **change}], COMPANY) == {}


def test_conflicting_dates_or_multiple_saved_versions_are_not_silently_folded():
    candidate = asdict(online_candidate())
    metadata = saved_metadata(candidate)
    first = SimpleNamespace(id="first", meta=metadata)
    second = SimpleNamespace(id="second", meta=metadata)
    assert _online_original_aliases([first, second], [candidate], COMPANY) == {}
    conflict = SimpleNamespace(id="conflict", meta=metadata.model_copy(update={"date_conflict": True}))
    assert _online_original_aliases([conflict], [candidate], COMPANY) == {}


def test_different_source_with_same_title_keeps_both_explicit_choices(online_ui):
    owner, manager, store, tmp_path = online_ui
    candidate = asdict(online_candidate())
    path = tmp_path / "different-source.txt"
    path.write_text(COMPANY["name"] + candidate["title"] + "\n营业收入200万元。", encoding="utf-8")
    metadata = saved_metadata(candidate).model_copy(update={"source_url": "https://example.com/another-version.pdf"})
    document = owner.ingest(path, metadata)
    key = scope_key("financial", COMPANY)
    store.save(key, online_candidates=[candidate])
    ui = app(owner)
    identifiers = [document.id, "online:" + candidate["id"]]
    set_materials(ui, key, identifiers)
    ui.button(key=key + "-start").click().run()
    assert_clean(ui)
    assert len(manager.submissions) == 1
    assert manager.submissions[0]["financial_document_ids"] == [document.id]
    assert manager.submissions[0]["selected_candidates"]["disclosure"] == [candidate]


def test_selected_failed_job_uses_current_intake_status_and_independent_original_count(online_ui, monkeypatch):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    identifier = manager.submit({"request_id": "failed-intake", "mode": "financial", "company": COMPANY,
        "selected_candidates": {"disclosure": [asdict(online_candidate())], "report": []}})
    manager.records[identifier].update(status="failed", error="测试：旧任务失败，原件保留",
        explicit_selection_summary={"selected_remote": 2, "selected_local": 2,
            "remote_ready": 2, "local_ready": 2, "unique_document_count": 2, "covered_by_local": 2})
    stale = {**manager.records[identifier], "status": "running"}
    monkeypatch.setattr(manager, "jobs", lambda **kwargs: [stale])
    store.save(key, selected_online_job=identifier)
    ui = app(owner)
    options = ui.selectbox(key=key + "-online-job").options
    assert len(options) == 1 and "取材失败" in options[0]
    assert "正在分析" not in options[0] and "正在取材" not in options[0]
    captions = "\n".join(item.value for item in ui.caption)
    assert "去重后可用独立原文 2 份" in captions and "2 项网上选择复用了已有原件" in captions
    assert "不能相加作为独立资料数" in captions
    assert not ui.button(key=key + "-online-retry").disabled


def test_verified_date_change_requires_click_and_selects_new_task_without_editing_old(online_ui, monkeypatch):
    owner, manager, store, _ = online_ui
    key = scope_key("research", COMPANY)
    store.save("global", mode="research")
    candidate = asdict(online_candidate(kind="report"))
    identifier = manager.submit({"request_id": "date-conflict-old", "mode": "research", "company": COMPANY,
        "selected_candidates": {"disclosure": [], "report": [candidate]}})
    manager.records[identifier].update(status="failed", error="目录与原文公开日期不同")
    original = copy.deepcopy(manager.records[identifier])
    corrections = [{"candidate_id": candidate["id"], "title": candidate["title"],
        "listing_date": "2026-09-02", "verified_date": "2026-08-29", "basis": "研报首页明确标注2026年8月29日"}]
    confirmed = []
    monkeypatch.setattr(manager, "date_corrections", lambda selected: corrections if selected == identifier else [], raising=False)

    def confirm_dates(selected):
        confirmed.append(selected)
        return manager.submit({"request_id": "date-corrected-new", "mode": "research", "company": COMPANY,
            "selected_candidates": {"disclosure": [], "report": [{**candidate, "published_at": "2026-08-29"}]},
            "parent_online_job_id": selected, "date_confirmation": corrections})

    monkeypatch.setattr(manager, "confirm_dates", confirm_dates, raising=False)
    store.save(key, selected_online_job=identifier)
    ui = app(owner)
    assert not confirmed and manager.records[identifier] == original
    table = next(item.value for item in ui.dataframe if "原文核实日期" in item.value.columns)
    assert table.iloc[0]["目录日期"] == "2026-09-02" and table.iloc[0]["原文核实日期"] == "2026-08-29"
    assert "首页" in table.iloc[0]["日期依据"]
    ui.button(key=key + "-online-confirm-dates").click().run()
    assert_clean(ui)
    assert confirmed == [identifier] and manager.records[identifier] == original
    assert len(manager.records) == 2
    assert ui.selectbox(key=key + "-online-job").value == "date-corrected-new"
    draft = store.read(key)
    assert draft["selected_online_job"] == "date-corrected-new" and draft["progress_kind"] == "online"
    assert draft["panel"] == "新建分析"
    ui.run()
    assert confirmed == [identifier] and len(manager.records) == 2


def test_unverified_or_outside_date_has_no_confirmation_button(online_ui, monkeypatch):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    identifier = manager.submit({"request_id": "unconfirmed-date", "mode": "financial", "company": COMPANY,
        "selected_candidates": {"disclosure": [asdict(online_candidate())], "report": []}})
    manager.records[identifier].update(status="failed", error="原文日期超出所选范围，不得自动使用")
    monkeypatch.setattr(manager, "date_corrections", lambda selected: [], raising=False)
    monkeypatch.setattr(manager, "confirm_dates", lambda selected: pytest.fail("unverified date must not be accepted"), raising=False)
    store.save(key, selected_online_job=identifier)
    ui = app(owner)
    assert not any(item.key == key + "-online-confirm-dates" for item in ui.button)
