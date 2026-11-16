"""Read-only editorial projection of saved research results.

The brief selects complete saved conclusions, never changes classifications,
and keeps exact qualifiers, dates, institutions and evidence relationships.
Low-information working notes remain available in the complete result.
"""
from __future__ import annotations

import ast
import re
from collections import Counter, OrderedDict
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

from .evidence_display import format_claim, format_evidence, format_formula, format_period

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_GENERIC = re.compile(
    r"^(?:(?:本项|该项|当前|暂时|目前|仍|尚|需|需要|请|应|须|有待|尚待|无法|未能|未|缺少|缺乏|没有|待|进一步|结合|以|详见|已保存).{0,95}"
    r"(?:核查|核验|核对|确认|判断|验证|补充|原文|上下文|附注|证据|资料|底稿|定位|范围|节选|分析|比较)[。；！!]?|"
    r"(?:证据不足|原文待核|未形成结论|口径待核|资料不足|暂无可比数据|无可用数据|待人工核验)[。；！!]?)$"
)
_SUBSTANTIVE = re.compile(r"\d|增长|下降|提升|改善|恶化|回落|收缩|扩张|上调|下调|维持|分红|回购|目标价|评级|减值|担保|诉讼|关联交易|持续经营|亏损|转盈|承压|背离|一致|冲突|分歧")
_CATEGORY_LABELS = {
    "verified_fact": "已核实财务关系", "confirmed_change": "已确认变化",
    "possible": "可能判断／待核", "needs_evidence": "证据待补", "insufficient": "证据不足",
    "consistent": "共同认识", "consensus": "共同认识", "disagreement": "机构分歧",
    "conflict": "机构分歧", "not_comparable": "口径不一", "unique_view": "独家观点",
}
_PRIORITIES = {"有冲突": 10, "机构分歧": 10, "已确认变化": 8, "已核实事实": 7,
               "已核实财务关系": 7, "共同认识": 7, "一致": 6, "独家观点": 5,
               "机构共同认识": 7, "独家关注": 5, "可能变化／待核": 3,
               "可能判断／待核": 3, "未变化对照": 2, "研报原文披露": 7,
               "原记录列示观察": 5}


def natural_text(value, *, source_quote=False):
    """Translate only documented display terms; literal source quotes stay intact.

    A replacement glyph is reported explicitly rather than silently repaired.
    Structured values are rendered through the existing evidence dictionary,
    never with Python braces or internal object identifiers.
    """
    if value is None:
        return ""
    if isinstance(value, (Mapping, list, tuple)):
        return format_claim(value)
    raw = str(value)
    if source_quote:
        return raw
    text = _CONTROL.sub("", _ANSI.sub("", raw)).strip()
    if text.startswith(("{", "[")) and text.endswith(("}", "]")):
        try:
            parsed = ast.literal_eval(text)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            parsed = None
        if isinstance(parsed, (dict, list, tuple)):
            return format_claim(parsed)
    text = re.sub(r"(?<![A-Za-z0-9_])current_interest_bearing_debt(?![A-Za-z0-9_])", "一年内到期的有息债务", text)
    text = re.sub(r"(?<![A-Za-z0-9_])purchases(?![A-Za-z0-9_])", "采购额", text)
    positions = {"begin": "期初", "end": "期末", "current": "本期", "prior": "上期", "flow": "本期累计"}
    text = re.sub(r"([A-Za-z_][A-Za-z_0-9]*):(begin|end|current|prior|flow)\b",
                  lambda match: positions[match[2]] + format_formula(match[1]), text)
    text = format_formula(text)
    # Python's Unicode word boundary treats Chinese characters as letters, so
    # a stored phrase such as “列示cash由” needs an ASCII identifier boundary.
    text = re.sub(r"(?<![A-Za-z0-9_])[A-Za-z_][A-Za-z_0-9]*(?![A-Za-z0-9_])",
                  lambda match: format_formula(match[0]), text)
    # Saved gap keys use a metric followed by the observation position.  They
    # are presentation labels, never literal source quotations.
    text = re.sub(r"([\u4e00-\u9fff]+):(begin|end|current|prior)\b",
                  lambda match: positions[match[2]] + match[1], text)
    text = re.sub(r"([\u4e00-\u9fff]+):截止日", lambda match: "期末" + match[1], text)
    text = re.sub(r"([\u4e00-\u9fff]+):flow\b", lambda match: "本期累计" + match[1], text)
    def plain_amount(match):
        try:
            amount = Decimal(match[0])
            if abs(amount.adjusted()) > 24:
                return match[0]
            return format(amount, ",f")
        except InvalidOperation:
            return match[0]
    text = re.sub(r"(?<![A-Za-z0-9_.-])[+-]?\d+(?:\.\d+)?[Ee][+-]?\d+(?![A-Za-z0-9_.-])", plain_amount, text)
    text = re.sub(r"(?<![A-Za-z0-9])\d{4}(?:FY|9M|Q[1-4]|H[12])(?![A-Za-z0-9])", lambda match: format_period(match[0]), text)
    return text.replace("\ufffd", "〔无法识别字符〕")


