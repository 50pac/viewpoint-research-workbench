"""Server-bound migration of frozen legacy workflow requests, never user waivers.

Old results remain immutable. A retry resolves its recorded request, while a new
revision may inherit a bounded exception only from an actual archived parent
whose company, dates, material roles and source versions remain exactly locked.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import date

KEY = "legacy_workflow_compatibility"
VERSION = "legacy-workflow-compat-v1"
_ROLES = ("financial_document_ids", "report_document_ids", "supporting_document_ids")


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _scope(spec):
    company = spec.get("company")
    if isinstance(company, str):
        company = {"name": company}
    if not isinstance(company, dict):
        raise ValueError("兼容重算需要原任务的明确公司")
    company = {key: str(company.get(key, "")).strip() for key in ("name", "short_name", "code", "exchange")}
    result = {"mode": spec.get("mode"), "company": company,
              "cutoff": str(date.fromisoformat(str(spec.get("cutoff", date.today())))),
              **{key: list(spec.get(key, [])) for key in _ROLES}}
    result["report_document_ids"].sort()
    for key in ("material_start", "material_end"):
        result[key] = str(date.fromisoformat(str(spec[key]))) if spec.get(key) else None
    return result


def _request_inputs(spec):
    from .provider import normalize_model_options

    result = {**_scope(spec), **normalize_model_options(spec), "financial_comparison_type": spec.get("financial_comparison_type", "auto"),
              "research_selection": spec.get("research_selection"), "parent": spec.get("parent"),
              "finding_id": spec.get("finding_id"), "correction": spec.get("correction", ""),
              "revision_reason": str(spec.get("revision_reason", "")).strip() if spec.get("parent") else ""}
    acquired = spec.get("online_acquisition")
    if acquired is not None:
        result["online_acquisition"] = {"job_id": acquired.get("job_id"),
            "requested_financial_count": acquired.get("requested_financial_count", 0),
            "requested_report_count": acquired.get("requested_report_count", 0),
            "notes": list(dict.fromkeys(acquired.get("notes", [])))}
    return result


def _record(archive, *, identifier=None, request_id=None):
    if not callable(getattr(archive, "_db", None)):
        return None
    with archive._db() as db:
        row = db.execute("SELECT id,spec FROM runs WHERE " + ("id=?" if identifier is not None else "request_id=?"),
                         (identifier if identifier is not None else request_id,)).fetchone()
    if row is None:
        return None
    frozen = json.loads(row[1])
    if frozen.get("workflow_version") != 2:
        return None
    snapshot = archive.read(row[0])
    if snapshot.get("analysis_spec") != frozen:
        raise ValueError("父任务或已有请求的冻结输入与历史记录不一致，不能启用兼容例外")
    return row[0], frozen, snapshot


def frozen_retry(archive, supplied):
    """Return the exact old spec for an identical known request, before new gates."""
    recorded = _record(archive, request_id=str(supplied.get("request_id", "")))
    if recorded is None:
        return None
    _, frozen, _ = recorded
    try:
        same = _request_inputs(supplied) == _request_inputs(frozen)
        if not same and frozen.get(KEY, {}).get("migrated_to_range"):
            validate_marker(frozen)
            context = parent_context(archive, supplied)
            if (context and supplied.get("financial_comparison_type", "auto") == "auto"
                    and context["source_run_id"] == frozen[KEY]["source_run_id"]
                    and context["source_spec_sha256"] == frozen[KEY]["source_spec_sha256"]):
                inherited = _request_inputs(supplied)
                inherited["financial_comparison_type"] = "range_analysis"
                same = inherited == _request_inputs(frozen)
    except (ValueError, TypeError, AttributeError):
        same = False
    if (not same or "source_versions" in supplied and supplied["source_versions"] != frozen.get("source_versions")
            or KEY in supplied and supplied[KEY] != frozen.get(KEY)
            or "workflow_version" in supplied and supplied["workflow_version"] != frozen["workflow_version"]):
        raise ValueError("同一请求编号对应了不同输入，未改变历史请求或新建重复任务")
    return copy.deepcopy(frozen)


def parent_context(archive, supplied):
    """Authorize only the parent's locked scope; normal changed selections stay normal."""
    identifier = supplied.get("parent")
    if not identifier:
        if KEY in supplied:
            raise ValueError("兼容标记只能由服务器根据真实父任务生成")
        return None
    recorded = _record(archive, identifier=identifier)
    if recorded is None:
        if KEY in supplied:
            raise ValueError("没有可核实的旧父任务，不能使用兼容标记")
        return None
    _, frozen, snapshot = recorded
    if snapshot.get("status") in {"queued", "running"}:
        raise ValueError("请等待原任务结束后再重新核对")
    marker = frozen.get(KEY)
    if marker:
        validate_marker(frozen)
        origin = _record(archive, identifier=marker["source_run_id"])
        if origin is None or _digest(origin[1]) != marker["source_spec_sha256"]:
            raise ValueError("兼容重算的旧来源任务或冻结输入指纹不一致")
        origin_id, original, _ = origin
        if _scope(frozen) != _scope(original) or frozen.get("source_versions") != original.get("source_versions"):
            raise ValueError("兼容任务已偏离旧来源的选材、日期或原件版本")
    else:
        origin_id, original = identifier, frozen
    if original.get("financial_comparison_type", "auto") != "auto" or original.get(KEY):
        if KEY in supplied:
            raise ValueError("该父任务不属于旧版兼容范围")
        return None
    try:
        same = (_scope(supplied) == _scope(frozen)
                and ("source_versions" not in supplied or supplied["source_versions"] == frozen.get("source_versions"))
                and supplied.get("financial_comparison_type", "auto") == frozen.get("financial_comparison_type", "auto"))
    except (ValueError, TypeError):
        same = False
    if not same:
        if KEY in supplied:
            raise ValueError("兼容修订必须保留原公司、日期范围、材料角色与原件版本；更换资料请新建普通分析")
        return None
    if KEY in supplied and supplied[KEY] != marker:
        raise ValueError("兼容标记与真实父任务不一致，不能自行声明例外")
    return {"source_run_id": origin_id, "source_spec_sha256": _digest(original),
            "frozen": copy.deepcopy(frozen), "origin": copy.deepcopy(original)}


