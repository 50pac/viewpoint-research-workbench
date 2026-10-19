"""Adapt selected immutable financial originals to per-research-report cutoffs."""
from __future__ import annotations

from datetime import date


def bind_financial_reports(bundle, documents=None):
    """Return a view compatible with the legacy chart proof consumers.

    Legacy bridge records already bind one research report. Workflow records
    bind an original to an explicit ``available_before`` list instead. Expand
    that list only with independently checked original metadata; the workflow's
    later submission cutoff must never become a research publication cutoff.
    The original bundle and its proof bytes are not modified.
    """
    rows, rejected = [], []
    for source in bundle.get("reports", []):
        if source.get("report_document_id"):
            rows.append(source)
            continue
        candidates = source.get("available_before")
        if not isinstance(candidates, list):
            rejected.append({"filing_document_id": source.get("filing_document_id"),
                             "reason": "财报缺少明确的研报关联清单。"})
            continue
        if not candidates:
            rejected.append({"filing_document_id": source.get("filing_document_id"),
                             "reason": "所选财报不早于本次任何研报的发表时点，未用于历史图表核验。"})
            continue
        for research_id in dict.fromkeys(candidates):
            try:
                if documents is None:
                    raise ValueError("缺少原件及研报元数据，无法核验新的财报关联。")
                research = documents[research_id]
                filing = documents[source["filing_document_id"]]
                research_day, filing_day = research.meta.published_at, filing.meta.published_at
                task_day = date.fromisoformat(str(source["cutoff"])[:10])
                if (research_day is None or filing_day is None
                        or filing_day >= research_day or research_day > task_day
                        or filing.meta.company != research.meta.company
                        or filing.sha256 != source["pdf_sha256"]):
                    raise ValueError("发行主体、原件指纹或研报历史可用时点不符。")
                rows.append({**source, "report_document_id": research_id, "cutoff": str(research_day)})
            except (KeyError, ValueError, TypeError, AttributeError) as error:
                rejected.append({"document_id": research_id,
                    "filing_document_id": source.get("filing_document_id"), "reason": str(error)})
    # If several selected originals qualify for one research report, prefer the
    # latest published original as the primary proof. All originals remain in
    # the pool for cross-filing derivations; none can cross the report cutoff.
    if any(not row.get("report_document_id") for row in bundle.get("reports", [])):
        rows.sort(key=lambda row: (row["report_document_id"],
            str(documents[row["filing_document_id"]].meta.published_at)
            if documents is not None and row.get("filing_document_id") in documents else "",
            row.get("filing_id", "")))
    return {**bundle, "reports": rows}, rejected
