"""Freeze bounded preparation time from selected originals before work starts.

This is an execution limit, never an ETA, a model-call allowance, or permission
to add material. Existing short tasks and recorded requests keep their limits.
"""
from __future__ import annotations

import copy
import math

POLICY = "selected-financial-pages-v1"


def execution_time_plan(spec, documents, base_timeout, *, parent=None):
    legacy = base_timeout * max(1, len(spec.get("report_document_ids") or []))
    if spec.get("finding_id") and parent is not None:
        # A finding correction cannot extend its recorded execution policy.
        return parent.get("timeout_seconds", legacy), copy.deepcopy(parent.get("execution_time_plan"))
    selected = set(spec.get("financial_document_ids") or []) | set(spec.get("supporting_document_ids") or [])
    originals = {doc.sha256: doc for doc in documents
        if doc.id in selected and doc.meta.kind == "disclosure" and doc.format == "pdf"}
    pages = sum(len(doc.pages) for doc in originals.values())
    if pages < 200 or base_timeout <= 0:
        return legacy, None
    # At the normal 300s base: 0.75s per financial page, capped at 900s extra.
    # Keep small explicitly configured test/operating limits proportional too.
    extra = min(base_timeout * 3, base_timeout * pages / 400)
    quantum = min(30.0, base_timeout)
    extra = min(base_timeout * 3, math.ceil(extra / quantum) * quantum)
    limit = legacy + extra
    return limit, {"schema_version": POLICY, "financial_pages": pages,
        "unique_financial_originals": len(originals), "research_reports": len(spec.get("report_document_ids") or []),
        "base_limit_seconds": legacy, "preparation_allowance_seconds": extra,
        "limit_seconds": limit,
        "scope": "提交时按选定PDF篇幅一次冻结总执行上限；各阶段共用剩余时间，取消与模型单次/调用次数上限保持有效。不是预计完成时间。"}