def verified_fact_statement(finding):
    """Name the supported claim, never certify its whole mixed source paragraph.

    A claim about one ratio may have been extracted from a paragraph containing
    other figures, forecasts or causes.  The existing assessment is the only
    supported presentation scope; source prose remains available verbatim.
    """
    point = finding.get("new") or finding.get("viewpoint") or finding
    claim = point.get("claim") or {}
    metric = natural_text(claim.get("metric") or point.get("topic") or "本项指标")
    period = natural_text(claim.get("period") or "期间未明确")
    checks = [item for item in finding.get("evidence") or [] if isinstance(item, Mapping)
              and item.get("status") in {"supports", "supported", "verified", "matched"}
              and item.get("side", "new") in {"new", None}]
    explanations = list(dict.fromkeys(natural_text(item.get("explanation") or item.get("conclusion")) for item in checks))
    explanations = [value for value in explanations if value]
    prefix = "已核范围：" + metric + "（" + period + "）。"
    note = " ".join(explanations) if explanations else "已有记录未单列可展示的分项核验说明，请查完整核验底稿。"
    boundary = "本分类仅指上述指标与期间；研报原句中的其他数字、预测和原因不随之获得核实。"
    return {"text": prefix + note + " " + boundary, "scope": boundary,
            "metric": metric, "period": period, "assessment_count": len(checks)}


def _numeric_conflict_inputs(snapshot):
    """Presentation inputs remain separate from model findings."""
    from .literal_income_review import POLICY, POLICY_FIELD, REVIEW_FIELD
    review = snapshot.get(REVIEW_FIELD) or {}
    if snapshot.get(POLICY_FIELD) == POLICY and review.get("schema_version") == POLICY:
        sources = {row.get("document_id"): row for row in review.get("sources", [])}
        for observation in review.get("observations", []):
            quote = observation.get("quote") or {}
            source = sources.get(quote.get("document_id")) or {}
            checks = observation.get("checks") or []
            if (observation.get("origin") != "source_literal_numeric_check" or observation.get("source_identity")
                    or quote.get("source_sha256") != source.get("sha256")
                    or quote.get("text_sha256") != source.get("text_sha256")
                    or not observation.get("period_binding")
                    or any(check.get("period_binding") != observation["period_binding"] for check in checks)):
                continue
            yield {"point": {"verified_quote": quote}, "checks": checks,
                "raw_metric": observation.get("raw_metric"), "identity_blocked": False,
                "literal": True, "observation_id": observation.get("id")}
    for finding in snapshot.get("findings") or []:
        if finding.get("review_status") == "pending":
            continue
        identity = finding.get("source_identity") or {}
        for side in ("old", "new"):
            if not finding.get(side):
                continue
            point = finding[side]
            blocked = (identity.get("sides", {}).get(side) or identity and not identity.get("sides")
                or any(row.get("side") == side and row.get("source_identity_restriction")
                       for row in finding.get("evidence") or []))
            yield {"point": point, "checks": [row for row in finding.get("shared_fact_checks") or [] if row.get("side") == side],
                "raw_metric": (point.get("claim") or {}).get("raw_metric"), "identity_blocked": bool(blocked),
                "literal": False}


