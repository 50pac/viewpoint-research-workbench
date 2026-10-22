"""Budget-independent, source-bound mandatory research-topic checks.

Identification is not confirmation: only unique, equally qualified values with a
common target period are compared. Missing text never means a plan was withdrawn.
"""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation

from .domain import Quote, verify_quote

VERSION = "critical-topics-v1"
CURRENT_VERSION = "critical-topics-v4"
DISCLOSURE_VERSION = "critical-disclosures-v1"
CONTENT_SCOPE_POLICY = "reference-title-and-risk-scope-v1"
TOPICS = {
    "dividends": ("分红与股东回报", r"分红|现金股利|股息|派息|每股派"),
    "buybacks": ("股份回购", r"回购"),
    "rating": ("投资评级", r"评级|优于大市|弱于大市|买入|增持|中性|减持|卖出"),
    "eps": ("每股收益预测", r"\bEPS\b|每股收益"),
    "valuation": ("估值与目标价", r"\bPE\b|市盈率|市净率|目标价|合理价值|EV/EBITDA"),
    "guidance": ("业绩指引与预测修订", r"业绩指引|盈利预测|业绩预告|经营目标|收入目标|利润目标"),
    "risks": ("重大风险与触发条件", r"风险提示|重大风险|减值|持续经营|违约|诉讼|关税|原材料.{0,8}上涨"),
}
_NUMBER = r"[-+]?\d+(?:\.\d+)?"
_RATING = r"优于大市|弱于大市|跑赢行业|跑输行业|同步大市|买入|增持|减持|卖出|中性|持有|推荐"


def _modality(text):
    if re.search(r"取消|撤销|终止|不再|未获通过|否决", text):
        return "cancelled_or_negated"
    if re.search(r"已完成|已实施|累计回购|实际回购|已派发|实施完毕", text):
        return "implemented"
    if re.search(r"拟|提议|预案|待.{0,8}审议", text):
        return "proposed"
    if re.search(r"规划|计划|预计|预测|目标|未来|有望", text):
        return "planned_or_forecast"
    return "reported_not_independently_verified"


def _relation(text):
    if re.search(r"不低于|不少于|至少|以上", text):
        return "lower_bound"
    if re.search(r"不高于|不超过|至多|以下", text):
        return "upper_bound"
    if re.search(r"约|左右|近似", text):
        return "approximate"
    if re.search(r"假设|如果|若|情景|条件下", text):
        return "conditional"
    return "point"


def _snippet(text, start, end):
    left = max(text.rfind("。", 0, start), text.rfind("！", 0, start), text.rfind("？", 0, start)) + 1
    right = re.search(r"[。！？]", text[end:])
    right = end + right.end() if right else len(text)
    # Long flattened tables remain identifiable, without losing the exact source.
    return max(left, start - 180), min(right, end + 350)


def _years(text):
    ranges = list(re.finditer(r"(20\d{2})\s*[-—–至]\s*(20\d{2})\s*年?", text))
    if not ranges:
        return []
    match = ranges[-1]
    a, b = int(match[1]), int(match[2])
    return [str(y) for y in range(a, b + 1)] if 0 <= b - a <= 5 else []


