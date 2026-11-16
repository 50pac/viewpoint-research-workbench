"""Tell the reader which saved conclusions need a human, and which do not.

A result can hold hundreds of rows. Most are already settled by a quoted
source or a bound cell, and some can never be settled by reading more
carefully (a forecast, a vague statement, a number the filing does not
contain). Only the remainder is worth a person's time. This module sorts the
brief's existing rows into those three groups. It never changes a status,
removes a row or promotes anything: every row stays in the full workpaper.
"""
from __future__ import annotations

# Rows whose saved status already rests on an exact quote or a bound cell.
_SETTLED = {
    "已确认变化", "已核实事实", "已核实财务关系", "一致", "共同认识", "机构共同认识",
    "已计算核验", "已计算", "研报原文披露", "披露精度容差内一致", "未变化对照",
    "原记录列示观察", "独家观点", "独家关注", "原文事项陈述", "原文披露不利事项",
    "已严格对照", "已形成严格对照", "证据支持",
}
# Rows a person can actually resolve: a contradiction, or a candidate judgement.
_REVIEW = {"有冲突", "可能变化／待核", "可能判断／待核"}
_OPEN = {"证据不足", "证据待补", "口径不一", "待核", "数据不足", "证据缺失", "待补证据", "上下文待核"}
_NO_ACTION_REASONS = ("材料本身无此数据", "研报表述过模糊")
_FIXABLE_REASON = "缺材料（可补）"
_UNFINISHED = "未取得通过引用核验的模型评价"
LIMIT = 8


def _is_conflict(view):
    # Cross-validation saves a research-versus-filing contradiction as "conflict",
    # which the shared label table shows as 机构分歧. Between institutions that
    # label is a finding; against the company's own filing it needs a person.
    return view.get("category") == "有冲突" or (view.get("module") == "综合交叉验证" and view.get("category") == "机构分歧")


def _cross_conflict(view):
    return view.get("module") == "综合交叉验证" and view.get("category") in {"有冲突", "机构分歧"}


def _bucket(view):
    text = view.get("scope", "") + "\n" + view.get("text", "")
    if _cross_conflict(view):
        return "review", 0, "研报判断与财报原格不一致：核对两边的期间、口径和原文"
    if _is_conflict(view):
        return "review", 0, "同一份资料内不同表格列示不一致：核对各表的口径与范围"
    if _UNFINISHED in text:
        # The model check stopped at its step deadline; no material is missing.
        return "review", 1, "模型核验未在时限内完成：创建复核修订重新核对即可"
    if _FIXABLE_REASON in text:
        return "review", 1, "缺少当时已公开的财报：补入后重新分析即可核验"
    if any(reason in text for reason in _NO_ACTION_REASONS):
        return "no_action", None, ""
    if view.get("category") in _SETTLED:
        return "settled", None, ""
    # A ratio computed from bound statement cells is arithmetic on the source,
    # even when its card is filed under the period's change category.
    if view.get("fact_status") == "calculated":
        return "settled", None, ""
    if view.get("category") in _REVIEW:
        return "review", 2, "候选判断：对照原文确认是否成立"
    if view.get("category") in _OPEN:
        return "no_action", None, ""
    return "settled", None, ""


def build_review_triage(brief):
    """Split the brief's analytical rows into settled / needs review / no action."""
    groups = {"settled": [], "review": [], "no_action": []}
    for view in brief.get("conclusions", []):
        bucket, rank, action = _bucket(view)
        groups[bucket].append((rank, view, action))
    # Working notes are processing records, not findings; reading more cannot close them.
    no_action = len(groups["no_action"]) + len(brief.get("working_notes", []))
    ordered = sorted(groups["review"], key=lambda item: (item[0], -bool(item[1].get("evidence")), item[1].get("ref", "")))
    seen, items = set(), []
    for _, view, action in ordered:
        identity = (view.get("title"), view.get("text"))
        if identity in seen:
            continue
        seen.add(identity)
        items.append({**view, "action": action, "category": "研报与财报冲突" if _cross_conflict(view) else "资料内列示冲突" if _is_conflict(view) else view.get("category", "待核")})
    return {
        "settled": len(groups["settled"]),
        "review": len(items),
        "no_action": no_action,
        "items": items[:LIMIT],
        "omitted": max(0, len(items) - LIMIT),
        "scope": ("已核实：依据原文引文或已绑定原格得出，无需逐条复核。需复核：与财报冲突、缺可补材料或仅为候选判断的结论，按优先级列出。"
                  "无法靠复核解决：预测、表述过模糊、财报本身没有该数据，或程序处理记录。分组只用于安排复核顺序，不改变任何结论的核验状态。"),
    }