def shared_numeric_conflict_rows(snapshot):
    """Expose only source-bound numerical conflicts, never a whole-page verdict."""
    ledger = snapshot.get("shared_fact_ledger") or {}
    if ledger.get("rules_version") != "shared-evidence-rules-v3":
        return []
    facts = {row["id"]: row for row in ledger.get("facts", [])}
    source_ids = set(snapshot.get("source_ids") or [])
    rows, seen, literal_keys = [], set(), set()
    for record in _numeric_conflict_inputs(snapshot):
        for check in record["checks"]:
            if check.get("status") != "conflict" or check.get("component") not in {"numeric_level", "year_on_year"}:
                continue
            side = check.get("side")
            point = record["point"]
            quote = point.get("verified_quote") or {}
            if record["identity_blocked"] or quote.get("document_id") not in source_ids:
                continue
            bindings = check.get("source_bindings") or []
            identifiers = set(check.get("fact_ids") or [])
            if not bindings or identifiers != {row.get("fact_id") for row in bindings}:
                continue
            valid = True
            for binding in bindings:
                fact = facts.get(binding.get("fact_id")) or {}
                proof = fact.get("income_component_proof") or {}
                row_quote = binding.get("row_quote") or {}
                if (not proof or binding.get("document_id") not in source_ids
                        or binding.get("value_cny") != fact.get("value")
                        or fact.get("key", {}).get("metric") != check.get("metric")
                        or row_quote != proof.get("row_quote") or binding.get("scope_quote") != proof.get("scope_quote")
                        or row_quote.get("document_id") != fact.get("document_id")
                        or row_quote.get("source_sha256") != fact.get("key", {}).get("pdf_sha256")):
                    valid = False
                    break
            key = (side, check.get("metric"), check.get("period"), check.get("component"),
                   check.get("reported_display"), tuple(sorted(identifiers)), quote.get("document_id"))
            value_quote = check.get("value_binding_quote") or next((row.get("value_binding_quote") or {}
                for row in record["checks"] if row.get("component") == "numeric_level"), {})
            literal_key = (quote.get("document_id"), check.get("metric"), check.get("period"), check.get("component"),
                           check.get("reported_display"), tuple(sorted(identifiers)), value_quote.get("start"), value_quote.get("end"))
            if not valid or key in seen or not record["literal"] and literal_key in literal_keys:
                continue
            seen.add(key)
            if record["literal"]:
                literal_keys.add(literal_key)
            raw = record["raw_metric"] or "所列指标"
            component = "同比" if check["component"] == "year_on_year" else "金额"
            primary = check.get("conclusion") or "所列数字与同口径原格不符。"
            matched_level = next((row for row in record["checks"]
                if row.get("side") == side and row.get("metric") == check["metric"]
                and row.get("period") == check.get("period") and row.get("component") == "numeric_level"
                and row.get("status") == "supported"), None)
            if component == "同比" and matched_level:
                unit = {"100000000": "亿元", "1000000": "百万元", "10000": "万元", "1": "元"}.get(
                    matched_level.get("display_scale"), "（按原句单位）")
                primary += f" 同句金额{matched_level['reported_display']}{unit}与原格一致；冲突仅针对同比数字。"
            limitations = list(dict.fromkeys(check.get("unproven_components") or []))
            scope = "只核验本指标、本期间及所列数字；不将整段研报、经营原因或其他观点一并判为错误。"
            if limitations:
                scope += " 未决范围：" + "；".join(limitations) + "。"
            if check.get("rounding_policy"):
                scope += " " + check["rounding_policy"]
            if check.get("formula"):
                scope += " 公式：" + check["formula"] + "。"
            originals = [quote, *[binding["row_quote"] for binding in bindings],
                         *[binding["scope_quote"] for binding in bindings]]
            context = check.get("period_binding") or {}
            if context.get("method") == "same_page_current_report_event_and_title":
                anchors = [context.get(key) for key in ("title_quote", "event_quote", "report_issuer_code_quote",
                    "financial_issuer_quote", "financial_code_quote", "legal_alias_quote")]
                originals.extend(anchor for anchor in anchors if anchor)
                scope += " 期间依据（同页原文）：" + "；".join(
                    context[key]["text"] for key in ("title_quote", "event_quote"))
                scope += " 仅将同句‘报告期’绑定至上述期间，不扩展核实范围。"
            if record["literal"]:
                scope = "来源原句的独立规则核对，不是模型新增观点或独立经营变化。 " + scope
            rows.append({"title": ("原文数字交叉核对：" if record["literal"] else "") + raw + component,
                "period": check.get("period"), "primary": primary,
                "conclusion": primary + "\n" + scope + "\n研报原句（仅核验所列数字）：" + quote.get("text", ""),
                "scope": scope, "proof": {"metric": check["metric"], "period": check.get("period"),
                    "status": "conflict", "quotes": originals, "formula": check.get("formula", ""),
                    **({"origin": "source_literal_numeric_check", "observation_id": record["observation_id"]}
                       if record["literal"] else {})}})
    return rows


def _saved_text(row):
    """Use a whole stored conclusion/line, without cutting a sentence to fit."""
    value = row.get("_primary_text") or row.get("display_conclusion") or row.get("conclusion") or row.get("结论与原文") or ""
    value = natural_text(value, source_quote=bool(row.get("_primary_verbatim")))
    # Source paragraphs following the saved conclusion remain in the detailed
    # result. A long first line is not cut into an apparently definitive claim.
    first = value.split("\n", 1)[0].strip()
    return first if len(first) <= 650 else ""


