"""Source-qualified facts shared by financial, chart and research readers.

These are proofs of listed amounts or explicitly limited arithmetic, never proofs
of causes, forecast realizability, or a semantic change between research reports.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

VERSION = "fact-registry-v1"
_METRICS = {"营业收入": "revenue", "营业总收入": "total_revenue", "归母净利润": "parent_profit",
    "归母利润": "parent_profit", "扣非归母净利润": "parent_profit_ex_nonrecurring",
    "经营性现金流量净额": "operating_cash_flow", "经营活动产生的现金流量净额": "operating_cash_flow",
    "毛利率": "gross_margin", "归母净利率": "parent_net_margin"}


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _period(value):
    if isinstance(value, dict):
        start, end, kind = value.get("start", ""), value.get("end", ""), value.get("kind")
        year = start[:4]
        if len(year) != 4 or end[:4] != year:
            return None
        if start == end and re.fullmatch(r"20\d{2}-\d{2}-\d{2}", start):
            return start
        if start.endswith("01-01") and end.endswith("12-31"):
            return year + "FY"
        if start.endswith("01-01") and end.endswith("09-30"):
            return year + "9M"
        if start.endswith("01-01") and end.endswith("06-30"):
            return year + "H1"
        if start.endswith("01-01") and end.endswith("03-31"):
            return year + "Q1"
        if kind == "quarterly":
            return year + {"06-30": "Q2", "09-30": "Q3", "12-31": "Q4"}.get(end[5:], "?")
        return None
    text = str(value or "").upper().replace("全年", "FY").replace("年", "")
    if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", text):
        return text
    if re.fullmatch(r"20\d{2}", text):
        return text + "FY"
    return text.replace("Q1-Q3", "9M") if re.fullmatch(r"20\d{2}(?:FY|Q[1-4]|H[12]|9M|Q1-Q3)", text) else None


def build_fact_registry(snapshot, documents):
    facts = {}
    bundle = snapshot.get("financial_analysis", {})

    def add(value, source, *, metric=None, period=None, amount=None, unit="CNY", formula=None, pieces=None, scope=None):
        document = documents.get(source.get("filing_document_id") or source.get("document_id"))
        if document is None or document.sha256 != source.get("pdf_sha256"):
            return
        if (value.get("pdf_sha256") and value["pdf_sha256"] != source["pdf_sha256"]
                or value.get("currency") and value["currency"] != "CNY"):
            return
        source_versions = {document.sha256}
        def versions(item):
            if isinstance(item, dict):
                if item.get("pdf_sha256"):
                    source_versions.add(item["pdf_sha256"])
                for nested in item.values():
                    versions(nested)
            elif isinstance(item, list):
                for nested in item:
                    versions(nested)
        if formula:
            versions(source.get("source_values", []))
        source_documents = [d for sha in sorted(source_versions) for d in documents.values() if d.sha256 == sha]
        if (source_versions != {d.sha256 for d in source_documents}
                or any(d.meta.company != document.meta.company or d.meta.date_conflict for d in source_documents)):
            return
        numeric = amount if amount is not None else value.get("amount_cny")
        try:
            if not Decimal(str(numeric)).is_finite():
                return
        except (InvalidOperation, ValueError):
            return
        target = period or _period(value.get("interval") or value.get("period"))
        if not target:
            return
        key = {"company": document.meta.company, "metric": metric or value.get("metric"), "period": target,
            "scope": scope or value.get("scope"), "unit": unit, "adjustment": value.get("adjustment", "listed_difference_not_economic_adjustment"),
            "nature": "actual", "pdf_sha256": source["pdf_sha256"], "source_versions": sorted(source_versions),
            "derivation_formula": formula}
        if not key["scope"] or not key["metric"]:
            return
        research_id = source.get("report_document_id") or source.get("chart_source", {}).get("document_id")
        eligible = list(source.get("available_before", []))
        if research_id:
            eligible.append(research_id)
        eligible = sorted({rid for rid in eligible if rid in documents and documents[rid].meta.company == document.meta.company
            and documents[rid].meta.published_at is not None and all(d.meta.published_at is not None
                and d.meta.published_at < documents[rid].meta.published_at for d in source_documents)})
        fact = {"key": key, "value": str(numeric), "document_id": document.id,
            "source_pieces": copy.deepcopy(pieces if pieces is not None else value.get("evidence", [])),
            "source_row": copy.deepcopy(value.get("row")), "available_before": eligible,
            "proof_kind": "derived_listed_arithmetic" if formula else "native_bound_value",
            "scope_note": "仅核对同公司、期间、指标、单位、范围、调整标记与来源的列示事实；经济可比性和原因独立评估。"}
        if value.get("word_proof"):
            fact.update(proof_kind="source_bound_word_value", word_proof=copy.deepcopy(value["word_proof"]))
        identity = _digest({"key": key, "value": fact["value"], "row": fact["source_row"], "pieces": fact["source_pieces"]})
        fact["id"] = "fact-" + identity[:24]
        if fact["id"] in facts:
            facts[fact["id"]]["available_before"] = sorted(set(facts[fact["id"]]["available_before"]) | set(eligible))
        else:
            facts[fact["id"]] = fact

    for report in [*bundle.get("reports", []), *bundle.get("supplemental_reports", [])]:
        for comparison in report.get("analysis", {}).get("comparisons", []):
            for side in ("prior", "current"):
                if comparison.get(side):
                    add(comparison[side], report)
        for value in report.get("extended", {}).get("values", []):
            add(value, report)
        dimensions = report.get("analysis", {}).get("dimensions") or {}
        if dimensions.get("pdf_sha256") == report.get("pdf_sha256"):
            from .financial_dimensions import DimensionValue
            for raw in dimensions.get("values", []):
                value = DimensionValue.model_validate(raw).model_dump(mode="json")
                value["interval"] = {"start": value["start"], "end": value["end"]}
                add(value, report)
            for item in dimensions.get("dimensions", []):
                if item.get("status") != "calculated" or item.get("result") is None:
                    continue
                # Reference day counts/stock-flow ratios are not interchangeable with reported metrics.
                add(item, report, metric=item["key"], period=dimensions["filing_id"].split("-")[-1],
                    amount=item["result"], unit=item["unit"], formula=item["substituted_formula"],
                    pieces=[p for v in item.get("inputs", []) for p in v.get("evidence", [])],
                    scope="consolidated_dimension_reference")
    for row in snapshot.get("chart_review", {}).get("chart_conclusions", []):
        if row.get("status") != "calculated" or not row.get("calculations"):
            continue
        for value in row.get("values", []):
            if value.get("unit") not in {"%", "CNY"} or not value.get("period") or "value" not in value:
                continue
            side = "current" if value["period"] == row.get("current_period") else "prior"
            formula = [c.get(side) for c in row["calculations"] if c.get(side)]
            if not formula:
                continue
            pieces = row.get("source_pieces", []) or [p for v in row.get("source_values", []) for p in v.get("evidence", [])]
            add(value, row, metric=row["metric"], period=_period(value["period"]), amount=value["value"],
                unit=value["unit"], formula=formula, pieces=pieces,
                scope="consolidated_derived_listed" if "cross_filing" in row.get("proof_kind", "")
                    or "cross_filing" in row.get("comparison_type", "") else "consolidated_listed_ratio")
    ordered = sorted(facts.values(), key=lambda f: f["id"])
    return {"schema_version": VERSION, "facts": ordered, "digest": _digest(ordered),
        "scope": "同一事实可由不同模块引用；注册不增加独立结论数，不把本期水平扩展为同比、原因、预测或投资判断。"}


def _reported_value(point):
    claim = point.get("claim", {})
    raw = claim.get("raw_metric") or claim.get("metric")
    text = (point.get("verified_quote") or point.get("quote") or {}).get("text", "")
    if not raw or raw not in text or claim.get("measure") not in {"amount", "ratio"}:
        return None
    tail = text.split(raw, 1)[1].split("。", 1)[0]
    if claim["measure"] == "amount":
        match = re.match(r"\s*(?:为|达|达到|实现|约|至)?\s*([-+]?\d+(?:\.\d+)?)\s*(亿元|亿|万元|元)", tail)
        if not match:
            return None
        return match[1], {"亿元": Decimal(100000000), "亿": Decimal(100000000), "万元": Decimal(10000), "元": Decimal(1)}[match[2]], "CNY"
    # A change percentage is never substituted for the ending level.
    match = re.search(r"(?:至|为|达到)\s*([-+]?\d+(?:\.\d+)?)\s*%", tail)
    if not match:
        match = re.match(r"\s*([-+]?\d+(?:\.\d+)?)\s*%", tail)
    return (match[1], Decimal(1), "%") if match else None


def attach_fact_checks(snapshot, documents):
    registry = build_fact_registry(snapshot, documents)
    snapshot["fact_registry"] = registry
    for finding in snapshot.get("findings", []):
        checks = []
        for side in ("old", "new"):
            point = finding.get(side)
            if not point:
                continue
            claim = point.get("claim", {})
            reported = _reported_value(point)
            if claim.get("kind") != "fact" or claim.get("subject") != "公司整体" or not reported:
                continue
            raw = claim.get("raw_metric") or claim.get("metric")
            alias = raw == "营收"
            metrics = {"revenue", "total_revenue"} if alias else {_METRICS.get(raw)}
            display, scale, unit = reported
            target = _period(claim.get("period"))
            report_id = (point.get("verified_quote") or point.get("quote") or {}).get("document_id")
            if report_id not in documents:
                continue
            quote = (point.get("verified_quote") or point.get("quote") or {}).get("text", "")
            adjustment = ("restated" if "重述" in quote else "adjusted" if "调整后" in quote
                else "unadjusted" if "调整前" in quote else "not_stated")
            candidates = [f for f in registry["facts"] if f["key"]["company"] == documents[report_id].meta.company
                and f["key"]["metric"] in metrics and f["key"]["period"] == target
                and f["key"]["unit"] == unit and report_id in f["available_before"]
                and (f["proof_kind"] == "derived_listed_arithmetic" or f["key"]["adjustment"] == adjustment)
                and f["key"]["scope"] in {"consolidated", "consolidated_derived_listed", "consolidated_listed_ratio"}]
            quantum = Decimal(1).scaleb(-len(display.partition(".")[2]))
            matches = [f for f in candidates if (Decimal(f["value"]) / scale).quantize(quantum, rounding=ROUND_HALF_UP) == Decimal(display)]
            # Opposing values from different versions/ranges remain unresolved.
            if len({(f["key"]["metric"], f["key"]["scope"], f["key"]["adjustment"], f["value"])
                    for f in candidates}) > len({(f["key"]["metric"], f["key"]["scope"], f["key"]["adjustment"], f["value"])
                    for f in matches}):
                continue
            if not matches:
                continue
            remaining = []
            if re.search(r"同比|环比|[+/][-+]?\d+(?:\.\d+)?%|pct", quote):
                remaining.append("该原句中的同比、环比或百分点变化未由本期水平证明")
            if re.search(r"因|受|拖累|带动|主要系|得益于", quote):
                remaining.append("该原句中的经营因果解释仍需独立证据")
            if alias:
                remaining.append("研报原词‘营收’与会计收入范围的语义等价性未单独证明；仅复用唯一匹配列示金额")
            check = {"side": side, "status": "numeric_level_supported" if alias else "level_supported",
                "fact_ids": [f["id"] for f in matches], "reported_display": display, "display_scale": str(scale),
                "reported_unit": unit, "period": target, "metric": raw,
                "conclusion": f"原文{target}{raw}{display}{'亿元' if scale == 100000000 else unit}已与既有原格/公式按显示精度核对。",
                "unproven_components": remaining, "rounding": "ROUND_HALF_UP at original displayed decimals",
                "scope": "仅核对本期数字水平，不证明两份研报之间发生变化。"}
            checks.append(check)
            for assessment in finding.get("evidence", []):
                if assessment.get("side") != side:
                    continue
                if "model_assessment" not in assessment:
                    assessment["model_assessment"] = {k: copy.deepcopy(v) for k, v in assessment.items()
                        if k not in {"model_assessment", "fact_reuse"}}
                assessment["fact_reuse"] = copy.deepcopy(check)
                if not alias:
                    assessment.update(status="supports", evaluated_as="历史事实（仅本期数字水平）",
                        explanation=check["conclusion"] + "同比、原因和比较变化另列。",
                        follow_up=remaining)
                else:
                    assessment["follow_up"] = remaining
                    assessment["explanation"] = "已复用原格核对列示金额；仅剩营收口径与其他子判断，毋须重复查找同一金额。"
        finding["fact_checks"] = checks
    return registry


def verify_fact_registry(snapshot, documents):
    if snapshot.get("fact_registry") != build_fact_registry(snapshot, documents):
        raise ValueError("统一事实注册与财务/图表证明不一致")
    original = {f["id"]: copy.deepcopy(f.get("fact_checks", [])) for f in snapshot.get("findings", [])}
    copied = copy.deepcopy(snapshot)
    attach_fact_checks(copied, documents)
    if original != {f["id"]: f.get("fact_checks", []) for f in copied.get("findings", [])}:
        raise ValueError("研报数字水平复用记录与统一事实不一致")
