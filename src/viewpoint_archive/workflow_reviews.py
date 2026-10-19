"""Append immutable, source-bound cell checks to an individual analysis."""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal, localcontext


def cell_choices(snapshot):
    rows = {}
    for report in (snapshot.get("financial_result") or {}).get("reports", []):
        values = list((report.get("receipt") or {}).get("values", []))
        for comparison in (report.get("analysis") or {}).get("comparisons", []):
            values.extend(comparison.get(side) for side in ("prior", "current"))
        values.extend((report.get("dimensions") or {}).get("values", []))
        for value in values:
            if not value or not value.get("evidence") or value.get("amount_cny") is None:
                continue
            fingerprint = hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
            rows.setdefault(fingerprint, {"document_id": report.get("document_id"), "value": value})
    return rows


def compare_cells(left, right):
    if left.get("state") or right.get("state"):
        from ._financial_values import BoundValue, UnresolvedValue, compare_values
        values = [(BoundValue if v.get("state") == "mechanically_bound" else UnresolvedValue).model_validate(v)
                  for v in (left, right)]
        return compare_values(*values).model_dump(mode="json")
    from .financial_dimensions import DimensionValue
    a, b = DimensionValue.model_validate(left), DimensionValue.model_validate(right)
    # Trial arithmetic uses the same disclosure's comparable columns only.
    for attribute in ("filing_id", "pdf_sha256", "metric", "currency", "scope", "temporal", "adjustment"):
        if getattr(a, attribute) != getattr(b, attribute):
            return {"kind": "refused", "detail": "原格的主体、指标、期间类型或调整口径不一致，不能直接试算。"}
    if (a.row.table_id, a.row.row_id, a.row.label_ids) != (b.row.table_id, b.row.row_id, b.row.label_ids) or a.row.value_id == b.row.value_id:
        return {"kind": "refused", "detail": "未证明为同一原表同一行的两列金额。"}
    if (b.start.year != a.start.year + 1 or b.end.year != a.end.year + 1
            or (a.start.month, a.start.day, a.end.month, a.end.day) != (b.start.month, b.start.day, b.end.month, b.end.day)):
        return {"kind": "refused", "detail": "应按基期到本期选择相邻年度同区间列，单季与累计不能混用。"}
    with localcontext() as context:
        context.prec = 50
        difference = b.amount_cny - a.amount_cny
        percent = difference / a.amount_cny * Decimal(100) if a.amount_cny > 0 else None
    return {"kind": "listed_arithmetic", "difference_cny": str(difference),
            "change_percent": str(percent) if percent is not None else None,
            "formula": f"{b.amount_cny} - {a.amount_cny}",
            "limitation": "原表列示金额的算术核对；未据此更改原分析的经济判断。基期非正时不计算普通增幅。"}


def record_review(archive, run_id, review, reason, request_id):
    if not reason.strip() or len(reason) > 4000 or not request_id or len(request_id) > 128:
        raise ValueError("请填写有效的复核原因及请求编号")
    parent = archive.replay(run_id)
    if parent.get("status") in {"running", "queued"} or not parent.get("analysis_spec"):
        raise ValueError("请从已完成或部分完成的新版分析中选择原格复核")
    choices = cell_choices(parent)
    if review.get("prior") not in choices or review.get("current") not in choices:
        raise ValueError("只能复核当前任务已经绑定证据的原格")
    before, after = choices[review["prior"]], choices[review["current"]]
    outcome = compare_cells(before["value"], after["value"])
    spec = {"cell_review_parent": run_id, "prior": review["prior"], "current": review["current"], "reason": reason}
    encoded_spec = json.dumps(spec, ensure_ascii=False, sort_keys=True)
    with archive._guard, archive._db() as db:
        previous = db.execute("SELECT id,spec FROM runs WHERE request_id=?", (request_id,)).fetchone()
        if previous:
            if previous[1] != encoded_spec:
                raise ValueError("同一请求编号对应了不同复核")
            return previous[0]
        identifier = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        child = copy.deepcopy(parent)
        child.update(id=identifier, parent=run_id, revision_reason=reason, result_version=parent.get("result_version", 1) + 1,
                     created_at=now, finished_at=now, model_new_attempts=0, model_cache_hits=0,
                     model_cache_tasks=[], stage="本次原格试算已独立归档")
        child.setdefault("cell_reviews", []).append({"prior": before, "current": after, "outcome": outcome,
                                                     "reason": reason, "reviewed_at": now, "parent": run_id})
        raw = json.dumps(child, ensure_ascii=False, sort_keys=True)
        budget_root = db.execute("SELECT budget_root FROM runs WHERE id=?", (run_id,)).fetchone()[0]
        db.execute("INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
                   (identifier, request_id, encoded_spec, budget_root, child["status"]))
        db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                   (identifier, raw, hashlib.sha256(raw.encode()).hexdigest()))
    return identifier