def _working_note(text):
    if not text:
        return True
    if re.match(r"^(?:全文检索已完成|这是不同观察期间的事实更新|数值比较未成立|未能形成同口径|本次仅识别)", text):
        # These are processing/comparability statements, not findings about a
        # company's performance. Quantified observations stay in full rows.
        return True
    if _GENERIC.fullmatch(text):
        # A concrete amount, interval or explicitly stated development must not
        # be hidden simply because the sentence also asks for verification.
        return not _SUBSTANTIVE.search(text)
    return False


def _row_view(row):
    category = row.get("category") or row.get("结论分类") or "待核"
    category = _CATEGORY_LABELS.get(category, natural_text(category))
    evidence = row.get("evidence_refs") or row.get("证据定位") or row.get("evidence") or row.get("citations") or []
    if isinstance(evidence, str):
        evidence = list(dict.fromkeys(line.strip() for line in evidence.splitlines() if line.strip()))
    return {
        "ref": str(row.get("ref") or row.get("id") or ""),
        "highlight_identity": str(row.get("_highlight_identity") or ""),
        "metric": str((row.get("_fact") or {}).get("metric") or row.get("metric") or ""),
        "fact_status": str((row.get("_fact") or {}).get("status") or ""),
        "modality": str((row.get("_fact") or {}).get("modality") or row.get("modality") or ""),
        "disclosure_side": str((row.get("_fact") or {}).get("disclosure_side") or row.get("disclosure_side") or ""),
        "title": natural_text(row.get("topic") or row.get("title") or row.get("主题") or "分析结论"),
        "text": _saved_text(row), "category": category,
        "period": natural_text(row.get("period") or row.get("期间") or ""),
        "module": natural_text(row.get("module") or row.get("模块") or "分析结果"),
        "scope": "\n".join(dict.fromkeys(natural_text(row.get("scope") or row.get("适用范围与缺口") or "").splitlines())),
        "evidence": evidence,
    }


def select_disclosure_highlights(items, *, limit=2):
    """Spread bounded disclosure cards across themes, preserving each period."""
    def family(item):
        metric, title = item.get("metric", ""), item.get("title", "")
        if metric == "buyback_budget" or "回购" in title:
            return "buybacks"
        if metric.startswith("dividend_") or "分红" in title or "股东回报" in title:
            return "dividends"
        if metric == "investment_rating":
            return "rating"
        return metric or title

    def priority(item):
        planned = item.get("modality") in {"proposed", "planned_or_forecast"}
        match = re.search(r"20\d{2}", item.get("period") or "")
        metric = item.get("metric")
        return (item.get("disclosure_side") == "old", not planned, not bool(match),
                0 if metric == "dividend_payout_ratio" else 1,
                int(match[0]) if match else 9999)

    ordered = sorted(items, key=priority)
    selected = []
    for theme in ("dividends", "buybacks", "rating"):
        item = next((row for row in ordered if family(row) == theme), None)
        if item is not None and len(selected) < limit:
            selected.append(item)
    used = {family(row) for row in selected}
    for item in ordered:
        if len(selected) >= limit:
            break
        if family(item) not in used:
            selected.append(item)
            used.add(family(item))
    return selected


def _identity(row):
    # The complete text/evidence is part of identity. Similar numbers across
    # institutions or periods must never be conflated as the same fact.
    import json
    return tuple(str(row.get(key) or "") for key in ("模块", "module", "结论分类", "category", "主题", "topic", "title", "period", "期间", "结论与原文", "conclusion", "scope", "适用范围与缺口", "institution", "机构", "document_id", "source_sha256")) + (
        json.dumps(row.get("证据定位") or row.get("evidence_refs") or row.get("evidence") or row.get("citations") or [], ensure_ascii=False, sort_keys=True, default=str),
        json.dumps(row.get("_fact") or {}, ensure_ascii=False, sort_keys=True, default=str))


def _complete_items(values):
    return [value for value in values if isinstance(value, Mapping)] if isinstance(values, list) else []


def institution_comparison_priority(item):
    """Prefer saved substantive disagreements, keeping each target period."""
    order = {"机构分歧": 0, "机构共同认识": 1, "独家关注": 2, "口径或时点待对齐": 3}
    period = re.search(r"20\d{2}", str(item.get("period") or ""))
    return (order.get(item.get("category"), 4), int(period[0]) if period else 9999)


