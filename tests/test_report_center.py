from copy import deepcopy

import pytest
from streamlit.testing.v1 import AppTest
from test_report_exports import report_fixture


def render(archive, snapshot):
    from viewpoint_archive.report_center import render_report_center
    render_report_center(archive, snapshot, key_prefix="test-report")


class Archive:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.calls = []
        self.error = None

    def export_snapshot(self, run_id):
        self.calls.append(run_id)
        if self.error:
            raise ValueError(self.error)
        return self.snapshot


def test_report_center_is_lazy_verifies_sources_and_exposes_all_formats():
    snapshot = report_fixture()
    archive = Archive(snapshot)
    at = AppTest.from_function(render, args=(archive, snapshot)).run()
    assert not at.exception and not archive.calls
    assert len(at.selectbox[0].options) == 6
    assert not at.get("download_button")
    at.selectbox[0].select("Word 可编辑报告").run()
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert not at.exception and not at.error
    assert archive.calls == [snapshot["id"]]
    assert at.get("download_button")[0].label == "下载 Word 可编辑报告"
    at.selectbox[0].select("Excel 分析台账").run()
    assert not at.get("download_button")
    assert len(archive.calls) == 1


def test_ordinary_navigation_does_not_hash_the_full_snapshot(monkeypatch):
    import viewpoint_archive.report_center as center
    calls = []
    original = center._snapshot_digest
    monkeypatch.setattr(center, "_snapshot_digest", lambda snapshot: calls.append(snapshot["id"]) or original(snapshot))
    snapshot = report_fixture()
    archive = Archive(snapshot)
    at = AppTest.from_function(render, args=(archive, snapshot)).run()
    at.selectbox[0].select("Word 可编辑报告").run()
    at.selectbox[0].select("Excel 分析台账").run()
    assert not at.exception and not calls and not archive.calls
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert not at.exception and calls and archive.calls == [snapshot["id"]]


def test_cached_download_is_not_reused_when_content_changes_without_a_version_bump():
    snapshot = report_fixture()
    archive = Archive(snapshot)
    at = AppTest.from_function(render, args=(archive, snapshot)).run()
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert at.get("download_button")
    snapshot["errors"] = ["同版本仍可能收到新的阶段缺口"]
    at.run()
    assert not at.exception and not at.get("download_button")


def test_partial_result_and_source_failure_are_visible_without_stale_download():
    snapshot = report_fixture()
    snapshot["status"] = "partial"
    archive = Archive(snapshot)
    at = AppTest.from_function(render, args=(archive, snapshot)).run()
    assert at.warning and "阶段结果" in at.warning[0].value
    archive.error = "文件指纹不一致"
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert "文件指纹不一致" in at.error[0].value
    assert not at.get("download_button")


def test_print_preview_generates_only_when_requested_and_contains_real_print_action():
    snapshot = report_fixture()
    archive = Archive(snapshot)
    at = AppTest.from_function(render, args=(archive, snapshot)).run()
    next(button for button in at.button if button.label == "打开打印预览").click().run()
    assert not at.exception and not at.error
    iframe = at.get("iframe")[0]
    assert "window.print()" in iframe.proto.srcdoc
    assert "收入与回购" in iframe.proto.srcdoc
    assert iframe.proto.alt == "本次分析报告打印预览"
    assert iframe.proto.scrolling is True
    assert archive.calls == [snapshot["id"]]


@pytest.mark.parametrize("field,value", [("status", "running"), ("result_version", 2), ("errors", ["新缺口"])])
@pytest.mark.parametrize("action", ["生成下载文件", "打开打印预览"])
def test_result_advancing_during_verification_does_not_attach_new_file_to_old_ui(field, value, action):
    snapshot = report_fixture()
    verified = deepcopy(snapshot)
    verified[field] = value
    archive = Archive(verified)
    at = AppTest.from_function(render, args=(archive, snapshot)).run()
    next(button for button in at.button if button.label == action).click().run()
    assert not at.exception
    assert any("分析结果刚刚更新" in message.value for message in at.warning)
    assert not at.get("download_button") and not at.get("iframe")


def test_export_only_catalogue_enrichment_does_not_invalidate_unchanged_result():
    snapshot = report_fixture()
    verified = deepcopy(snapshot)
    snapshot.pop("sources")
    verified["export_provenance"] = {"snapshot_sha256": "proof"}
    archive = Archive(verified)
    at = AppTest.from_function(render, args=(archive, snapshot)).run()
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert not at.exception and not at.error
    assert at.get("download_button")


def test_download_and_print_cache_share_a_byte_and_item_limit_without_retaining_oversized_files():
    from viewpoint_archive.report_center import _remember
    cache = {}
    assert _remember(cache, "task-1-print", {"data": b"1" * 6}, max_bytes=10, max_items=2)
    assert _remember(cache, "task-2-json", {"data": b"2" * 5}, max_bytes=10, max_items=2)
    assert list(cache) == ["task-2-json"]
    assert _remember(cache, "task-3-pdf", {"data": b"3"}, max_bytes=10, max_items=2)
    assert _remember(cache, "task-4-print", {"data": b"4"}, max_bytes=10, max_items=2)
    assert list(cache) == ["task-3-pdf", "task-4-print"]
    assert not _remember(cache, "task-5-json", {"data": b"5" * 11}, max_bytes=10, max_items=2)
    assert "task-5-json" not in cache
    assert sum(len(row["data"]) for row in cache.values()) <= 10


def test_oversized_export_is_downloadable_without_entering_session_cache(monkeypatch):
    import viewpoint_archive.report_center as center
    original = center._remember
    monkeypatch.setattr(center, "_remember", lambda cache, key, record: original(cache, key, record, max_bytes=1))
    snapshot = report_fixture()
    at = AppTest.from_function(render, args=(Archive(snapshot), snapshot)).run()
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert not at.exception and not at.error
    assert at.get("download_button")
    assert not at.session_state[center._CACHE_KEY]


def test_known_source_failure_clears_previous_print_preview_and_downloads():
    import viewpoint_archive.report_center as center
    snapshot = report_fixture()
    archive = Archive(snapshot)
    at = AppTest.from_function(render, args=(archive, snapshot)).run()
    next(button for button in at.button if button.label == "打开打印预览").click().run()
    assert at.get("iframe")
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert at.get("download_button")
    archive.error = "原件校验失败"
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert not at.get("download_button") and not at.get("iframe")
    assert not at.session_state[center._CACHE_KEY]


def test_reading_and_full_appendix_are_explicit_and_never_share_cached_files():
    from viewpoint_archive.report_center import _CACHE_KEY
    snapshot = report_fixture("financial")
    snapshot["financial_result"]["conclusions"][0]["conclusion"] = "完整长原文中的条件与数值保留。" * 200 + "FULL-APPENDIX-END"
    archive = Archive(snapshot)
    at = AppTest.from_function(render, args=(archive, snapshot)).run()
    at.selectbox[0].select("HTML 网页报告").run()
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert not at.exception and not at.error
    cache = at.session_state[_CACHE_KEY]
    reading = next(record["data"] for key, record in cache.items() if "-reading-generated-html" in key)
    assert b"FULL-APPENDIX-END" not in reading and "不是完整结论清单".encode() in reading
    next(box for box in at.selectbox if box.label == "报告篇幅").select("完整附录版（全部结论与原文）").run()
    assert not at.get("download_button")
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert not at.exception and not at.error
    cache = at.session_state[_CACHE_KEY]
    full = next(record["data"] for key, record in cache.items() if "-full-generated-html" in key)
    assert b"FULL-APPENDIX-END" in full
    assert reading != full
