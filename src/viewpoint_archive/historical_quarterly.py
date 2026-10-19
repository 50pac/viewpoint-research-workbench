"""Bounded historical quarterly tables for newly built research snapshots only.

The original bundle and replay rules remain unchanged. Additional originals must
pass each research report's own historical catalog decision before registration.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

from .domain import Document, DocumentMeta, text_digest
from .financial_facts import _read_object
from .financial_workspace import FinancialWorkspace


def load_historical_quarterly_candidates(config, research_reports, bundle, *, max_filings=2, checkpoint=lambda: None):
    """Return up to two older qualified local FY files, without registering them."""
    if type(max_filings) is not int or not 0 <= max_filings <= 2:
        raise ValueError("历史季度补充最多两份年度财报")
    workspace = FinancialWorkspace.open(config)
    excluded = {r["pdf_sha256"] for r in bundle.get("quarterly_facts", [])}
    current_years = [int(m[1]) for r in bundle.get("reports", [])
        if (m := re.fullmatch(r"\d{6}-(20\d{2})(?:FY|H1|Q1|Q3)", r.get("filing_id", "")))]
    latest_year = max(current_years, default=None)
    selected, issues = {}, []
    for report in research_reports:
        checkpoint()
        if report.meta.kind != "report" or report.meta.published_at is None or report.meta.date_conflict:
            issues.append(f"{report.id}日期不明确或冲突，未补充历史季度资料")
            continue
        try:
            qualified = workspace.catalog(company=report.meta.company, cutoff=report.meta.published_at)
            decisions = {d.filing_id:d for d in qualified.decisions}
            for material in qualified.materials:
                decision = decisions.get(material.source.filing_id)
                if (material.company != report.meta.company or not material.period.endswith("FY")
                        or material.source.pdf_sha256 in excluded or decision is None
                        or decision.code != "selected" or decision.day is None
                        or not decision.day < report.meta.published_at
                        or (latest_year is not None and int(material.period[:4]) >= latest_year)):
                    continue
                source = material.source
                original = Document.model_validate_json(_read_object(workspace.financial_root, source.text_object))
                if (original.sha256 != source.pdf_sha256 or original.meta.kind != "disclosure"
                        or original.meta.company != report.meta.company or text_digest(original.pages) != original.text_sha256):
                    raise ValueError("较早年度冻结文本与原件、公司不一致")
                _read_object(workspace.financial_root, source.pdf_object)
                metadata = original.meta.model_copy(update={"published_at": decision.day, "date_conflict":False,
                    "date_note":"官方历史台账selected决定；仅日精度，原件字节连接及版本范围已重新核验"})
                row = selected.setdefault(source.pdf_sha256, {"filing_id":source.filing_id,
                    "source_path":str((workspace.financial_root/source.pdf_object).resolve()),
                    "pdf_sha256":source.pdf_sha256, "metadata":metadata.model_dump(mode="json"),
                    "available_before":[], "qualification":[]})
                if row["metadata"]["published_at"] != str(decision.day):
                    raise ValueError("同一原件的历史披露日出现冲突，未自动选择")
                row["available_before"].append(report.id)
                row["qualification"].append({"research_document_id":report.id,
                    "research_cutoff":str(report.meta.published_at), "ledger_sha256":qualified.ledger_sha256,
                    "decision":decision.model_dump(mode="json")})
        except (OSError, ValueError, KeyError) as error:
            issues.append(f"{report.id}历史季度候选资格未完成：{error}")
    ordered = sorted(selected.values(), key=lambda r:(r["filing_id"],r["pdf_sha256"]), reverse=True)
    for row in ordered:
        row["available_before"] = sorted(set(row["available_before"]))
    return {"candidates":ordered[:max_filings], "omitted_candidates":len(ordered[max_filings:]),
        "max_filings":max_filings, "issues":issues,
        "scope":"仅选择本地已具备、每份研报历史时点分别通过资格决定的较早年度；未联网补采。"}


def extend_historical_quarters(root, config, research_reports, documents, bundle, *,
        ingest_document=None, max_filings=2, checkpoint=lambda: None):
    """Build a new proof-pinned bundle and return extra registered documents.

    `ingest_document(path, DocumentMeta)` is supplied by the owning archive. With
    no callback, only already archived matching originals can be used. Never
    instantiate RunArchive here, and never mutate an older frozen snapshot.
    """
    from .quarterly_facts import build_quarterly_facts, tieout_quarters
    from .research_financial_bridge import _encoded, _publish

    selection = load_historical_quarterly_candidates(config, research_reports, bundle,
        max_filings=max_filings, checkpoint=checkpoint)
    result, added_documents = copy.deepcopy(bundle), []
    result.pop("proof",None)
    issues = list(selection["issues"])
    entries = []
    for candidate in selection["candidates"]:
        checkpoint()
        try:
            metadata = DocumentMeta.model_validate(candidate["metadata"])
            matches = [d for d in [*documents.values(),*added_documents]
                if d.sha256 == candidate["pdf_sha256"] and d.meta.kind == "disclosure"
                and d.meta.company == metadata.company and d.meta.published_at == metadata.published_at
                and not d.meta.date_conflict]
            document = sorted(matches,key=lambda d:d.id)[0] if matches else None
            if document is None:
                if ingest_document is None:
                    raise ValueError("合格历史原件尚未归档，需由调用方提供资料注册回调")
                document = ingest_document(Path(candidate["source_path"]), metadata)
                if (document.sha256 != candidate["pdf_sha256"] or document.meta.company != metadata.company
                        or document.meta.published_at != metadata.published_at or document.meta.date_conflict
                        or document.meta.kind != "disclosure"):
                    raise ValueError("历史资料注册结果与已核资格原件不一致")
                added_documents.append(document)
            built = build_quarterly_facts(Path(candidate["source_path"]), document, candidate["filing_id"])
            if built is None:
                raise ValueError("合格历史年报未找到明确的分季度摘要表，未推测读点")
            entry,evidence = built
            if not entry["values"]:
                raise ValueError("较早年度季度摘要未形成有效原格，未扩大核验覆盖")
            entry.update(document_id=document.id, published_at=str(metadata.published_at),
                available_before=candidate["available_before"], historical_source_qualification=candidate["qualification"])
            annual = next((r["analysis"] for r in [*bundle.get("reports",[]),*bundle.get("supplemental_reports",[])]
                if r.get("filing_id")==candidate["filing_id"] and r.get("pdf_sha256")==candidate["pdf_sha256"]),{})
            entry["annual_tieout"] = tieout_quarters(entry,annual)
            entry["annual_tieout_state"] = "checked_available_metrics" if entry["annual_tieout"] else "not_checked_no_annual_analysis"
            entry["proof"] = _publish(root,_encoded({"entry":entry,"evidence":evidence.model_dump(mode="json")}))
            entries.append(entry)
        except (OSError,ValueError,KeyError) as error:
            issues.append(f"{candidate['filing_id']}历史季度补充未完成：{error}")
    result.setdefault("quarterly_facts",[]).extend(entries)
    result["historical_quarterly_extension"] = {"schema_version":"historical-quarterly-extension-v1",
        "selected_filings":len(selection["candidates"]), "added_filings":len(entries),
        "added_values":sum(len(r["values"]) for r in entries), "max_filings":max_filings,
        "omitted_candidates":selection["omitted_candidates"], "issues":issues,
        "scope":selection["scope"]+"季度原格只支撑对应季度和指标，不认证整幅历史图；未自动新增投资结论。"}
    result["proof"] = _publish(root,_encoded(result))
    return {"bundle":result, "added_documents":added_documents,
        "added_document_ids":[d.id for d in added_documents],
        "selection":selection}