def research_comparison_overview(snapshot):
    """Count located saved comparisons, never convert them into actual facts."""
    synthesis = snapshot.get("research_synthesis") or {}
    mode = (snapshot.get("analysis_spec") or {}).get("mode") or snapshot.get("mode")
    if mode != "research" or synthesis.get("mode") != "cross_institution":
        return []
    overview = []
    for key, label in (("consensus", "机构共识"), ("disagreements", "原文列示分歧"),
                       ("not_comparable", "口径待对齐"), ("unique_views", "独家关注")):
        identities = set()
        for row in _complete_items(synthesis.get(key)):
            located = []
            for observation in _complete_items(row.get("observations") or row.get("sources")):
                quote = observation.get("quote") or {}
                if isinstance(quote, Mapping) and quote.get("document_id") and quote.get("text") and observation.get("institution"):
                    located.append((observation["institution"], str(quote.get("document_id")),
                        str(quote.get("page", quote.get("physical_page", ""))), str(quote.get("start", "")),
                        str(quote.get("end", "")), str(quote["text"])))
            if not row.get("conclusion") or len({item[0] for item in located}) < (1 if key == "unique_views" else 2):
                continue
            identities.add((str(row.get("metric") or row.get("title") or ""), str(row.get("period") or ""),
                str(row.get("nature") or ""), str(row.get("conclusion")), tuple(sorted(set(located)))))
        overview.append({"label": label, "count": len(identities)})
    return overview


RESEARCH_COMPARISON_SCOPE = ("统计所选研报中有原文定位的机构观点对照；共识仅表示材料表述一致，"
    "原文列示分歧不代表某家预测正确或实际业绩已实现。不同目标期间分别列示，同文重复不重复计数；"
    "评级体系、币种、期限或量度未对齐的条目另列，缺少原文的必检项保留在缺口与附录。")


def financial_binding_quality(snapshot):
    """Project explicit preparation gaps without changing a saved task status."""
    reports = (snapshot.get("financial_result") or {}).get("reports") or []
    unbound = [row for row in reports if (row.get("coverage") or {}).get("bound_values") == 0
               or (row.get("source_binding") or {}).get("status") == "failed"]
    incomplete = [row for row in reports if (row.get("source_binding") or {}).get("status") == "partial"]
    if reports and len(unbound) == len(reports):
        return {"label": "原格取证未完成", "notice": "财报原件已保存，但关键财务原格尚未绑定；当前不能形成有效财务分析。附注线索和待补条目不等于研究结论，请重新分析或补充证据。"}
    if unbound or incomplete:
        return {"label": "部分财报取证未完成", "notice": f"所选财报中有 {len(unbound)} 份尚未绑定财务原格、{len(incomplete)} 份关键主表取证不完整，其余已完成结果保留；未完成范围不能视为通过。"}
    return {"label": "", "notice": ""}


def _evidence_working_note(row, view):
    """Distinguish an unavailable input or note lead from an economic finding."""
    meta = row.get("_fact") or {}
    if view["module"] == "机构观点综合" and not view["evidence"]:
        return True
    if view["module"] == "重要主题":
        return (meta.get("status") in {"not_mentioned", "identified_unpaired"}
                or view["category"] in {"未见明确原文", "已识别未配对"})
    if view["module"] == "附注分析":
        return view["category"] not in {"原文披露不利事项", "原文事项陈述"}
    return (view["module"] in {"财报分析", "财务维度"}
            and meta.get("status") in {"needs_evidence", "not_comparable"})


