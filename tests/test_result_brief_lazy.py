from streamlit.testing.v1 import AppTest


def test_closed_workpapers_and_evidence_are_not_rendered_but_opening_restores_them():
    source = '''
import viewpoint_archive.result_brief_page as page
from unittest.mock import patch
def item(title, evidence):
    return {"title": title, "text": title + " body", "evidence": [evidence]}
brief = {
    "finding_counts": {"core_total": 1, "current_actual": 1, "current_forecast": 0,
        "historical": 0, "target_period": "2025FY", "scope": "Test scope", "derived": 0,
        "duplicate_corroborations": 0, "unresolved": 1},
    "core_findings": [], "highlights": [item("VISIBLE_HIGHLIGHT", "DEFERRED_EVIDENCE")],
    "research_groups": [], "financial_meaning": [], "questions": [{"title": "DEFERRED_QUESTION",
        "text": "DEFERRED_QUESTION_DETAIL", "count": 1}], "working_note_count": 1,
    "conclusion_count": 1, "conclusions": [item("DEFERRED_CONCLUSION", "DEFERRED_LONG_ORIGINAL")],
    "scope": "Summary scope"}
with patch.object(page, "build_result_editorial", return_value=brief):
    page.render_result_brief({"id": "task-a"}, key_prefix="task-a")
'''
    at = AppTest.from_string(source, default_timeout=30).run()
    assert not at.exception

    def rendered():
        return "\n".join(str(item.value) for item in at.markdown)

    assert "VISIBLE_HIGHLIGHT" in rendered()
    assert "DEFERRED_" not in rendered()
    at.session_state["task-a-highlight-0-evidence"] = True
    at.session_state["task-a-all-conclusions"] = True
    at.session_state["task-a-questions"] = True
    at.run()
    assert not at.exception
    assert all(text in rendered() for text in ("DEFERRED_EVIDENCE", "DEFERRED_CONCLUSION", "DEFERRED_QUESTION_DETAIL"))
    assert "DEFERRED_LONG_ORIGINAL" not in rendered()
    at.session_state["task-a-conclusion-0-evidence"] = True
    at.session_state["task-a-all-conclusions"] = True
    at.run()
    assert not at.exception and "DEFERRED_LONG_ORIGINAL" in rendered()
    at.session_state["task-a-all-conclusions"] = False
    at.run()
    assert not at.exception and "DEFERRED_CONCLUSION" not in rendered()
    assert "DEFERRED_LONG_ORIGINAL" not in rendered()
