"""Replay a frozen identity check through the task's exact issuer aliases.

Only the in-memory company label may differ. Source versions, page text and all
identity conclusions are still verified by the unchanged source rule module.
"""
from __future__ import annotations

from .domain import Document
from .research_source_identity import validate_source_identity_review


def validate_task_source_identity_review(snapshot, docs):
    review = snapshot.get("research_source_identity_review")
    if not isinstance(review, dict):
        return validate_source_identity_review(snapshot, docs)
    projected = dict(docs)
    spec = snapshot.get("analysis_spec") or {}
    company = snapshot.get("company")
    for row in review.get("reports", []):
        key = row.get("document_id")
        source = docs.get(key)
        if source is None:
            # Let the original validator reject missing/changed report sets.
            continue
        doc = source if isinstance(source, Document) else Document.model_validate(source)
        expected = row.get("expected_company")
        if expected == doc.meta.company:
            continue
        if not isinstance(company, dict) or company != spec.get("company"):
            raise ValueError("研报身份视图缺少同一任务冻结的公司身份")
        aliases = {company.get("name"), company.get("short_name")} - {None, ""}
        version = (spec.get("source_versions") or {}).get(key)
        actual = {"sha256": doc.sha256, "text_sha256": doc.text_sha256, "parser": doc.parser}
        if (doc.meta.company not in aliases or expected not in aliases
                or key not in spec.get("report_document_ids", [])
                or key not in snapshot.get("source_ids", []) or version != actual):
            raise ValueError("研报身份视图不是已选同版本原件的精确全称／简称映射")
        projected[key] = doc.model_copy(update={"meta": doc.meta.model_copy(update={"company": expected})})
    return validate_source_identity_review(snapshot, projected)