def _capability_sections(snapshot):
    meaning = []
    financial = snapshot.get("financial_interpretation") or {}
    for row in _complete_items(financial.get("conclusions")):
        if not row.get("business_meaning"):
            continue
        item = _row_view(row)
        if row.get("category") == "conflict" or row.get("status") == "conflict":
            item["category"] = "有冲突"
        elif row.get("status") == "rounded":
            item["category"] = "披露精度容差内一致"
        # Full saved financial inference, not a new causal/valuation claim.
        item["text"] = natural_text(row.get("conclusion")) + "\n经营含义：" + natural_text(row["business_meaning"])
        item["evidence"] = [format_evidence(snapshot, value) or natural_text(value)
                            for value in row.get("evidence", [])]
        meaning.append(item)
    synthesis = snapshot.get("research_synthesis") or {}
    groups = []
    comprehensive = []
    for row in _complete_items((snapshot.get("comprehensive_interpretation") or {}).get("conclusions")):
        item = _row_view(row)
        if row.get("category") == "verified_fact":
            item["category"] = "已核实综合判断"
        if row.get("business_meaning"):
            item["text"] = natural_text(row.get("conclusion")) + "\n经营含义：" + natural_text(row["business_meaning"])
        item["evidence"] = [format_evidence(snapshot, value) or natural_text(value)
                            for value in row.get("evidence", [])]
        item["follow_up"] = [natural_text(value) for value in row.get("verification_variables", [])]
        comprehensive.append(item)
    if comprehensive:
        groups.append({"title": "综合判断与证据边界", "items": comprehensive})
    for key, title in (("consensus", "共同认识"), ("disagreements", "机构分歧"),
                       ("not_comparable", "口径不一 暂不直接比较"), ("unique_views", "独家观点")):
        if synthesis.get("mode") in {"single", "temporal_comparison"}:
            continue
        values = []
        for row in _complete_items(synthesis.get(key)):
            item = _row_view(row)
            item["category"] = {"consensus": "共同认识", "disagreements": "机构分歧",
                                 "not_comparable": "口径不一", "unique_views": "独家观点"}[key]
            institutions = list(dict.fromkeys(str(value) for value in row.get("institutions", []) if value))
            if institutions:
                item["scope"] = "涉及机构：" + "、".join(institutions) + ("；" + item["scope"] if item["scope"] else "")
            item["evidence"] = []
            item["perspectives"] = []
            for observation in _complete_items(row.get("observations")):
                quote = observation.get("quote") or {}
                location = format_evidence(snapshot, quote)
                if location and location not in item["evidence"]:
                    item["evidence"].append(location)
                item["perspectives"].append({"institution": natural_text(observation.get("institution") or "机构未注明"),
                    "published_at": str(observation.get("published_at") or ""),
                    "statement": natural_text(observation.get("statement"), source_quote=True),
                    "quote": natural_text(quote.get("text"), source_quote=True) if isinstance(quote, Mapping) else "",
                    "location": location})
            item["follow_up"] = [natural_text(value) for value in row.get("verification_variables", [])]
            item["unverified_explanations"] = [natural_text(value) for value in row.get("inferred_causes", [])]
            # One institution's time-series revision is not inter-institution
            # dissent. Leave its original comparison in the core result.
            if key == "disagreements" and (synthesis.get("mode") == "temporal_comparison" or len(institutions) < 2):
                continue
            values.append(item)
        if values:
            groups.append({"title": title, "items": values})
    return meaning, groups


