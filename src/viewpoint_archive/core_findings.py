"""Conservative, read-only identities for independent research findings.

This is a counting projection, not another truth classifier.  A saved confirmed
row stays confirmed, but a ratio, an old quarter and a second citation of the
same amount do not each become a new current operating development.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, OrderedDict
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

_ACCEPTED = {"已确认变化", "已核实事实", "已核实财务关系", "已核实综合判断", "已计算核验", "已计算", "一致"}
_METRICS = {"营业收入": "revenue", "营业总收入": "total_revenue", "归母净利润": "parent_profit",
            "归母利润": "parent_profit", "扣非归母净利润": "parent_profit_ex_nonrecurring",
            "经营活动现金流量净额": "operating_cash_flow", "净利润": "net_profit"}
_FLOW_KINDS = {"fact", "actual", "historical", "financial"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))


def _number(value):
    try:
        amount = Decimal(str(value).replace(",", ""))
        return format(amount, "f").rstrip("0").rstrip(".") if "." in format(amount, "f") else format(amount, "f")
    except (InvalidOperation, ValueError, TypeError):
        return str(value or "")


def _period(value):
    text = str(value or "")
    chinese = re.fullmatch(r"(20\d{2})年\s*(?:第?([一二三四1-4])季度|([上下])半年|半年度|全年|年度|([1-9]|1[0-2])\s*[—－\-至~～]\s*([1-9]|1[0-2])月)", text)
    if chinese:
        year, quarter, half, start, end = chinese.groups()
        if quarter:
            code = "Q" + str({"一": 1, "二": 2, "三": 3, "四": 4}.get(quarter, quarter))
        elif half:
            code = "H1" if half == "上" else "H2"
        elif "半年度" in text:
            code = "H1"
        elif start:
            code = {("1", "3"): "Q1", ("4", "6"): "Q2", ("7", "9"): "Q3", ("10", "12"): "Q4",
                    ("1", "6"): "H1", ("7", "12"): "H2", ("1", "9"): "9M", ("1", "12"): "FY"}.get((start, end))
        else:
            code = "FY"
        if code:
            return _period(year + code)
    match = re.search(r"(20\d{2})(FY|H[12]|Q[1-4]|9M)\b", text, re.I)
    if match:
        year, code = match[1], match[2].upper()
        ends = {"FY": "12-31", "H1": "06-30", "H2": "12-31", "Q1": "03-31", "Q2": "06-30",
                "Q3": "09-30", "Q4": "12-31", "9M": "09-30"}
        return year + "-" + ends[code], code
    dates = re.findall(r"20\d{2}-\d{2}-\d{2}", text)
    if dates:
        return max(dates), text
    match = re.fullmatch(r"(20\d{2})(?:年)?", text)
    return (match[1] + "-12-31", "FY") if match else ("", text)


def _proof_identity(value, snapshot):
    """Use original bytes + native position, never a generated conclusion ID."""
    sources = snapshot.get("sources") or {}
    found = set()

    def visit(item, inherited=""):
        if isinstance(item, (list, tuple)):
            for child in item:
                visit(child, inherited)
        elif isinstance(item, Mapping):
            source = item.get("source_sha256") or item.get("pdf_sha256") or inherited
            doc = item.get("document_id") or ""
            source = source or (sources.get(doc) or {}).get("sha256") or doc
            page = item.get("physical_page", item.get("page"))
            text = item.get("exact_text") if item.get("role") == "value" else item.get("text")
            # Label/header IDs differ for total_revenue and revenue even when
            # the very same numeric cell is reused.  Count the value cell only.
            if page is not None and (text is not None or item.get("bbox")):
                location = item.get("bbox") or item.get("location") or [item.get("start"), item.get("end")]
                if item.get("role") not in {"label", "header", "scope", "unit", "period"}:
                    found.add(_json([source, page, location, text]))
            for key, child in item.items():
                if key in {"evidence", "source_pieces", "citations", "quote", "verified_quote", "quotes", "inputs", "values", "old", "new", "observations", "sources", "report_quote"}:
                    visit(child, source)

    visit(value)
    return tuple(sorted(found))


def _value_identity(value):
    interval = value.get("interval") or {}
    period = (interval.get("start") or value.get("start") or "", interval.get("end") or value.get("end") or value.get("period") or "")
    metric = _METRICS.get(str(value.get("metric") or ""), str(value.get("metric") or ""))
    # The alias is eligible only with an equal value vector, period, currency,
    # scope and original evidence; separate values never merge on alias alone.
    metric = "revenue" if metric == "total_revenue" else metric
    return (metric, *period, _number(value.get("amount_cny", value.get("value", value.get("result")))),
            value.get("currency") or value.get("unit") or "", value.get("scope") or "", value.get("adjustment") or "")


def finding_metadata(raw, module, snapshot, *, kind="", period="", inherited_period=""):
    """Attach compact structured counting fields only to presentation rows."""
    if not isinstance(raw, Mapping):
        return {}
    point = raw.get("new") or raw.get("viewpoint") or raw
    claim = point.get("claim") or {}
    values = [row for row in (raw.get("values") or raw.get("source_values") or []) if isinstance(row, Mapping)]
    inputs = [row for row in raw.get("inputs", []) if isinstance(row, Mapping)]
    company = snapshot.get("company") or (snapshot.get("analysis_spec") or {}).get("company") or ""
    if isinstance(company, Mapping):
        company = company.get("code") or company.get("name") or company.get("short_name") or ""
    subject = claim.get("subject") or raw.get("subject") or company
    metric = raw.get("metric") or claim.get("metric") or raw.get("key") or ""
    metrics = {_METRICS.get(str(value.get("metric") or ""), str(value.get("metric") or "")) for value in (values or inputs)} - {""}
    metrics = {"revenue" if name == "total_revenue" else name for name in metrics}
    if not metric and len(metrics) == 1:
        metric = next(iter(metrics))
    metric = _METRICS.get(str(metric), str(metric))
    metric = "revenue" if metric == "total_revenue" else metric
    current_intervals = [(row.get("interval") or {"start": row.get("start", ""), "end": row.get("end", "")}) for row in values
                         if row.get("side") == "current" or row.get("period") == "current" or str(row.get("name", "")).endswith("_current")]
    if not current_intervals:
        current_intervals = [row.get("interval") or {"start": row.get("start", ""), "end": row.get("end", "")} for row in values]
    endpoints = [row.get("end") for row in current_intervals if row.get("end")]
    target_period = raw.get("current_period") or raw.get("period") or raw.get("claim_period") or claim.get("period") or raw.get("year") or inherited_period or period or raw.get("filing_id")
    endpoint, grain = _period(target_period)
    if endpoints:
        endpoint = max(endpoints)
        # Adjacent cumulative filings are inputs to a derived single-quarter
        # finding. Their January start must not relabel April-June as H1.
        explicit_end, _ = _period(raw.get("current_period"))
        derived_period = (kind == "financial_interpretation"
                          and raw.get("fact_type") == "financial_operating_context"
                          and explicit_end == endpoint)
        if not derived_period:
            target_period = next((row.get("start", "") + " 至 " + row["end"] for row in current_intervals if row.get("end") == endpoint), target_period)
    # Counting targets the current endpoint, but the reading card must retain
    # both periods of an explicit comparison between different originals.
    display_period = ""
    comparison = raw.get("comparison")
    comparison = comparison if isinstance(comparison, Mapping) else {}
    old, new = comparison.get("old"), comparison.get("new")
    old = old if isinstance(old, Mapping) else {}
    new = new if isinstance(new, Mapping) else {}
    if (old.get("pdf_sha256") and new.get("pdf_sha256")
            and old["pdf_sha256"] != new["pdf_sha256"]):
        def side_period(value):
            interval = value.get("interval")
            interval = interval if isinstance(interval, Mapping) else value
            start, end = interval.get("start"), interval.get("end")
            return f"{start} 至 {end}" if start and end and start != end else str(end or start or "")
        before, after = side_period(old), side_period(new)
        if before and after and before != after:
            display_period = f"上期：{before}；本期：{after}"
    claim_kind = raw.get("claim_kind") or claim.get("kind") or ""
    derived = module in {"财务维度", "财务关系研判"} or kind == "financial_interpretation" or len(metrics) > 1 or str(raw.get("id", "")).startswith(("financial-insight-", "financial-ratio-"))
    fact_kind = ("legacy_observation" if kind == "legacy_angle" else "disclosure" if kind == "reported_disclosure"
                 else "derived" if derived else "forecast" if kind == "forecast" or claim_kind == "forecast"
                 else "actual" if module == "财报分析" or kind == "financial" or claim_kind in _FLOW_KINDS
                 else "judgment")
    if kind == "chart_conclusion":
        fact_kind = "derived"
    institution = raw.get("institution") or ""
    for value in (point.get("verified_quote") or point.get("quote") or {},):
        institution = institution or (snapshot.get("sources", {}).get(value.get("document_id")) or {}).get("institution") or ""
    doc = point.get("origin_document_id") or raw.get("origin_document_id") or raw.get("document_id") or (point.get("verified_quote") or point.get("quote") or {}).get("document_id") or raw.get("report_document_id") or ""
    vector = tuple(sorted(_value_identity(row) for row in (values or inputs)))
    number = raw.get("number") or {}
    if not vector and number:
        vector = _json({key: _number(number.get(key)) for key in ("old", "new", "difference", "unit", "year") if number.get(key) is not None})
    if not vector and kind == "forecast":
        vector = _json([[side, _number((raw.get(side) or {}).get("value")), (raw.get(side) or {}).get("unit") or ""] for side in ("old", "new")])
    if not vector and point.get("quantity"):
        vector = _json(point["quantity"])
    relation = ("derived:" + str(raw.get("key") or raw.get("id") or raw.get("title")) if derived
                else "revision" if fact_kind == "forecast" and raw.get("old") and raw.get("new")
                else "comparison" if values and len({(_value_identity(row)[1], _value_identity(row)[2]) for row in values}) > 1
                else str(claim.get("relation") or point.get("relation") or "observation"))
    return {"subject": str(subject), "metric": metric, "period": str(target_period or ""), "display_period": display_period, "endpoint": endpoint,
            "period_grain": grain, "fact_kind": fact_kind, "relation": relation, "vector": vector,
            "measure": str(raw.get("claim_measure") or claim.get("measure") or ""),
            "modality": str(claim.get("modality") or point.get("modality") or ""),
            "disclosure_side": str(raw.get("side") or "") if kind == "reported_disclosure" else "",
            "historical_support": raw.get("fact_type") == "historical_chart_support" or claim.get("fact_type") == "historical_chart_support"
                or raw.get("comparison_type") == "historical_source_comparison",
            "proof": _proof_identity(raw, snapshot), "institution": str(institution), "document_id": str(doc),
            "status": str(raw.get("status") or raw.get("category") or ""), "structured": bool(metric and (vector or claim))}


def _target(snapshot, items):
    financial = snapshot.get("financial_result") or snapshot.get("financial_analysis") or {}
    filings = [_period(row.get("filing_id")) for row in financial.get("reports", [])]
    filings = [(end, period) for end, period in filings if end]
    if filings:
        end, code = max(filings)
        return end, end[:4] + code
    financial_items = [item for item in items if item.get("module") in {"财报分析", "研报对比"} and item["meta"].get("fact_kind") in {"actual", "derived"}]
    periods = [(item["meta"].get("endpoint", ""), item["meta"].get("period", "")) for item in financial_items if item["meta"].get("endpoint")]
    return max(periods) if periods else ("", "当前选定研报对应期间")


def build_core_findings(snapshot, items):
    """Partition unique substantive rows without changing their saved status."""
    target_end, target_period = _target(snapshot, items)
    groups = OrderedDict()
    duplicates = []
    text_repetitions = []
    latest_reports = set((snapshot.get("analysis_spec") or {}).get("report_document_ids") or [])
    if snapshot.get("new_document_id"):
        latest_reports = {snapshot["new_document_id"]}
    # A dimension's exact arithmetic may also be saved as a broader pending
    # financial conclusion. Present one card with both boundaries; never let
    # the arithmetic label promote the pending economic interpretation.
    arithmetic = OrderedDict()
    for item in items:
        meta = item.get("meta") or {}
        if (item.get("module") in {"财报分析", "财务维度"} and meta.get("fact_kind") == "derived"
                and meta.get("vector") and meta.get("proof")):
            key = (meta.get("subject"), meta.get("endpoint"), item.get("title"), item.get("text"),
                   _json(meta.get("vector")), meta.get("proof"))
        else:
            key = ("unmerged", len(arithmetic))
        arithmetic.setdefault(key, []).append(item)
    items = []
    for matches in arithmetic.values():
        if len(matches) == 1:
            items.append(matches[0])
            continue
        primary = next((row for row in matches if row.get("category") not in _ACCEPTED), matches[0])
        states = list(dict.fromkeys(row.get("category") for row in matches if row.get("category")))
        scopes = list(dict.fromkeys(row.get("scope") for row in matches if row.get("scope")))
        explanation = "同一原格算术合并展示；原记录状态分别为" + "、".join(states) + "。计算成立不提升待核判断，原分类均保留。"
        items.append({**primary, "scope": "\n".join([explanation, *scopes]),
                      "semantic_states": states, "_related_refs": [row.get("ref") for row in matches if row.get("ref")],
                      "_merged_refs": [row.get("ref") for row in matches if row is not primary and row.get("ref")]})
    for item in items:
        meta = item.get("meta") or {}
        if item.get("module") in {"附注分析", "重要主题原文", "原格复核修订"}:
            # Keyword hits and revision receipts are not new company findings.
            continue
        if meta.get("structured") and meta.get("proof"):
            identity = (meta.get("subject"), meta.get("metric"), meta.get("period"), meta.get("fact_kind"), meta.get("relation"),
                        _json(meta.get("vector")), meta.get("measure"), meta.get("modality"),
                        (meta.get("proof"), item.get("text")) if not meta.get("vector") else "",
                        meta.get("institution") if meta.get("fact_kind") != "actual" else "",
                        item.get("category"))
        else:
            # Unknown semantics are never merged on a guessed metric or an
            # equal-looking number.  Exact text + exact evidence is safe.
            identity = (item.get("module"), item.get("title"), item.get("text"),
                        meta.get("period") or item.get("period"), item.get("category"),
                        meta.get("subject"), meta.get("document_id") if not meta.get("proof") else "",
                        _json(item.get("evidence")))
        if identity in groups:
            existing = groups[identity]
            if item.get("ref") and item["ref"] not in existing["related_refs"]:
                existing["related_refs"].append(item["ref"])
            if meta.get("proof"):
                fingerprint = hashlib.sha256(_json(meta["proof"]).encode()).hexdigest()
                if fingerprint not in existing["evidence_fingerprints"]:
                    existing["evidence_fingerprints"].append(fingerprint)
            corroborated = bool(meta.get("structured") and meta.get("proof") and meta.get("vector"))
            target = duplicates if corroborated else text_repetitions
            target.append({"ref": item.get("ref", ""), "primary_ref": existing.get("ref", ""),
                           "reason": ("主体、指标、期间、量度与数值一致；保留对应原始证据。" if corroborated else
                                      "同文记录合并展示；没有独立的数值与原格证明，不计作同事实重复记录。")})
            continue
        row = {key: value for key, value in item.items() if key != "meta"}
        fact_kind = meta.get("fact_kind") or "judgment"
        accepted = item.get("category") in _ACCEPTED
        if fact_kind == "legacy_observation":
            bucket = "legacy_observation" if item.get("category") == "原记录列示观察" else "unresolved"
        elif fact_kind == "disclosure":
            bucket = "reported_disclosure"
        elif meta.get("historical_support"):
            bucket = "historical" if accepted else "unresolved"
        elif (accepted and fact_kind == "actual" and meta.get("metric") == "liabilities_equity_total"
              and meta.get("endpoint") and meta["endpoint"] == target_end):
            bucket = "reconciliation"
        elif fact_kind == "derived":
            bucket = ("historical" if target_end and meta.get("endpoint") and meta["endpoint"] < target_end
                      else "derived") if accepted else "unresolved"
        elif not accepted:
            bucket = "unresolved"
        elif fact_kind == "forecast":
            bucket = "current_forecast" if not latest_reports or not meta.get("document_id") or meta.get("document_id") in latest_reports else "historical"
        elif fact_kind == "actual":
            bucket = ("unresolved" if not meta.get("endpoint") else "historical"
                      if target_end and meta["endpoint"] < target_end else "current_actual")
        else:
            bucket = "current_judgment"
        row.pop("_related_refs", None)
        row.pop("_merged_refs", None)
        row.update(related_refs=item.get("_related_refs") or ([item["ref"]] if item.get("ref") else []), fact_kind=fact_kind,
                   target_scope=bucket, metric=meta.get("metric") or "", subject=meta.get("subject") or "",
                   modality=meta.get("modality") or "",
                   disclosure_side=meta.get("disclosure_side") or "",
                   period=re.sub(r"^\d{6}-(20\d{2}(?:FY|H[12]|Q[1-4]|9M))$", r"\1", meta.get("display_period") or meta.get("period") or item.get("period") or "期间未记录"),
                   is_historical=bool(meta.get("historical_support") or target_end and meta.get("endpoint") and meta["endpoint"] < target_end),
                   evidence_fingerprints=[hashlib.sha256(_json(meta.get("proof")).encode()).hexdigest()] if meta.get("proof") else [],
                   identity=hashlib.sha256(_json(identity).encode()).hexdigest()[:20])
        groups[identity] = row
        for ref in item.get("_merged_refs") or []:
            duplicates.append({"ref": ref, "primary_ref": item.get("ref", ""),
                               "reason": "同一算术与原始证据合并成一个主项，分别保留计算状态和待核边界。"})
    values = list(groups.values())
    counts = Counter(row["target_scope"] for row in values)
    labels = ("current_actual", "current_forecast", "current_judgment", "historical", "derived", "unresolved",
              "reconciliation", "legacy_observation", "reported_disclosure")
    result = {key: counts[key] for key in labels}
    result.update(core_total=counts["current_actual"] + counts["current_forecast"],
                  duplicate_corroborations=len(duplicates), text_repetitions=len(text_repetitions), target_period=target_period,
                  scope="独立当期核心发现仅计已核实的当期实际事实与已确认的研报预测修订；派生关系、勾稽对照、历史观察、原文披露、同事实重复记录及待核判断分列。预测修订不代表业绩已实现；去重不提升原核验状态。")
    return {"items": values, "counts": result, "duplicates": duplicates, "text_repetitions": text_repetitions}
