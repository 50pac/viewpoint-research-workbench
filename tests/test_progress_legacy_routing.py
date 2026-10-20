"""Legacy pairs keep their source identity when the live UI uses a compact view."""
from pathlib import Path
from streamlit.testing.v1 import AppTest
from test_archive import SyntheticProvider, finish, inputs
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.workflow_progress import compact_progress_snapshot
from viewpoint_archive.workflow_state import DraftStore


def test_compact_legacy_pair_keeps_source_routing_ids_without_result_payload():
    compact = compact_progress_snapshot({'id': 'legacy', 'status': 'completed',
        'old_document_id': 'old', 'new_document_id': 'new', 'findings': [{'new': {'statement': 'body'}}]})
    assert compact['old_document_id'] == 'old' and compact['new_document_id'] == 'new'
    assert 'findings' not in compact and 'body' not in str(compact)


def test_old_pair_next_run_resolves_company_from_compact_new_document(tmp_path, monkeypatch):
    owner = RunArchive(tmp_path / 'archive', SyntheticProvider())
    try:
        ids = inputs(owner, tmp_path)
        identifier = owner.submit(ids[0], ids[1], 'legacy-routing')
        parent = finish(owner, identifier)
        assert 'company' not in parent and 'mode' not in parent
        compact = owner.analysis_progress(identifier)
        assert compact['new_document_id'] == ids[1]
        monkeypatch.setattr('viewpoint_archive.local_service.get_local_archive', lambda *args: owner)
        ui = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py'), default_timeout=30)
        ui.session_state['workflow-next-run'] = identifier
        ui.run()
        assert not ui.exception and not ui.error
        draft = DraftStore(owner).read('global')
        assert draft['company']['name'] == 'Company' and draft['mode'] == 'research'
        assert any(item.value == '本次分析要点' for item in ui.subheader)
    finally:
        owner.close()

def test_progress_submission_time_uses_beijing_day_and_preserves_unknown_timezone():
    from viewpoint_archive.workflow_page import _submission_time
    assert _submission_time('2026-10-20T17:44:00+00:00') == '2026-10-21 01:44（北京时间）'
    assert _submission_time('2026-10-21T01:44:00+08:00') == '2026-10-21 01:44（北京时间）'
    assert '未注明时区' in _submission_time('2026-10-21T01:44:00')
    assert _submission_time('bad') == '时间未能确认'
    assert _submission_time(None) == ''
