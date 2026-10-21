"""Evidence-gap fill: suggest dated filings for unverifiable claims, never add them.

The model's first verification pass proposes statuses; this module only reads
those rows and declared filing metadata.  It decomposes each assessed claim
into an atomic requirement (FActScore), tags whether retrieval would help and
how the evidence stands (Self-RAG), back-derives the missing filing periods
(FLARE) and offers only filings first announced strictly before the report's
publication date (point-in-time).  Adding a suggestion always requires an
explicit user decision recorded by :func:`apply_confirmation`.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date

from .material_selection import material_row
from .temporal_material_plan import REVISION_PATTERN, filing_period, period_end

SCHEMA_VERSION = "evidence-gap-fill-v1"
KIND_LABELS = {"Q1": "第一季度报告", "H1": "半年度报告", "Q3": "第三季度报告", "FY": "年度报告"}
SUPPORT = {"consistent": "supported", "conflict": "contradicted", "insufficient": "insufficient"}
REASONS = {
    "missing_filing": "缺材料（可补）",
    "not_in_filing": "材料本身无此数据",
    "too_vague": "研报表述过模糊",
}
# Claims about the future cannot be closed by any filing announced before the report.
_FORWARD_KINDS = {"forecast", "rating"}


@dataclass(frozen=True)
class AtomicClaim:
    claim_id: str
    report_document_id: str
    report_published_at: str
    company: str
    metric: str
    period: str
    caliber: str
    kind: str
    text: str
    status: str
    required: tuple[tuple[int, str], ...] = ()




@dataclass(frozen=True)
class FilingVersion:
    """One file of a filing.  ``available_at`` is when *this* text became public.

    ``first_announced_at`` is the period's first announcement (equal to
    ``available_at`` for an original); ``corrected_at`` on an original records
    when a corrected text replaced it.  Point-in-time use depends only on
    ``available_at``: a corrected text published after a report never serves
    as that report's evidence, even though the period was first announced earlier.
    """
    filing_id: str
    title: str
    period: tuple[int, str]
    available_at: date
    first_announced_at: date
    corrected_at: date | None = None
    selected: bool = False
    # Whether the verdict being explained already saw this filing.
    verified: bool = False

    @property
    def label(self):
        return f"{self.period[0]}年{KIND_LABELS[self.period[1]]}"

    @property
    def is_revision(self):
        return self.available_at > self.first_announced_at

    def superseded_before(self, cutoff):
        """An original whose correction was already public at the cutoff."""
        return not self.is_revision and bool(self.corrected_at) and self.corrected_at < cutoff


@dataclass
class GapItem:
    gap_id: str
    period: str
    label: str
    filing_id: str
    title: str
    first_announced_at: str
    available_at: str
    corrected_at: str | None
    earliest_report_published_at: str
    unlocks_claim_ids: list[str] = field(default_factory=list)
    unlock_count: int = 0
    # Only claims whose report postdates this file's own publication are unlocked.
    pit_ok: bool = True
    note: str = ""


def parse_claim_period(value):
    """Map a claim period (2025Q3, 20259M, 2025H1, 2026, 2025年前三季度) to the filings it needs."""
    text = str(value or "").strip().upper().replace(" ", "")
    if not text:
        return ()
    match = re.fullmatch(r"(20\d{2})(?:年)?(Q[1-4]|H[12]|9M|FY|E|A)?", text)
    if match:
        year, token = int(match[1]), match[2] or "FY"
        if token == "Q2":
            # A single second quarter is H1 minus Q1; both filings are required.
            return ((year, "H1"), (year, "Q1"))
        if token == "Q4":
            return ((year, "FY"), (year, "Q3"))
        kind = {"H2": "FY", "9M": "Q3", "E": "FY", "A": "FY"}.get(token, token)
        return ((year, kind),)
    match = re.fullmatch(r"(20\d{2})年?(前三季度|三季度|第三季度|上半年|半年度|中期|一季度|第一季度|全年|年度)", text)
    if not match:
        return ()
    kind = {"前三季度": "Q3", "三季度": "Q3", "第三季度": "Q3", "上半年": "H1", "半年度": "H1", "中期": "H1",
            "一季度": "Q1", "第一季度": "Q1"}.get(match[2], "FY")
    return ((int(match[1]), kind),)


def decompose_claims(cross_validation, documents=None, company=""):
    """FActScore-style atomic claims from the assessed cross-validation rows."""
    documents = documents or {}
    claims = []
    for row in (cross_validation or {}).get("rows", []):
        report = documents.get(row.get("report_document_id"))
        # Rows record "未记录" when the report date was unknown; fall back to the document.
        published = row.get("report_cutoff") if _date(row.get("report_cutoff")) else (
            str(report.meta.published_at) if report and report.meta.published_at else "")
        claims.append(AtomicClaim(
            claim_id=f"{row.get('finding_id', '')}:{row.get('side', '')}",
            report_document_id=str(row.get("report_document_id") or ""),
            report_published_at=str(published or ""),
            company=company or (report.meta.company if report else ""),
            metric=str(row.get("claim_metric") or ""), period=str(row.get("claim_period") or ""),
            caliber=str(row.get("claim_measure") or ""), kind=str(row.get("claim_kind") or "unknown"),
            text=str(row.get("statement") or ""), status=str(row.get("status") or "insufficient"),
            required=parse_claim_period(row.get("claim_period"))))
    return claims


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def filing_versions(candidates, selected_ids=(), verified_ids=None):
    """Normalize declared filings; undated, conflicted or summary versions are dropped.

    ``verified_ids`` are the filings the explained verdict used; by default the
    current selection.  Versions of one period are linked: a revision title
    inherits the original's first announcement date, and the original records
    the earliest later revision as its correction date unless the listing
    already carries ``first_announced_at`` / ``corrected_at``.
    """
    selected_ids = set(selected_ids)
    verified_ids = selected_ids if verified_ids is None else set(verified_ids)
    rows = []
    for candidate in candidates:
        row = material_row(candidate)
        if row.get("kind", "disclosure") != "disclosure" or row.get("date_conflict") or "摘要" in str(row.get("title", "")):
            continue
        period = filing_period(row.get("title", ""), row.get("period", ""))
        available = _date(row.get("published_at"))
        if not period or not available or period_end(period) >= available:
            continue
        rows.append((row, period, available, bool(REVISION_PATTERN.search(str(row.get("title", ""))))))
    originals = {}
    for row, period, available, revision in rows:
        if not revision:
            originals.setdefault(period, []).append(available)
    revisions = {}
    for row, period, available, revision in rows:
        if revision:
            revisions.setdefault(period, []).append(available)
    result = []
    for row, period, available, revision in rows:
        first = _date(row.get("first_announced_at")) or (
            min((day for day in originals.get(period, []) if day <= available), default=available) if revision else available)
        later = [day for day in revisions.get(period, []) if day > available]
        corrected = _date(row.get("corrected_at")) or (available if revision else min(later, default=None))
        result.append(FilingVersion(row["id"], str(row.get("title", "")), period, available, min(first, available),
                                    corrected, row["id"] in selected_ids, row["id"] in verified_ids))
    return result


def _usable(version, claim):
    """Point-in-time: only text that was public strictly before the report's publication."""
    cutoff = _date(claim.report_published_at)
    return bool(cutoff) and version.available_at < cutoff


