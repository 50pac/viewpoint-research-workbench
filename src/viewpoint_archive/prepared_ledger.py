"""Append-only uploaded-filing ledger and conservative cross-period comparison.

It supplements the frozen historical workspace without granting historical-date
certification or changing the original facts/ledger configuration.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path

from .domain import VerifiedQuote, verify_quote


def _identity(document, record):
    company_pattern = re.compile(r"\s*".join(re.escape(c) for c in re.sub(r"\s+", "", record.metadata.company)))
    security = record.filing_id.split("-")[0] if record.filing_id else ""
    code_pattern = re.compile(r"(?:证券|股票|公司)\s*代码\s*[：:]?\s*"+re.escape(security)+r"(?!\d)") if security else None
    quotes, company_found, security_found = [], False, False
    for page in document.pages:
        if page.number > 5 and company_found and security_found:
            break
        for kind, pattern in (("company", company_pattern), ("security", code_pattern)):
            if page.number > 5 and (company_found if kind == "company" else security_found):
                continue
            match = pattern.search(page.text) if pattern else None
            if match is None:
                continue
            quote = VerifiedQuote(document_id=document.id, page=page.number, text=match.group(),
                start=match.start(), end=match.end(), source_sha256=document.sha256, text_sha256=document.text_sha256)
            verify_quote(quote, {document.id: document})
            quotes.append({"kind": kind, "quote": quote.model_dump(mode="json")})
            company_found |= kind == "company"
            security_found |= kind == "security"
    return {"company_supported": company_found, "security_supported": security_found, "quotes": quotes,
        "scope": "仅确认用户主体与原件明确名称及证券代码相符，不等于法律主体或首次公开日独立认证。"}


class PreparationRulesChanged(ValueError):
    """Only a stale rule version permits automatic append-only preparation."""


def _preparation_reading(root, record, result):
    """Read the immutable packet named by this preparation, not a newer pointer."""
    from .domain import Document, text_digest
    from .filing_intake import _path
    from .pdf_reading import ReadingReceipt, load_reading_record, verify_packet

    directory = _path(root, f"outputs/pdf-reading-v2/{record.id}")
    try:
        document, receipt = load_reading_record(directory)
    except (OSError, ValueError, KeyError):
        document, receipt = None, None
    if receipt is None or receipt.packet_sha256 != result.reading_packet_sha256:
        import json

        found = None
        for path in directory.glob("record-*.json"):
            raw = path.read_bytes()
            try:
                value = json.loads(raw)
            except ValueError:
                continue
            if (value.get("receipt") or {}).get("packet_sha256") != result.reading_packet_sha256:
                continue
            if path.name != f"record-{hashlib.sha256(raw).hexdigest()}.json":
                raise ValueError("准备记录引用的历史阅读记录散列不符")
            document = Document.model_validate(value["document"])
            receipt = ReadingReceipt.model_validate(value["receipt"])
            if (document.sha256 != receipt.source_sha256 or document.text_sha256 != receipt.text_sha256
                    or text_digest(document.pages) != receipt.text_sha256
                    or len(document.pages) != receipt.pages):
                raise ValueError("准备记录引用的历史全文和阅读包不一致")
            verify_packet(directory, receipt)
            found = document, receipt
            break
        if found is None:
            raise ValueError("准备记录引用的原始阅读包缺失，未改用较新阅读结果")
        document, receipt = found
    if (receipt.source_sha256 != record.source_sha256 or document.meta != record.metadata
            or receipt.pages != result.reading_pages):
        raise ValueError("准备记录与阅读包原件、公司、日期或完整页数不一致")
    return document


def load_preparation(config: Path, intake_id: str, sha256: str, *, require_current_rules=False):
    """Recover one frozen preparation; an old rule never selects a newer result.

    Historical reads verify immutable content, original and reading-packet
    identity. They preserve old dimension dictionaries without interpreting
    those dictionaries through a different version of today's binding rules.
    """
    from .filing_intake import _root, load_intake

    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("准备记录散列格式无效")
    root = _root(config)
    record = load_intake(config, intake_id)
    return _load_preparation(root, record, sha256, require_current_rules=require_current_rules)


def _load_preparation(root, record, sha256, *, require_current_rules):
    from .filing_intake import IntakeAnalysis, _path
    from .financial_dimensions import FinancialDimensions, rules_digest

    intake_id = record.id
    raw = _path(root, f"outputs/filing-intake-v1/preparations/{intake_id}-{sha256}.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise ValueError("新财报准备记录内容散列不符，已撤下")
    result = IntakeAnalysis.model_validate_json(raw)
    if result.intake_id != record.id or result.source_sha256 != record.source_sha256:
        raise ValueError("准备记录与注册原件不一致")
    document = _preparation_reading(root, record, result)
    dimensions = result.dimension_report or {}
    if dimensions:
        if dimensions.get("pdf_sha256") != record.source_sha256 or dimensions.get("filing_id") != record.filing_id:
            raise ValueError("准备金额与原件或期别不一致")
        if require_current_rules:
            if dimensions.get("rules_sha256") != rules_digest():
                raise PreparationRulesChanged("财务规则已更新，请重新准备材料；旧记录仍保留")
            FinancialDimensions.model_validate(dimensions)
    return result, sha256, document


def load_latest_preparation(config: Path, intake_id: str, *, request_id=None):
    """Recover a compatible immutable preparation after a new browser session."""
    from .filing_intake import IntakeAnalysis, _path, _root, load_intake

    root = _root(config)
    record = load_intake(config, intake_id)
    folder = _path(root, "outputs/filing-intake-v1/preparations")
    candidates = sorted(folder.glob(f"{intake_id}-*.json"), key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True) if folder.is_dir() else []
    stale = False
    for path in candidates:
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if path.name != f"{intake_id}-{digest}.json":
            raise ValueError("新财报准备记录内容散列不符，已撤下")
        result = IntakeAnalysis.model_validate_json(raw)
        if request_id is not None and result.preparation_request_id != request_id:
            continue
        try:
            return _load_preparation(root, record, digest, require_current_rules=True)
        except PreparationRulesChanged:
            stale = True
    if stale:
        raise PreparationRulesChanged("财务规则已更新，请重新准备材料；旧记录仍保留")
    return None


def list_prepared_filings(config: Path, *, company: str | None = None, cutoff: date | None = None,
                          intake_ids: tuple[str, ...] | None = None) -> tuple[dict, ...]:
    """Read prepared originals only; never parse PDF pages or call a model here."""
    from .filing_intake import list_intakes, load_intake
    from .financial_notes import rules_digest as note_rules
    rows = []
    # A selected comparison must not depend on unrelated historical preparations.
    # Resolve selected registrations directly, retaining their complete source,
    # reading-packet, rule-version and identity checks in the normal path below.
    records = list_intakes(config) if intake_ids is None else tuple(
        load_intake(config, identifier) for identifier in dict.fromkeys(intake_ids))
    for record in records:
        if company is not None and record.metadata.company != company:
            continue
        loaded = load_latest_preparation(config, record.id)
        if loaded is None:
            continue
        result, digest, document = loaded
        identity = _identity(document, record)
        issues = []
        if record.filing_id is None:
            issues.append("期别未确认")
        if not identity["company_supported"] or not identity["security_supported"]:
            issues.append("公司名称或证券代码尚未与原件身份页匹配")
        if record.metadata.published_at is None or record.metadata.date_note.strip() in {"", "用户提供日期，尚未独立核实", "公开日期未知", "未知"} or record.metadata.date_conflict:
            issues.append("公开日期或日期依据缺失/冲突")
        if record.filing_id and record.metadata.published_at:
            from .financial_dimensions import _filing
            if record.metadata.published_at < _filing(record.filing_id)[1]:
                issues.append("声明公开日早于所填报告期结束日")
        if record.metadata.published_at and cutoff and record.metadata.published_at > cutoff:
            issues.append("声明公开日晚于所选截止日")
        dimensions = result.dimension_report or {}
        values = dimensions.get("values", [])
        if not any(v.get("scope") == "consolidated" for v in values):
            issues.append("尚无原件绑定的合并财务观测")
        if record.filing_id:
            from .financial_dimensions import _filing
            expected_end = str(_filing(record.filing_id)[1])
            observed_ends = [v["end"] for v in values if v.get("scope") == "consolidated"]
            if not observed_ends or max(observed_ends) != expected_end:
                issues.append("所填期别与原格实际期末尚未匹配")
        rows.append({"intake_id": record.id, "filing_id": record.filing_id, "company": record.metadata.company,
            "security_id": record.filing_id.split("-")[0] if record.filing_id else "",
            "published_at": str(record.metadata.published_at) if record.metadata.published_at else None,
            "date_note": record.metadata.date_note, "source_url": record.metadata.source_url,
            "status": "available" if not issues else "blocked", "issues": issues,
            "values": values, "dimensions": dimensions.get("dimensions", []),
            "source_sha256": record.source_sha256, "preparation_sha256": digest,
            "reading_packet_sha256": result.reading_packet_sha256, "source_identity": identity,
            "date_basis": "user_declared_unverified", "historical_eligibility": "not_verified",
            "note_analysis": result.note_analysis if result.note_analysis.get("rules_sha256") == note_rules() else {},
            "note_analysis_state": "current" if result.note_analysis.get("rules_sha256") == note_rules() else "needs_refresh",
            "scope": "可用于声明日期下的原格对照；不证明首次公开日、数据独立真实性或历史回测可用性。"})
    return tuple(rows)


def _current_values(row):
    from .financial_dimensions import _filing
    start, end = _filing(row["filing_id"])
    grouped = {}
    for value in row["values"]:
        if value["scope"] != "consolidated" or value["end"] != str(end):
            continue
        if value["temporal"] == "duration" and value["start"] != str(start):
            continue
        key = (value["metric"], value["scope"], value["currency"], value["temporal"])
        grouped.setdefault(key, []).append(value)
    return grouped


def compare_prepared_filings(config: Path, old_id: str, new_id: str, *, cutoff: date) -> dict:
    """Compare compatible amounts; do not relabel a different interval as YoY."""
    by = {r["intake_id"]: r for r in list_prepared_filings(config, cutoff=cutoff, intake_ids=(old_id, new_id))}
    if old_id not in by or new_id not in by or old_id == new_id:
        raise ValueError("请选择两份不同且已准备的财报")
    old, new = by[old_id], by[new_id]
    if old["status"] != "available" or new["status"] != "available":
        raise ValueError("所选材料尚未满足身份、日期、期间和原件门槛："+"；".join(old["issues"]+new["issues"]))
    if (old["security_id"], old["company"]) != (new["security_id"], new["company"]):
        raise ValueError("不同公司或证券主体不能自动对比")
    from .financial_dimensions import _filing
    a_start, a_end = _filing(old["filing_id"])
    b_start, b_end = _filing(new["filing_id"])
    if a_end >= b_end or old["published_at"] > new["published_at"]:
        raise ValueError("新旧报告期或声明公开日期顺序不成立")
    a, b = _current_values(old), _current_values(new)
    comparisons = []
    for key in sorted(a.keys() | b.keys()):
        left, right = a.get(key, []), b.get(key, [])
        gaps = []
        if not left or not right:
            gaps.append("缺少一侧同指标合并原格")
        if len({(v["amount_cny"], v["adjustment"]) for v in left}) > 1 or len({(v["amount_cny"], v["adjustment"]) for v in right}) > 1:
            gaps.append("同侧存在数值或调整状态冲突")
        prior, current = left[0] if left else None, right[0] if right else None
        comparative_versions = []
        if prior:
            comparative_versions = [v for v in new["values"]
                if (v.get("metric"), v.get("scope"), v.get("currency"), v.get("temporal")) == key
                and (v.get("start"), v.get("end")) == (prior["start"], prior["end"])]
            if any(Decimal(v["amount_cny"]) != Decimal(prior["amount_cny"]) for v in comparative_versions):
                gaps.append("新报告同期间比较列与旧原件列示金额冲突，可能涉及追溯调整或重述；保留两版本，未硬算增幅")
        if prior and current:
            if prior["adjustment"] != current["adjustment"]:
                gaps.append("调整或重述口径不一致")
            if key[-1] == "duration" and (a_start.month, a_start.day, a_end.month, a_end.day) != (b_start.month, b_start.day, b_end.month, b_end.day):
                gaps.append("累计流量覆盖月份不同，不能直接同比或自动年化")
        row = {"metric": key[0], "scope": key[1], "currency": key[2], "temporal": key[3],
            "status": "not_comparable" if gaps else "calculated", "gaps": gaps, "old": prior, "new": current,
            "economic_comparability": "未调整经营范围、会计估计及重述影响；仅对照来源列示金额"}
        if comparative_versions:
            row["comparative_version_check"] = {
                "status": "conflict" if any(Decimal(v["amount_cny"]) != Decimal(prior["amount_cny"])
                    for v in comparative_versions) else "same_listed_amount",
                "old_original": {name: prior.get(name) for name in ("amount_cny", "adjustment", "observation_id", "pdf_sha256")},
                "latest_comparatives": [{name: v.get(name) for name in ("amount_cny", "adjustment", "observation_id", "pdf_sha256")}
                    for v in comparative_versions],
                "scope": "逐指标核对新报告的同期间比较金额；金额一致不证明全部经营范围或会计政策未改变。"}
        if not gaps:
            x, y = Decimal(prior["amount_cny"]), Decimal(current["amount_cny"])
            with localcontext() as ctx:
                ctx.prec = 34
                row.update(difference_cny=str(y-x), change_pct=str((y/x-1)*100) if x > 0 else None,
                    formula=f"{y} - {x}", conclusion=f"同口径列示{key[0]}由{x}元变为{y}元，差额{y-x}元。"+("基期非正，未计算普通增幅。" if x <= 0 else ""))
        else:
            row["conclusion"] = "暂不比较："+"；".join(gaps)
        comparisons.append(row)
    return {"schema_version": "prepared-comparison-v1", "company": old["company"], "security_id": old["security_id"],
        "cutoff": str(cutoff), "old_intake_id": old_id, "new_intake_id": new_id,
        "source_preparations": [old["preparation_sha256"], new["preparation_sha256"]],
        "comparisons": comparisons, "calculated": sum(r["status"] == "calculated" for r in comparisons),
        "date_basis": "user_declared_unverified", "historical_eligibility": "not_verified",
        "scope": "原件绑定的跨期列示比较；用户声明日期未获独立历史认证，原因、可持续性和投资价值另行验证。"}
