"""Reuse an already verified finished result between page reruns.

Every widget click reruns the page. Without this, each rerun fetched the whole
multi-megabyte checkpoint again, re-verified its digest, re-parsed its JSON and
rebuilt the reading brief. Checkpoints are append-only: a correction, review
or new stage always receives a larger ``seq``. One cheap ``MAX(seq)`` lookup
therefore tells whether the verified copy in memory is still the latest one.

Only presentation uses this module. Exports, replay and source verification
keep reading and checking the stored result themselves.
"""
from __future__ import annotations

import copy
import hashlib
import threading
from collections import OrderedDict

_LIMIT = 3
_GUARD = threading.Lock()
_ENTRIES: OrderedDict = OrderedDict()


def _latest_seq(owner, run_id):
    # Old financial receipts live outside the snapshots table and are small.
    if str(run_id).startswith("legacy-financial-") or not callable(getattr(owner, "_db", None)):
        return None
    try:
        with owner._db() as db:
            row = db.execute("SELECT MAX(seq) FROM snapshots WHERE run_id=?", (run_id,)).fetchone()
    except Exception:
        return None
    return row[0] if row else None


def read_finished_result(owner, run_id):
    """Return ``(snapshot, derived)`` for a finished task.

    ``derived`` is a per-result dictionary for presentation values computed
    from this exact checkpoint. Callers must treat ``snapshot`` as read-only.
    Anything that cannot be identified cheaply falls back to a plain read.
    """
    seq = _latest_seq(owner, run_id)
    if seq is None:
        return owner.read(run_id), {}
    key = (id(owner), str(getattr(owner, "root", "")), run_id)
    with _GUARD:
        entry = _ENTRIES.get(key)
        if entry is not None and entry[0] == seq:
            _ENTRIES.move_to_end(key)
            return entry[1], entry[2]
    snapshot = owner.read(run_id)
    if _latest_seq(owner, run_id) != seq:
        # A newer checkpoint arrived while reading; the next rerun retries.
        return snapshot, {}
    derived: dict = {}
    with _GUARD:
        _ENTRIES[key] = (seq, snapshot, derived)
        _ENTRIES.move_to_end(key)
        while len(_ENTRIES) > _LIMIT:
            _ENTRIES.popitem(last=False)
    return snapshot, derived


_FINISHED = {"complete", "completed", "partial", "cancelled", "failed", "interrupted", "blocked"}
_PROGRESS: OrderedDict = OrderedDict()


def finished_progress(owner, run_id, load):
    """Reuse the small progress card of a finished task across reruns.

    The archive's own progress cache is deliberately dropped whenever the
    database file changes, which every saved page preference does. A finished
    task keeps the same last checkpoint, so its card is keyed by that instead.
    Running tasks always go through ``load`` and see every new stage.
    """
    key, head = (id(owner), str(getattr(owner, "root", "")), run_id), None
    if not str(run_id).startswith("legacy-financial-") and callable(getattr(owner, "_db", None)):
        try:
            with owner._db() as db:
                head = db.execute("SELECT s.seq,r.status FROM snapshots s JOIN runs r ON r.id=s.run_id "
                                  "WHERE s.run_id=? ORDER BY s.seq DESC LIMIT 1", (run_id,)).fetchone()
        except Exception:
            head = None
    if head is None or head[1] not in _FINISHED:
        return load()
    with _GUARD:
        entry = _PROGRESS.get(key)
        if entry is not None and entry[0] == tuple(head):
            _PROGRESS.move_to_end(key)
            return copy.deepcopy(entry[1])
    projected = load()
    if (isinstance(projected, dict) and projected.get("status") == head[1]
            and not projected.get("progress_notice")):
        with _GUARD:
            _PROGRESS[key] = (tuple(head), copy.deepcopy(projected))
            _PROGRESS.move_to_end(key)
            while len(_PROGRESS) > 8:
                _PROGRESS.popitem(last=False)
    return projected


def documents_token(documents):
    """Identity of the display metadata joined onto a result."""
    digest = hashlib.sha256()
    for identifier in sorted(documents or {}):
        document = documents[identifier]
        meta = getattr(document, "meta", None)
        digest.update(repr((identifier, getattr(document, "sha256", ""), getattr(document, "text_sha256", ""),
            getattr(document, "parser", ""), getattr(document, "format", ""),
            meta.model_dump_json() if hasattr(meta, "model_dump_json") else repr(meta))).encode("utf-8"))
    return digest.hexdigest()


def clear():
    with _GUARD:
        _ENTRIES.clear()
        _PROGRESS.clear()