def tag_claim(claim, versions):
    """Self-RAG-style reflection tags plus a reason for every remaining insufficient claim.

    ``evidence_support`` is supported / contradicted / insufficient from the
    verdict, ``pending`` once a filing the verdict did not see is now selected,
    or ``unverified`` for a pre-check claim that has no verdict yet.
    """
    support = SUPPORT.get(claim.status, "unverified" if claim.status == "unverified" else "insufficient")
    label = " ".join(part for part in (claim.metric, claim.period) if part) or claim.text[:40] or claim.claim_id
    tags = {"claim_id": claim.claim_id, "label": label, "evidence_support": support, "needs_retrieval": False,
            "insufficient_reason": None, "missing_periods": [], "detail": ""}
    if support in {"supported", "contradicted"}:
        return tags
    if not claim.metric or not claim.required:
        tags.update(insufficient_reason="too_vague",
                    detail="研报未写明可核对的指标或期间，补充财报也无法闭合。")
        return tags
    cutoff = _date(claim.report_published_at)
    if claim.kind in _FORWARD_KINDS or (cutoff and any(period_end(p) >= cutoff for p in claim.required)):
        tags.update(insufficient_reason="not_in_filing",
                    detail="所述期间在研报发布时尚未披露，任何当时已公告的财报都不含此数据。")
        return tags
    seen = {v.period for v in versions if v.verified and _usable(v, claim)}
    selected = {v.period for v in versions if v.selected and _usable(v, claim)}
    unseen = [p for p in claim.required if p not in seen]
    if not unseen and support == "insufficient":
        tags.update(insufficient_reason="not_in_filing",
                    detail="对应期间的财报已参与核验，但未找到该指标或口径的原文数据。")
        return tags
    if all(p in selected for p in claim.required):
        tags.update(evidence_support="pending",
                    detail="对应期间的财报已在本次选材中，开始分析后核验。")
        return tags
    missing = [p for p in claim.required if p not in selected]
    fillable = all(any(v.period == p and _usable(v, claim) for v in versions) for p in missing)
    tags.update(insufficient_reason="missing_filing", needs_retrieval=fillable,
                missing_periods=[f"{y}{k}" for y, k in missing],
                detail=("本次未选对应期间的财报；补齐建议中已列出研报发布前公告的版本。" if fillable
                        else "本次未选对应期间的财报，候选清单中也没有研报发布前公告的版本，可先联网搜索后再补。"))
    return tags