def _observe_v1(doc):
    found = {key: [] for key in TOPICS}
    seen = set()

    def add(topic, page, start, end, *, metric=None, period=None, value=None, upper=None,
            unit=None, relation=None, modality=None, extra=None):
        left, right = _snippet(page.text, start, end)
        text = page.text[left:right]
        key = (doc.id, topic, page.number, start, end, metric, period)
        if key in seen:
            return
        seen.add(key)
        quote = verify_quote(Quote(document_id=doc.id, page=page.number, text=text), {doc.id: doc})
        exact_term = page.text[start:end]
        record = {"id": "topic-" + hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()[:18],
            "company": doc.meta.company, "topic": topic, "metric": metric or topic,
            "period": period, "value": value, "upper": upper, "unit": unit,
            "relation": relation or _relation(exact_term), "modality": modality or _modality(text),
            "quote": quote.model_dump(mode="json"), "exact_term": exact_term,
            "scope": "仅确认研报中该项表述；不单独证明公司已实施或预测将实现。"}
        record.update(extra or {})
        found[topic].append(record)

    for page in doc.pages:
        if page.status != "text":
            continue
        text = page.text
        if page.number > 1:
            boilerplate = re.search(r"国信证券投资评级|投资评级标准|免责声明|分析师声明|重要声明", text)
            if boilerplate:
                text = text[:boilerplate.start()]
        for topic, (_, pattern) in TOPICS.items():
            for match in re.finditer(pattern, text, re.I):
                add(topic, page, match.start(), match.end())
        for match in re.finditer(r"每股(?:派发|分配|派|现金|股利|分红)[^。；]{0,18}?(" + _NUMBER + r")\s*元", text):
            add("dividends", page, match.start(), match.end(), metric="dividend_per_share",
                value=match[1], unit="元/股（原文）")
        for match in re.finditer(r"现金分红率\s*(为|不低于|不少于|不超过|至少)?\s*(" + _NUMBER + r")\s*%", text):
            prefix = text[max(0, match.start() - 30):match.start()]
            periods = re.search(r"(20\d{2}(?:\s*/\s*20\d{2})*)\s*年[^。；，]{0,12}$", prefix)
            years = re.findall(r"20\d{2}", periods[1]) if periods else [None]
            for year in years:
                add("dividends", page, match.start(), match.end(), metric="dividend_payout_ratio", period=year,
                    value=match[2], unit="%", relation=_relation(match[0]))
        for match in re.finditer(r"股息率\s*(?:为|约|达到)?\s*(" + _NUMBER + r")\s*%", text):
            add("dividends", page, match.start(), match.end(), metric="dividend_yield", value=match[1], unit="%",
                extra={"price_basis": "仅保留原句中的价格日期；不同报价日股息率不直接作为分红变化。"})
        for match in re.finditer(r"回购\s*(" + _NUMBER + r")\s*(?:[-—–~至]\s*(" + _NUMBER + r"))?\s*亿(?:元)?", text):
            context = text[max(0, match.start() - 8):match.end() + 90]
            purpose = re.search(r"(?:用于|用作|用途为)[^。；]{1,45}", context)
            add("buybacks", page, match.start(), match.end(), metric="buyback_budget", value=match[1],
                upper=match[2], unit="亿元（原文）", relation="range" if match[2] else _relation(context),
                modality=_modality(context), extra={"purpose": purpose[0] if purpose else None,
                    "progress": _modality(context), "purpose_note": "员工持股用途不等同注销，计划金额不等同已投入金额。"})
        for match in re.finditer(_RATING, text):
            if page.number != 1:
                continue  # Rating-definition and distribution tables are not the issuer rating.
            context = text[max(0, match.start() - 20):match.end() + 8]
            if not ((page.number == 1 and match.start() < 200) or re.search(r"评级|投资建议|维持|给予|上调|下调", context)):
                continue
            if re.search(r"评级说明|评级定义|评级标准|相对.{0,6}指数", context):
                continue
            add("rating", page, match.start(), match.end(), metric="investment_rating", value=match[0],
                modality="conditional_or_negated" if re.search(r"拟|若|不再|撤销|取消|可能", context) else "stated_rating")
        for metric, topic, pattern, unit in (
            ("eps", "eps", r"EPS\s*[=＝：:]\s*((?:\d+(?:\.\d+)?\s*/\s*)*\d+(?:\.\d+)?)\s*元", "元/股（原文）"),
            ("pe", "valuation", r"PE\s*[=＝：:]\s*((?:\d+(?:\.\d+)?\s*/\s*)*\d+(?:\.\d+)?)\s*[xX倍]", "multiple"),
        ):
            for match in re.finditer(pattern, text, re.I):
                years = _years(text[max(0, match.start() - 450):match.start()])
                values = [v.strip() for v in match[1].split("/")]
                if len(years) == len(values):
                    left, right = _snippet(text, match.start(), match.end())
                    constraint_text = text[left:right]
                    # Backward references after the full stop constrain the vector too.
                    next_clause = text[right:right + 90]
                    if re.match(r"\s*(?:以上|上述|该组|该预测|均为)", next_clause):
                        constraint_text += next_clause.split("。", 1)[0]
                    for year, value in zip(years, values, strict=True):
                        add(topic, page, match.start(), match.end(), metric=metric, period=year, value=value,
                            unit=unit, relation=_relation(constraint_text),
                            modality="broker_forecast" if metric == "eps" else "reported_market_multiple",
                            extra={"comparison_limit": "同目标年研报列示值；PE同时受股价和预测变化影响，不是独立合理估值。"})
        for match in re.finditer(r"目标价\s*(?:为|至|：|:)?\s*(" + _NUMBER + r")\s*元", text):
            add("valuation", page, match.start(), match.end(), metric="target_price", value=match[1], unit="元/股（原文）")
        for match in re.finditer(r"风险提示[：:][^。]{1,250}(?:。|$)", text):
            add("risks", page, match.start(), match.end(), metric="disclosed_risk_list", value=match[0],
                modality="risk_description", extra={"comparison_limit": "仅比较研报风险清单原文，不证明风险已发生或概率严重程度变化。"})
    # Keep all identified exact spans, including generic signals which cannot be parsed safely.
    from .research_review import forecast_observations
    for (year, metric), candidates in forecast_observations(doc).items():
        for value in candidates:
            found["guidance"].append({"id": "topic-" + hashlib.sha256(
                f"{doc.id}:{year}:{metric}:{value['quote']['start']}".encode()).hexdigest()[:18],
                "company": doc.meta.company, "topic": "guidance", "metric": metric, "period": year,
                "value": value["value"], "upper": None, "unit": value["unit"],
                "relation": "point" if value.get("comparable_as_point") else value.get("constraint_type", "unknown"),
                "modality": "broker_forecast", "quote": value["quote"], "exact_term": value["quote"]["text"],
                "scope": "与既有预测序列共用同一正文年度绑定规则，属于研报列示预测，不是独立预测或实现保证。"})
    return found


