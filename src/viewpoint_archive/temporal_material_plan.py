"""Select dated original filings for each report's historical evidence window.

This is a source acquisition plan, never proof that a filing verifies a claim.
Quarterly, cumulative and annual measurements retain their separate meanings.
"""
from __future__ import annotations

import re
from datetime import date

# A later full-text version of the same filing (更新后 / 修订版 / 更正后).
REVISION_PATTERN = re.compile(r"[（(]\s*(?:更新后|修订版|修订稿|更正后|修订后|更新版)\s*[)）]")


def filing_period(title, period=""):
    text = str(title) + " " + str(period)
    if re.search(r"摘要|英文|English|港股|H\s*股|境外|海外监管|取消|撤销|作废|提示性|更正公告|修订说明|董事会决议|审计报告", text, re.I):
        return None
    found = re.search(r"(20\d{2})\s*年?\s*(半年度|半年报|中报|第一季度|一季度|一季报|第三季度|三季度|三季报|年度|年报|Q[13]|H1)", text, re.I)
    if not found:
        return None
    token = found[2].upper()
    kind = "H1" if token in {"半年度", "半年报", "中报", "H1"} else (
        "Q1" if token in {"第一季度", "一季度", "一季报", "Q1"} else (
            "Q3" if token in {"第三季度", "三季度", "三季报", "Q3"} else "FY"))
    return int(found[1]), kind


def period_end(period):
    year, kind = period
    month, day = {"Q1": (3, 31), "H1": (6, 30), "Q3": (9, 30), "FY": (12, 31)}[kind]
    return date(year, month, day)


def _mentioned_periods(text, published):
    result = []
    pattern = r"(?<!\d)(20\d{2}|\d{2})\s*年?\s*(Q[1-4]|H[12]|第一季度|一季度|第三季度|三季度|上半年|半年度|前三季度|年度|年报)"
    for match in re.finditer(pattern, text[:20000], re.I):
        year = int(match[1]) + (2000 if len(match[1]) == 2 else 0)
        token = match[2].upper()
        kind = {"Q2": "H1", "Q4": "FY", "H2": "FY", "第一季度": "Q1", "一季度": "Q1",
            "第三季度": "Q3", "三季度": "Q3", "前三季度": "Q3", "上半年": "H1", "半年度": "H1",
            "年度": "FY", "年报": "FY"}.get(token, token)
        period = year, kind
        if published.year - 3 <= year <= published.year and period_end(period) < published and period not in result:
            result.append(period)
    return sorted(result, key=period_end, reverse=True)[:3]


def plan_historical_materials(reports, candidates):
    """Reports carry id/title/text/published_at; candidate mappings are immutable."""
    plans, selected = [], []
    for report in reports:
        published = date.fromisoformat(str(report["published_at"]))
        available = []
        for candidate in candidates:
            period = filing_period(candidate.get("title", ""), candidate.get("period", ""))
            try:
                disclosed = date.fromisoformat(str(candidate["published_at"]))
            except (ValueError, KeyError, TypeError):
                continue
            if period and period_end(period) < published and disclosed < published:
                available.append((candidate, period))
        available.sort(key=lambda item: (period_end(item[1]), item[0]["published_at"]), reverse=True)
        requested = _mentioned_periods(str(report.get("title", "")) + "\n" + str(report.get("text", "")), published)
        chosen = []
        for period in requested:
            match = next((candidate for candidate, key in available if key == period), None)
            if match and match["id"] not in chosen:
                chosen.append(match["id"])
        for match in (available[0][0] if available else None,
                      next((candidate for candidate, key in available if key[1] == "FY"), None)):
            if match and match["id"] not in chosen:
                chosen.append(match["id"])
        chosen = chosen[:4]
        missing = [f"{year}{kind}" for year, kind in requested if not any(key == (year, kind) for _, key in available)]
        plans.append({"report_document_id": report["id"], "report_title": report.get("title", ""),
            "report_published_at": str(published), "candidate_ids": chosen,
            "requested_periods": [f"{year}{kind}" for year, kind in requested], "missing_periods": missing})
        selected.extend(identifier for identifier in chosen if identifier not in selected)
    return {"schema_version": "historical-material-plan-v1", "plans": plans, "candidate_ids": selected,
        "scope": "只取得每篇研报公开日前的原件；季报累计额、单季推导、币种和预测实现仍须逐项核验，不以较晚财报补证。"}