def _version_note(version, cutoff):
    if version.is_revision:
        return f"更正后版本，{version.available_at} 公开，早于研报；该期首次公告 {version.first_announced_at}。"
    if version.superseded_before(cutoff):
        return f"该期 {version.corrected_at} 已有更正版本早于研报，但候选中未列出；建议同时找更正后全文。"
    if version.corrected_at:
        return f"更正版本 {version.corrected_at} 晚于研报发布，按当时可见的原始版本核验。"
    return ""


def suggest_gaps(claims, versions):
    """FLARE-style back-derivation: missing filing periods ranked by claims they could unlock."""
    by_period = {}
    for claim in claims:
        tags = tag_claim(claim, versions)
        if not tags["needs_retrieval"]:
            continue
        for year, kind in claim.required:
            if f"{year}{kind}" in tags["missing_periods"]:
                by_period.setdefault((year, kind), []).append(claim)
    items = []
    for period, needing in by_period.items():
        options = [v for v in versions if v.period == period and not v.selected]
        # Point-in-time "as known then": each claim takes the latest text public before
        # its own report, so reports with different dates may need different versions.
        by_version = {}
        for claim in needing:
            usable = [v for v in options if _usable(v, claim)]
            if usable:
                best = max(usable, key=lambda v: (v.available_at, v.filing_id))
                by_version.setdefault(best, []).append(claim)
        ranked = sorted(by_version.items(), key=lambda pair: (len(pair[1]), pair[0].available_at), reverse=True)
        for index, (chosen, unlocked) in enumerate(ranked):
            earliest = min(_date(c.report_published_at) for c in unlocked)
            items.append(GapItem(
                gap_id=f"gap-{period[0]}{period[1]}" + (f"-{index + 1}" if index else ""),
                period=f"{period[0]}{period[1]}", label=chosen.label, filing_id=chosen.filing_id,
                title=chosen.title, first_announced_at=str(chosen.first_announced_at),
                available_at=str(chosen.available_at),
                corrected_at=str(chosen.corrected_at) if chosen.corrected_at else None,
                earliest_report_published_at=str(earliest), unlocks_claim_ids=[c.claim_id for c in unlocked],
                unlock_count=len(unlocked), pit_ok=all(_usable(chosen, c) for c in unlocked),
                note=_version_note(chosen, earliest)))
    # Most claims unlocked first, then the nearest (latest) accounting period.
    return sorted(items, key=lambda item: (item.unlock_count, item.period[:4], "Q1H1Q3FY".find(item.period[4:])),
                  reverse=True)


def summarize(claims, versions, accepted_gap_ids=None):
    """Counts before and the projected counts after the confirmed suggestions are added."""
    tags = [tag_claim(claim, versions) for claim in claims]
    gaps = suggest_gaps(claims, versions)
    accepted = {item.gap_id for item in gaps} if accepted_gap_ids is None else set(accepted_gap_ids)
    # A claim needing several periods (single Q2 = H1 and Q1) unlocks only when every gap it is in is accepted.
    involved = {}
    for item in gaps:
        for claim_id in item.unlocks_claim_ids:
            involved.setdefault(claim_id, set()).add(item.gap_id)
    by_tag = {tag["claim_id"]: tag for tag in tags}
    unlocked = {claim_id for claim_id, needed in involved.items()
                if needed <= accepted and len(needed) == len(by_tag[claim_id]["missing_periods"])}

    def counts(rows):
        result = dict.fromkeys(("supported", "contradicted", "insufficient", "pending", "unverified"), 0)
        reasons = dict.fromkeys(REASONS, 0)
        for row in rows:
            result[row["evidence_support"]] += 1
            if row["insufficient_reason"]:
                reasons[row["insufficient_reason"]] += 1
        total = len(rows)
        return {**result, "total": total, "reasons": reasons,
                "insufficient_ratio": round(result["insufficient"] / total, 4) if total else 0.0}

    after = [{**row, "evidence_support": "pending", "insufficient_reason": None} if row["claim_id"] in unlocked else row
             for row in tags]
    after_counts = counts(after)
    return {"schema_version": SCHEMA_VERSION, "tags": tags, "gaps": [asdict(item) for item in gaps],
            "precheck": any(claim.status == "unverified" for claim in claims),
            "verdict_insufficient": sum(claim.status == "insufficient" for claim in claims),
            "before": counts(tags), "after_projection": after_counts,
            "scope": "补齐后的数字是上限估计：补入的财报须重新核验，可能仍为依据不足或出现冲突。"}