def freeze_marker(context, normalized, *, financial_limit, migrated):
    """Freeze the server-derived bound after current original identities pass."""
    frozen = context["frozen"]
    if normalized["source_versions"] != frozen.get("source_versions"):
        raise ValueError("原任务选定的原件版本已改变，不能借用旧任务兼容例外")
    marker = {"version": VERSION, "source_run_id": context["source_run_id"],
              "source_spec_sha256": context["source_spec_sha256"],
              "scope_sha256": _digest(_scope(normalized)),
              "source_versions_sha256": _digest(normalized["source_versions"]),
              "financial_limit": financial_limit,
              "supporting_limit": max(12, len(frozen["supporting_document_ids"])),
              "migrated_to_range": migrated}
    normalized[KEY] = marker
    marker["grant_sha256"] = _digest(marker)
    validate_marker(normalized)


def validate_marker(spec):
    marker = spec.get(KEY)
    if not marker:
        return None
    fields = {"version", "source_run_id", "source_spec_sha256", "scope_sha256", "source_versions_sha256",
              "financial_limit", "supporting_limit", "migrated_to_range", "grant_sha256"}
    if (not isinstance(marker, dict) or set(marker) != fields or marker.get("version") != VERSION
            or not isinstance(marker.get("source_run_id"), str) or len(marker["source_run_id"]) != 32
            or any(not isinstance(marker.get(key), str) or len(marker[key]) != 64 for key in
                   ("source_spec_sha256", "scope_sha256", "source_versions_sha256"))
            or type(marker.get("financial_limit")) is not int or marker["financial_limit"] < 14
            or type(marker.get("supporting_limit")) is not int or marker["supporting_limit"] < 12
            or type(marker.get("migrated_to_range")) is not bool
            or marker.get("grant_sha256") != _digest({key: value for key, value in marker.items() if key != "grant_sha256"})
            or marker["scope_sha256"] != _digest(_scope(spec))
            or marker["source_versions_sha256"] != _digest(spec.get("source_versions"))
            or len(spec.get("supporting_document_ids", [])) > marker["supporting_limit"]
            or marker["financial_limit"] > max(14, len(spec.get("financial_document_ids", []))
                                                + len(spec.get("supporting_document_ids", [])))
            or marker["migrated_to_range"] and spec.get("financial_comparison_type") != "range_analysis"):
        raise ValueError("旧任务兼容标记与冻结选材、日期、版本或有界数量不一致")
    return marker


def financial_limit(spec):
    marker = validate_marker(spec)
    return marker["financial_limit"] if marker else 14


def needs_financial_rebuild(spec, parent):
    """A migrated local correction needs actual range proof, never a new label."""
    marker = validate_marker(spec)
    if not marker or not marker["migrated_to_range"] or not spec.get("financial_document_ids"):
        return False
    financial = parent.get("financial_result") or {}
    return not financial.get("range_analysis") or not financial.get("period_analysis")
