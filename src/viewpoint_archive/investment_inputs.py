"""Select annual source amounts without annualising interim financial statements."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal, InvalidOperation


def annual_revenue_candidates(snapshot, *, prepared_filings=(), company=None, cutoff=None, documents=None):
    """Return source-linked calendar-year consolidated revenue, plus explicit refusals.

    Old financial cards and the independent new-material ledger share only this
    small value contract. Reading a candidate never upgrades publication dates
    supplied by a user into independently certified historical eligibility.
    """
    financial = snapshot.get("financial_analysis") or {}
    inputs = []
    for card in financial.get("conclusions", []):
        if card.get("id") == "financial-revenue":
            inputs.extend((value, {"document_id": card.get("document_id"), "origin": "archived_financial_card"})
                          for value in card.get("values", []))
    for report in [*financial.get("reports", []), *financial.get("supplemental_reports", [])]:
        context = {"document_id": report.get("filing_document_id"), "origin": "archived_financial_dimensions"}
        inputs.extend((value, context) for value in
                      (report.get("analysis", {}).get("dimensions") or {}).get("values", []))
    for prepared in prepared_filings:
        if company and prepared.get("company") != company:
            continue
        if prepared.get("status") != "available":
            continue
        context = {key: prepared.get(key) for key in ("published_at", "intake_id", "preparation_sha256",
                   "date_basis", "historical_eligibility", "company", "security_id")}
        context["origin"] = "prepared_financial_ledger"
        inputs.extend((value, context) for value in prepared.get("values", []))
    accepted, refused, seen = [], [], set()
    for value, context in inputs:
        if value.get("metric") != "revenue":
            continue
        interval = value.get("interval") or {}
        try:
            start = date.fromisoformat(str(value.get("start") or interval.get("start")))
            end = date.fromisoformat(str(value.get("end") or interval.get("end")))
            amount = Decimal(str(value.get("amount_cny")))
        except (TypeError, ValueError, InvalidOperation):
            refused.append({"observation_id": value.get("observation_id"), "reason": "缺少完整期间或有限金额"})
            continue
        reason = None
        if (value.get("temporal", "duration") != "duration" or start != date(end.year, 1, 1)
                or end != date(end.year, 12, 31) or interval.get("kind", "annual") != "annual"):
            reason = "中期、单季度或未明确全年口径，不能静默年化为全年基期"
        elif value.get("scope") != "consolidated" or value.get("currency") != "CNY":
            reason = "需要人民币合并营业收入，主体或币种不能隐式转换"
        elif not amount.is_finite() or amount <= 0:
            reason = "全年基期收入必须为正的有限金额"
        elif not value.get("pdf_sha256") or not value.get("observation_id") or not value.get("evidence"):
            reason = "缺少原件、原格编号或来源证据"
        available = context.get("published_at")
        document = (documents or {}).get(context.get("document_id"))
        if document is not None:
            available = document.meta.published_at
            if company and document.meta.company != company:
                reason = "基期原件主体与研究公司不一致"
            elif getattr(document.meta, "date_conflict", False):
                reason = "基期原件公开日期存在未解决冲突"
            elif value.get("pdf_sha256") != document.sha256:
                reason = "基期原格散列与所绑定的原件不一致"
        try:
            available_date = date.fromisoformat(str(available)) if available else None
        except ValueError:
            available_date = None
        if cutoff and not available_date:
            reason = "基期来源公开日未明确，不能自动当作截止日内已可用材料"
        if cutoff and (end >= cutoff or (available_date and available_date > cutoff)):
            reason = "年度或公开日在研究截止日之后，不能前视使用"
        if reason:
            refused.append({"observation_id": value.get("observation_id"), "start": str(start), "end": str(end), "reason": reason})
            continue
        identity = (str(start), str(end), str(amount), value["pdf_sha256"])
        if identity in seen:
            continue
        seen.add(identity)
        accepted.append({"year": end.year, "start": str(start), "end": str(end), "amount_cny": str(amount),
            "scope": "consolidated", "currency": "CNY", "period_type": "annual",
            "filing_id": value.get("filing_id", ""), "pdf_sha256": value["pdf_sha256"],
            "observation_id": value["observation_id"], "evidence": value["evidence"],
            "available_on": str(available_date) if available_date else None,
            "date_basis": context.get("date_basis") or "archived_document_metadata",
            "historical_eligibility": context.get("historical_eligibility") or "not_independently_certified",
            "origin": context["origin"], "intake_id": context.get("intake_id"),
            "company": context.get("company") or (document.meta.company if document is not None else company),
            "security_id": context.get("security_id") or str(value.get("filing_id", "")).split("-")[0],
            "preparation_sha256": context.get("preparation_sha256")})
    accepted.sort(key=lambda row: (row["year"], row["filing_id"], row["pdf_sha256"]), reverse=True)
    conflicts = []
    for year in sorted({row["year"] for row in accepted}):
        if len({row["amount_cny"] for row in accepted if row["year"] == year}) > 1:
            conflicts.append(year)
    return {"candidates": accepted, "refusals": refused, "conflicting_years": conflicts,
        "scope": "仅选择全年合并原格，不按季度乘倍数，不认证用户填写的首次公开日。"}


def candidate_key(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
