"""Explainable material preferences; publication windows are not accounting periods.

This module selects sources, never declares that their amounts are comparable.
The financial evidence engine still verifies duration, entity, currency and basis.
"""
from __future__ import annotations

import re
from dataclasses import asdict, is_dataclass
from datetime import date

from .temporal_material_plan import filing_period, period_end

FINANCIAL_COMPARISON_TYPES = {"auto", "same_annual", "same_interim", "annual_interim", "range_analysis"}
MAX_RANGE_FINANCIAL = 14
RESEARCH_SELECTION_TYPES = {"default", "latest_nearby"}


def material_row(value):
    """Use only declared metadata, including lightweight document summaries."""
    if isinstance(value, dict):
        row = dict(value)
        metadata = row.pop("meta", {})
        if hasattr(metadata, "model_dump"):
            metadata = metadata.model_dump(mode="json")
        row = {**metadata, **row}
    elif hasattr(value, "meta"):
        metadata = value.meta
        row = metadata.model_dump(mode="json") if hasattr(metadata, "model_dump") else dict(metadata)
        row["id"] = value.id
    elif is_dataclass(value):
        row = asdict(value)
    else:
        row = dict(value)
    row["id"] = str(row.get("id", ""))
    row["published_at"] = str(row.get("published_at") or "")
    return row


def declared_period(value):
    row = material_row(value)
    return filing_period(row.get("title", ""), row.get("period", ""))


def _valid_publication(row):
    try:
        return date.fromisoformat(row["published_at"])
    except (TypeError, ValueError, KeyError):
        return None


def financial_candidates(candidates, comparison_type="auto"):
    """Newest accounting period first; restatements cannot displace newer periods."""
    if comparison_type not in FINANCIAL_COMPARISON_TYPES:
        raise ValueError("未知财报比较类型")
    rows = []
    for candidate in candidates:
        row = material_row(candidate)
        period, published = declared_period(row), _valid_publication(row)
        if (row.get("kind", "disclosure") != "disclosure" or not row["id"] or not period or not published
                or row.get("date_conflict") or period_end(period) > published):
            continue
        if comparison_type == "same_annual" and period[1] != "FY":
            continue
        if comparison_type == "same_interim" and period[1] == "FY":
            continue
        row["report_period"] = f"{period[0]}{period[1]}"
        row["period_end"] = str(period_end(period))
        rows.append(row)
    return sorted(rows, key=lambda row: (row["period_end"], row["published_at"], row["id"]), reverse=True)


def research_category(value):
    """Classify the stated report event for source preference, not amount binding."""
    row = material_row(value)
    text = str(row.get("title", "")) + " " + str(row.get("period", ""))
    period = filing_period(text)
    if period:
        return period[1]
    # Research headings often abbreviate the year (26Q1), unlike filing titles.
    match = re.search(r"(?<!\d)(?:20)?\d{2}\s*年?\s*(Q[1-4]|H1|年报|年度|中报|半年报|半年度|一季报|三季报)", text, re.I)
    if match:
        token = match[1].upper()
        return {"Q2": "H1", "Q4": "FY", "年度": "FY", "年报": "FY", "中报": "H1",
                "半年报": "H1", "半年度": "H1", "一季报": "Q1", "三季报": "Q3"}.get(token, token)
    for pattern, category in ((r"年报|年度业绩", "FY"), (r"中报|半年报|半年度|中期业绩", "H1"),
                              (r"一季报|第一季度", "Q1"), (r"三季报|第三季度|前三季度", "Q3"),
                              (r"业绩预告|业绩快报", "earnings_preview"), (r"深度|首次覆盖", "in_depth")):
        if re.search(pattern, text):
            return category
    return "general"


def research_candidates(candidates):
    rows = [material_row(value) for value in candidates]
    rows = sorted((row for row in rows if row.get("kind", "report") == "report" and row["id"]
                   and _valid_publication(row) and not row.get("date_conflict")),
                  key=lambda row: (row["published_at"], row["id"]), reverse=True)
    if len(rows) < 2:
        return rows
    latest, rest = rows[0], rows[1:]
    category = research_category(latest)
    # Preserve the newest source as anchor; same-event reports are then nearest
    # by publication date. No institution is treated as independent confirmation.
    rest.sort(key=lambda row: research_category(row) == category, reverse=True)
    return [latest, *rest]


def distinct_broker_picks(candidates, count=3):
    """Offer one recent report per named broker. Only pass eligible reports for one company."""
    if type(count) is not int or not 2 <= count <= 6:
        raise ValueError("跨机构选材限二至六家")
    rows = research_candidates(candidates)
    latest, picks = None, {}
    for row in rows:
        inst = re.sub(r"\s+|(?:股份有限公司|有限责任公司|有限公司)$", "",
                      str(row.get("institution") or "").strip()).casefold()
        if (inst in {"", "未知", "未知机构", "待核", "原文待核", "东方财富研报中心（转载平台）"}
                or row.get("fulltext_available") is False):
            continue
        day = _valid_publication(row)
        if latest is None:
            latest = day
        if (latest - day).days >= 30:
            continue
        if inst not in picks or row["published_at"] > picks[inst]["published_at"]:
            picks[inst] = row
    if len(picks) < 2:
        return []
    recent = sorted(picks.values(), key=lambda r: (r["published_at"], r["id"]), reverse=True)
    return [row["id"] for row in recent[:count]]


