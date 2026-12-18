"""Evidence numbering shared by the model, result preview and document exports."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

_REF = re.compile(r"\[E([1-9][0-9]?)\]")


def cited_note(note: str, limit: int, *, peer_groups: Sequence[set[int]] | None = None) -> str:
    """Check references, not the truth of prose. Numbers stay in the Python-generated evidence table."""
    if not isinstance(note, str) or len(note) > 300:
        return ""
    indices = {int(x) for x in _REF.findall(note)}
    prose = _REF.sub("", note).strip()
    if not indices or max(indices) > limit or not prose or re.search(r"[\d\[\]]", prose):
        return ""
    if peer_groups is not None and (len(indices) < 2 or not any(indices <= group for group in peer_groups)):
        return ""
    return note.strip()


def visible_research_notes(lookback: Mapping, limit: int) -> tuple[str, ...]:
    """Do not leave dangling references in the short preview, HTML, Word or PDF."""
    notes = lookback.get("dimension_notes") or ()
    if not isinstance(notes, (tuple, list)):
        notes = ()
    values = (lookback.get("divergence_note"), *notes)
    return tuple(dict.fromkeys(n for value in values if (n := cited_note(value, limit))))
