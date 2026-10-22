"""Source-bound synthesis of several institutions, separate from temporal change.

Only frozen, exactly located report statements participate. Consensus describes
what the selected institutions say; it never certifies truth or future results.
No model calls, file writes, or mutable cross-task state are used here.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .domain import Document, text_digest

SYNTHESIS_VERSION = "research-synthesis-1.0"


def rules_digest():
    """Fingerprint interpretation dependencies for replay compatibility."""
    root = Path(__file__).parent
    digest = hashlib.sha256()
    for name in ("research_synthesis.py", "research_table_facts.py", "research_target_prices.py", "research_source_identity.py", "critical_topics.py", "research_review.py", "domain.py"):
        digest.update(name.encode("utf-8"))
        digest.update((root / name).read_bytes())
    return digest.hexdigest()


_UNKNOWN = {"", "unknown", "未知", "未说明", "不详", "未记录", "不适用", "n/a", "none"}
_METRICS = {"归母利润": "归母净利润", "归属于母公司股东的净利润": "归母净利润",
            "归属于上市公司股东的净利润": "归母净利润"}
_TOPIC_METRICS = {"dividend_per_share": "每股分红", "dividend_payout_ratio": "现金分红率",
                  "dividend_yield": "股息率", "buyback_budget": "回购预算", "investment_rating": "投资评级",
                  "eps": "每股收益", "pe": "市盈率", "target_price": "目标价",
                  "disclosed_risk_list": "风险清单", "disclosed_risk_item": "风险事项"}
_DIRECTIONS = {"positive": "积极", "optimistic": "积极", "bullish": "积极", "看好": "积极",
               "乐观": "积极", "积极": "积极", "negative": "谨慎", "pessimistic": "谨慎",
               "bearish": "谨慎", "看空": "谨慎", "悲观": "谨慎", "谨慎": "谨慎",
               "neutral": "中性", "中性": "中性"}
_LABELS = {"company": "公司", "subject": "业务对象", "period": "分析期间", "nature": "事实或预测属性",
           "measure": "金额、增速或比率", "scope": "统计范围", "basis": "调整口径",
           "period_type": "单季或累计口径", "unit": "单位", "constraint": "预测限定条件",
           "data_as_of": "资料所对应的信息时点", "currency": "目标价币种",
           "security_class": "目标价股类", "scenario": "目标价情景"}
_VARIABLES = {
    "收入": "核对销量、产品价格、业务结构与汇率对收入的影响。",
    "利润": "核对收入、毛利率、费用率、税率及非经常性损益假设。",
    "毛利": "核对产品组合、售价、原材料成本与汇率假设。",
    "现金": "核对应收、存货、应付及现金收付的实际变化。",
    "目标价": "核对目标期限、目标盈利、估值方法、估值倍数与基准股价。",
    "评级": "核对评级定义、比较基准、预期收益阈值与评价期限。",
    "分红": "核对董事会方案、股东大会进展、分红基数及实施时间。",
    "回购": "核对回购方案、金额区间、价格上限、实施进度及资金来源。",
}


def _plain(value):
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


def _text(value):
    return str(value or "").strip()


def _known(value):
    return _text(value).lower() not in _UNKNOWN


def _normal(value):
    return re.sub(r"\s+", "", _text(value))


def _period(value):
    value = _normal(value).upper()
    value = re.sub(r"^(20\d{2})(?:年|年度|FY|全年)?$", r"\1FY", value)
    value = value.replace("年", "")
    for before, after in (("前三季度", "9M"), ("Q1-Q3", "9M"), ("第一季度", "Q1"),
                          ("一季度", "Q1"), ("第二季度", "Q2"), ("二季度", "Q2"),
                          ("第三季度", "Q3"), ("三季度", "Q3"), ("第四季度", "Q4"),
                          ("四季度", "Q4"), ("上半年", "H1"), ("下半年", "H2")):
        value = value.replace(before, after)
    return value


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _quantity(point):
    quantity = _plain(point.get("quantity")) or {}
    if not isinstance(quantity, dict):
        return {}
    return quantity


def _bind_single_value(point, document):
    """Bind one metric-local number only; vectors and mixed years go elsewhere."""
    if point.get("quantity"):
        return point
    claim = point.get("claim") or {}
    raw, period = _text(claim.get("raw_metric")), _period(claim.get("period"))
    quote = point.get("verified_quote") or point.get("quote") or {}
    text = _normal(quote.get("text"))
    if (claim.get("kind") not in {"fact", "forecast"} or not raw or not period
            or len(set(re.findall(r"20\d{2}", text))) != 1
            or re.search(r"20\d{2}", period) is None
            or re.search(r"20\d{2}", period)[0] not in text):
        return point
    number = r"([-+]?\d+(?:,\d{3})*(?:\.\d+)?)"
    suffix = r"(亿元|百万元|万元|元|亿|%|％|个百分点)"
    pattern = re.escape(_normal(raw)) + r"([^。；;，,]{0,14}?)" + number + r"\s*" + suffix
    candidates = []
    for match in re.finditer(pattern, text):
        lead, value, unit = match.groups()
        measure = claim.get("measure")
        percentage = unit in {"%", "％", "个百分点"}
        if ((measure == "amount" and (percentage or re.search(r"增长|增速|同比|环比|下降", lead)))
                or (measure in {"growth_rate", "ratio"} and not percentage)
                or measure not in {"amount", "growth_rate", "ratio"}):
            continue
        candidates.append((value.replace(",", ""), unit))
    if len(candidates) != 1:
        return point
    value, unit = candidates[0]
    subject = _text(claim.get("subject"))
    scope = "公司整体" if subject in {"公司整体", "公司", document.meta.company} else subject
    period_type = "annual" if period.endswith("FY") else "quarterly" if re.fullmatch(
        r"20\d{2}Q[1-4]", period) else "cumulative" if period.endswith(("H1", "9M")) else ""
    quantity = {"company": document.meta.company, "metric": claim.get("metric"), "period": period,
                "period_type": period_type, "scope": scope, "basis": "未说明",
                "nature": "actual" if claim["kind"] == "fact" else "forecast", "unit": unit, "value": value}
    return {**point, "quantity": quantity, "source_binding": "单指标单期间原句绑定"}


def _finite(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _constraint(point):
    # Only protect qualifiers actually attached to this atom. Never infer a
    # point forecast from a paragraph containing approximate/conditional values.
    explicit = point.get("constraint_type") or point.get("relation")
    if explicit and explicit not in {"point", "exact"}:
        return str(explicit)
    quote = point.get("verified_quote") or point.get("quote") or {}
    text = str(quote.get("text") or "")
    found = []
    for name, pattern in (("lower_bound", r"不低于|不少于|至少|下限"),
                          ("upper_bound", r"不超过|不高于|至多|上限"),
                          ("approximate", r"大约|约为|约\d|左右|接近"),
                          ("conditional", r"如果|假设|若|条件下|为条件|为前提|情景|场景"),
                          ("range", r"区间|介于|上下浮动|±")):
        if re.search(pattern, text):
            found.append(name)
    return "+".join(found) if found else "point"


def _located_quote(point, document, valid_documents):
    quote = _plain(point.get("verified_quote") or point.get("quote")) or {}
    if not isinstance(quote, dict) or quote.get("document_id") != document.id:
        return None
    if not valid_documents[document.id]:
        return None
    page = next((p for p in document.pages if p.number == quote.get("page") and p.status == "text"), None)
    text = quote.get("text")
    if page is None or not isinstance(text, str) or not text:
        return None
    if any(k in quote for k in ("start", "end", "source_sha256", "text_sha256")):
        start, end = quote.get("start"), quote.get("end")
        if (not isinstance(start, int) or not isinstance(end, int) or start < 0 or end <= start
                or end > len(page.text) or page.text[start:end] != text
                or quote.get("source_sha256") != document.sha256
                or quote.get("text_sha256") != document.text_sha256):
            return None
    else:
        start = page.text.find(text)
        if start < 0:
            return None
        end = start + len(text)
    return {**quote, "start": start, "end": end, "source_sha256": document.sha256,
            "text_sha256": document.text_sha256, "location": dict(page.location)}


def _iter_points(snapshot):
    """Assessment data wins over extraction data; quote identity deduplicates."""
    current_sources = set()
    findings = snapshot.get("findings") or (snapshot.get("research_collection_result") or {}).get("findings") or (
        snapshot.get("single_report_result") or {}).get("findings") or []
    for finding in findings:
        for side in ("old", "new"):
            point = _plain(finding.get(side))
            if isinstance(point, dict):
                quote = point.get("verified_quote") or point.get("quote") or {}
                if quote.get("document_id"):
                    current_sources.add(quote["document_id"])
                assessments = [a for a in finding.get("evidence", []) if a.get("side") == side]
                yield point, assessments, str(finding.get("id") or "")
    for document_id, extraction in (snapshot.get("extractions") or {}).items():
        # Current findings are the versioned authority for a report. After a
        # correction, the older extraction quote/claim must not reappear as a
        # second opinion merely because its original identity is different.
        if document_id in current_sources:
            continue
        extraction = _plain(extraction)
        if isinstance(extraction, dict):
            extraction = [p for group in ("narrative", "financial", "outlook", "risks")
                          for p in extraction.get(group, [])]
        if isinstance(extraction, list):
            for point in extraction:
                point = _plain(point)
                if isinstance(point, dict):
                    yield point, [], ""


def _topic_points(document, *, content_scope_policy=None):
    """Use the existing exact-span annual-vector and important-theme binders.

    This path matters when selected-extraction deliberately leaves quantity
    empty. A published number can be displayed without pretending its economic
    scope and accounting adjustments have already been established.
    """
    from .critical_topics import CONTENT_SCOPE_POLICY, _observe_v3, observe_current_topics

    if content_scope_policy not in (None, CONTENT_SCOPE_POLICY):
        raise ValueError("综合分析的重要主题内容范围策略无法识别")
    observer = observe_current_topics if content_scope_policy == CONTENT_SCOPE_POLICY else _observe_v3
    for candidates in observer(document).values():
        for row in candidates:
            if row.get("value") is None or row.get("metric") not in {
                    *_TOPIC_METRICS, "归母净利润", "归母利润"}:
                continue
            metric = _TOPIC_METRICS.get(row["metric"], row["metric"])
            numeric = _finite(row["value"]) is not None
            kind = "rating" if row["metric"] == "investment_rating" else "risk" if not numeric else "forecast"
            # A company plan and a broker estimate remain different natures.
            nature = "forecast" if row.get("modality") == "broker_forecast" or row["metric"] in {
                "target_price", "eps"} else "reported_plan"
            if kind in {"rating", "risk"}:
                nature = kind
            quantity = None
            if numeric:
                quantity = {"company": document.meta.company, "metric": metric,
                            "period": row.get("period") or "", "period_type": "annual" if re.fullmatch(
                                r"20\d{2}", str(row.get("period") or "")) else "",
                            "scope": "公司整体", "basis": "未说明", "nature": nature,
                            "unit": row.get("unit") or "", "value": row["value"]}
            yield {"id": row["id"], "topic": metric, "statement": row.get("exact_term") or row["quote"]["text"],
                   "stance": "未单独判断", "rationale": "", "quote": row["quote"], "verified_quote": row["quote"],
                   "quantity": quantity, "relation": row.get("relation"), "source_binding": "重要主题原文绑定",
                   "reported_nature": nature, "reported_value": str(row["value"]),
                   "reported_upper": row.get("upper"), "comparison_blockers": row.get("comparison_blockers", []),
                   **{key: row.get(key, "") for key in ("currency", "security_class", "scenario", "target_role", "target_binding")
                      if row["metric"] == "target_price"},
                   "claim": {"kind": kind, "subject": "公司整体", "metric": metric,
                             "raw_metric": row["metric"], "period": row.get("period"),
                             "measure": "amount" if numeric and row.get("unit") != "%" else
                                        "ratio" if numeric else "qualitative"}}


def _table_points(document):
    from .research_table_facts import annual_table_observations

    result = annual_table_observations(document)
    points = []
    for index, row in enumerate(result["observations"], 1):
        quantity = {key: row[key] for key in ("metric", "period", "period_type", "nature", "unit", "value")}
        quantity.update(company=document.meta.company, scope="公司整体", basis="未说明")
        label = "历史列示" if row["nature"] == "actual" else "机构预测"
        points.append({"id": f"annual-table-{row['page']}-{index}", "topic": row["metric"],
            "statement": f"{row['period']}年{row['metric']}（{label}）：{row['value']}{row['unit']}。",
            "quote": row["quote"], "verified_quote": row["quote"], "quantity": quantity,
            "stance": "未单独判断", "rationale": "", "relation": "point", "source_binding": row["binding"]["method"],
            "reported_value": row["raw_value"], "original_unit": row["raw_unit"], "table_binding": row["binding"],
            "claim": {"kind": "fact" if row["nature"] == "actual" else "forecast", "subject": "公司整体",
                      "metric": row["metric"], "raw_metric": row["raw_metric"],
                      "period": row["period"], "measure": row["measure"]}})
    return points, result["gaps"]


def _observation(point, assessments, finding_id, document, quote):
    claim, quantity = point.get("claim") or {}, _quantity(point)
    metric = _METRICS.get(_text(claim.get("metric")), _text(claim.get("metric"))) or _text(point.get("topic"))
    kind = _text(claim.get("kind")) or "unknown"
    nature = point.get("reported_nature") or ("actual" if kind == "fact" else "forecast" if kind == "forecast" else kind)
    company = document.meta.company
    subject = _text(claim.get("subject"))
    if subject in {company, company + "股份有限公司", "公司", "公司整体", "集团整体"}:
        subject = "公司整体"
    statuses = [str(a.get("status") or "insufficient") for a in assessments]
    if any(a.get("fact_reuse", {}).get("unproven_components") for a in assessments):
        evidence_status = "insufficient"
    elif any(s in {"conflicts", "partial_conflict"} for s in statuses):
        evidence_status = "conflicts"
    elif statuses and all(s == "supports" for s in statuses):
        evidence_status = "supports"
    else:
        evidence_status = "insufficient"
    tokens = re.findall(r"[-+]?\d+(?:,\d{3})*(?:\.\d+)?", quote["text"])
    numeric_located = (_finite(quantity.get("value")) is not None and any(
        _finite(token.replace(",", "")) == _finite(quantity.get("value")) for token in tokens))
    raw_value, raw_unit = _text(quantity.get("value")), _text(quantity.get("unit"))
    value, unit, normalization = raw_value, raw_unit, None
    if "每股" in metric and raw_unit in {"元/股（原文）", "元／股", "元/股"}:
        unit = "元/股"
    scales = {"元": Decimal("0.00000001"), "万元": Decimal("0.0001"), "百万元": Decimal("0.01"),
              "亿元": Decimal("1"), "亿": Decimal("1")}
    # Explicit metric and unit scale only. Never convert currencies or per-share
    # values; preserve the actual source number and native unit alongside it.
    if (raw_unit in scales and _finite(raw_value) is not None and claim.get("measure") == "amount"
            and "每股" not in metric and not re.search(r"目标价|股价", metric)):
        converted = _finite(raw_value)*scales[raw_unit]
        unit, value = "亿元", "0" if converted == 0 else format(converted.normalize(), "f")
        normalization = {"raw_value": raw_value, "raw_unit": raw_unit, "factor": str(scales[raw_unit]),
                         "formula": f"{raw_value}{raw_unit}×{scales[raw_unit]}＝{value}亿元",
                         "scope": "仅换算原文明确金额数量级，未换汇或认证经济口径。"}
    direction = _DIRECTIONS.get(_text(point.get("stance")), "")
    direction_basis = "已提取的明确立场" if direction else ""
    # Direction is the literal movement of this indicator, not an investment
    # sentiment. Lower costs, for example, are never labelled pessimistic.
    if not direction and _known(claim.get("raw_metric")) and kind != "rating":
        raw = re.escape(_normal(claim["raw_metric"]))
        text = _normal(quote["text"])
        motions = re.findall(raw + r"([^。；;，,]{0,10}?)(增长|上升|提升|下降|下滑|降低|持平)", text)
        literal = set()
        for prefix, verb in motions:
            if re.search(r"不|未|难以|停止|扭转|并非|放缓|增幅|降幅|增速|增长率", prefix):
                continue
            literal.add("上升" if verb in {"增长", "上升", "提升"} else "下降" if verb != "持平" else "持平")
        if len(literal) == 1:
            direction, direction_basis = next(iter(literal)), "同一指标原文明示的升降方向"
    target_identity = {"currency": "", "security_class": "", "scenario": "", "target_role": ""}
    target_blockers = []
    if metric == "目标价":
        from .research_target_prices import _currency, _scenario_binding, _security

        currency = _text(point.get("currency") or quantity.get("currency")) or _currency(quote["text"])
        scenario, _ = _scenario_binding(quote["text"], raw_value, currency) if _finite(raw_value) is not None else ("scenario_unresolved", None)
        target_identity = {"currency": currency,
            "security_class": _text(point.get("security_class") or quantity.get("security_class")) or _security(quote["text"]),
            "scenario": _text(point.get("scenario")) or scenario,
            "target_role": _text(point.get("target_role")) or ("main_target" if scenario == "main_target" else "scenario_target")}
        if re.search(r"取消|撤销|撤回|终止|不再|未获通过|否决|未计划|不计划", quote["text"]):
            target_blockers.append("negated_or_cancelled")
    return {"document_id": document.id, "finding_id": finding_id, "point_id": _text(point.get("id")),
            "company": company, "institution": _text(document.meta.institution), "title": document.meta.title,
            "published_at": str(document.meta.published_at or ""), "date_conflict": document.meta.date_conflict,
            "date_note": document.meta.date_note, "source_url": document.meta.source_url,
            "statement": _text(point.get("statement")) or quote["text"], "quote": quote,
            "rationale": "" if _text(point.get("rationale")) == "经营理由须结合本项原文及历史证据核查。" else _text(point.get("rationale")), "evidence_status": evidence_status,
            "assessments": assessments, "kind": kind, "nature": nature,
            "topic": metric or "主题未明确", "metric": metric, "subject": subject,
            "period": _period(quantity.get("period") or claim.get("period")),
            "period_type": _text(quantity.get("period_type")), "measure": _text(claim.get("measure")),
            "scope": _text(quantity.get("scope")) or (subject if claim.get("measure") == "qualitative" else ""), "basis": _text(quantity.get("basis")),
            "unit": unit, "value": value, "raw_value": raw_value, "raw_unit": raw_unit,
            "unit_normalization": normalization,
            "quantity_company": _text(quantity.get("company")),
            "quantity_nature": _text(quantity.get("nature")),
            "numeric_located": numeric_located,
            "constraint": _constraint(point), "direction": direction, "direction_basis": direction_basis,
            "rating_definition": _normal(point.get("rating_definition")),
            "rating_horizon": _normal(point.get("rating_horizon")),
            "rating_benchmark": _normal(point.get("rating_benchmark")),
            "data_as_of": _text(point.get("data_as_of")), "source_binding": point.get("source_binding", "已抽取观点原文"),
            "reported_value": point.get("reported_value", ""), "reported_upper": point.get("reported_upper"),
            "comparison_blockers": list(dict.fromkeys([*(point.get("comparison_blockers") or []), *target_blockers])),
            "table_binding": point.get("table_binding"), **target_identity,
            **({"target_binding": point["target_binding"]} if point.get("target_binding") else {})}


def _key(observation):
    fields = ("company", "subject", "metric", "nature", "measure", "period", "period_type",
              "scope", "basis", "unit", "constraint", "data_as_of")
    key = tuple(observation.get(k, "") for k in fields)
    if observation.get("metric") == "目标价":
        key += tuple(observation.get(k, "") for k in ("currency", "security_class", "scenario", "target_role"))
    return key


def _latest_per_institution(rows):
    groups, current, history = defaultdict(list), [], []
    for row in rows:
        # Missing institution is source-specific, never a fabricated institution.
        groups[row["institution"] or "source:" + row["document_id"]].append(row)
    for candidates in groups.values():
        if all(_date(r["published_at"]) and not r["date_conflict"] for r in candidates):
            latest = max(r["published_at"] for r in candidates)
            current.extend(r for r in candidates if r["published_at"] == latest)
            history.extend({**r, "history_reason": "同机构同口径已有更晚报告；仅保留作历史追溯。"}
                           for r in candidates if r["published_at"] < latest)
        else:
            # Unknown/conflicting dates cannot silently supersede another view.
            current.extend(candidates)
    return current, history


def _numeric_problems(rows):
    problems = []
    required = ("subject", "period", "period_type", "scope", "basis", "unit", "measure")
    missing = [k for k in required if any(not _known(r[k]) for r in rows)]
    if missing:
        problems.append("缺少" + "、".join(_LABELS[k] for k in missing) + "，不能认定为同口径数值。")
    if any(_finite(r["value"]) is None for r in rows):
        problems.append("未取得每家机构完整、有限的数值，未用原文中的其他数字代填。")
    if any(not r["numeric_located"] for r in rows):
        problems.append("已有数值记录未在本项已核引文中定位，停止自动求差。")
    if any(r["quantity_company"] != r["company"] for r in rows):
        problems.append("金额记录的公司与研报公司不一致或未明确。")
    if any(r["quantity_nature"] != r["nature"] for r in rows):
        problems.append("金额记录与观点的实际数／预测属性不一致。")
    if any(r["constraint"] not in {"point", "exact"} for r in rows):
        problems.append("原文含上下限、约数、区间或条件，不能当作普通点预测求差。")
    problems.extend(_target_problems(rows))
    return problems


def _target_problems(rows):
    if rows[0]["metric"] != "目标价":
        return []
    problems = []
    if any(row.get("currency") not in {"CNY", "HKD", "USD"} for row in rows):
        problems.append("目标价币种未明确，未换汇或跨币种求差。")
    if any(row.get("security_class") not in {"A", "H"} for row in rows):
        problems.append("目标价未明确绑定A股或H股，不按币种推断股类。")
    if any(row.get("scenario") in {None, "", "scenario_unresolved"} for row in rows):
        problems.append("目标价的情景未唯一绑定，不把乐观或悲观情景当作主目标价。")
    if any(row.get("comparison_blockers") or row.get("target_role") == "scenario_target" for row in rows):
        problems.append("目标价带条件、情景、撤回或其他限制，未按普通主目标价求差。")
    return problems


def _variables(metric):
    return [text for key, text in _VARIABLES.items() if key in metric] or [
        "核对该主题的业务范围、观察期间、直接经营事实与原文明示假设。"]


def _reported_forecast_comparison(rows):
    """Confirm what forecasts say, independently of economic equivalence.

    Missing accounting adjustment is a boundary on interpretation, not a reason
    to hide an exactly bound, same-year, same-metric published forecast gap.
    """
    required = ("company", "subject", "metric", "period", "unit", "measure")
    if (any(r["nature"] != "forecast" or r["constraint"] not in {"point", "exact"} for r in rows)
            or any(not _known(r[k]) for r in rows for k in required)
            or any(_finite(r["value"]) is None for r in rows)
            or any(not r["numeric_located"] for r in rows)
            or any(r["quantity_company"] != r["company"] or r["quantity_nature"] != "forecast" for r in rows)
            or any(r.get("comparison_blockers") for r in rows) or _target_problems(rows)):
        return None
    grouped = defaultdict(set)
    for row in rows:
        grouped[row["institution"]].add(_finite(row["value"]))
    if any(len(v) > 1 for v in grouped.values()):
        return None
    values = [next(iter(v)) for v in grouped.values()]
    low, high, unit, metric = min(values), max(values), rows[0]["unit"], rows[0]["metric"]
    if metric == "目标价":
        from .research_target_prices import target_price_label

        metric = target_price_label(rows[0])
    same = low == high
    attributed = "、".join(f"{institution}为{next(iter(grouped[institution]))}{unit}"
        for institution in sorted(grouped, key=lambda name: (next(iter(grouped[name])), name)))
    conclusion = (f"{len(grouped)}家机构对{rows[0]['period']}的{metric}列示点预测一致，为{low}{unit}。"
                  if same else f"{len(grouped)}家机构对{rows[0]['period']}的{metric}列示点预测存在分歧："
                  f"{attributed}；最低{low}{unit}、最高{high}{unit}，列示差额{high-low}{unit}。")
    result = _row(rows, "consensus" if same else "disagreements", conclusion +
                  "结论确认的是原文预测表述，未裁决未来实现或哪家机构更准确。",
                  differences=[] if same else [{"type": "reported_numeric", "label": "研报列示预测分歧",
                      "detail": f"同一目标期间的最高列示点预测－最低列示点预测＝{high-low}{unit}。"}])
    result["economic_comparability"] = "经济范围、调整项目及模型假设未独立认证；仅按相同字段比较原文列示。"
    result["numeric_range"] = {"low": str(low), "high": str(high), "gap": str(high-low),
                               "unit": unit, "formula": "最高列示点预测－最低列示点预测"}
    result["scope"] += "；" + result["economic_comparability"]
    if not same:
        result["inferred_causes"] = ["待验证解释：可能包含发布时点、可用信息或模型假设差异，尚未证明是纯机构观点矛盾。"]
    return result


def _row(rows, classification, conclusion, *, differences=(), reasons=()):
    institutions = sorted({r["institution"] for r in rows if r["institution"]})
    first = rows[0]
    dates = sorted({r["published_at"] for r in rows if r["published_at"]})
    notes = []
    if len(dates) > 1:
        notes.append("报告发布于" + "至".join((dates[0], dates[-1])) + "；信息时点不同，不能据差异认定谁更准确。")
    if any(not r["published_at"] or r["date_conflict"] for r in rows):
        notes.append("部分报告发布日期缺失或有冲突，未擅自判定机构观点的新旧次序。")
    if any(r["evidence_status"] != "supports" for r in rows):
        notes.append("部分观点的外部事实依据尚未闭合；原文已定位不等于结论已证实。")
    if first["nature"] == "forecast":
        notes.append("比较的是机构预测，未来实现情况尚未发生。")
    return {"id": "", "title": first["topic"], "classification": classification, "topic": first["topic"], "metric": first["metric"],
            "period": first["period"], "nature": first["nature"], "conclusion": conclusion,
            "source_ids": list(dict.fromkeys(r["document_id"] for r in rows)),
            "institution_count": len(institutions), "institutions": institutions, "sources": rows, "observations": rows,
            "differences": list(differences), "comparability_reasons": list(reasons),
            "verification_variables": _variables(first["metric"]), "inferred_causes": [],
            "scope": "；".join(notes) or "结论限于所选研报已定位的同口径表述。"}


def _classify(rows):
    institutions = {r["institution"] for r in rows if r["institution"]}
    metric = rows[0]["metric"] or "该主题"
    if any(row.get("source_identity") for row in rows):
        return _row(rows, "incomparable", f"{metric}的部分原文页出现与封面不一致的公司标题；保留各家观点，"
                    "暂不认定机构共识、分歧或计算差额。", reasons=["先核对原件异常页的公司归属。"])
    if metric == "目标价":
        from .research_target_prices import target_price_label

        metric = target_price_label(rows[0])
    if not all(r["institution"] for r in rows):
        return _row(rows, "incomparable", f"{metric}有来源未明确发布机构，未计入跨机构共识或分歧。",
                    reasons=["发布机构未明确。"])
    if len(institutions) < 2:
        return _row(rows, "unique_views", f"{metric}在当前同口径材料中仅见于一家机构；其他材料未提及不代表反对。")
    if rows[0]["kind"] == "rating":
        definitions = {(r["rating_definition"], r["rating_horizon"], r["rating_benchmark"]) for r in rows}
        if len(definitions) != 1 or any(not all(values) for values in definitions):
            return _row(rows, "incomparable", f"多家机构对{metric}给出评价，评级体系、期限或基准未统一，未比较评级高低。",
                        differences=[{"type": "rating_system", "label": "评级体系差异",
                                      "detail": "保留各家原评级及原定义；买入、增持、跑赢行业不能仅按字面换算。"}],
                        reasons=["必须同时取得相同的评级定义、评价期限和比较基准。"])
    missing = [key for key in ("metric", "subject", "period", "measure")
               if any(not _known(r[key]) for r in rows)]
    if missing:
        return _row(rows, "incomparable", f"多家机构讨论{metric}，但缺少完整对齐条件，暂不归为真实分歧。",
                    reasons=["未明确" + "、".join(_LABELS.get(k, "指标") for k in missing) + "。"])
    numeric = rows[0]["measure"] in {"amount", "growth_rate", "ratio"}
    if numeric:
        problems = _numeric_problems(rows)
        if problems:
            if (reported := _reported_forecast_comparison(rows)) is not None:
                return reported
            return _row(rows, "incomparable", f"{metric}的数值尚不能直接比较，未计算跨机构差额。", reasons=problems)
        by_institution = defaultdict(set)
        for row in rows:
            by_institution[row["institution"]].add(_finite(row["value"]))
        if any(len(values) > 1 for values in by_institution.values()):
            return _row(rows, "incomparable", f"{metric}在同机构最新材料中存在多个不同值，先核清机构内部口径。",
                        reasons=["同机构同口径的同日材料、重复提取或日期不明材料存在多个数值。"])
        values = [next(iter(v)) for v in by_institution.values()]
        if len(set(values)) == 1:
            return _row(rows, "consensus", f"{len(institutions)}家机构对{metric}同口径列示值一致，为{values[0]}{rows[0]['unit']}；这表示材料一致，不证明该值必然正确。")
        low, high = min(values), max(values)
        gap = high - low
        row = _row(rows, "disagreements",
                   f"{len(institutions)}家机构对{metric}的同口径列示值为{low}至{high}{rows[0]['unit']}，高低差{gap}{rows[0]['unit']}。这是跨机构数值差异，不是同机构前后修订。",
                   differences=[{"type": "numeric", "label": "同口径数值分歧",
                                 "detail": f"最高值减最低值＝{high}－{low}＝{gap}{rows[0]['unit']}"}])
        row["numeric_range"] = {"low": str(low), "high": str(high), "gap": str(gap),
                                "unit": rows[0]["unit"], "formula": "最高列示值－最低列示值"}
        row["inferred_causes"] = ["待验证解释：数值差异可能来自业务假设或信息时点差异；当前未将该原因认定为事实。"]
        return row
    if any(not _known(r["scope"]) for r in rows) and len({r["statement"] for r in rows}) > 1:
        return _row(rows, "incomparable", f"多家机构讨论{metric}，但业务范围未明确，保留观点并列。",
                    reasons=["定性判断的业务范围未明确，不能仅按正负情绪断定观点相反。"])
    directions = {r["direction"] for r in rows}
    compatible_directions = directions <= {"积极", "谨慎", "中性"} or directions <= {"上升", "下降", "持平"}
    if compatible_directions and len(directions) > 1:
        return _row(rows, "disagreements", f"多家机构对{metric}的明确评价方向不同：{'、'.join(sorted(directions))}；需结合各家理由及后续经营指标验证。",
                    differences=[{"type": "direction", "label": "评价方向分歧",
                                  "detail": "按已提取的明确立场比较，未由词语正负推断公司好坏。"}])
    if compatible_directions or len({_normal(r["statement"]) for r in rows}) == 1:
        row = _row(rows, "consensus", f"{len(institutions)}家机构对{metric}的已定位表述或明确方向一致；一致意见仍需事实与后续表现验证。")
        reasons = {_normal(r["rationale"]) for r in rows if _known(r["rationale"])}
        if len(reasons) > 1:
            row["differences"].append({"type": "explanation", "label": "理由表述不同",
                                       "detail": "各家理由的原文表述不同；尚未据此断定因果机制互相矛盾。"})
        return row
    return _row(rows, "incomparable", f"多家机构涉及{metric}，现有表述不足以确定方向一致或相反，保留各家的判断和理由。",
                differences=[{"type": "explanation", "label": "观点或解释未对齐",
                              "detail": "文字表述不同不自动等于意见冲突。"}])


def _cross_basis_rows(rows, existing):
    """Show why adjacent themes were not compared; never perform cross-key math."""
    coarse = defaultdict(list)
    for row in rows:
        coarse[(row["company"], row["metric"])].append(row)
    output = []
    for candidates in coarse.values():
        institutions = {r["institution"] for r in candidates if r["institution"]}
        keys = {_key(r) for r in candidates}
        if len(institutions) < 2 or len(keys) < 2:
            continue
        # A full matching cohort already explains that topic. Only add sources
        # left without any genuinely comparable cross-institution cohort.
        comparable_sources = {s["document_id"] for group in existing
                              if group["classification"] in {"consensus", "disagreements"}
                              and group["metric"] == candidates[0]["metric"] for s in group["sources"]}
        if all(r["document_id"] in comparable_sources for r in candidates):
            continue
        fields = [k for k in _LABELS if len({_normal(r[k]) for r in candidates}) > 1]
        labels = [_LABELS[k] for k in fields]
        reasons = ["、".join(labels) + "不同，未放入同一组数值或观点比较。"]
        difference_type = "timing" if set(fields) <= {"period", "data_as_of"} else "basis"
        output.append(_row(candidates, "incomparable",
            f"多家机构涉及{candidates[0]['metric']}，但{'、'.join(labels) or '主题口径'}不同，不能将差别直接解释为意见冲突。",
            differences=[{"type": difference_type, "label": "时点错位" if difference_type == "timing" else "可比口径不同",
                          "detail": reasons[0]}], reasons=reasons))
    return output


def build_research_synthesis(snapshot, docs) -> dict:
    """Build an immutable derived view from one to six selected report originals.

    ``docs`` is the existing ``dict[str, Document]`` (dict-models also accepted).
    A point retains its own quote.document_id, even when many per-report single
    findings share a task. ``analysis_spec.report_document_ids`` limits eligible
    originals when present. Do not merge assessment sides between documents.
    """
    from .critical_topics import CONTENT_SCOPE_POLICY
    from .research_identity_view import validate_task_source_identity_review
    from .research_source_identity import restrict_observation
    validate_task_source_identity_review(snapshot, docs)
    content_scope_policy = (snapshot.get("critical_topic_review") or {}).get("content_scope_policy")
    if content_scope_policy not in (None, CONTENT_SCOPE_POLICY):
        raise ValueError("综合分析的重要主题内容范围策略无法识别")
    result = {"version": SYNTHESIS_VERSION, "rules_sha256": rules_digest(), "mode": "single", "company": "", "summary": "",
              "consensus": [], "disagreements": [], "incomparable": [], "unique_views": [],
              "observations": [], "history": [], "exclusions": [], "coverage": {}, "reports": [], "topics": [], "table_gaps": [],
              "notes": ["共识仅表示本次所选机构材料一致，不能代替事实核验，也不代表整个市场共识。",
                        "跨机构不同意见称为分歧；同机构不同日期的前后变化仍由原有研报比较流程处理。",
                        "保留未提及和依据不足范围，不把未提及认定为否定或撤回。"]}
    if content_scope_policy is not None:
        result["content_scope_policy"] = content_scope_policy
    spec = snapshot.get("analysis_spec") or snapshot.get("spec") or {}
    chosen = spec.get("report_document_ids")
    cutoff = _date(spec.get("cutoff") or spec.get("cutoff_date") or snapshot.get("cutoff"))
    documents, valid_documents = {}, {}
    for identifier in sorted(docs):
        source = docs[identifier]
        doc = source if isinstance(source, Document) else Document.model_validate(source)
        if doc.meta.kind != "report" or (chosen is not None and identifier not in chosen):
            continue
        if cutoff and doc.meta.published_at and doc.meta.published_at > cutoff:
            result["exclusions"].append({"document_id": identifier, "reason": "发布日期晚于任务截止日。"})
            continue
        documents[identifier] = doc
        valid_documents[identifier] = text_digest(doc.pages) == doc.text_sha256
    institutions = {d.meta.institution for d in documents.values() if _known(d.meta.institution)}
    companies = {d.meta.company for d in documents.values() if _known(d.meta.company)}
    result["company"] = next(iter(companies)) if len(companies) == 1 else "公司未统一"
    result["mode"] = "cross_institution" if len(institutions) > 1 else "temporal_comparison" if len(documents) > 1 else "single"
    seen, observations = set(), []
    point_candidates = list(_iter_points(snapshot))
    for doc in documents.values():
        if valid_documents[doc.id]:
            point_candidates.extend((point, [], "") for point in _topic_points(doc,
                content_scope_policy=content_scope_policy))
            table_points, table_gaps = _table_points(doc)
            point_candidates.extend((point, [], "") for point in table_points)
            result["table_gaps"].extend(table_gaps)
    for point, assessments, finding_id in point_candidates:
        quote = _plain(point.get("verified_quote") or point.get("quote")) or {}
        doc = documents.get(quote.get("document_id"))
        if doc is None:
            continue
        bound = _located_quote(point, doc, valid_documents)
        if bound is None:
            result["exclusions"].append({"document_id": doc.id, "finding_id": finding_id,
                                          "reason": "引文未通过冻结文本或原文位置校验，未计入综合结论。"})
            continue
        point = _bind_single_value(point, doc)
        claim = point.get("claim") or {}
        identity = (doc.id, bound["page"], bound["start"], bound["end"], str(claim), str(point.get("quantity")))
        if identity in seen:
            continue
        seen.add(identity)
        observations.append(restrict_observation(snapshot, _observation(point, assessments, finding_id, doc, bound)))
    result["observations"] = observations
    groups = defaultdict(list)
    for row in observations:
        groups[_key(row)].append(row)
    current = []
    for candidates in groups.values():
        latest, history = _latest_per_institution(candidates)
        current.extend(latest)
        result["history"].extend(history)
        group = _classify(latest)
        result[group["classification"]].append(group)
    all_groups = [group for category in ("consensus", "disagreements", "incomparable", "unique_views")
                  for group in result[category]]
    result["incomparable"].extend(_cross_basis_rows([row for row in current if not row.get("source_identity")], all_groups))
    if len(companies) > 1:
        result["notes"].append("所选材料包含不同公司；只在同一公司内部对齐，不形成跨公司共识。")
    for category in ("consensus", "disagreements", "incomparable", "unique_views"):
        for index, group in enumerate(result[category], 1):
            group["id"] = f"synthesis-{category}-{index}"
            if group["classification"] == "incomparable":
                group["classification"] = "not_comparable"
    result["not_comparable"] = result.pop("incomparable")
    result["topics"] = [group for category in ("consensus", "disagreements", "not_comparable", "unique_views")
                        for group in result[category]]
    result["reports"] = [{"document_id": doc.id, "title": doc.meta.title,
                          "institution": doc.meta.institution, "published_at": str(doc.meta.published_at or ""),
                          "company": doc.meta.company, "date_conflict": doc.meta.date_conflict,
                          "date_note": doc.meta.date_note, "source_url": doc.meta.source_url}
                         for doc in documents.values()]
    result["coverage"] = {"selected_reports": len(documents), "institutions": len(institutions),
                          "source_bound_observations": len(observations), "historical_observations": len(result["history"]),
                          **{name: len(result[name]) for name in ("consensus", "disagreements", "not_comparable", "unique_views")},
                          "excluded_observations": len(result["exclusions"])}
    if result["mode"] != "cross_institution":
        result["summary"] = ("本次仅一家机构，沿用原有同机构前后比较，不生成跨机构共识。"
                             if result["mode"] == "temporal_comparison" else "本次为单篇研报，展示其观点与依据，不制造跨机构共识或前后变化。")
    else:
        result["summary"] = (f"本次{len(documents)}份研报来自{len(institutions)}家机构："
                             f"同口径一致{len(result['consensus'])}项，真实分歧{len(result['disagreements'])}项，"
                             f"尚不直接可比{len(result['not_comparable'])}组；各家独有主题另列。")
    return result