def compatible_financial_period(period, anchor, comparison_type="auto"):
    if not period or not anchor:
        return False
    if comparison_type == "range_analysis":
        # Eligibility does not establish numeric comparability.  Keep each
        # declared period for the downstream duration and version checks.
        return True
    if comparison_type == "annual_interim":
        if anchor[1] == "FY":
            return period[0] == anchor[0] + 1 and period[1] != "FY"
        return period == (anchor[0] - 1, "FY")
    return period[1] == anchor[1] and period[0] < anchor[0]


def operating_year(candidates):
    periods = [period for row in candidates if (period := declared_period(row))]
    return max((year + (kind == "FY") for year, kind in periods), default=None)


def recommend_materials(candidates, comparison_type="auto", count=2, *, kind=None):
    """Return an auditable recommendation without downloading or parsing sources."""
    if comparison_type not in FINANCIAL_COMPARISON_TYPES:
        raise ValueError("未知财报比较类型")
    rows = [material_row(value) for value in candidates]
    kind = kind or (rows[0].get("kind", "disclosure") if rows else "disclosure")
    maximum = MAX_RANGE_FINANCIAL if comparison_type == "range_analysis" and kind == "disclosure" else 6
    if type(count) is not int or not 1 <= count <= maximum:
        raise ValueError(f"推荐资料数量须为一至{maximum}份")
    ordered = research_candidates(rows) if kind == "report" else financial_candidates(rows, comparison_type)
    chosen, gaps = [], []
    if ordered:
        if kind == "report":
            chosen = ordered[:count]
        elif comparison_type == "range_analysis":
            chosen = ordered[:count]
            if len(ordered) > count:
                gaps.append(f"范围内有{len(ordered)}份有效财报，本次最多选{count}份；其余{len(ordered) - count}份未纳入，未覆盖部分可缩小日期范围后另建分析。")
        elif comparison_type == "annual_interim":
            year = operating_year(ordered)
            latest_interim = next((row for row in ordered if declared_period(row)[0] == year
                                   and declared_period(row)[1] != "FY"), None)
            if latest_interim:
                anchor = declared_period(latest_interim)
                annual = next((row for row in ordered if declared_period(row) == (anchor[0] - 1, "FY")), None)
                chosen = [latest_interim] + ([annual] if annual and count > 1 else [])
                if not annual and count > 1:
                    gaps.append(f"未找到与{anchor[0]}年最新季报衔接的{anchor[0] - 1}年完整年报，不以其他年份替代。")
            else:
                chosen = [row for row in ordered if declared_period(row) == (year - 1, "FY")][:1]
                gaps.append(f"未找到最新完整年报之后的{year}年季报，尚不能形成年度与季报经营研判，不退回旧年度组合。")
        else:
            chosen = [ordered[0]]
            anchor = declared_period(ordered[0])
            for row in ordered[1:]:
                if len(chosen) >= count:
                    break
                period = declared_period(row)
                if compatible_financial_period(period, anchor, comparison_type):
                    chosen.append(row)
                    anchor = period
    if len(chosen) < count and not (kind == "disclosure" and comparison_type == "range_analysis"):
        gaps.append("同类且最近的完整材料不足；不混用年度、半年度、第一季度和前三季度累计口径。" if kind != "report"
                    else "范围内可用研报不足，按实际篇数解读，不制造前后变化。")
    reasons = {}
    for index, row in enumerate(chosen):
        if kind == "report":
            same = chosen and research_category(row) == research_category(chosen[0])
            reason = "公开日期最新的研报" if index == 0 else ("与最新研报同类且公开日期最近" if same else "同类资料不足，补充其他近期研报")
        elif comparison_type == "annual_interim":
            reason = "最新可用季报，作为运营年度观察锚点" if declared_period(row)[1] != "FY" else "运营年度之前的完整年报基线"
        elif comparison_type == "range_analysis":
            reason = "范围内最新报告期，保留原始期间口径" if index == 0 else "范围内其余财报，保留原始期间及版本，不直接混作同比"
        else:
            reason = "最新可用报告期的同类财报" if index == 0 else "最近上一可比年度的同类财报"
        reasons[row["id"]] = reason
    return {"schema_version": "material-selection-v1", "comparison_type": comparison_type,
            "kind": kind, "selected_ids": [row["id"] for row in chosen], "reasons": reasons,
            "materials": [{"id": row["id"], "title": row.get("title", ""),
                "published_at": row["published_at"], "report_period": row.get("report_period", ""),
                "period_end": row.get("period_end", ""), "reason": reasons[row["id"]]} for row in chosen],
            "gaps": list(dict.fromkeys(gaps)),
            **({"unselected_ids": [row["id"] for row in ordered if row["id"] not in reasons]}
               if comparison_type == "range_analysis" and kind == "disclosure" else {})}


def recommend_document_ids(documents, comparison_type="auto", count=2, kind="disclosure"):
    rows = [material_row(value) for value in documents]
    return recommend_materials([row for row in rows if row.get("kind") == kind],
        comparison_type, count, kind=kind)["selected_ids"]
