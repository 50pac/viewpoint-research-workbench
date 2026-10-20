"""Durable local UI drafts, independent of Streamlit's widget cleanup."""
from __future__ import annotations

import hashlib
import json


def company_key(company: dict | str) -> str:
    if isinstance(company, str):
        return company.strip()
    return str(company.get("code") or company.get("name") or "").strip()


def scope_key(mode: str, company: dict | str) -> str:
    identity = mode + ":" + company_key(company)
    return "workflow-" + hashlib.sha256(identity.encode()).hexdigest()[:24]


class DraftStore:
    def __init__(self, archive):
        self.archive = archive
        with archive._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS workflow_drafts (scope TEXT PRIMARY KEY,value TEXT NOT NULL)")

    def read(self, scope: str) -> dict:
        with self.archive._db() as db:
            row = db.execute("SELECT value FROM workflow_drafts WHERE scope=?", (scope,)).fetchone()
        return json.loads(row[0]) if row else {}

    def save(self, scope: str, **updates) -> dict:
        with self.archive._guard, self.archive._db() as db:
            row = db.execute("SELECT value FROM workflow_drafts WHERE scope=?", (scope,)).fetchone()
            current = json.loads(row[0]) if row else {}
            current.update(updates)
            value = json.dumps(current, ensure_ascii=False, default=str)
            # A page rerun often persists the same company, filters and selected
            # task. Reading those drafts must not turn every poll into a write
            # transaction while the analysis worker is saving a checkpoint.
            if row is None or json.loads(value) != json.loads(row[0]):
                db.execute("INSERT OR REPLACE INTO workflow_drafts(scope,value) VALUES(?,?)",
                           (scope, value))
        return current
