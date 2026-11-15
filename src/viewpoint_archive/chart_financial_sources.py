"""Prepare explicitly selected originals for per-report chart and fact checks.

Reference filings never become a second financial analysis result.  Immutable
source preparations and the report-specific availability list can be reused by
the existing chart, fact-registry and shared-evidence consumers.
"""
from __future__ import annotations

import copy
from datetime import date


def _extended(archive, row, document, checkpoint):
    from ._financial_pdf import capture_pdf
    from .financial_extended import derive_extended
    from .materials import source_path
    # Select income-statement pages from source-bound scope pieces, not report
    # page constants or the chart's requested numbers. The extended reader still
    # validates each native cell, header, scope, scale and accounting interval.
    pages = sorted({piece["physical_page"] for value in row.get("dimensions", {}).get("values", [])
        if any(scope.get("role") == "scope" and "合并利润表" in scope.get("exact_text", "").replace(" ", "")
            for scope in value.get("evidence", [])) for piece in value.get("evidence", [])})
    if not pages or not row.get("filing_id"):
        return {}
    checkpoint()
    evidence = capture_pdf(source_path(archive, document), expected_sha256=document.sha256, pages=tuple(pages))
    return derive_extended(evidence, row["filing_id"]).model_dump(mode="json")


def prepare_chart_financial_sources(archive, snapshot, spec, docs, checkpoint):
    """Reuse main filings and prepare selected historical references once."""
    if not spec.get("report_document_ids"):
        return
    from .analysis_workflow import _financial_document
    from .materials import source_path
    from .quarterly_facts import build_quarterly_facts, tieout_quarters
    from .research_financial_bridge import _encoded, _publish

    bundle = copy.deepcopy(snapshot.get("financial_analysis") or {
        "schema_version": "research-financial-v1", "reports": [], "conclusions": [],
        "issues": [], "status": "completed", "supplemental_reports": [], "quarterly_facts": []})
    bundle.pop("proof", None)
    reports = [docs[key] for key in spec["report_document_ids"]]
    identity = spec.get("company") or {}
    aliases = {identity.get("name"), identity.get("short_name")} - {None, ""}
    cutoff = date.fromisoformat(spec["cutoff"])
    existing = {row["filing_document_id"]: row for row in bundle["reports"]}
    main_rows = {row["document_id"]: row for row in (snapshot.get("financial_result") or {}).get("reports", [])}
    identifiers = [*spec.get("financial_document_ids", []), *spec.get("supporting_document_ids", [])]
    seen = {row["pdf_sha256"] for row in bundle["reports"]}
    prepared, gaps = [], []
    def save_reference_progress(*, finished=False):
        bundle["reference_scope"] = {"schema_version": "selected-chart-sources-v1", "sources": copy.deepcopy(prepared),
            "gaps": list(dict.fromkeys(gaps)),
            "scope": "仅复用本次选定原件；每篇研报只使用其发表日前的同公司财报，参考财报不混入本次主财报结论。"}
        payload = {key: value for key, value in bundle.items() if key != "proof"}
        snapshot["financial_analysis"] = {**copy.deepcopy(payload), "proof": _publish(archive.root, _encoded(payload))}
        snapshot["stages"]["financial_reference"] = ("partial" if gaps else "completed") if finished else "running"
        snapshot["limitations"].extend(gap for gap in gaps if gap not in snapshot["limitations"])
        archive._save(snapshot)

    for identifier in identifiers:
        document = docs[identifier]
        if document.meta.kind != "disclosure":
            continue
        if aliases and document.meta.company not in aliases:
            gaps.append(f"《{document.meta.title}》主体与本次选定公司不符，未作为参考证据。")
            continue
        available = [report.id for report in reports if (document.meta.company == report.meta.company
                or document.meta.company in aliases and report.meta.company in aliases)
            and not getattr(document.meta, "date_conflict", False) and not getattr(report.meta, "date_conflict", False)
            and document.meta.published_at is not None and report.meta.published_at is not None
            and document.meta.published_at < report.meta.published_at <= cutoff]
        target = existing.get(identifier)
        if target is None and document.sha256 in seen:
            continue
        if not available and target is None:
            gaps.append(f"《{document.meta.title}》晚于所选研报的历史时点，未作历史图表核验依据。")
            continue
        checkpoint()
        snapshot["stage"] = "准备研报参考财报原格：" + document.meta.title
        archive._save(snapshot)
        try:
            row = main_rows.get(identifier) or _financial_document(archive, document, spec, checkpoint)
            if target is None:
                analysis = copy.deepcopy(row.get("analysis") or {"comparisons": []})
                if row.get("dimensions"):
                    analysis["dimensions"] = row["dimensions"]
                target = {"filing_document_id": identifier, "filing_id": row.get("filing_id"),
                    "pdf_sha256": document.sha256, "analysis": analysis, "extended": {}, "attachments": [],
                    "available_before": available, "cutoff": spec["cutoff"], "side": "reference"}
                bundle["reports"].append(target)
                existing[identifier] = target
                seen.add(document.sha256)
            target["available_before"] = available
            if not target.get("extended"):
                try:
                    target["extended"] = _extended(archive, row, document, checkpoint)
                except (OSError, ValueError, KeyError) as error:
                    gaps.append(f"《{document.meta.title}》扩展利润表原格未齐：{error}")
            extension = target.get("extended") or {}
            extension_values = extension.get("values") or []
            extension_refusals = extension.get("refusals") or []
            if not extension_values:
                gaps.append(f"《{document.meta.title}》扩展利润表未形成新增可核验原格；已完成的主表原格与结论继续保留。")
            for refusal in extension_refusals:
                gaps.append(f"《{document.meta.title}》扩展读取缺口（物理页{refusal.get('physical_page', '未记录')}）：{refusal.get('reason', '未完成原格绑定')}")
            prepared.append({"document_id": identifier, "filing_id": row.get("filing_id"),
                "available_before": available, "bound_values": len(row.get("dimensions", {}).get("values", [])),
                "extended_values": len(extension_values),
                "extended_status": ("partial" if extension_refusals else "bound") if extension_values else "not_bound"})
            gaps.extend(f"《{document.meta.title}》参考核验：{issue}" for issue in row.get("issues", []))
            if (row.get("filing_id") or "").endswith("FY") and not any(
                    item["pdf_sha256"] == document.sha256 for item in bundle.get("quarterly_facts", [])):
                checkpoint()
                built = build_quarterly_facts(source_path(archive, document), document, row["filing_id"])
                if built:
                    entry, evidence = built
                    entry.update(document_id=identifier, published_at=str(document.meta.published_at),
                        available_before=available, annual_tieout=tieout_quarters(entry, target["analysis"]))
                    entry["proof"] = _publish(archive.root, _encoded({"entry": entry,
                        "evidence": evidence.model_dump(mode="json")}))
                    bundle.setdefault("quarterly_facts", []).append(entry)
        except (OSError, ValueError, KeyError) as error:
            gaps.append(f"《{document.meta.title}》参考原格准备未完成：{error}")
        save_reference_progress()
    save_reference_progress(finished=True)
