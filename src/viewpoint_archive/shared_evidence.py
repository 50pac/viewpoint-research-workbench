"""Reuse individual proven numerical components without certifying their causes.

The legacy registry is preserved for historical replay.  This extra immutable
layer also registers validated quarterly cells and checks every visual point,
including points outside the latest pair selected by chart grounding.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

from .domain import VerifiedQuote, verify_quote
from .fact_registry import _period, _reported_value, build_fact_registry

VERSION = "shared-evidence-v1"
RULES_VERSION = "shared-evidence-rules-v3"
_PREVIOUS_RULES_VERSION = "shared-evidence-rules-v2"
# Only frozen revisions known to predate the complete-statement guard may use
# the old policy. research-9.0 also contains guarded revisions, so its display
# version alone cannot select a replay policy. These digests use exact source
# bytes from 108f581, a8a6fff, d309d95, a43277d/9949dc4, 1215ab0/c63d713,
# and 02d528a respectively. The final pair identifies the sealed research-8.0
# archive imported with the project (run 738d49f2866949b29b738da7e936a55f).
_LEGACY_RULE_REVISIONS = {
    ("research-9.0", "d340136223fdbe7af7df4abf7fd9c26e1769c89b6e37c279d22925d41d70ab4b"),
    ("research-9.0", "138fe9603c4a61a12fbabe80989afdd490a3f1951dd4aa285891177c18ac3e13"),
    ("research-9.0", "53e5e9d869176a644f79f9838e7252f9d13c8d16f4975dfc25e99a6d7af29833"),
    ("research-9.0", "f95ea20265b6268b68359e2c97987ffc1dba5d0b5f16b9745aed0a47977ba307"),
    ("research-9.0", "f27e9151edb4219d131fbd2394ba202f40bd8f009e48cca6e0e69f44163855cb"),
    ("research-9.0", "9c11b1eb4ca814f0f29d51b8966b906bd2c2dd3af70118db2c60f4560f74e675"),
    ("research-8.0", "c24a4e15f16793eec6c7d7c97f13a2980fd039e5a17929f14ab038e5cb34d1e4"),
}
_METRICS = {
    "营业收入": "revenue", "营业总收入": "total_revenue", "营收": "revenue",
    "归母净利润": "parent_profit", "归母利润": "parent_profit",
    "扣非归母净利润": "parent_profit_ex_nonrecurring",
    "经营性现金流量净额": "operating_cash_flow", "经营活动产生的现金流量净额": "operating_cash_flow",
    "毛利率": "gross_margin", "归母净利率": "parent_net_margin", "合并净利率": "consolidated_net_margin",
    "研发费用": "research_expense", "研发费用率": "research_expense_ratio",
    "销售费用率": "selling_expense_ratio", "管理费用率": "administrative_expense_ratio",
    "财务费用率": "finance_expense_ratio",
}
_V3_METRICS = {**_METRICS, "非利息净收入": "noninterest_net_income",
    "非利息净收入总额": "noninterest_net_income"}
_SCOPES = {"consolidated", "issuer_reported_quarterly", "consolidated_derived_listed", "consolidated_listed_ratio"}
_SCALES = {"元": Decimal(1), "CNY": Decimal(1), "人民币元": Decimal(1), "万元": Decimal(10000),
           "百万元": Decimal(1000000), "亿元": Decimal(100000000), "亿": Decimal(100000000)}
_SERIES_NAMES = {
    "revenue": {"收入", "营收", "营业收入"}, "total_revenue": {"营业总收入"},
    "parent_profit": {"归母净利润", "归母利润", "归属于母公司股东的净利润", "归属于上市公司股东的净利润"},
    "research_expense": {"研发费用", "研究开发费用"},
    "gross_margin": {"毛利率"}, "parent_net_margin": {"归母净利率"},
    "consolidated_net_margin": {"合并净利率"},
    "research_expense_ratio": {"研发费用率"}, "selling_expense_ratio": {"销售费用率"},
    "administrative_expense_ratio": {"管理费用率"}, "admin_expense_ratio": {"管理费用率"},
    "finance_expense_ratio": {"财务费用率"},
    "revenue_yoy": {"YOY", "收入YOY", "营收YOY", "营业收入YOY", "同比", "同比增速", "收入同比增速", "营业收入同比增长率"},
    "parent_profit_yoy": {"YOY", "利润YOY", "归母利润YOY", "归母净利润YOY", "同比", "同比增速", "归母净利润同比增长率"},
}


def _global_series_label(series):
    metric = series.get("metric")
    company = str(series.get("issuer_company") or "")
    name = str(series.get("name") or "")
    if company:
        name = name.replace(company, "公司")
    name = re.sub(r"[（(](?:亿元|百万元|万元|元|%|百分比|倍|CNY|RMB|人民币元)[）)]", "", name, flags=re.I)
    name = re.sub(r"\s+", "", name).upper()
    name = re.sub(r"^(?:(?:公司整体|公司|合并|集团|当季|单季度|单季|季度|年度|全年|本期|当期|当年|累计))+", "", name)
    if name not in _SERIES_NAMES.get(metric, set()):
        return False
    title = str(series.get("chart_title") or series.get("title") or "")
    if not title:
        return True
    if company:
        title = title.replace(company, "公司")
    title = re.sub(r"^\s*图\s*\d+\s*[:：]?", "", title)
    title = re.sub(r"[（(](?:亿元|百万元|万元|元|%|百分比|倍|CNY|RMB|人民币元)[）)]", "", title, flags=re.I)
    title = re.sub(r"20\d{2}(?:年度|年)?(?:FY|Q[1-4]|H[12])?|Q[1-4]", "", title, flags=re.I)
    tokens = {"公司", "整体", "合并", "集团", "单季度", "单季", "当季", "季度", "年度", "全年", "当年", "累计", "历史",
        "营业总收入", "营业收入", "营收", "收入", "归母净利润", "归母利润", "利润", "毛利率", "净利率", "归母净利率", "合并净利率",
        "期间费用率", "期间费用", "费用率", "销售费用率", "管理费用率", "研发费用率", "财务费用率", "研发费用",
        "同比增速", "同比增长率", "同比", "增速", "增长率", "YOY", "情况", "变化", "趋势", "走势", "及其", "及", "与", "和", "总额", "各", "项", "的", "水平", "等"}
    title = re.sub("|".join(map(re.escape, sorted(tokens, key=len, reverse=True))), "", title, flags=re.I)
    return not re.sub(r"[\s\d，,、:：;；.。%（）()\-/—–~～]+", "", title)


def is_forecast_period(value):
    """Detect forecast labels before a normalizer can discard E/F or intent."""
    text = str(value or "")
    return bool(re.search(r"20\d{2}\s*(?:年)?\s*(?:(?:FY|Q[1-4]|H[12])\s*)?[EF](?![A-Z])|"
        r"(?:^|\W)[EF]\s*20\d{2}|预测|预计|预估|预算|目标|预期|假设|情景|"
        r"forecast|estimate|projected|guidance", text, re.I))


def chart_series_eligible(series):
    """Only issuer-wide actual CNY series can use the issuer-wide ledger.

    Callers can supply ``chart_title`` when the object/region only appears in a
    chart heading. Unknown business/region definitions stay visual evidence.
    """
    text = " ".join(str(series.get(k, "")) for k in ("name", "title", "chart_title", "nature", "period_basis"))
    issuer = str(series.get("issuer_company") or "")
    if issuer:
        text = text.replace(issuer, "公司")
    if is_forecast_period(text) or series.get("forecast") is True or series.get("is_forecast") is True:
        return False
    if series.get("is_actual") is False:
        return False
    metric = series.get("metric")
    if metric in {"consolidated_net_margin", "parent_net_margin"}:
        label = "合并净利率" if metric == "consolidated_net_margin" else "归母净利率"
        if label not in str(series.get("name", "")):
            return False
    if re.search(r"国内|海外|内销|外销|境内|境外|中国|欧洲|美国|亚太|地区|区域|分部|分业务|分产品|"
                 r"冰箱|空调|洗衣机|厨电|小家电|酒店|地产|经销|直销|线上|线下|渠道", text):
        return False
    if re.search(r"美元|美金|港元|港币|欧元|日元|\b(?:USD|HKD|EUR|JPY)\b", text+" "+str(series.get("unit", "")), re.I):
        return False
    currency = str(series.get("currency") or "").upper()
    if currency not in {"", "CNY", "RMB", "人民币", "%"}:
        return False
    subject = str(series.get("subject") or "").lower()
    scope = str(series.get("scope") or "").lower()
    allowed = {"", "company", "company_overall", "consolidated", "group", "issuer", "公司整体", "合并", "合并集团"}
    return subject in allowed and scope in allowed and _global_series_label(series)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _numeric(value):
    try:
        result = Decimal(str(value).replace(",", "").strip())
        return result if result.is_finite() else None
    except (ValueError, InvalidOperation):
        return None


def _income_components_for_original(snapshot, report, document, components):
    from .filing_intake import _encode
    from .financial_income_components import rebind_income_components, validate_income_components

    if components.get("document_id") == document.id:
        validate_income_components(components, document)
        return components
    matching = []
    financial = snapshot.get("financial_result") or {}
    for row in [*financial.get("reports", []), *financial.get("supporting_reports", [])]:
        prepared = row.get("preparation") or {}
        dimensions = prepared.get("dimension_report") or {}
        pin = row.get("preparation_proof") or {}
        intake_id = row.get("intake_id", "")
        if (row.get("document_id") != document.id or row.get("source_sha256") != document.sha256
                or prepared.get("source_sha256") != document.sha256 or prepared.get("intake_id") != intake_id
                or not re.fullmatch(r"intake-[0-9a-f]{64}", intake_id)
                or row.get("dimensions") != dimensions or report.get("analysis", {}).get("dimensions") != dimensions
                or dimensions.get("income_components") != components
                or hashlib.sha256(_encode(prepared)).hexdigest() != pin.get("sha256")
                or pin.get("path") != f"outputs/filing-intake-v1/preparations/{intake_id}-{pin.get('sha256')}.json"
                or pin.get("reading_packet_sha256") != prepared.get("reading_packet_sha256")
                or pin.get("rules_sha256") != dimensions.get("rules_sha256")):
            continue
        # Replay the registration's exact identity, including explicit legacy
        # registrations which predated an archive ID. Other IDs never alias it.
        for registered_id in (document.id, ""):
            identity = {"sha256": document.sha256, "metadata": components.get("metadata"),
                "filing_id": dimensions.get("filing_id"), "document_id": registered_id, "pages": len(document.pages)}
            if "intake-" + hashlib.sha256(_encode(identity)).hexdigest() == intake_id:
                matching.append((row, registered_id))
    if len(matching) != 1:
        raise ValueError("非息读包身份未与唯一固定注册、准备内容及本次原件对应")
    row, registered_id = matching[0]
    rebound = rebind_income_components(components, document)
    rebound["source_identity_rebinding"]["preparation"] = {
        "intake_id": row["intake_id"], "registered_document_id": registered_id,
        "preparation_sha256": row["preparation_proof"]["sha256"],
        "reading_packet_sha256": row["preparation_proof"]["reading_packet_sha256"]}
    return rebound


def build_shared_ledger(snapshot, documents, *, rules_version=RULES_VERSION, context_policy=None, literal_policy=None):
    from .chart_grounding import _quarter_values

    bundle = snapshot.get("financial_analysis") or {}
    reports = list(bundle.get("reports") or [])
    for item in bundle.get("quarterly_facts") or []:
        # _quarter_values validates original cells, labels, currency and period.
        values = _quarter_values(item)
        if values:
            reports.append({"document_id": item.get("document_id"), "pdf_sha256": item.get("pdf_sha256"),
                "available_before": item.get("available_before", []),
                "analysis": {"comparisons": [{"current": v} for v in values]}})
    expanded = {**snapshot, "financial_analysis": {**bundle, "reports": reports}}
    registry = build_fact_registry(expanded, documents)
    facts = registry["facts"]
    income_gaps = []
    if rules_version == RULES_VERSION:
        from .financial_income_components import validate_income_components
        source_ids = set(snapshot.get("source_ids") or [])
        for report in [*bundle.get("reports", []), *bundle.get("supplemental_reports", [])]:
            components = (report.get("analysis", {}).get("dimensions") or {}).get("income_components")
            if components is None:
                continue
            identifier = report.get("filing_document_id") or report.get("document_id")
            document = documents.get(identifier)
            if (identifier not in source_ids or document is None or document.meta.kind != "disclosure"
                    or document.sha256 != report.get("pdf_sha256")):
                raise ValueError("非息原格不在本任务冻结发行人原件内")
            if literal_policy is not None and components.get("values") == []:
                from .literal_income_review import POLICY as LITERAL_POLICY
                from .literal_income_review import validate_empty_income_gap
                if literal_policy != LITERAL_POLICY or components.get("pdf_sha256") != document.sha256:
                    raise ValueError("空非息原格缺口与本次策略或原件不一致")
                # A genuine empty derivation needs no issuer-alias projection:
                # it registers no fact. Replay its native capture nevertheless,
                # so deleting real values cannot bypass their strict binding.
                validate_empty_income_gap(components, document)
                income_gaps.append({"document_id": identifier, "source_sha256": document.sha256,
                    "prepared_document_id": components.get("document_id"), "status": "no_registered_income_values",
                    "original_proof_sha256": _digest(components), "refusals": copy.deepcopy(components.get("refusals", [])),
                    "scope": "未形成可注册的非息原格，仅保留原拒绝原因；未进行公司别名重绑定，也不证明财报未披露。"})
                continue
            components = _income_components_for_original(snapshot, report, document, components)
            values = validate_income_components(components, document)
            projection = {**report, "analysis": {"comparisons": [{"current": value} for value in values]}, "extended": {}}
            extra = build_fact_registry({"financial_analysis": {"reports": [projection]}}, documents)["facts"]
            by_row = {value["row"]["value_id"]: value for value in values}
            for fact in extra:
                value = by_row[fact["source_row"]["value_id"]]
                fact["income_component_proof"] = {"version": components["schema_version"],
                    "rounding_step_cny": value["rounding_step_cny"], "row_key": value["row_quote_key"],
                    "row_quote": components["source_quotes"][value["row_quote_key"]],
                    "scope_quote": components["source_quotes"][value["scope_quote_key"]]}
                if components.get("source_identity_rebinding"):
                    fact["income_component_proof"]["source_identity_rebinding"] = components["source_identity_rebinding"]
            facts.extend(extra)
        facts = sorted({fact["id"]: fact for fact in facts}.values(), key=lambda fact: fact["id"])
    ledger = {"schema_version": VERSION, "rules_version": rules_version, "facts": facts, "digest": _digest(facts),
        "scope": "统一复用财报原格、已验证季度原格和派生公式；本期水平、同比和因果分开核验。"}
    if income_gaps:
        ledger["income_component_gaps"] = income_gaps
    if literal_policy is not None:
        ledger["literal_numeric_review_policy"] = literal_policy
    if context_policy is not None:
        from .research_period_context import POLICY
        if rules_version != RULES_VERSION or context_policy != POLICY:
            raise ValueError("统一证据报告期上下文规则无法校验")
        ledger["report_period_context_policy"] = context_policy
    return ledger


def _candidates(ledger, documents, report_id, metric, period, unit, adjustment=None):
    report = documents.get(report_id)
    if report is None:
        return []
    return [f for f in ledger["facts"] if f["key"]["company"] == report.meta.company
        and f["key"].get("nature") == "actual"
        and f["key"]["metric"] == metric and f["key"]["period"] == period
        and f["key"]["unit"] == unit and f["key"]["scope"] in _SCOPES
        and report_id in f["available_before"]
        and (adjustment is None or f["proof_kind"] == "derived_listed_arithmetic" or f["key"]["adjustment"] == adjustment)]


def _unique(candidates):
    """Conflicting source versions stay unresolved even if one matches the quote."""
    amounts = {_numeric(f["value"]) for f in candidates}
    return next(iter(amounts)) if candidates and None not in amounts and len(amounts) == 1 else None


def _same_display(source, display, scale=Decimal(1)):
    value = _numeric(display)
    if value is None:
        return False
    quantum = Decimal(1).scaleb(value.as_tuple().exponent)
    with localcontext() as context:
        context.prec = 60
        return (source / scale).quantize(quantum, rounding=ROUND_HALF_UP) == value


def _yoy(ledger, documents, report_id, metric, period, adjustment=None):
    if not period or not re.fullmatch(r"20\d{2}(?:FY|9M|H[12]|Q[1-4])", period):
        return None
    prior_period = str(int(period[:4]) - 1) + period[4:]
    current = _candidates(ledger, documents, report_id, metric, period, "CNY", adjustment)
    prior = _candidates(ledger, documents, report_id, metric, prior_period, "CNY", adjustment)
    before, after = _unique(prior), _unique(current)
    # Mixing consolidated and issuer-reported quarterly scope needs a separate proof.
    signatures = [{(f["key"]["scope"], f["key"]["adjustment"]) for f in side} for side in (prior, current)]
    if before is None or after is None or before <= 0 or not signatures[0] or signatures[0] != signatures[1]:
        return None
    with localcontext() as context:
        context.prec = 50
        result = (after - before) / before * 100
    output = {"value": result, "fact_ids": sorted({f["id"] for f in [*prior, *current]}),
        "formula": f"({after} - {before}) / {before} × 100", "prior_period": prior_period,
        "current_period": period}
    if metric == "noninterest_net_income" and ledger.get("rules_version") == RULES_VERSION:
        pair_keys = [{(f["key"]["pdf_sha256"], (f.get("income_component_proof") or {}).get("row_key"))
                     for f in side} for side in (prior, current)]
        if pair_keys[0] != pair_keys[1] or any(not f.get("income_component_proof") for f in [*prior, *current]):
            return None
        prior_step = max(Decimal(f["income_component_proof"]["rounding_step_cny"]) for f in prior)
        current_step = max(Decimal(f["income_component_proof"]["rounding_step_cny"]) for f in current)
        low_before, high_before = before - prior_step / 2, before + prior_step / 2
        if low_before <= 0:
            return None
        with localcontext() as context:
            context.prec = 50
            corners = [(numerator / denominator - 1) * 100
                for numerator in (after - current_step / 2, after + current_step / 2)
                for denominator in (low_before, high_before)]
            output["rounding_bounds_percent"] = [str(min(corners)), str(max(corners))]
    return output


def _growth_display_matches(growth, display):
    bounds = growth.get("rounding_bounds_percent")
    if not bounds:
        return _same_display(growth["value"], display)
    value = Decimal(display)
    half = Decimal(1).scaleb(value.as_tuple().exponent) / 2
    # The source cells and the reported rate each have a disclosed precision.
    # Overlap is rounding compatibility, never proof of extra precise decimals.
    return Decimal(bounds[0]) < value + half and Decimal(bounds[1]) >= value - half



def _quoted_period(prefix):
    """Require an original year and interval; never fill the year from a claim."""
    text = re.sub(r"\s+", "", prefix)
    matches = list(re.finditer(r"20\d{2}", text))
    if not matches or len({m[0] for m in matches}) != 1:
        return None
    match = matches[-1]
    suffix = text[match.end():]
    if re.match(r"年\d{1,2}月\d{1,2}日", suffix):
        return None  # A balance-sheet/announcement date is not a flow interval.
    if re.search(r"[-—–至/]20\d{2}", suffix):
        return None
    tags = set()
    if re.search(r"Q1[-—–至~～]Q3|前三季度|1[-—–至]9月|9M", suffix, re.I):
        tags.add("9M")
    else:
        for quarter in re.finditer(r"Q([1-4])|第?([一二三四1-4])季度", suffix, re.I):
            raw = quarter[1] or quarter[2]
            tags.add("Q"+(raw if raw.isdigit() else str("一二三四".find(raw)+1)))
    if re.search(r"H1|上半年|半年度", suffix, re.I):
        tags.add("H1")
    if re.search(r"H2|下半年", suffix, re.I):
        tags.add("H2")
    if re.search(r"FY|全年|年度", suffix, re.I):
        tags.add("FY")
    if len(tags) > 1 or "累计" in suffix and tags & {"Q2", "Q3", "Q4"} or not tags and re.search(r"累计|季报|半年报|截至|期末", suffix):
        return None
    return match[0] + (next(iter(tags)) if tags else "FY")


def _foreign_currency(text):
    return bool(re.search(r"\d\s*(?:亿|百万|万)?\s*(?:美元|美金|港元|港币|欧元|日元)|"
        r"(?:USD|HKD|EUR|JPY)\s*\d|(?:单位|计量|计价|口径)\s*[:：为]?\s*(?:百万|万|亿)?"
        r"(?:美元|港元|欧元|日元)|(?:美元|港元|欧元|日元)(?:口径|计价|计量)|以(?:美元|港元|欧元|日元)计|"
        r"^(?:USD|HKD|EUR|JPY|(?:亿|百万|万)?(?:美元|美金|港元|港币|欧元|日元)(?:/股)?)$", text, re.I))


def _forecast_at_metric(prefix, raw, tail):
    before_amount = re.split(r"[-+]?\d+(?:\.\d+)?\s*(?:亿元|百万元|万元|亿|元|%)", tail, maxsplit=1)[0]
    anchor = prefix + raw + before_amount
    anchor = re.sub(r"不及预期|低于预期|高于预期|超预期|符合预期", "", anchor)
    if is_forecast_period(anchor) or re.search(r"有望|可能|未来|将实现|将达到|如果|倘若|若|条件下", anchor):
        return True
    return bool(re.search(r"[（(]\s*(?:预测|预计|预估|估计|假设|情景)(?:值|数)?\s*[）)]|"
        r"(?:以上|上述|该数值|该数据|该组|均为).{0,10}(?:预测|预计|预估|估计|假设|情景)", tail))


def _metric_mentions(text, raw, metrics=None):
    labels = set(_METRICS if metrics is None else metrics) | {"扣非归母利润", "扣非后归母净利润", "扣除非经常性损益后的归母净利润",
        "扣除非经常性损益后的归母利润", "扣除非经常性损益的归母净利润"}
    # Longest accounting labels own their complete span: the parent-profit
    # substring inside 扣非归母净利润 is a different metric, not a second mention.
    return [m for m in re.finditer("|".join(map(re.escape, sorted(labels, key=len, reverse=True))), text)
        if m[0] == raw]


def _same_sentence_quarter_binding(quote, prefix, raw, documents):
    """Bind Q4's omitted year only to an explicit same-metric antecedent.

    This deliberately requires a semicolon within one complete source sentence.
    It never searches other sentences, page dates, publication dates or the
    model's year. Multi-year and differently scoped antecedents stay unbound.
    """
    if re.search(r"20\d{2}", prefix):
        return None
    quarters = []
    for match in re.finditer(r"Q([1-4])|第?([一二三四1-4])季度", prefix, re.I):
        raw_quarter = match[1] or match[2]
        quarters.append(raw_quarter if raw_quarter.isdigit() else str("一二三四".find(raw_quarter)+1))
    if len(set(quarters)) != 1:
        return None
    document = documents.get(quote["document_id"])
    page = next((p for p in document.pages if p.number == quote["page"]), None) if document else None
    if page is None:
        return None
    boundaries = list(re.finditer(r"[。！？]", page.text[:quote["start"]]))
    left = boundaries[-1].end() if boundaries else 0
    antecedent = page.text[left:quote["start"]]
    if not re.search(r"[；;]\s*$", antecedent) or len(set(re.findall(r"20\d{2}", antecedent))) != 1:
        return None
    mentions = _metric_mentions(antecedent, raw)
    if len(mentions) != 1:
        return None
    before_metric = antecedent[:mentions[0].start()]
    if not ("公司" in before_metric or document.meta.company in before_metric):
        return None
    if re.search(r"同行|竞对|可比公司|其他公司|行业|分部|海外|国内|内销|外销", before_metric):
        return None
    annual = _quoted_period(before_metric)
    if annual is None or not annual.endswith("FY"):
        return None
    after = re.search(r"[。！？]", page.text[quote["start"]:])
    right = min(quote["end"], quote["start"]+after.end()) if after else quote["end"]
    binding_quote = VerifiedQuote(document_id=document.id, page=quote["page"], text=page.text[left:right],
        start=left, end=right, source_sha256=document.sha256, text_sha256=document.text_sha256)
    cleaned = re.sub(r"不及预期|低于预期|高于预期|超预期|符合预期", "", antecedent)
    return {"period": annual[:4]+"Q"+quarters[0], "method": "same_sentence_explicit_year_and_quarter",
        "quote": verify_quote(binding_quote, documents).model_dump(mode="json"),
        "antecedent_metric": raw, "forecast_context": is_forecast_period(cleaned) or bool(re.search(r"有望|可能|如果|假设|若|条件下", cleaned)),
        "scope": "仅从同一完整句、同指标年度前文绑定季度年份，不证明同比或经营原因。"}


def _report_review(point, side, ledger, documents):
    """Return proved components and separate hard blocks for legacy overrides."""
    claim = point.get("claim") or {}
    quote = point.get("verified_quote") or {}
    raw = claim.get("raw_metric") or claim.get("metric")
    metrics = _V3_METRICS if ledger.get("rules_version") == RULES_VERSION else _METRICS
    metric = metrics.get(raw)
    period = _period(claim.get("period"))
    blocks = []

    def block(code, reason, components=("numeric_level", "year_on_year"), **extra):
        blocks.append({"side": side, "blocked_components": list(components), "reason_code": code,
            "reason": reason, "hard_rejection": True, "metric": metric, "claim_period": period, **extra})

    if claim.get("kind") != "fact" or claim.get("subject") != "公司整体":
        if metric and claim.get("kind") == "forecast":
            block("claim_is_forecast", "预测表述不能由历史实际值认证为已实现事实。")
        return [], blocks
    try:
        if verify_quote(VerifiedQuote.model_validate(quote), documents).model_dump(mode="json") != quote:
            block("quote_invalid", "引用与冻结原文或字符位置不一致。")
            return [], blocks
    except (ValueError, TypeError, KeyError):
        block("quote_invalid", "引用缺少有效的原文位置或来源证明。")
        return [], blocks
    if not metric or not period or raw not in quote.get("text", ""):
        return [], blocks
    text = quote["text"]
    positions = _metric_mentions(text, raw, metrics)
    if len(positions) != 1:
        block("metric_mentions_ambiguous", "原句未唯一列示本项完整会计指标，不能从其他口径子串或多个同指标选取金额。")
        return [], blocks
    occurrence = positions[0]
    prefix = re.split(r"[。；;]", text[:occurrence.start()])[-1]
    tail = re.split(r"[。；;]", text[occurrence.end():])[0]
    other_metrics = sorted(set(metrics) | {"营业成本", "销售费用", "管理费用", "财务费用", "研发费用", "应收账款", "净利润", "资产总额"}, key=len, reverse=True)
    following = re.search("|".join(map(re.escape, other_metrics)), tail)
    if following:
        tail = tail[:following.start()]
    context = prefix + raw + tail
    quantity = point.get("quantity") or {}
    if quantity.get("nature") == "forecast" or _forecast_at_metric(prefix, raw, tail):
        block("forecast_or_conditional_text", "原句含预测、意向或条件限定，不能借实际值放行为历史事实。")
        return [], blocks
    if _foreign_currency(context) or _foreign_currency(str(quantity.get("unit", ""))):
        block("foreign_currency", "原句金额为外币或外币口径，不能与人民币原格直接比较。")
        return [], blocks
    report = documents.get(quote.get("document_id"))
    scope_text = (prefix + raw).replace(report.meta.company, "公司") if report else prefix + raw
    if re.search(r"国内|海外|内销|外销|境内|境外|地区|区域|分部|分业务|分产品|冰箱|空调|洗衣机|白酒|北美|欧洲", scope_text):
        block("business_scope_mismatch", "原句含地区、业务或其他范围限定，不能用公司整体金额认证。")
        return [], blocks
    if metric == "noninterest_net_income" and re.search(r"母公司|母行|本行", scope_text):
        block("business_scope_mismatch", "原句为母公司或本行口径，不能用本集团非息总额认证。")
        return [], blocks
    if raw in {"归母净利润", "归母利润"} and re.search(r"扣非\s*$", prefix):
        block("metric_definition_mismatch", "扣非归母利润不能作为未扣非归母利润认证。")
        return [], blocks
    quoted_period = _quoted_period(prefix)
    period_binding = None
    if quoted_period is None:
        period_binding = _same_sentence_quarter_binding(quote, prefix, raw, documents)
        if period_binding:
            if period_binding["forecast_context"]:
                block("forecast_or_conditional_text", "同句年份前文含预测或条件限定，不能用于放行历史季度。", period_binding=period_binding)
                return [], blocks
            quoted_period = period_binding["period"]
    if quoted_period is None and metric == "noninterest_net_income":
        from .research_period_context import POLICY, bind_current_report_period
        if ledger.get("report_period_context_policy") == POLICY:
            period_binding = bind_current_report_period(quote, raw, ledger, documents)
            if period_binding:
                quoted_period = period_binding["period"]
    if quoted_period is None:
        block("quoted_period_missing", "原句未唯一明确年份及期间，不能由模型期间补齐后放行。")
        return [], blocks
    if quoted_period != period:
        block("quoted_period_mismatch", "原句期间与观点标签不一致，年度、累计与单季不能混用。", quoted_period=quoted_period,
            **({"period_binding": period_binding} if period_binding else {}))
        return [], blocks
    adjustment = "restated" if "重述" in text else "adjusted" if "调整后" in text else "unadjusted" if "调整前" in text else "not_stated"
    checks = []
    value_quote = VerifiedQuote(document_id=quote["document_id"], page=quote["page"], text=raw+tail,
        start=quote["start"]+occurrence.start(), end=quote["start"]+occurrence.start()+len(raw+tail),
        source_sha256=quote["source_sha256"], text_sha256=quote["text_sha256"])
    value_binding = verify_quote(value_quote, documents).model_dump(mode="json")
    reported = _reported_value({**point, "verified_quote": value_binding})
    if reported:
        display, scale, unit = reported
        candidates = _candidates(ledger, documents, quote.get("document_id"), metric, period, unit, adjustment)
        source = _unique(candidates)
        if source is not None:
            matched = _same_display(source, display, scale)
            checks.append({"side": side, "component": "numeric_level", "status": "supported" if matched else "conflict",
                "metric": metric, "period": period, "unit": unit, "reported_display": display,
                "source_value": str(source), "display_scale": str(scale), "fact_ids": sorted(f["id"] for f in candidates),
                "value_binding_quote": value_binding,
                "conclusion": f"{period}{raw}的列示水平{'已按原文精度复用核验' if matched else '与同口径原格不符'}。"})
    # Only a growth phrase immediately after this metric's amount belongs here.
    # Searching the entire sentence can borrow another metric's nearby 10%.
    level = re.match(r"\s*(?:为|达|达到|实现|约|至)?\s*[-+]?\d+(?:\.\d+)?\s*(?:亿元|百万元|万元|亿|元)", tail)
    growth_tail = tail[level.end():] if level else tail
    separator = r"[，,]?"
    if metric == "noninterest_net_income" and ledger.get("report_period_context_policy"):
        separator = r"[，,、]?"
    match = re.match(r"\s*" + separator + r"\s*同比\s*(?P<direction>增长|增加|上升|下降|减少|下滑)?\s*(?P<value>[+-]?\d+(?:\.\d+)?)\s*%", growth_tail)
    if match and raw != "营收":
        growth = _yoy(ledger, documents, quote.get("document_id"), metric, period, adjustment)
        if growth:
            display = match["value"]
            if match["direction"] in {"下降", "减少", "下滑"}:
                display = str(-abs(Decimal(display)))
            matched = _growth_display_matches(growth, display)
            checks.append({"side": side, "component": "year_on_year", "status": "supported" if matched else "conflict",
                "metric": metric, "period": period, "unit": "%", "reported_display": display,
                "source_value": str(growth["value"]), "fact_ids": growth["fact_ids"], "formula": growth["formula"],
                "conclusion": f"{period}{raw}同比{display}%{'已由同期间原格计算支持' if matched else '与同期间原格计算不符'}。"})
            if growth.get("rounding_bounds_percent"):
                checks[-1]["source_rounding_bounds_percent"] = growth["rounding_bounds_percent"]
                checks[-1]["rounding_policy"] = "同时保留金额原格和研报百分数的披露精度；舍入区间相交仅表示数字相容。"
                computed = growth["value"].quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                checks[-1]["conclusion"] = (f"{period}{raw}：研报原句列示同比{display}%，"
                    f"财报同行原格复算为{computed}%；" + ("在披露舍入范围内相符。" if matched else "超出披露舍入范围，存在数字冲突。"))

    if "同比" in text and match is None:
        block("growth_not_bound_to_metric", "原句同比未紧邻本指标金额，或属于另一指标，不能借用其变化率。", components=("year_on_year",))
    if checks:
        unresolved = []
        if re.search(r"因|受|拖累|带动|主要系|得益于", text):
            unresolved.append("经营原因尚未由数字关系证明")
        if "环比" in text:
            unresolved.append("本句环比需单独核验")
        if "同比" in text and not any(c["component"] == "year_on_year" for c in checks):
            unresolved.append("本句同比未获得同期间原数证明")
        if raw == "营收":
            unresolved.append("营收与会计收入定义的语义等价性未证明")
        if is_forecast_period(tail):
            unresolved.append("同句其他前瞻或预期表述未由本期数字证明")
        if (period_binding and period_binding.get("method") == "same_page_current_report_event_and_title"
                and re.search(r"净利息收入|占比|占营业收入|成本收入比|净手续费", period_binding["quote"]["text"])):
            unresolved.append("同句其他指标、比重及其变化未由非利息净收入原格证明")
        for check in checks:
            if metric == "noninterest_net_income":
                fact_ids = set(check["fact_ids"])
                check["source_bindings"] = [{"fact_id": f["id"], "document_id": f["document_id"],
                    "value_cny": f["value"], "period": f["key"]["period"],
                    **f["income_component_proof"]} for f in ledger["facts"]
                    if f["id"] in fact_ids and f.get("income_component_proof")]
            check["unproven_components"] = list(unresolved)
            if period_binding:
                check["period_binding"] = period_binding
    return checks, blocks


def _report_checks(point, side, ledger, documents):
    return _report_review(point, side, ledger, documents)[0]


def _chart_review(observation, ledger, documents):
    results, blocks = [], []
    report_id = (observation.get("source") or {}).get("document_id")
    source_pdf = (observation.get("source") or {}).get("pdf_sha256")
    document = documents.get(report_id)
    if document is None or source_pdf and source_pdf != document.sha256:
        return [], [{"reason_code": "chart_source_version_mismatch", "reason": "图表来源版本与冻结研报不一致。"}]
    for series_index, series in enumerate(observation.get("series") or []):
        metric = {"admin_expense_ratio": "administrative_expense_ratio"}.get(series.get("metric"), series.get("metric"))
        contextual = {**series, "chart_title": observation.get("title", ""), "issuer_company": document.meta.company}
        # Do not mistake the issuer's own name (e.g. 中国石油) for a region.
        contextual["chart_title"] = str(contextual["chart_title"]).replace(document.meta.company, "公司")
        if not chart_series_eligible(contextual):
            blocks.append({"series_index": series_index, "metric": metric, "reason_code": "series_not_issuer_actual",
                "reason": "系列存在预测、分部地区、外币或定义限制，不能借公司整体实际原值核准。"})
            continue
        for point_index, point in enumerate(series.get("points") or []):
            def blocked(code, reason):
                blocks.append({"series_index": series_index, "point_index": point_index,
                    "metric": metric, "raw_period": point.get("period"), "reason_code": code, "reason": reason})
            if is_forecast_period(point.get("period")) or is_forecast_period(point.get("nature")) or point.get("forecast") is True or point.get("is_forecast") is True or point.get("is_actual") is False:
                blocked("forecast_point", "预测图点不能用实际值认证为历史已实现图点。")
                continue
            point_context = {**contextual, **{k: point[k] for k in ("subject", "scope", "currency") if k in point}}
            if not chart_series_eligible(point_context) or point.get("series_name") not in {None, series.get("name")}:
                blocked("point_scope_mismatch", "图点的对象、币种或系列名称与可核准的公司整体系列不一致。")
                continue
            if point.get("metric") not in {None, metric, series.get("metric")}:
                blocked("point_metric_mismatch", "图点与系列的指标不一致。")
                continue
            if point.get("unit") not in {None, series.get("unit")}:
                blocked("point_unit_mismatch", "图点与系列单位不一致，未隐式换算。")
                continue
            from .chart_coverage import _period as chart_period
            period = _period(chart_period(point.get("period"), series.get("period_basis")))
            if period is None:
                blocked("point_period_missing", "图点未明确可核验的年份和期间。")
                continue
            basis = series.get("period_basis")
            if (basis == "annual" and not period.endswith("FY") or basis == "quarterly" and not re.fullmatch(r"20\d{2}Q[1-4]", period)
                    or basis == "cumulative" and not period.endswith(("9M", "H1", "H2", "Q1"))):
                blocked("point_interval_mismatch", "系列的年度、累计或单季定义与图点期间冲突。")
                continue
            source, ids = None, []
            unit = series.get("unit", "")
            if metric in {"revenue_yoy", "parent_profit_yoy"} and unit in {"%", "百分比"}:
                derived = _yoy(ledger, documents, report_id, metric.removesuffix("_yoy"), period)
                if derived:
                    source, ids = derived["value"], derived["fact_ids"]
            else:
                scale = Decimal(1) if unit in {"%", "百分比"} else _SCALES.get(unit)
                if scale is None:
                    continue
                candidates = _candidates(ledger, documents, report_id, metric, period, "%" if unit in {"%", "百分比"} else "CNY")
                amount = _unique(candidates)
                if amount is not None:
                    source, ids = amount / scale, sorted(f["id"] for f in candidates)
            if source is None or _numeric(point.get("value")) is None:
                continue
            if point.get("approximate") or point.get("read_method") == "axis_estimate":
                low, high = _numeric(point.get("lower")), _numeric(point.get("upper"))
                visual = _numeric(point.get("value"))
                if low is None or high is None or low > high or not low <= visual <= high:
                    blocked("invalid_visual_range", "估读区间缺失或与该图点读数不一致。")
                    continue
                status = "approximate_consistent" if low <= source <= high else "conflict"
            else:
                status = "matched" if _same_display(source, point["value"]) else "conflict"
            results.append({"metric": metric, "period": period.replace("9M", "Q1-Q3"), "unit": unit,
                "source_value": str(source), "visual_value": point["value"], "status": status, "fact_ids": ids,
                "proof_kind": "shared_registered_point", "scope": "仅核对该图点，不由单点证明趋势或整图。"})
    return results, blocks


def _chart_checks(observation, ledger, documents):
    return _chart_review(observation, ledger, documents)[0]


def _restore_blocked_legacy_evidence(finding):
    for evidence in finding.get("evidence") or []:
        relevant = [b for b in finding.get("shared_fact_blocks") or []
            if b["side"] == evidence.get("side") and "numeric_level" in b["blocked_components"]]
        if not relevant:
            previous = evidence.pop("fact_reuse_block", None)
            if previous:
                original = evidence.get("model_assessment")
                if original is not None and "fact_reuse" not in evidence:
                    for key in ("status", "evaluated_as", "explanation", "follow_up"):
                        if key in original:
                            evidence[key] = copy.deepcopy(original[key])
                        else:
                            evidence.pop(key, None)
                elif previous.get("reason"):
                    evidence["explanation"] = evidence.get("explanation", "").replace(previous["reason"], "").strip()
            continue
        original = evidence.get("model_assessment")
        had_reuse = "fact_reuse" in evidence or "fact_reuse_block" in evidence
        evidence.pop("fact_reuse", None)
        if original is not None and had_reuse:
            for key in ("status", "evaluated_as", "explanation", "follow_up"):
                if key in original:
                    evidence[key] = copy.deepcopy(original[key])
                else:
                    evidence.pop(key, None)
        note = "统一证据守卫未认证本期数字：" + "；".join(dict.fromkeys(b["reason"] for b in relevant))
        evidence["fact_reuse_block"] = {"reason_codes": sorted({b["reason_code"] for b in relevant}), "reason": note,
            "scope": "撤销旧层数字复用覆盖；保留原模型意见不等于该数字已获原格认证。"}
        base = evidence.get("explanation", "")
        if note not in base:
            evidence["explanation"] = (base + " " + note).strip()


def _attach_shared_evidence(snapshot, documents, *, statement_scope_guard, rules_version=RULES_VERSION, context_policy=None, literal_policy=None):
    from .analysis_planning import fact_statement_scope_gaps
    from .literal_income_review import required_policy
    required_literal_policy = required_policy(snapshot)
    active_literal_policy = literal_policy
    if literal_policy is not None:
        from .literal_income_review import POLICY as LITERAL_POLICY
        from .literal_income_review import eligible
        if literal_policy != LITERAL_POLICY:
            raise ValueError("独立原文数字核对策略无法校验")
        active_literal_policy = literal_policy if eligible(snapshot) or required_literal_policy else None
    elif required_literal_policy is not None:
        active_literal_policy = required_literal_policy
    ledger = build_shared_ledger(snapshot, documents, rules_version=rules_version, context_policy=context_policy,
        literal_policy=active_literal_policy)
    snapshot["shared_fact_ledger"] = ledger
    for finding in snapshot.get("findings") or []:
        reviews = [_report_review(finding[side], side, ledger, documents)
            for side in ("old", "new") if finding.get(side)]
        finding["shared_fact_checks"] = [check for checks, _ in reviews for check in checks]
        finding["shared_fact_blocks"] = [block for _, blocks in reviews for block in blocks]
        _restore_blocked_legacy_evidence(finding)
        for evidence in finding.get("evidence") or [] if statement_scope_guard else []:
            point = finding.get(evidence.get("side")) or {}
            gaps = fact_statement_scope_gaps(point)
            if context_policy is not None:
                # New same-page inheritance never broadens a single-metric
                # check into validation of sibling amounts or causal prose.
                for check in finding["shared_fact_checks"]:
                    if (check.get("side") == evidence.get("side") and
                            (check.get("period_binding") or {}).get("method") == "same_page_current_report_event_and_title"):
                        gaps.extend(check.get("unproven_components") or [])
                gaps = list(dict.fromkeys(gaps))
            if gaps and evidence.get("status") == "supports":
                # Preserve the original claim assessment, citations and statement.
                # Only the scope-wide certification is withheld downstream.
                evidence.setdefault("statement_scope_original", {key: copy.deepcopy(evidence.get(key))
                    for key in ("status", "explanation", "follow_up")})
                evidence["status"] = "insufficient"
                evidence["statement_scope_guard"] = {"unproven_components": gaps,
                    "scope": "原文保留；单项依据不扩展为整句所有指标、预测或原因的事实认证。"}
                evidence["explanation"] = "；".join(gaps)
                evidence["follow_up"] = ["按指标、期间及实际/预测分别复核，保留完整原文和原有单项评价。"]
    for observation in (snapshot.get("chart_review") or {}).get("observations") or []:
        checks, blocks = _chart_review(observation, ledger, documents)
        if checks or "registered_point_checks" in observation:
            observation["registered_point_checks"] = checks
        if blocks or "registered_point_blocks" in observation:
            observation["registered_point_blocks"] = blocks
    if active_literal_policy is not None:
        from .literal_income_review import POLICY, POLICY_FIELD, REVIEW_FIELD, build_literal_income_review
        if active_literal_policy != POLICY or rules_version != RULES_VERSION:
            raise ValueError("独立原文数字核对策略无法校验")
        literal_review = build_literal_income_review(snapshot, ledger, documents)
        if literal_review is not None:
            snapshot[POLICY_FIELD], snapshot[REVIEW_FIELD] = active_literal_policy, literal_review
        else:
            snapshot.pop(POLICY_FIELD, None)
            snapshot.pop(REVIEW_FIELD, None)
    if rules_version == RULES_VERSION:
        from .research_source_identity import restrict_research_findings
        restrict_research_findings(snapshot)
    return ledger


def attach_shared_evidence(snapshot, documents):
    """New analysis always uses the complete-statement guard and records it."""
    from .literal_income_review import POLICY as LITERAL_POLICY
    from .literal_income_review import validate_required_records
    from .research_period_context import POLICY
    validate_required_records(snapshot, allow_unbuilt=True)
    return _attach_shared_evidence(snapshot, documents, statement_scope_guard=True, context_policy=POLICY,
        literal_policy=LITERAL_POLICY)


def verify_shared_evidence(snapshot, documents):
    from .literal_income_review import validate_required_records
    validate_required_records(snapshot)
    ledger = snapshot.get("shared_fact_ledger", {})
    if ledger.get("schema_version") != VERSION:
        raise ValueError("统一证据层版本无法校验")
    if "rules_version" in ledger and ledger["rules_version"] not in {RULES_VERSION, _PREVIOUS_RULES_VERSION}:
        raise ValueError("统一证据规则版本无法校验")
    context_policy = ledger.get("report_period_context_policy")
    if "report_period_context_policy" in ledger:
        from .research_period_context import POLICY
        if ledger.get("rules_version") != RULES_VERSION or context_policy != POLICY:
            raise ValueError("统一证据报告期上下文规则无法校验")
    from .literal_income_review import POLICY as LITERAL_POLICY
    from .literal_income_review import POLICY_FIELD, REVIEW_FIELD
    literal_policy = snapshot.get(POLICY_FIELD)
    if ledger.get(POLICY_FIELD) != literal_policy or (POLICY_FIELD in ledger) != (POLICY_FIELD in snapshot):
        raise ValueError("独立原文数字核对策略与冻结证据台账不一致")
    if POLICY_FIELD in snapshot:
        if (literal_policy != LITERAL_POLICY or ledger.get("rules_version") != RULES_VERSION
                or not isinstance(snapshot.get(REVIEW_FIELD), dict)
                or snapshot[REVIEW_FIELD].get("schema_version") != LITERAL_POLICY):
            raise ValueError("独立原文数字核对策略或记录无法校验")
    elif REVIEW_FIELD in snapshot:
        raise ValueError("独立原文数字核对记录缺少明确策略")
    revision = snapshot.get("analysis_revision") or {}
    legacy = "rules_version" not in ledger and (
        revision.get("version"), revision.get("rules_sha256")) in _LEGACY_RULE_REVISIONS
    # Share the large original proof bundle; copy only fields changed by attach.
    expected = {**snapshot, "findings": [{**f, "evidence": [dict(e) for e in f.get("evidence") or []]}
        for f in snapshot.get("findings") or []],
        "chart_review": {**(snapshot.get("chart_review") or {}), "observations":
            [dict(o) for o in (snapshot.get("chart_review") or {}).get("observations") or []]}}
    for finding in expected["findings"]:
        for evidence in finding["evidence"]:
            has_guard = "statement_scope_guard" in evidence
            has_original = "statement_scope_original" in evidence
            if legacy and (has_guard or has_original):
                raise ValueError("统一证据旧规则记录混入整句范围守卫")
            if not legacy and (has_guard or has_original):
                original = evidence.get("statement_scope_original")
                if (not has_guard or not has_original or not isinstance(original, dict)
                        or set(original) != {"status", "explanation", "follow_up"}
                        or original.get("status") != "supports"):
                    raise ValueError("统一证据整句范围守卫缺少原始评价")
                # Rebuild the guard from the preserved pre-guard assessment;
                # starting from today's insufficient status would be a no-op.
                evidence.update(copy.deepcopy(original))
                evidence.pop("statement_scope_guard")
                evidence.pop("statement_scope_original")
    _attach_shared_evidence(expected, documents, statement_scope_guard=not legacy,
        rules_version=ledger.get("rules_version", _PREVIOUS_RULES_VERSION), context_policy=context_policy,
        literal_policy=literal_policy)
    if "rules_version" not in ledger:
        # Missing markers are historical data, never added during replay.
        expected["shared_fact_ledger"].pop("rules_version")
    actual_checks = [f.get("shared_fact_checks") or [] for f in snapshot.get("findings") or []]
    actual_points = [o.get("registered_point_checks") or [] for o in (snapshot.get("chart_review") or {}).get("observations") or []]
    def evidence_state(value):
        return [[{key: e.get(key) for key in ("status", "evaluated_as", "explanation", "follow_up", "fact_reuse", "fact_reuse_block",
                    "statement_scope_original", "statement_scope_guard")}
            for e in f.get("evidence") or []] for f in value.get("findings") or []]
    if (snapshot["shared_fact_ledger"] != expected["shared_fact_ledger"]
        or actual_checks != [f.get("shared_fact_checks") or [] for f in expected["findings"]]
        or [f.get("shared_fact_blocks") or [] for f in snapshot.get("findings") or []] != [f.get("shared_fact_blocks") or [] for f in expected["findings"]]
        or actual_points != [o.get("registered_point_checks") or [] for o in expected["chart_review"]["observations"]]
        or [o.get("registered_point_blocks") or [] for o in (snapshot.get("chart_review") or {}).get("observations") or []] != [o.get("registered_point_blocks") or [] for o in expected["chart_review"]["observations"]]
        or evidence_state(snapshot) != evidence_state(expected)
        or snapshot.get(POLICY_FIELD) != expected.get(POLICY_FIELD)
        or snapshot.get(REVIEW_FIELD) != expected.get(REVIEW_FIELD)):
        raise ValueError("统一证据复用记录与原格、期间或公式不一致")