def build_result_editorial(snapshot, rows=None):
    """Return an inspectable brief with links back to every selected source row."""
    if rows is None:
        from .report_exports import report_rows
        rows = report_rows(snapshot, presentation=True)
    rows = [{**row, "ref": row.get("ref") or f"K{index:03d}"} for index, row in enumerate(rows, 1)]
    unique, duplicates = OrderedDict(), 0
    for row in rows:
        key = _identity(row)
        if key in unique:
            duplicates += 1
        else:
            unique[key] = row
    candidates, working = [], []
    gap_groups = OrderedDict()
    for index, row in enumerate(unique.values()):
        view = _row_view(row)
        evidence_note = _evidence_working_note(row, view)
        if evidence_note or _working_note(view["text"]) or view["module"] == "范围与未完成事项":
            full_text = str(row.get("conclusion") or row.get("结论与原文") or "").strip()
            view["hide_in_reading"] = evidence_note or (full_text == str(row.get("_primary_text") or full_text).strip() and not re.search(r"\d", full_text))
            working.append(view)
            label = ("重要主题必检：" + view["title"] if view["module"] == "重要主题" else
                     "附注线索（完整附录保留）" if view["module"] == "附注分析" else
                     "机构观点出处待补" if view["module"] == "机构观点综合" and evidence_note else
                     "财务原格取证缺口" if evidence_note else
                     view["title"] if view["title"] != "分析结论" else view["module"])
            gap_groups.setdefault(label, []).append(view)
            continue
        # The brief promotes evidence-backed meaning and actual developments,
        # rather than the longest quotation or the largest number of rows.
        score = _PRIORITIES.get(view["category"], 1)
        score += bool(view["evidence"]) * 2 + bool(re.search(r"\d", view["text"]))
        score += bool(re.search(r"分红|回购|目标价|现金流|偿债|盈利质量|减值|分歧", view["title"] + view["text"])) * 2
        view["_score"], view["_order"] = score, index
        candidates.append(view)
    candidates.sort(key=lambda row: (-row["_score"], row["_order"]))
    disclosure_refs = {row["ref"] for row in select_disclosure_highlights(
        [row for row in candidates if row["category"] == "研报原文披露"], limit=3)}
    # Two passes keep a note-dense financial module from displacing every
    # research and cross-validation conclusion from a combined brief.
    selected, used, selected_facts = [], set(), set()
    for row in select_disclosure_highlights([row for row in candidates if row["category"] == "研报原文披露"], limit=2):
        selected.append(row)
        used.add((row["module"], row["category"]))
    for diverse in (True, False):
        for row in candidates:
            if row["category"] == "研报原文披露" and row["ref"] not in disclosure_refs:
                continue
            identity = (row["module"], row["category"])
            fact_key = row.get("highlight_identity")
            if row in selected or fact_key and fact_key in selected_facts or (diverse and (identity in used or row["_score"] < 7 or row["category"] == "未变化对照")):
                continue
            selected.append(row)
            used.add(identity)
            if fact_key:
                selected_facts.add(fact_key)
            if len(selected) == 6:
                break
        if len(selected) == 6:
            break
    for row in candidates:
        row.pop("_score", None)
        row.pop("_order", None)
    questions = []
    for label, values in gap_groups.items():
        first = (f"保留{len(values)}条附注原文或主题线索，未列为独立经营结论；金额及完整引文可在附录复核。"
                 if label == "附注线索（完整附录保留）" else
                 (f"所选原件中尚未定位{values[0]['title']}的明确披露，不等于公司未发生该事项。" if not any(value["evidence"] for value in values) else
                  f"{values[0]['title']}已定位原文，但尚未形成严格可比结论；原文及限定条件保留在完整附录。")
                 if label.startswith("重要主题必检：") else
                 f"{len(values)}项指标未绑定足够的原格，不能计算；需处理资料解析与期间、单位、主体证明，不能据此认定原文没有披露。"
                 if label == "财务原格取证缺口" else
                 next((value["text"] for value in values if value["text"]), "尚未形成可核验的结论。"))
        questions.append({"title": label, "text": first, "count": len(values),
                          "refs": [value["ref"] for value in values if value["ref"]]})
    if snapshot.get("legacy") and not snapshot.get("sources"):
        questions.append({"title": "旧资料来源信息待补", "text": "该旧记录没有完整的来源身份映射；已保留原格指纹与物理页定位，不把未匹配的来源视为重新核实通过。",
                          "count": 1, "refs": []})
    for field in ("financial_interpretation", "comprehensive_interpretation"):
        for gap in _complete_items((snapshot.get(field) or {}).get("gaps")):
            text = natural_text(gap.get("reason") or gap.get("missing_evidence"))
            if text and not any(question["text"] == text for question in questions):
                questions.append({"title": natural_text(gap.get("title") or "分析依据待补"), "text": text, "count": 1, "refs": []})
    counts = Counter(row["category"] for row in candidates)
    meaning, research_groups = _capability_sections(snapshot)
    from .core_findings import build_core_findings

    metadata = {str(row.get("ref") or ""): row.get("_fact") or {} for row in unique.values()}
    core = build_core_findings(snapshot, [{**item, "meta": metadata.get(item["ref"], {})} for item in candidates])
    # Opening highlights use the same read-only arithmetic projection as the
    # reading edition, so one amount cannot occupy two cards with apparently
    # contradictory statuses. Complete rows below keep every original state.
    core_by_ref = {ref: item for item in core["items"] for ref in item.get("related_refs") or []}
    research_overview = research_comparison_overview(snapshot)
    research_first = sorted((row for row in candidates if row["module"] == "机构观点综合" and row["evidence"]),
                            key=institution_comparison_priority) if research_overview else []
    projected, seen_refs, seen_highlights = [], set(), set()
    for candidate in [*research_first, *selected, *candidates]:
        if candidate["category"] == "研报原文披露" and candidate["ref"] not in disclosure_refs:
            continue
        item = core_by_ref.get(candidate.get("ref"), candidate)
        refs = set(item.get("related_refs") or [item.get("ref")])
        highlight = item.get("highlight_identity")
        if refs & seen_refs or highlight and highlight in seen_highlights:
            continue
        projected.append(item)
        seen_refs.update(refs)
        if highlight:
            seen_highlights.add(highlight)
        if len(projected) == 6:
            break
    selected = projected
    status_overview = []
    if snapshot.get("legacy"):
        views = [_row_view(row) for row in unique.values()]
        status_overview = [{"label": label, "count": count} for label, count in (
            ("原记录列示观察", sum(row["category"] == "原记录列示观察" for row in views)),
            ("原记录已计算维度", sum(row["module"] == "财务维度" and row["category"] in {"已计算核验", "已计算"} for row in views)),
            ("原记录待补条目", sum(row["module"] in {"历史财务分析", "财务维度"} and row["category"]
                                not in {"原记录列示观察", "已计算核验", "已计算"} for row in views)))]
    return {"highlights": selected, "conclusions": candidates,
            "financial_disclosures": financial_disclosure_highlights(rows),
            "working_notes": working, "questions": questions,
            "counts": dict(counts), "original_count": len(rows), "duplicate_count": duplicates,
            "conclusion_count": len(candidates), "working_note_count": len(working),
            "record_counts": {"analytical_rows": len(candidates), "working_rows": len(working),
                              "note_rows": sum(_row_view(row)["module"] == "附注分析" for row in rows),
                              "evidence_gaps": sum(_evidence_working_note(row, _row_view(row)) and _row_view(row)["module"] in {"财报分析", "财务维度"} for row in rows)},
            "core_findings": core["items"], "finding_counts": core["counts"], "duplicate_corroborations": core["duplicates"],
            "status_overview": status_overview, "research_overview": research_overview,
            "research_scope": RESEARCH_COMPARISON_SCOPE if research_overview else "",
            "financial_meaning": meaning, "research_groups": research_groups,
            "scope": "摘要摘取本次已保存的完整结论，不改变核验状态。所有分类、原文、证据和复核记录仍保留在完整分析底稿及导出文件中。"}


