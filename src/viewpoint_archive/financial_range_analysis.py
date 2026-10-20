"""Plan same-period comparisons across an explicitly selected filing range.

This pure planner does not infer dates from filenames or decide which restated
version is correct.  It retains all originals for individual analysis while
withholding ambiguous periods from automatic cross-document comparisons.
"""

from __future__ import annotations

import calendar
import copy
import hashlib
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

_FILING = re.compile(r"^(\d{6})-(20\d{2})(FY|H1|Q1|Q3)$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_LABEL = {"FY": "年度", "H1": "半年度", "Q1": "第一季度", "Q3": "第三季度"}
_MONTH = {"FY": 12, "H1": 6, "Q1": 3, "Q3": 9}


def rules_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _period_label(filing_id):
    matched = _FILING.fullmatch(filing_id)
    return f"{matched[2]}年{_LABEL[matched[3]]}"


def _published(raw):
    try:
        return date.fromisoformat(str(raw.get("published_at"))[:10])
    except (TypeError, ValueError):
        return date.max


def _material_groups(reports):
    """Preserve selected originals, including those without a known period."""
    originals, documents = defaultdict(list), defaultdict(set)
    for raw in reports:
        if not isinstance(raw, dict):
            continue
        identifier, sha = raw.get("document_id"), raw.get("source_sha256")
        if not isinstance(identifier, str) or not identifier.strip():
            continue
        known_sha = isinstance(sha, str) and _SHA.fullmatch(sha)
        source_key = ("sha", sha) if known_sha else ("document", identifier)
        originals[source_key].append(raw)
        documents[identifier].add((str(raw.get("filing_id")), sha if known_sha else None))
    groups = defaultdict(list)
    for candidates in originals.values():
        known = [(row, _FILING.fullmatch(row["filing_id"])) for row in candidates
                 if isinstance(row.get("filing_id"), str) and _FILING.fullmatch(row["filing_id"])]
        periods = {row["filing_id"] for row, _ in known}
        conflicted = any(len(documents[row["document_id"]]) > 1 for row in candidates)
        classified = len(periods) == 1 and not conflicted
        eligible = [row for row, _ in known] if classified else candidates
        original = min(eligible, key=lambda row: (row["document_id"], _published(row)))
        if classified:
            matched = _FILING.fullmatch(original["filing_id"])
            month, year = _MONTH[matched[3]], int(matched[2])
            ending = date(year, month, calendar.monthrange(year, month)[1])
            key = "annual" if matched[3] == "FY" else "interim"
        else:
            ending, key = date.max, "unclassified"
        groups[key].append((ending, _published(original), original["document_id"]))
    labels = {"annual": "年报", "interim": "季度及中期财报", "unclassified": "待识别期间的财报"}
    result = []
    for key, label in labels.items():
        identifiers = list(dict.fromkeys(row[2] for row in sorted(groups[key])))
        if identifiers:
            result.append({"key": key, "label": label, "document_ids": identifiers})
    return result


def build_comparison_card(pair, comparison, row, group_index, row_index, *, source_sha256, cutoff):
    """Project one verified pair row identically for execution and replay.

    This function does not verify or recompute the comparison itself. It binds
    every displayed field to that comparison so a changed narrative cannot hide
    behind an unchanged nested arithmetic record.
    """
    from .financial_dimensions import LABELS

    names = {metric: label for label, metric in LABELS.items()}
    name = names.get(row["metric"], "财务指标")
    category = "possible_change"
    if row.get("status") == "calculated":
        try:
            difference = Decimal(str(row.get("difference_cny")))
            if difference.is_finite():
                category = "confirmed_change" if difference != 0 else "unchanged"
        except (InvalidOperation, ValueError):
            pass
    original_row = copy.deepcopy(row)
    return {"id": f"range-comparison-{group_index}-{row_index}",
        "title": pair["label"] + "：" + name, "category": category,
        "conclusion": row["conclusion"].replace(row["metric"], name),
        "business_meaning": row["economic_comparability"], "comparison": original_row,
        "fact_type": "selected_financial_comparison", "status": row["status"],
        "filing_id": pair["new_filing_id"], "document_id": pair["new_document_id"],
        "comparison_document_ids": [pair["old_document_id"], pair["new_document_id"]],
        "cutoff": cutoff, "pdf_sha256": source_sha256,
        "scope": pair["label"] + "；" + comparison["scope"],
        "values": [original_row[side] for side in ("old", "new") if original_row.get(side)],
        "calculations": [{"formula": row.get("formula"), "difference_cny": row.get("difference_cny"),
            "change_pct": row.get("change_pct")}], "limitations": [row["economic_comparability"]]}


def build_range_plan(reports, *, max_reports=14):
    """Return nearest-available-year pairs; source eligibility stays upstream.

    Each input is an already parsed workflow report with ``document_id``,
    ``filing_id`` and ``source_sha256``. Public-date/cutoff checks and actual
    statement/reclassification comparisons remain in their existing engines.
    ``period_kind`` is FY, H1, Q1 or Q3. Missing intervening years are disclosed;
    their multi-year change must never be presented as year-on-year growth.
    """
    if not isinstance(reports, (list, tuple)):
        raise ValueError("范围分析需要已解析财报记录列表")
    if type(max_reports) is not int or max_reports < 14:
        raise ValueError("范围分析的资料上限须为已核实的有界数量")
    if len(reports) > max_reports:
        raise ValueError("范围分析最多接入十四份已选定财报，未静默截取材料")
    gaps, valid, unusable_periods = set(), [], set()
    for raw in reports:
        if not isinstance(raw, dict):
            gaps.add("有财报记录结构不完整，未将其加入自动比较；原件仍应保留逐份核对。")
            continue
        filing_id = raw.get("filing_id")
        matched = _FILING.fullmatch(filing_id) if isinstance(filing_id, str) else None
        if not matched:
            gaps.add("有财报尚未唯一识别证券代码、报告年度或期别，未凭文件名或发布日期猜测比较期间。")
            continue
        document_id, sha = raw.get("document_id"), raw.get("source_sha256")
        if not isinstance(document_id, str) or not document_id.strip():
            unusable_periods.add(filing_id)
            gaps.add(f"{_period_label(filing_id)}缺少原件登记编号，未加入自动比较。")
            continue
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            unusable_periods.add(filing_id)
            gaps.add(f"{_period_label(filing_id)}缺少有效原件指纹，无法排除重复文件，未加入自动比较。")
            continue
        valid.append({"filing_id": filing_id, "document_id": document_id, "sha": sha,
                      "company": matched[1], "year": int(matched[2]), "kind": matched[3]})

    by_sha, by_document, by_period = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in valid:
        by_sha[row["sha"]].append(row)
        by_document[row["document_id"]].append(row)
        by_period[row["filing_id"]].append(row)
    excluded = set(unusable_periods)
    for rows in by_sha.values():
        periods = {row["filing_id"] for row in rows}
        if len(periods) > 1:
            excluded.update(periods)
            gaps.add("同一原件被登记为不同报告期间或不同公司，相关期间未自动配对，须先核实原件身份。")
    for rows in by_document.values():
        if len({(row["filing_id"], row["sha"]) for row in rows}) > 1:
            excluded.update(row["filing_id"] for row in rows)
            gaps.add("同一财报登记编号对应竞争的原件或期间，相关期间未自动配对。")

    version_groups, canonical = [], []
    for filing_id, rows in sorted(by_period.items()):
        originals = defaultdict(list)
        for row in rows:
            originals[row["sha"]].append(row)
        representatives = []
        for candidates in originals.values():
            representatives.append(min(candidates, key=lambda row: row["document_id"]))
            if len(candidates) > 1:
                gaps.add(f"{_period_label(filing_id)}有同一原件的重复登记，已按一份资料处理，未计为独立版本。")
        if len(representatives) > 1:
            excluded.add(filing_id)
            version_groups.append({"filing_id": filing_id,
                                   "document_ids": sorted({row["document_id"] for row in representatives})})
            gaps.add(f"{_period_label(filing_id)}存在多份不同原件版本，未按发布日期静默择一；各原件保留逐份分析，该期间暂不自动跨报比较。")
        elif filing_id not in excluded:
            canonical.append(representatives[0])

    pairs = []
    if len({row["company"] for row in valid}) > 1:
        gaps.add("本批财报包含不同证券代码，未跨公司拼接自动比较；请分别选择目标公司的材料。")
    else:
        kinds = defaultdict(list)
        for row in canonical:
            kinds[row["kind"]].append(row)
        for kind, rows in sorted(kinds.items()):
            ordered = sorted(rows, key=lambda row: row["year"])
            for old, new in zip(ordered, ordered[1:]):
                # Same-year competing sources have already been withheld above.
                pairs.append({"old_document_id": old["document_id"], "new_document_id": new["document_id"],
                    "old_filing_id": old["filing_id"], "new_filing_id": new["filing_id"], "period_kind": kind,
                    "label": f"{old['year']}年{_LABEL[kind]}与{new['year']}年{_LABEL[kind]}"})
                if new["year"] - old["year"] > 1:
                    years = "、".join(f"{year}年" for year in range(old["year"] + 1, new["year"]))
                    gaps.add(f"{old['year']}年与{new['year']}年{_LABEL[kind]}之间缺少可自动采用的{years}同类财报；该比较是跨年度对照，不称同比，也不自动年化。")
        for kind, rows in kinds.items():
            if len(rows) == 1:
                gaps.add(f"{rows[0]['year']}年{_LABEL[kind]}尚无另一年度同类原件，仅保留逐份阅读与已有同期原格分析。")
    pairs.sort(key=lambda pair: (-int(pair["new_filing_id"][7:11]), -_MONTH[pair["period_kind"]],
                                pair["old_filing_id"], pair["new_filing_id"]))
    return {"schema_version": "financial-range-v1", "rules_sha256": rules_digest(), "pairs": pairs,
            "gaps": sorted(gaps), "version_groups": version_groups,
            "material_groups": _material_groups(reports)}
