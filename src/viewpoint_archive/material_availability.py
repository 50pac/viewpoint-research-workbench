"""Read proven source availability without changing frozen report dates or IDs."""
from __future__ import annotations

import json
import re
from datetime import date


def _listing_dates(note):
    result = []
    for value in re.findall(r"目录原标示日期(\d{4}-\d{2}-\d{2})(?!\d)", str(note or "")):
        try:
            result.append(date.fromisoformat(value))
        except ValueError:
            continue
    return result


def _record_listing_date(job, document, digest):
    """Accept only a successful intake tied to this exact original and identity."""
    meta = document.meta
    provenance = job.get("provenance") or {}
    if not isinstance(provenance, dict):
        return None
    candidate = provenance.get("candidate") or {}
    verification = provenance.get("verification") or {}
    metadata = job.get("metadata") or {}
    if any(not isinstance(row, dict) for row in (candidate, verification, metadata)):
        return None
    if (job.get("status") != "completed" or job.get("document_id") != document.id
            or not re.fullmatch(r"[a-f0-9]{64}", str(digest or ""))
            or job.get("sha256") != digest or provenance.get("sha256") != digest
            or not meta.source_url or candidate.get("source_url") != meta.source_url
            or provenance.get("original_source_url") != meta.source_url
            or candidate.get("kind") != meta.kind
            or candidate.get("institution") != meta.institution
            or "".join(str(candidate.get("title", "")).split()) != "".join(meta.title.split())
            or meta.company not in (candidate.get("company_name"), candidate.get("short_name"))
            or not re.fullmatch(r"\d{6}", str(candidate.get("code", "")))
            or not candidate.get("exchange")
            or candidate.get("company_id") != f"{candidate.get('exchange')}:{candidate.get('code')}"
            or candidate.get("source_code") and candidate["source_code"] != candidate.get("code")
            or verification.get("company_matched") is not True
            or verification.get("institution_matched") is not True
            or meta.kind == "report" and verification.get("code_matched") is not True
            or verification.get("date_conflict") is not False
            or verification.get("effective_published_at") != str(meta.published_at)
            or any(metadata.get(key) != value for key, value in (
                ("company", meta.company), ("kind", meta.kind), ("institution", meta.institution), ("title", meta.title),
                ("source_url", meta.source_url), ("published_at", str(meta.published_at))))
            or metadata.get("date_conflict")):
        return None
    dates = _listing_dates(candidate.get("date_basis"))
    if not dates:
        try:
            dates = [date.fromisoformat(candidate["published_at"])]
        except (KeyError, ValueError, TypeError):
            return None
    return min(dates)


def source_available_dates(archive, documents):
    """Return source eligibility dates; the printed report date stays untouched.

    Our explicit original-listing marker takes precedence over a corrected
    candidate date. Older originals may recover their first proven directory date
    from successful, identity-matched intake receipts. Metadata-only uploads keep
    their established behavior. No file timestamps or later research are used.
    """
    documents = list(documents)
    available = {doc.id: doc.meta.published_at for doc in documents}
    unresolved = {}
    for document in documents:
        dates = _listing_dates(document.meta.date_note)
        if dates and document.meta.published_at is not None:
            available[document.id] = max(document.meta.published_at, min(dates))
        elif document.meta.published_at is not None and not document.meta.date_conflict:
            unresolved[document.id] = document
    if not unresolved or not callable(getattr(archive, "_db", None)):
        return available
    digests = {identifier: getattr(doc, "sha256", None) for identifier, doc in unresolved.items()}
    with archive._db() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "material_jobs" not in tables:
            return available
        missing = [identifier for identifier, digest in digests.items() if not digest]
        if missing and "documents" in tables:
            digests.update(db.execute("SELECT id,json_extract(value,'$.sha256') FROM documents "
                "WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(missing),)))
        rows = db.execute("SELECT value FROM material_jobs WHERE status='completed' "
            "AND json_extract(value,'$.document_id') IN (SELECT value FROM json_each(?))",
            (json.dumps(list(unresolved)),)).fetchall()
    proofs = {}
    for (raw,) in rows:
        job = json.loads(raw)
        document = unresolved.get(job.get("document_id"))
        if document is None:
            continue
        disclosed = _record_listing_date(job, document, digests.get(document.id))
        if disclosed is not None:
            proofs[document.id] = min(proofs.get(document.id, disclosed), disclosed)
    for identifier, disclosed in proofs.items():
        available[identifier] = max(unresolved[identifier].meta.published_at, disclosed)
    return available
