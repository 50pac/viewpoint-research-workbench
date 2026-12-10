from streamlit.testing.v1 import AppTest


def test_visual_layer_preserves_controls_and_escapes_company_text():
    def page():
        import streamlit as st

        from viewpoint_archive.workbench_style import (
            apply_workbench_style,
            render_hero,
            render_section_heading,
            render_steps,
        )
        st.set_page_config(layout="wide")
        apply_workbench_style()
        render_hero({"name": '<script>alert("company")</script>', "code": "600690"})
        mode = st.radio("分析模式", ["财报分析", "研报分析", "综合分析"], key="workflow-mode", horizontal=True)
        render_steps(3 if mode == "综合分析" else 1)
        with st.container(key="wb-downloads"):
            render_section_heading("报告下载", "保留结论、证据与本次复核记录。")
            st.download_button("下载报告", b"report", "report.txt")
        with st.expander("来源与缺口"):
            st.warning("原件存在未识别内容")
        if st.button("查询结果", type="primary"):
            st.success("已显示本次结果")

    at = AppTest.from_function(page).run()
    assert not at.exception
    assert at.radio(key="workflow-mode").options == ["财报分析", "研报分析", "综合分析"]
    hero = next(value.value for value in at.markdown if 'class="wb-hero"' in value.value)
    assert "<script>" not in hero and "&lt;script&gt;" in hero
    assert at.get("download_button")[0].label == "下载报告"
    assert at.warning[0].value == "原件存在未识别内容"
    at.radio(key="workflow-mode").set_value("综合分析").run()
    at.button[0].click().run()
    assert not at.exception
    assert at.success[0].value == "已显示本次结果"


def test_browser_window_chrome_and_ascii_stream_render_safely():
    def page():
        import streamlit as st

        from viewpoint_archive.workbench_style import apply_workbench_style, render_hero

        st.set_page_config(layout="wide")
        st.session_state["workflow-view"] = "查询结果"
        st.session_state["workflow-mode"] = "comprehensive"
        apply_workbench_style()
        render_hero({"name": '<b>测试公司</b>', "code": "000333", "exchange": "深交所"})
        with st.container(key="wb-browser-nav"):
            if st.button("新建分析", key="workflow-go-新建分析", type="secondary"):
                st.session_state["workflow-view"] = "新建分析"

    at = AppTest.from_function(page).run()
    assert not at.exception
    hero = next(value.value for value in at.markdown if 'class="wb-hero"' in value.value)
    assert 'class="wb-chrome"' in hero
    assert 'class="wb-address-bar"' in hero
    assert 'class="wb-chrome-progress"' in hero
    assert 'class="wb-ascii-ribbon"' in hero
    assert "viewpoint.local/archive/results/000333" in hero
    assert "SYNTHESIS · VERIFIED" in hero
    assert "<b>" not in hero and "&lt;b&gt;" in hero
    assert any("wb-ascii-stream-canvas" in item.proto.body for item in at.get("html"))
    at.button(key="workflow-go-新建分析").click().run()
    assert not at.exception
    assert at.session_state["workflow-view"] == "新建分析"
