import sqlite3
import threading
from contextlib import contextmanager

from viewpoint_archive.workflow_state import DraftStore, scope_key


class Archive:
    def __init__(self, path):
        self.path = path
        self._guard = threading.RLock()

    @contextmanager
    def _db(self):
        with sqlite3.connect(self.path) as db:
            yield db


def test_company_mode_drafts_survive_recreation_and_do_not_overwrite_other_selection(tmp_path):
    path = tmp_path / "archive.db"
    store = DraftStore(Archive(path))
    scopes = [scope_key(mode, {"code": code})
              for mode in ("financial", "research", "comprehensive") for code in ("600690", "000333")]
    for number, scope in enumerate(scopes):
        store.save(scope, financial_ids=[str(number)], selected_run=f"run-{number}")
    restored = DraftStore(Archive(path))
    restored.save(scopes[0], selected_run="revision")
    assert restored.read(scopes[0]) == {"financial_ids": ["0"], "selected_run": "revision"}
    for number, scope in enumerate(scopes[1:], start=1):
        assert restored.read(scope)["selected_run"] == f"run-{number}"
