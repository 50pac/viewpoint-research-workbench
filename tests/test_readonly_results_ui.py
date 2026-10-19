from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / "app.py"


def readonly_app(*, status="completed", managed=True, readonly_flag="read_only"):
    source = f'''
import copy
import runpy
import streamlit as st
render = runpy.run_path({str(APP)!r}, run_name="readonly_result_test")
SNAPSHOT = {{"id":"readonly-trial", "status":{status!r}, "schema_version":4,
    "viewpoint_contract":"atomic-v2", "analysis_revision":{{"version":"old"}},
    "old_document_id":"old", "new_document_id":"new", "source_ids":[],
    "created_at":"2026-10-18", "errors":[], "coverage":{{}}, "budget_used":0,
    "findings":[{{"id":"finding", "kind":"uncertain", "explanation":"等待核验的观点",
        "old":{{"topic":"利润", "statement":"利润稳定", "rationale":"成本下降"}},
        "new":{{"topic":"利润", "statement":"利润改善", "rationale":"海外增长"}},
        "quotes":[], "questions":[], "evidence":[], "verification":"quoted"}}]}}
class Archive:
    root = None
    {readonly_flag} = True
    def runs(self):
        return [copy.deepcopy(SNAPSHOT), {{"id":"replacement", "supersedes":"readonly-trial", "status":"completed"}}]
    def read(self, key): return copy.deepcopy(SNAPSHOT)
    def documents(self): return []
    def replay(self, key):
        st.session_state["readonly-replay-called"] = True
        return copy.deepcopy(SNAPSHOT)
    def export_snapshot(self, key):
        st.session_state["readonly-export-called"] = True
        return copy.deepcopy(SNAPSHOT)
    def fork(self, *args, **kwargs): raise AssertionError("read-only fork attempted")
    def cancel(self, *args, **kwargs): raise AssertionError("read-only cancel attempted")
    def reanalyze(self, *args, **kwargs): raise AssertionError("read-only reanalysis attempted")
    def refresh_research_layers(self, *args, **kwargs): raise AssertionError("read-only refresh attempted")
render["results_page"](Archive(), selected_run="readonly-trial", managed_exports={managed!r})
'''
    return AppTest.from_string(source, default_timeout=30).run()


@pytest.mark.parametrize("readonly_flag", ["read_only", "readonly"])
def test_readonly_pair_keeps_classification_and_replay_without_mutation_actions(readonly_flag):
    test = readonly_app(readonly_flag=readonly_flag)
    assert not test.exception and not test.error
    test.radio(key="conclusion-category-readonly-trial").set_value("可能变化／待核").run()
    assert not test.exception and not test.error
    labels = [button.label for button in test.button]
    assert labels == ["核验存档完整性"]
    assert not test.text_area
    assert not test.get("download_button")
    assert "readonly-export-called" not in test.session_state
    assert any("利润改善" in element.value for element in test.text)
    test.button(key="replay-readonly-trial").click().run()
    assert test.session_state["readonly-replay-called"] is True
    assert any("来源校验通过" in item.value for item in test.success)


def test_readonly_running_record_does_not_offer_cancel_or_reanalysis():
    test = readonly_app(status="running")
    assert not test.exception and not test.error
    assert not test.button
    assert not test.text_area


def test_unmanaged_readonly_legacy_result_uses_same_lazy_report_center():
    test = readonly_app(managed=False)
    assert not test.exception and not test.error
    assert "readonly-export-called" not in test.session_state
    assert len(next(box for box in test.selectbox if box.label == "选择报告格式").options) == 6
    next(button for button in test.button if button.label == "生成下载文件").click().run()
    assert not test.exception and not test.error
    assert test.session_state["readonly-export-called"] is True
    assert len(test.get("download_button")) == 1
