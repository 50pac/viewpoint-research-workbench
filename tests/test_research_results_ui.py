from pathlib import Path

from streamlit.testing.v1 import AppTest


def test_results_poll_while_running_and_stop_after_completion():
    app = Path(__file__).resolve().parents[1] / "app.py"
    source = f'''
import runpy
import streamlit as st
from viewpoint_archive.research_review import analysis_revision
st.checkbox("模拟运行中任务", key="fixture_running")
render = runpy.run_path({str(app)!r}, run_name="research_ui_test")
class Archive:
    root = None
    def value(self):
        return {{"id":"fixture", "status":"running" if st.session_state.fixture_running else "completed",
                 "schema_version":4, "analysis_revision":analysis_revision(), "created_at":"test",
                 "findings":[], "source_ids":[], "errors":[], "coverage":{{}}, "budget_used":0}}
    def runs(self): return [self.value()]
    def read(self, key): return self.value()
    def documents(self): return []
    def export_snapshot(self, key): return self.value()
    def replay(self, key): return self.value()
render["results_page"](Archive())
'''
    test = AppTest.from_string(source, default_timeout=30).run()
    assert not test.exception and not test.error
    assert not test.session_state.get("research_auto_refresh", False)
    test.checkbox(key="fixture_running").check().run()
    assert not test.exception and not test.error
    assert test.session_state["research_auto_refresh"] is True
    assert any("后台任务正在处理" in item.value for item in test.info)
    test.checkbox(key="fixture_running").uncheck().run()
    assert not test.exception and not test.error
    assert test.session_state["research_auto_refresh"] is False
    assert test.radio(key="conclusion-category-fixture").options == ["已确认变化", "可能变化／待核"]
    assert not any("后台任务正在处理" in item.value for item in test.info)
    test.radio(key="conclusion-category-fixture").set_value("可能变化／待核").run()
    test.button(key="replay-fixture").click().run()
    assert any("来源校验通过" in item.value for item in test.success)
    assert test.radio(key="conclusion-category-fixture").value == "可能变化／待核"
    test.run()
    assert any("来源校验通过" in item.value for item in test.success)
