"""Keep concrete unresolved chart points visible beside valid arithmetic proof."""
from __future__ import annotations

import copy
from decimal import Decimal, InvalidOperation

from .chart_coverage import build_chart_coverage
from .evidence_display import display_term, format_period

_SUPPORTED = {"exact_label_matched", "approximate_consistent"}
_REASONS = {"conflict": "图点或来源数值存在差异", "ambiguous_reading": "视觉读数不一致",
    "definition_unproved": "系列定义尚未对齐", "scope_unproved": "对象或口径尚未对齐",
    "forecast_unproven": "预测点不能用历史实际数核准", "unchecked": "尚无对应原格对照",
    "unreadable": "读数尚未取得"}


def _numeric_values(checks):
    values = {}
    for check in checks:
        try:
            value = Decimal(str(check.get("source_value")))
            if value.is_finite():
                values.setdefault(value, str(check["source_value"]))
        except (InvalidOperation, TypeError, ValueError):
            pass
    return list(values.values())


def chart_pending_reviews(review):
    """A legacy packet is projected read-only; no saved classification is rewritten."""
    coverage = build_chart_coverage(review)
    rows = {row.get("chart_id"): row for row in review.get("observations", [])}
    missing = set(review.get("unreviewed_chart_ids") or [])
    pending = {}
    for chart in coverage["charts"]:
        identity = chart["chart_id"]
        observation = rows.get(identity, {})
        points = [copy.deepcopy(point) for point in chart["points"] if point["status"] not in _SUPPORTED]
        unread = identity in missing or observation.get("readable") is False
        if not points and not unread:
            continue
        details, versions = [], 0
        for point in points:
            name = point.get("series_name") or display_term(point["metric"])
            label = format_period(point.get("period") or point.get("raw_period")) + name
            amounts = _numeric_values(point["checks"])
            if point["status"] == "conflict" and len(amounts) > 1:
                versions += 1
                values = "、".join(value + point["unit"] for value in amounts[:3])
                if len(amounts) > 3:
                    values += f"等{len(amounts)}个列示值"
                point["unresolved_kind"] = "source_version_difference"
                point["source_values"] = amounts
                details.append(f"{label}对应原表分别列示{values}，来源版本差异尚未解释")
            else:
                point["unresolved_kind"] = point["status"]
                details.append(label + "：" + _REASONS.get(point["status"], "尚未核准"))
        if unread:
            details.append("本图的视觉读取尚未完成，不能用已完成的原表计算替代读图")
        prefix = "来源版本差异待核。" if versions else "图表仍有具体未核范围。"
        reason = prefix + "；".join(details[:3]) + "。"
        if len(details) > 3:
            reason += f"另有{len(details) - 3}项未核范围，详见图点证据。"
        if observation.get("grounding", {}).get("confirmed_subclaims"):
            reason += "已成立的局部算术结论继续保留；其成立不代表上述图点或版本差异已解决。"
        if versions:
            reason += "这不能直接归因为模型误读，也不能擅自合并为同一原值。"
        pending[identity] = {"reason": reason, "points": points, "unread": unread,
            "source_version_difference_points": versions,
            "scope": "待核范围仅针对列明图点、来源版本及未读内容；不否定已有原件算术证明。"}
    return pending