def apply_confirmation(selected_ids, gaps, accepted_gap_ids, *, maximum=None, decided_at=""):
    """Return the new selection and an audit record; only explicitly accepted gaps are added."""
    by_id = {item["gap_id"]: item for item in gaps}
    unknown = [gap_id for gap_id in accepted_gap_ids if gap_id not in by_id]
    if unknown:
        raise ValueError("确认的补齐项不在本次建议中：" + "、".join(unknown))
    selected = list(selected_ids)
    decisions = []
    for gap_id in dict.fromkeys(accepted_gap_ids):
        item = by_id[gap_id]
        if not item["pit_ok"]:
            raise ValueError(f"{item['title']} 公告日不早于研报发布日，不能作为当时依据")
        if item["filing_id"] not in selected:
            selected.append(item["filing_id"])
        decisions.append({"gap_id": gap_id, "filing_id": item["filing_id"], "action": "add",
                          "decided_at": decided_at, "source": CONFIRMATION_SOURCE,
                          "title": item["title"], "period": item["period"],
                          "first_announced_at": item["first_announced_at"],
                          "available_at": item.get("available_at") or item["first_announced_at"],
                          "report_published_at": item["earliest_report_published_at"],
                          "unlock_count": item["unlock_count"]})
    if maximum is not None and len(selected) > maximum:
        raise ValueError(f"补入后共 {len(selected)} 份财报，超过本次上限 {maximum} 份；请先取消部分财报或只补入部分建议。")
    return selected, decisions


CONFIRMATION_SOURCE = "补齐建议（用户确认）"
CONFIRMATION_FIELDS = ("title", "period", "first_announced_at", "available_at", "report_published_at",
                       "unlock_count", "decided_at", "source")


def confirmations_for(decisions, selected_ids):
    """The audit record for a submission: confirmed additions that are still selected."""
    selected_ids = set(selected_ids)
    latest = {}
    for decision in decisions or []:
        latest[decision.get("filing_id")] = decision  # an undo after an add cancels it
    return normalize_confirmations([row for identifier, row in latest.items()
                                    if row.get("action") == "add" and identifier in selected_ids])


def normalize_confirmations(value):
    """Bounded, display-only record carried in the analysis specification."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 14:
        raise ValueError("补齐确认记录须为不超过十四项的清单")
    result = []
    for row in value:
        if not isinstance(row, dict):
            raise ValueError("补齐确认记录格式无效")
        item = {key: row.get(key, "") for key in CONFIRMATION_FIELDS}
        if type(item["unlock_count"]) is not int or not 0 <= item["unlock_count"] <= 10000:
            raise ValueError("补齐确认记录的预计条数无效")
        for key in CONFIRMATION_FIELDS:
            if key != "unlock_count" and (not isinstance(item[key], str) or len(item[key]) > 500):
                raise ValueError("补齐确认记录字段无效")
        for key in ("first_announced_at", "available_at", "report_published_at"):
            if not _date(item[key]):
                raise ValueError("补齐确认记录日期无效")
        if not item["available_at"] < item["report_published_at"]:
            raise ValueError("补齐确认的财报须早于研报发布日公开")
        result.append(item)
    return result


def snapshot_reasons(snapshot):
    """Reason tags reproducible from a saved result alone (used by every export format).

    Only the filings that result used are known here, so a missing period is
    reported as 缺材料 without claiming whether a candidate exists.
    """
    cross = snapshot.get("cross_validation") or {}
    if not cross.get("rows"):
        return {}
    spec = snapshot.get("analysis_spec") or {}
    sources = snapshot.get("sources") or {}
    used = [*spec.get("financial_document_ids", []), *spec.get("supporting_document_ids", [])]
    rows = [{"id": key, "kind": (sources.get(key) or {}).get("kind", "disclosure"), "title": (sources.get(key) or {}).get("title", ""),
             "published_at": (sources.get(key) or {}).get("published_at") or ""} for key in used]
    claims = decompose_claims(cross, company=(snapshot.get("company") or {}).get("name", ""))
    versions = filing_versions(rows, selected_ids=used)
    return {tag["claim_id"]: tag for tag in (tag_claim(claim, versions) for claim in claims)}


def reason_text(tag):
    if not tag or not tag.get("insufficient_reason"):
        return ""
    missing = "、".join(tag.get("missing_periods") or [])
    if tag["insufficient_reason"] == "missing_filing":
        return "依据不足原因：" + REASONS["missing_filing"] + (f"（缺 {missing} 财报）" if missing else "")
    return "依据不足原因：" + REASONS[tag["insufficient_reason"]] + "。" + tag.get("detail", "")


def confirmation_text(row):
    return (f"用户确认补入《{row['title']}》（报告期 {row['period']}，本版本公开 {row['available_at']}，"
            f"早于研报发布 {row['report_published_at']}；预计多验证 {row['unlock_count']} 条；确认于 {row['decided_at'] or '未记录'}）。")
