from types import SimpleNamespace

from viewpoint_archive import workflow_page


def test_deliberate_start_scroll_is_one_shot_and_keeps_other_company_request(monkeypatch):
    calls = []
    state = {"workflow-focus-progress": "financial:company-one"}
    monkeypatch.setattr(workflow_page, "st", SimpleNamespace(
        session_state=state, html=lambda body, **options: calls.append((body, options))))
    workflow_page._focus_current_progress("financial:company-two")
    assert not calls and state["workflow-focus-progress"] == "financial:company-one"
    workflow_page._focus_current_progress("financial:company-one")
    assert len(calls) == 1
    assert "workflow-focus-progress" not in state
    workflow_page._focus_current_progress("financial:company-one")
    assert len(calls) == 1
    assert calls[0][1] == {"unsafe_allow_javascript": True}
    assert "wb-current-analysis-progress" in calls[0][0]
    assert "scrollIntoView" in calls[0][0]


def test_navigation_script_never_embeds_company_or_source_text(monkeypatch):
    calls = []
    unsafe_scope = "company:</script><script>fetch('https://untrusted.invalid')</script>"
    state = {"workflow-focus-progress": unsafe_scope}
    monkeypatch.setattr(workflow_page, "st", SimpleNamespace(
        session_state=state, html=lambda body, **options: calls.append(body)))
    workflow_page._focus_current_progress(unsafe_scope)
    assert len(calls) == 1
    assert "untrusted.invalid" not in calls[0]
    assert "fetch(" not in calls[0]
    assert unsafe_scope not in calls[0]


def test_new_user_start_reexecutes_focus_but_background_render_does_not(monkeypatch):
    calls = []
    state = {}
    monkeypatch.setattr(workflow_page, "st", SimpleNamespace(
        session_state=state, html=lambda body, **options: calls.append(body)))
    workflow_page._focus_current_progress("scope")
    assert not calls
    for _ in range(2):
        state["workflow-focus-progress"] = "scope"
        workflow_page._focus_current_progress("scope")
    assert len(calls) == 2 and calls[0] != calls[1]
