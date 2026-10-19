import json

from streamlit.testing.v1 import AppTest
from test_report_exports import report_fixture


def test_compact_result_can_open_full_review_without_running_analysis():
    snapshot = report_fixture("comprehensive")
    encoded = json.dumps(snapshot, ensure_ascii=True)
    script = "from viewpoint_archive.result_brief_page import render_result_brief\nimport json\nimport streamlit as st\n"
    script += "result = render_result_brief(json.loads(" + repr(encoded) + "), key_prefix='brief-test')\n"
    script += "if result: st.success('完整底稿入口已开启')\n"
    app = AppTest.from_string(script).run()
    assert not app.exception
    assert any(value.value == "本次分析要点" for value in app.subheader)
    assert any("计划不能当作已经完成" in str(value.value) or "收入数值一致" in str(value.value) for value in app.markdown)
    assert len(app.checkbox) == 1 and not app.checkbox[0].value
    app.checkbox[0].check().run()
    assert not app.exception
    assert any("完整底稿入口" in value.value for value in app.success)

