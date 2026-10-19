"""Pure source-language guards shared by initial extraction and correction."""

from __future__ import annotations

import re

from .domain import Viewpoint

REVENUE_TERMS = frozenset({"营收", "收入", "营业收入", "营业总收入", "总收入"})
_COMBINED_RISK_SCOPES = frozenset({
    "国内外", "海内外", "国内及海外", "国内和海外", "国内与海外", "国内外市场", "海内外市场",
    "国内及海外市场", "国内和海外市场", "国内与海外市场",
})
_COMBINED_DEMAND = re.compile(r"(?:国内外|海内外|国内(?:及|和|与)海外)[\u3400-\u9fff]{0,4}需求")


def normalize_risk_subject(subject: str | None) -> str | None:
    if subject is None:
        return None
    compact = "".join(subject.split())
    return "国内与海外" if compact in _COMBINED_RISK_SCOPES else subject


def ground_point(point: Viewpoint) -> tuple[Viewpoint, list[str]]:
    """Keep source terms literal; diagnose uncertainty without adding source claims."""
    claim = point.claim
    updates, notes = {}, []
    raw = claim.raw_metric
    if raw is not None and (not raw.strip() or raw not in point.quote.text):
        updates["raw_metric"] = None
        raw = None
        notes.append("指标原词未定位到精确引文，保留未知，不据摘要补猜。")
    if raw is None and claim.kind in {"fact", "forecast"}:
        updates["measure"] = "unknown"
        notes.append("财务判断缺少可定位的指标原词，量度与口径保留待核。")
    quantity = point.quantity
    text_updates = {}
    if raw in REVENUE_TERMS:
        if claim.metric != raw:
            updates["metric"] = raw
            notes.append("收入指标保留原文用词，未将简称改写为另一财务口径。")
        if quantity is not None and quantity.metric != raw:
            quantity = None
            notes.append("数值指标与收入原词不一致，已清空候选数量，不能猜测营业收入口径。")
        if raw in {"营收", "收入", "总收入"}:
            prefix = f"【口径待核，原文用词：{raw}】"
            for field in ("statement", "rationale"):
                text = getattr(point, field)
                if not text.startswith(prefix) and any(
                    term in text and term not in point.quote.text for term in ("营业收入", "营业总收入")
                ):
                    text_updates[field] = prefix + text
                    notes.append("模型摘要含未经原文确认的收入科目，已标注口径待核，未推测正确账户。")
    if claim.kind == "risk":
        subject = normalize_risk_subject(claim.subject)
        demand_claim = any("需求" in (text or "") for text in (claim.metric, point.statement))
        if demand_claim and _COMBINED_DEMAND.search(point.quote.text) and subject != "国内与海外":
            updates["subject"] = None
            notes.append("原文为国内与海外的复合需求风险，当前范围不完整，保留待核而不伪造完整判断。")
        elif subject != claim.subject:
            updates["subject"] = subject
    grounded_claim = claim.model_copy(update=updates) if updates else claim
    if grounded_claim == claim and quantity is point.quantity and not text_updates:
        return point, notes
    return point.model_copy(update={"claim": grounded_claim, "quantity": quantity, **text_updates}), notes


def is_ambiguous_revenue(point: dict) -> bool:
    claim = point.get("claim") or {}
    raw = claim.get("raw_metric")
    return raw in {"营收", "收入", "总收入"} or (raw is None and claim.get("metric") in REVENUE_TERMS)