def _build_review_v1(old, new):
    """Keep the original parser byte-for-byte compatible with frozen v1 proof."""
    values = {"old": _observe_v1(old), "new": _observe_v1(new)}
    topics = []
    for key, (label, _) in TOPICS.items():
        observations = {side: values[side][key] for side in values}
        compared = []
        candidates = {}
        for side, rows in observations.items():
            groups = {}
            for row in rows:
                if row["value"] is not None and (row["period"] or row["metric"] in {"investment_rating", "disclosed_risk_list"}):
                    signature = tuple(row[k] for k in ("company", "metric", "period", "unit", "relation", "modality"))
                    groups.setdefault(signature, {})[(row["value"], row["upper"])] = row
            candidates[side] = groups
        for signature, left in candidates["old"].items():
            right = candidates["new"].get(signature, {})
            if len(left) != 1 or len(right) != 1 or signature[-1] in {"conditional_or_negated", "cancelled_or_negated"}:
                continue
            if signature[-2] in {"conditional", "approximate"}:
                continue
            if key == "guidance" and signature[-2] != "point":
                continue
            before, after = next(iter(left.values())), next(iter(right.values()))
            changed = (before["value"], before["upper"]) != (after["value"], after["upper"])
            qualifier = {"lower_bound": "下限", "upper_bound": "上限", "range": "区间"}.get(before["relation"], "")
            metric_label = {"eps": "每股收益（EPS）", "pe": "市盈率（PE）", "target_price": "目标价",
                "disclosed_risk_list": "风险清单", "investment_rating": "投资评级"}.get(before["metric"], label)
            compared.append({"metric": before["metric"], "period": before["period"], "unit": before["unit"],
                "old": before, "new": after, "status": "reported_change" if changed else "reported_unchanged",
                "conclusion": f"{before['period'] or '两期'}{metric_label}研报列示{qualifier}值由{before['value']}变为{after['value']}" +
                    ("，表述有变化。" if changed else "，未发生变化。"),
                "scope": before.get("comparison_limit", before["scope"])})
        state = "compared" if compared else "identified_unpaired" if any(observations.values()) else "not_mentioned"
        topics.append({"key": key, "label": label, "status": state,
            "old_state": "identified" if observations["old"] else "not_mentioned",
            "new_state": "identified" if observations["new"] else "not_mentioned",
            "observations": observations, "comparisons": compared,
            "note": "全文检索已完成；未提及不等同撤回，已识别不等同已验证变化。"})
    return {"schema_version": VERSION, "topics": topics,
        "checked_pages": {"old": [p.number for p in old.pages if p.status == "text"],
                          "new": [p.number for p in new.pages if p.status == "text"]},
        "unread_pages": {"old": [p.number for p in old.pages if p.status != "text"],
                         "new": [p.number for p in new.pages if p.status != "text"]},
        "budget_independent": True, "title_priorities": {"old": old.meta.title, "new": new.meta.title},
        "scope": "确定性全文必检独立于核心观点预算；已比较仅指严格限定的研报表述比较，预测与计划不当作实际结果。"}


def _sentence_bounds(text, start, end):
    """Retain the complete sentence which supplies a date or plan qualifier."""
    before = list(re.finditer(r"[。！？；;]", text[:start]))
    left = before[-1].end() if before else 0
    after = re.search(r"[。！？；;]", text[end:])
    right = end + after.end() if after else len(text)
    return left, right


def _period_binding(context, offset, length):
    """Bind an explicit single event year, never the publication date or a range.

    A nearby number alone cannot establish whether an event is for that year.
    Ambiguous multi-year clauses remain identified rather than being guessed.
    """
    prefix = context[:offset]
    suffix = context[offset + length:]
    if re.search(r"20\d{2}\s*(?:[-—–至/]\s*20\d{2})+\s*年", prefix):
        return None
    years = re.findall(r"(20\d{2})\s*年(?:度)?(?!\s*\d{1,2}\s*月)", prefix)
    # Some reports put the distribution year directly after the amount.
    trailing = re.match(r"\s*[（(]\s*(20\d{2})\s*年度[）)]", suffix)
    if trailing:
        years.append(trailing[1])
    if len(set(years)) != 1:
        return None
    year = years[0]
    # Annual, interim and quarterly distributions cannot be conflated.
    tag = "H1" if re.search(r"中期|半年度|上半年", context) else ""
    quarter = re.search(r"第([一二三四1-4])季度|Q([1-4])", context, re.I)
    if quarter:
        raw = quarter[2] or quarter[1]
        q = raw if raw.isdigit() else str("一二三四".find(raw) + 1)
        tag = "Q" + q
    return year + tag


def _blockers(text):
    values = []
    if re.search(r"如果|假设|若|情景|条件下|可能|有望|视.{0,10}情况", text):
        values.append("conditional")
    if re.search(r"约(?:为|达)?\s*[-+]?\d|\d\s*(?:亿元|元|%|倍)?\s*左右|近似", text):
        values.append("approximate")
    if re.search(r"取消|撤销|终止|不再|未获通过|否决|未计划|不计划|不派发|不回购", text):
        values.append("negated_or_cancelled")
    return values