def financial_disclosure_highlights(rows, *, limit=6):
    """Select literal reported developments separately from verified findings."""
    labels = {"dividend": "分红安排", "share_repurchase": "股份回购进展",
              "share_cancellation": "股份注销进展", "operating_driver": "主营经营变化",
              "expense_driver": "费用变化说明"}
    values, seen = [], set()
    for row in rows:
        raw = row.get("_financial_disclosure") or {}
        modality = raw.get("modality")
        statement = raw.get("reported_statement") or ""
        quote = raw.get("quote") or {}
        if (raw.get("status") != "reported_fact" or modality not in
                {"proposal", "implemented", "management_explanation"} or not statement
                or quote.get("text") != statement or not quote.get("document_id")
                or not quote.get("source_sha256")):
            continue
        kinds = [key for key in raw.get("disclosure_kinds") or [raw.get("disclosure_kind")] if key in labels]
        if not kinds:
            continue
        identity = (quote.get("source_sha256"), re.sub(r"\s+", "", statement))
        if identity in seen:
            continue
        seen.add(identity)
        values.append({"ref": row.get("ref", ""), "title": "、".join(labels[key] for key in kinds),
            "text": statement, "category": {"proposal": "拟议安排（原文披露）",
                "implemented": "已实施事项（原文披露）", "management_explanation": "公司经营解释（原文披露）"}[modality],
            "period": natural_text(str(raw.get("filing_id") or raw.get("period") or "期间见原文").split("-", 1)[-1]),
            "scope": "仅确认公司在该份财报中如此披露；拟议安排不等于已实施，公司给出的经营原因尚未经独立验证。",
            "evidence": list(dict.fromkeys(line for line in row.get("证据定位", "").splitlines() if line)),
            "kinds": kinds, "filing_id": raw.get("filing_id", ""), "modality": modality,
            "completed": raw.get("implementation_status") == "completed"})
    def period_end(item):
        match = re.search(r"(20\d{2})(FY|H1|Q1|Q3)$", item["filing_id"])
        return match[1] + {"FY": "-12-31", "H1": "-06-30", "Q1": "-03-31", "Q3": "-09-30"}[match[2]] if match else ""
    values.sort(key=lambda item: (period_end(item), item["completed"], len(item["text"])), reverse=True)
    selected = []
    for kind in labels:
        choices = [item for item in values if kind in item["kinds"]]
        if kind == "dividend":
            choices.sort(key=lambda item: (period_end(item), item["modality"] == "proposal"), reverse=True)
        elif kind in {"share_repurchase", "share_cancellation"}:
            choices.sort(key=lambda item: (item["completed"], item["modality"] == "implemented", period_end(item)), reverse=True)
        if choices and choices[0] not in selected:
            selected.append(choices[0])
    for item in values:
        if len(selected) >= limit:
            break
        # Remaining slots add distinct operating explanations. Repeated plans
        # from the cover, dividend section and notes stay in the full appendix.
        if item not in selected and any(kind in {"operating_driver", "expense_driver"} for kind in item["kinds"]):
            selected.append(item)
    return {"items": selected[:limit], "total": len(values), "omitted": max(0, len(values)-len(selected[:limit])),
            "scope": "经营解释与股东回报单独列示，不计作独立已核实核心发现；公司给出的经营原因尚未经独立验证，拟议安排不等于已实施。其余原文陈述及完整证据保留在附录。"}


def reading_result_rows(model, rows):
    """Reading exports group empty working notes; full exports keep every row."""
    editorial = model.get("editorial") or {}
    if model.get("include_full_excerpts") is not False or not editorial:
        return list(rows)
    working = {row.get("ref") for row in editorial.get("working_notes", []) if row.get("ref") and row.get("hide_in_reading", True)}
    return [row for row in rows if row.get("ref") not in working]