def _currency(text):
    currencies = [key for key, pattern in (("HKD", r"港元|港币|HKD"),
        ("USD", r"美元|美金|USD"), ("CNY", r"人民币|CNY|RMB")) if re.search(pattern, text, re.I)]
    return currencies[0] if len(currencies) == 1 else "ambiguous" if currencies else "not_stated"


def _amount_modality(context, offset, length):
    # Execution of another amount later in the sentence must not turn a budget
    # marked 拟 into an already executed amount (or vice versa).
    before = list(re.finditer(r"[，,:：]", context[:offset]))
    left = before[-1].end() if before else 0
    after = re.search(r"[，,。；;]", context[offset+length:])
    right = offset+length+after.start() if after else len(context)
    return _modality(context[left:right])


def _plan_identifier(text):
    announcement = re.search(r"公告编号\s*[：:]?\s*([A-Z\d]+[-—]\d+)", text, re.I)
    if announcement:
        return "announcement:" + announcement[1].replace("—", "-").upper()
    patterns = (
        r"第[一二三四五六七八九十\d]+(?:期|次|轮)(?:股份)?回购(?:方案|计划)?",
        r"回购(?:方案|计划)\s*[A-ZＡ-Ｚ一二三四五六七八九十\d]+",
        r"[“\"]([^”\"。；]{1,35})[”\"]回购(?:方案|计划)",
        r"回购(?:方案|计划)\s*[（(]\s*第[一二三四五六七八九十\d]+(?:期|次|轮)\s*[）)]",
        r"(?:上一轮|前次|新一轮)回购(?:方案|计划)?",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return re.sub(r"\s+", "", match[0])
    return "not_identified"


def _announcement_date(text):
    dates = []
    for match in re.finditer(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text):
        context = text[max(0, match.start()-15):match.end()+15]
        if re.search(r"公告|决议|董事会|方案发布", context):
            dates.append(f"{match[1]}-{int(match[2]):02d}-{int(match[3]):02d}")
    return sorted(set(dates))


def _purpose(text):
    match = re.search(r"(?:用于|用作|用途为)[^。；;]{1,80}", text)
    raw = match[0] if match else None
    if raw is None:
        return None, "not_stated"
    categories = [key for key, pattern in (("cancellation", r"注销"),
        ("employee_ownership", r"员工持股"), ("equity_incentive", r"股权激励")) if re.search(pattern, raw)]
    return raw, "+".join(categories) if categories else re.sub(r"\s+", "", raw)


def _emit_v2(found, doc, topic, page, start, end, *, metric, value, period=None,
             upper=None, unit=None, context_bounds=None, extra=None):
    left, right = context_bounds or _sentence_bounds(page.text, start, end)
    context = page.text[left:right]
    quote = verify_quote(Quote(document_id=doc.id, page=page.number, text=context), {doc.id: doc})
    exact = page.text[start:end]
    key = (doc.id, topic, page.number, start, end, metric, period)
    row = {"id": "topic-" + hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()[:18],
        "company": doc.meta.company, "topic": topic, "metric": metric, "period": period,
        "value": value, "upper": upper, "unit": unit,
        "relation": "range" if upper is not None else _relation(exact),
        "modality": _modality(context), "quote": quote.model_dump(mode="json"), "exact_term": exact,
        "comparison_blockers": _blockers(context),
        "scope": "仅比较同公司、明确期间及匹配口径的研报列示；计划与预测不当作已实现。"}
    row.update(extra or {})
    found[topic].append(row)


def _risk_sections(text):
    headings = list(re.finditer(r"风险提示\s*[：:]", text))
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        tail = text[heading.end():end]
        boundary = re.search(r"请务必阅读正文之后|免责声明|分析师声明|重要声明|投资评级标准|国信证券投资评级|"
            r"(?:投资建议|估值与投资建议|公司基本情况|财务报表)\s*[:：]|盈利预测和财务指标|"
            r"(?:^|\n)\s*(?:[一二三四五六七八九十\d]+[、.．]\s*)?"
            r"(?:盈利预测(?:与估值)?|财务预测|估值与投资建议|投资建议|公司基本情况|财务报表)\s*[:：\n]", tail)
        if boundary:
            end = heading.end() + boundary.start()
        body = text[heading.end():end]
        items = []
        for fragment in re.finditer(r"[^；;。！？\n]+", body):
            raw = fragment[0]
            # Only remove list markers, never bare numerical risk thresholds.
            cleaned = re.sub(r"^\s*(?:[（(][一二三四五六七八九十\d]+[）)]|"
                r"[一二三四五六七八九十\d]+[、)]|\d+[.](?!\d)|[一二三四五六七八九十]是)\s*", "", raw).strip()
            if cleaned:
                lo = heading.end() + fragment.start() + raw.find(cleaned)
                items.append((lo, lo + len(cleaned), re.sub(r"\s+", "", cleaned)))
        if items:
            yield heading.start(), end, items


def _observe_v2(doc):
    found = _observe_v1(doc)
    replaced = {"dividend_per_share", "buyback_budget", "target_price", "disclosed_risk_list"}
    for topic, rows in found.items():
        found[topic] = [r for r in rows if r["metric"] not in replaced]
        for row in found[topic]:
            if row["value"] is not None and topic != "risks":
                row["comparison_blockers"] = _blockers(row["quote"]["text"])
    for page in doc.pages:
        if page.status != "text":
            continue
        text = page.text
        if page.number > 1:
            boilerplate = re.search(r"国信证券投资评级|投资评级标准|免责声明|分析师声明|重要声明", text)
            if boilerplate:
                text = text[:boilerplate.start()]
        patterns = (
            ("dividends", "dividend_per_share", r"每股(?:派发|分配|派|现金|股利|分红)[^。；;\n]{0,18}?(" + _NUMBER + r")\s*(?:人民币元|港元|美元|元)", "元/股（原文）"),
            ("buybacks", "buyback_budget", r"回购\s*(?:约\s*)?(" + _NUMBER + r")\s*(?:[-—–~至]\s*(" + _NUMBER + r"))?\s*亿(?:(人民币元|港元|美元|元)|(?!\s*(?:股|人民币元|港元|美元)))", "亿元（原文）"),
            ("valuation", "target_price", r"目标价\s*(?:为|至|：|:)?\s*(?:约\s*)?(" + _NUMBER + r")\s*(?:人民币元|港元|美元|元)", "元/股（原文）"),
        )
        for topic, metric, pattern, unit in patterns:
            for match in re.finditer(pattern, text):
                record_unit = unit
                left, right = _sentence_bounds(text, match.start(), match.end())
                context = text[left:right]
                period = _period_binding(context, match.start() - left, match.end() - match.start())
                purpose, purpose_key = _purpose(context)
                currency = _currency(match[0])
                if currency == "not_stated":
                    currency = _currency(context)
                extra = {"currency": currency, "scheme_identifier": _plan_identifier(context),
                    "announcement_dates": _announcement_date(context),
                    "modality": _amount_modality(context, match.start()-left, match.end()-match.start()),
                    "distribution_kind": "special" if "特别" in context else "final" if "末期" in context else "ordinary",
                    "tax_basis": "after_tax" if "税后" in context else "before_tax" if re.search(r"含税|税前", context) else "not_stated",
                    "security_class": "A" if re.search(r"A\s*股", context, re.I) else "H" if re.search(r"H\s*股", context, re.I) else "not_stated"}
                if metric == "buyback_budget":
                    extra.update(purpose=purpose, purpose_key=purpose_key, progress=extra["modality"],
                        purpose_note="用途与拟议/实施状态须一致；员工持股不等同注销，预算不等同实际投入。")
                    if purpose_key == "not_stated":
                        extra["comparison_blockers"] = [*_blockers(context), "buyback_purpose_not_stated"]
                    if match[3] in {"港元", "美元"}:
                        record_unit = "亿" + match[3] + "（原文）"
                if currency == "ambiguous":
                    extra["comparison_blockers"] = [*extra.get("comparison_blockers", _blockers(context)), "currency_ambiguous"]
                if Decimal(match[1]) < 0 or (metric == "buyback_budget" and match[2] is not None and Decimal(match[2]) < Decimal(match[1])):
                    extra["comparison_blockers"] = [*extra.get("comparison_blockers", _blockers(context)), "invalid_amount_or_range"]
                _emit_v2(found, doc, topic, page, match.start(), match.end(), metric=metric,
                    value=match[1], upper=match[2] if metric == "buyback_budget" else None,
                    period=period, unit=record_unit, context_bounds=(left, right), extra=extra)
        for start, end, items in _risk_sections(text):
            canonical = sorted({value for _, _, value in items})
            _emit_v2(found, doc, "risks", page, start, end, metric="disclosed_risk_list",
                value="；".join(canonical), context_bounds=(start, end), extra={
                    "risk_items": canonical, "relation": "point", "modality": "risk_description", "comparison_blockers": [],
                    "comparison_limit": "仅比较已定位风险段的原文条目；增减或措辞不同不证明风险已发生、程度或概率变化。"})
            for lo, hi, value in items:
                _emit_v2(found, doc, "risks", page, lo, hi, metric="disclosed_risk_item", value=value,
                    context_bounds=(lo, hi), extra={"modality": "risk_description", "comparison_blockers": [],
                        "parent_risk_section_start": start})
    return found


def _numeric_key(value):
    try:
        return str(Decimal(value).normalize()) if value is not None else None
    except InvalidOperation:
        return value


def _observe_v3(doc):
    """Keep legacy observers intact; new targets carry their full identity."""
    from .research_target_prices import target_price_observations

    found = _observe_v2(doc)
    found["valuation"] = [row for row in found["valuation"] if row["metric"] != "target_price"]
    found["valuation"].extend(target_price_observations(doc))
    return found


def _reference_title_hit(text, start, end):
    """Recognize only an explicit dated reference-title tail, not its column.

    Native reading can interleave a bibliography title with current prose. Do
    not discard the whole angle-bracket span or everything after the related
    research heading: those ranges may also contain real current disclosures.
    """
    before, after = text[max(0, start - 240):start], text[end:end + 90]
    opened = list(re.finditer(r"<<|《", before))
    if not opened or re.search(r">>|》", before[opened[-1].end():]):
        return False
    close = r">>" if opened[-1][0] == "<<" else "》"
    closed = re.search(close + r"\s*[-—–]*\s*20\d{2}(?:[-年/.]|\b)", after)
    if closed is None:
        return False
    tail = after[:closed.start()]
    # A current numerical disclosure interleaved before the closing title is
    # not proven to belong to the bibliography. Keep it for normal checking.
    return not re.search(r"[。；;！？!?\d%％]|每股|同比|亿元|派发|公司拟|计划分配", tail)


def _symbol_only(value):
    return not re.search(r"[A-Za-z0-9\u4e00-\u9fff]", value or "")


def observe_current_topics(doc):
    """New optional scope policy; legacy observers remain byte compatible."""
    found = _observe_v3(doc)
    for topic, rows in found.items():
        retained = []
        for row in rows:
            if row["metric"] == topic and row["value"] is None:
                quote, term = row["quote"], row["exact_term"]
                hits = [quote["start"] + match.start() for match in re.finditer(re.escape(term), quote["text"])]
                page = next(page for page in doc.pages if page.number == quote["page"])
                if hits and all(_reference_title_hit(page.text, start, start + len(term)) for start in hits):
                    continue
            if row["metric"] == "disclosed_risk_item" and _symbol_only(row.get("value")):
                continue
            if row["metric"] == "disclosed_risk_list":
                items = [item for item in row.get("risk_items", []) if not _symbol_only(item)]
                if not items:
                    continue
                row = {**row, "risk_items": items, "value": "；".join(items)}
            retained.append(row)
        found[topic] = retained
    return found


def _comparison_signature(row):
    base = tuple(row[k] for k in ("company", "metric", "period", "unit", "relation", "modality"))
    if row["metric"] in {"dividend_per_share", "buyback_budget", "target_price"}:
        signature = base + tuple(tuple(row.get(k, [])) if k == "announcement_dates" else row.get(k)
            for k in ("currency", "scheme_identifier", "distribution_kind",
            "tax_basis", "security_class", "purpose_key", "announcement_dates"))
        if row["metric"] == "target_price" and row.get("target_price_binding_version"):
            signature += (row.get("scenario"), row.get("target_role"))
        return signature
    return base


def _build_review_v2(old, new, *, observer=_observe_v2):
    values = {"old": observer(old), "new": observer(new)}
    review = {"schema_version": "critical-topics-v2",
        "checked_pages": {"old": [p.number for p in old.pages if p.status == "text"],
                          "new": [p.number for p in new.pages if p.status == "text"]},
        "unread_pages": {"old": [p.number for p in old.pages if p.status != "text"],
                         "new": [p.number for p in new.pages if p.status != "text"]},
        "budget_independent": True, "title_priorities": {"old": old.meta.title, "new": new.meta.title},
        "scope": "确定性全文必检独立于核心观点预算；已比较仅指严格限定的研报表述比较，预测与计划不当作实际结果。"}
    topics = []
    for key, (label, _) in TOPICS.items():
        observations = {side: values[side][key] for side in values}
        candidates = {}
        for side, rows in observations.items():
            groups = {}
            for row in rows:
                if row["value"] is None or row.get("comparison_blockers"):
                    continue
                if not row["period"] and row["metric"] not in {"investment_rating", "disclosed_risk_list"}:
                    continue
                if row["modality"] in {"conditional_or_negated", "cancelled_or_negated"} or row["relation"] in {"conditional", "approximate"}:
                    continue
                if key == "guidance" and row["relation"] != "point":
                    continue
                groups.setdefault(_comparison_signature(row), {})[(_numeric_key(row["value"]), _numeric_key(row["upper"]))] = row
            candidates[side] = groups
        compared = []
        for signature, left in candidates["old"].items():
            right = candidates["new"].get(signature, {})
            if len(left) != 1 or len(right) != 1:
                continue
            before, after = next(iter(left.values())), next(iter(right.values()))
            changed = next(iter(left)) != next(iter(right))
            metric = before["metric"]
            metric_label = {"dividend_per_share": "每股分红", "buyback_budget": "回购列示预算",
                "eps": "每股收益（EPS）", "pe": "市盈率（PE）", "target_price": "目标价",
                "disclosed_risk_list": "风险清单", "investment_rating": "投资评级"}.get(metric, label)
            qualifier = {"lower_bound": "下限", "upper_bound": "上限", "range": "区间"}.get(before["relation"], "")
            def display(row):
                return str(row["value"]) + ("—" + str(row["upper"]) if row["upper"] is not None else "")
            comparison = {"metric": metric, "period": before["period"], "unit": before["unit"],
                "old": before, "new": after, "status": "reported_change" if changed else "reported_unchanged",
                "conclusion": f"{before['period'] or '两期'}{metric_label}研报列示{qualifier}由{display(before)}变为{display(after)}" +
                    ("，表述有变化。" if changed else "，未发生变化。"),
                "scope": before.get("comparison_limit", before["scope"])}
            identity = (before["company"], key, metric, before["period"], before["id"], after["id"])
            comparison["id"] = "topic-comparison-" + hashlib.sha256(
                json.dumps(identity, ensure_ascii=False).encode()).hexdigest()[:24]
            comparison["comparison_kind"] = "reported_topic_revision"
            comparison["nature"] = {"target_price": "broker_target_estimate", "eps": "broker_estimate",
                "pe": "reported_market_multiple", "investment_rating": "broker_rating",
                "disclosed_risk_list": "reported_risk_text"}.get(metric,
                    "reported_plan" if before["modality"] in {"proposed", "planned_or_forecast"} else "reported_disclosure_statement")
            if metric == "buyback_budget":
                comparison["scope"] += "同年、同用途、同状态列示预算修订；未验证同一方案，不代表实际执行金额变化。"
            if metric == "disclosed_risk_list":
                old_items, new_items = set(before["risk_items"]), set(after["risk_items"])
                comparison.update(added_items=sorted(new_items-old_items), removed_items=sorted(old_items-new_items),
                    unchanged_items=sorted(old_items & new_items))
                comparison["conclusion"] = (f"风险清单原文条目新增{len(new_items-old_items)}项、未再列示{len(old_items-new_items)}项；"
                    "仅比较文本，不据此认定风险发生、消除或程度变化。")
            compared.append(comparison)
        state = "compared" if compared else "identified_unpaired" if any(observations.values()) else "not_mentioned"
        topics.append({"key": key, "label": label, "status": state,
            "old_state": "identified" if observations["old"] else "not_mentioned",
            "new_state": "identified" if observations["new"] else "not_mentioned",
            "observations": observations, "comparisons": compared,
            "note": "全文检索已完成；缺期间、用途、冲突值或限定口径未解决时仅识别，不强行确认变化。"})
    review["topics"] = topics
    return review


_DISCLOSURE_METRICS = {
    "dividend_per_share": "每股分红", "dividend_payout_ratio": "现金分红率",
    "dividend_yield": "股息率", "buyback_budget": "回购预算",
    "target_price": "目标价", "investment_rating": "投资评级",
}


def _single_disclosures(topic, *, target_display=False):
    """Publish supported report statements without inventing a before/after change."""
    paired = {(side, comparison[side]["id"]) for comparison in topic["comparisons"]
              for side in ("old", "new")}
    seen, result = set(), []
    for side in ("new", "old"):
        for observation in topic["observations"][side]:
            metric = observation.get("metric")
            if metric not in _DISCLOSURE_METRICS or observation.get("value") is None or (side, observation["id"]) in paired:
                continue
            signature = (side, observation["quote"]["document_id"], _comparison_signature(observation), _numeric_key(observation["value"]),
                         _numeric_key(observation.get("upper")))
            if signature in seen:
                continue
            seen.add(signature)
            qualifier = {"lower_bound": "下限", "upper_bound": "上限", "range": "区间",
                         "approximate": "近似值", "conditional": "条件值"}.get(observation.get("relation"), "")
            value = str(observation["value"]) + (
                "—" + str(observation["upper"]) if observation.get("upper") is not None else "")
            modality = {"proposed": "拟议", "planned_or_forecast": "规划／预测",
                        "implemented": "已实施表述", "cancelled_or_negated": "取消或否定表述",
                        "conditional_or_negated": "条件或否定表述"}.get(observation.get("modality"), "原文列示")
            if "conditional" in observation.get("comparison_blockers", []):
                modality = "附条件的" + modality
            unresolved = []
            if not observation.get("period"):
                unresolved.append("原句未唯一注明适用期间，不推断为报告当年。")
            if observation.get("comparison_blockers"):
                unresolved.append("原文存在条件、用途、币种或口径限制，未据此比较变化；限定内容见原句。")
            if metric == "buyback_budget":
                unresolved.append("预算不等于实际投入，员工持股用途不等于注销。")
            if metric == "dividend_yield":
                unresolved.append("股息率受价格时点影响，不能直接视为分红金额变化。")
            metric_label = _DISCLOSURE_METRICS[metric]
            if target_display and metric == "target_price":
                from .research_target_prices import target_price_label

                metric_label = target_price_label(observation)
                if observation.get("security_class") == "not_stated":
                    unresolved.append("原文未唯一绑定A股或H股，不按币种推断股类。")
            result.append({**observation, "id": "topic-disclosure-" + hashlib.sha256(
                (side + observation["id"]).encode()).hexdigest()[:18],
                "side": side, "status": "reported_disclosure", "category": "reported_disclosure",
                "observation_id": observation["id"], "unresolved": unresolved,
                "conclusion": f"{'本篇' if side == 'new' else '前篇'}研报披露："
                    f"{str(observation['period']) + '年' if re.fullmatch(r'20\d{2}', str(observation.get('period'))) else observation.get('period') or '期间未明确的'}"
                    f"{metric_label}"
                    f"{qualifier}为{value}{observation.get('unit') or ''}（{modality}）。"
                    "已核对原文；未形成可比前后变化。",
                "scope": "仅确认本篇研报确有该项披露，不证明公司已实施、方案获批或预测将实现；"
                    "缺少同期间同口径旧值不等于该事项首次出现或被撤回。"})
    return result


def _build_review_v3(old, new):
    review = _build_review_v2(old, new)
    review["schema_version"] = "critical-topics-v3"
    for topic in review["topics"]:
        topic["disclosures"] = _single_disclosures(topic)
    return review


def _build_current_review(old, new, *, content_scope=False):
    review = _build_review_v2(old, new, observer=observe_current_topics if content_scope else _observe_v3)
    review["schema_version"] = CURRENT_VERSION
    for topic in review["topics"]:
        topic["disclosures"] = _single_disclosures(topic, target_display=True)
        for comparison in topic["comparisons"]:
            if comparison["metric"] == "target_price":
                from .research_target_prices import target_price_label

                before, after = comparison["old"], comparison["new"]
                comparison["conclusion"] = (f"{before['period'] or '两期'}{target_price_label(before)}研报列示由"
                    f"{before['value']}{before['unit']}变为{after['value']}{after['unit']}，"
                    + ("表述有变化。" if comparison["status"] == "reported_change" else "未发生变化。"))
    if content_scope:
        review["content_scope_policy"] = CONTENT_SCOPE_POLICY
    return review


def build_critical_topic_review(old, new):
    return _build_current_review(old, new, content_scope=True)


def _build_critical_disclosure_review(documents, *, legacy=False, content_scope=False):
    """Single and multi-institution materials do not create an invented pair."""
    documents = sorted(documents, key=lambda doc: (str(doc.meta.published_at or ""), doc.id))
    if not documents or len({doc.id for doc in documents}) != len(documents):
        raise ValueError("重要披露必检需要不重复的研报原件")
    topics = []
    observer = _observe_v2 if legacy else observe_current_topics if content_scope else _observe_v3
    by_document = {doc.id: observer(doc) for doc in documents}
    for key, (label, _) in TOPICS.items():
        rows = [{**observation, "institution": doc.meta.institution,
                 "report_title": doc.meta.title, "published_at": str(doc.meta.published_at or "")}
                for doc in documents for observation in by_document[doc.id][key]]
        topic = {"key": key, "label": label, "status": "identified_unpaired" if rows else "not_mentioned",
            "old_state": "not_mentioned", "new_state": "identified" if rows else "not_mentioned",
            "observations": {"old": [], "new": rows}, "comparisons": [],
            "note": "按每份原件分别核对披露，不构造不存在的前后变化或跨机构同一方案。"}
        topic["disclosures"] = _single_disclosures(topic, target_display=not legacy)
        topics.append(topic)
    result = {"schema_version": DISCLOSURE_VERSION, "review_mode": "single" if len(documents) == 1 else "collection",
        "source_document_ids": [doc.id for doc in documents], "topics": topics, "budget_independent": True,
        "checked_pages": {doc.id: [p.number for p in doc.pages if p.status == "text"] for doc in documents},
        "unread_pages": {doc.id: [p.number for p in doc.pages if p.status != "text"] for doc in documents},
        "scope": "逐篇全文必检，不受模型观点名额限制；仅核对研报原文披露，计划与预测不当作已实现，单篇与跨机构不制造前后变化。"}
    if not legacy:
        from .research_target_prices import TARGET_BINDING_VERSION

        result["target_price_binding_version"] = TARGET_BINDING_VERSION
    if content_scope:
        result["content_scope_policy"] = CONTENT_SCOPE_POLICY
    return result


def build_critical_disclosure_review(documents):
    return _build_critical_disclosure_review(documents, content_scope=True)


def verify_critical_disclosure_review(review, documents):
    from .research_target_prices import TARGET_BINDING_VERSION

    version = review.get("target_price_binding_version")
    policy = review.get("content_scope_policy")
    if (policy not in {None, CONTENT_SCOPE_POLICY} or version not in {None, TARGET_BINDING_VERSION}
            or policy is not None and version is None
            or review != _build_critical_disclosure_review(documents, legacy=version is None,
                content_scope=policy == CONTENT_SCOPE_POLICY)):
        raise ValueError("重要披露记录与所选原件、机构或限定词不一致")


def verify_critical_topic_review(review, old, new):
    builders = {VERSION: _build_review_v1, "critical-topics-v2": _build_review_v2,
                "critical-topics-v3": _build_review_v3,
                CURRENT_VERSION: _build_current_review}
    builder = builders.get(review.get("schema_version"))
    policy = review.get("content_scope_policy")
    if policy is not None and (policy != CONTENT_SCOPE_POLICY or review.get("schema_version") != CURRENT_VERSION):
        raise ValueError("重要主题内容范围策略无法识别")
    expected = builder(old, new, content_scope=policy == CONTENT_SCOPE_POLICY) if builder == _build_current_review else builder(old, new) if builder else None
    if builder is None or review != expected:
        raise ValueError("重要主题必检记录与冻结原文或限定词不一致")
