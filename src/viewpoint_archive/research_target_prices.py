"""Source-bound target prices: currency, share class and scenarios stay separate.

Only explicit target fields are read. Prices on graph axes are not targets and
currencies never establish a share class. Flattened multi-column scenarios need
an exact, unique scenario/value witness; otherwise their identity stays open.
"""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal

from .domain import Quote, verify_quote

TARGET_BINDING_VERSION = "target-price-binding-v1"
_NUMBER = r"[-+]?\d+(?:\.\d+)?"
_CURRENCY = r"人民币元?|港元|港币|美元|CNY|RMB|HKD|USD"
_SCENARIO = r"乐观|悲观|基本|基准|中性|保守"
_CURRENCY_NAMES = {"CNY": "人民币元/股", "HKD": "港元/股", "USD": "美元/股"}


def _currency(text):
    values = [code for code, pattern in (("CNY", r"人民币|CNY|RMB"),
        ("HKD", r"港元|港币|HKD"), ("USD", r"美元|USD")) if re.search(pattern, text, re.I)]
    return values[0] if len(values) == 1 else "ambiguous" if values else "not_stated"


def _bounds(text, start, end):
    before = list(re.finditer(r"[。！？；;]", text[:start]))
    after = re.search(r"[。！？；;]", text[end:])
    return (before[-1].end() if before else 0,
            end + after.end() if after else len(text))


def _security(text):
    """Require an explicit A/H label or native exchange suffix, never currency."""
    values = set()
    for kind, pattern in (("A", r"A\s*股|\b\d{6}\.(?:CH|SH|SZ)\b"),
                          ("H", r"H\s*股|\b\d{1,5}\.HK\b")):
        if re.search(pattern, text, re.I):
            values.add(kind)
    return next(iter(values)) if len(values) == 1 else "ambiguous" if values else "not_stated"


def _scenario_binding(text, value, currency):
    labels = set(re.findall(_SCENARIO + r"(?=\s*情景|\s*场景)", text))
    if not re.search(r"情景|场景|假设|如果|条件下", text):
        return "main_target", None
    # A sole explicit scenario is unambiguous in the enclosing statement.
    if len(labels) == 1:
        label = next(iter(labels))
        match = re.search(label + r"\s*(?:情景|场景)", text)
        return label, match.group(0)
    # A PDF may flatten two columns' headings before both target fields. The
    # graph's explicit currency/value label can provide a separate exact witness.
    witnesses = []
    pattern = (r"(?P<label>" + _SCENARIO + r")(?:\s*情景)?\s*"
        r"(?:(?:\d+(?:\.\d+)?)\s+){0,3}(?P<currency>" + _CURRENCY + r")\s*(?P<value>" + _NUMBER + r")(?![\d.])")
    for match in re.finditer(pattern, text, re.I):
        if Decimal(match["value"]) == Decimal(value) and _currency(match["currency"]) == currency:
            witnesses.append((match["label"], match.group(0)))
    if len({label for label, _ in witnesses}) == 1 and witnesses:
        return witnesses[0]
    return "scenario_unresolved", None


def target_price_observations(document):
    """Read explicit inline, paired A/H, and currency-header target fields."""
    result = []
    seen = set()

    def add(page, start, end, value, currency, *, security=None, security_witness=None,
            currency_witness=None, amount_span=None, paired=False):
        left, right = _bounds(page.text, start, end)
        context = page.text[left:right]
        security = security or _security(context)
        scenario, scenario_witness = _scenario_binding(context, value, currency)
        exact = page.text[start:end]
        conditional = bool(re.search(r"如果|假设|若|情景|条件下|可能|有望", context))
        blockers = ["conditional"] if conditional else []
        negated = bool(re.search(r"取消|撤销|撤回|终止|不再|未获通过|否决|未计划|不计划", context))
        if negated:
            blockers.append("negated_or_cancelled")
        if scenario == "scenario_unresolved":
            blockers.append("scenario_not_uniquely_bound")
        if currency == "ambiguous":
            blockers.append("currency_ambiguous")
        if security == "ambiguous":
            blockers.append("security_class_ambiguous")
        if Decimal(value) < 0:
            blockers.append("invalid_amount_or_range")
        relation = "point"
        constraint_text = re.sub(r"[（(][^）)]*[）)]", "", exact) if paired else exact
        if re.search(r"约|左右|近似", constraint_text):
            relation = "approximate"
            blockers.append("approximate")
        elif re.search(r"不低于|不少于|至少|以上", constraint_text):
            relation = "lower_bound"
        elif re.search(r"不高于|不超过|至多|以下", constraint_text):
            relation = "upper_bound"
        if conditional and relation == "point":
            relation = "conditional"
        # An annual target period must be explicit, not a report's date.
        prefix = page.text[left:start]
        years = re.findall(r"(20\d{2})\s*年(?:度)?(?!\s*\d{1,2}\s*月)", prefix)
        period = years[0] if len(set(years)) == 1 and not re.search(r"20\d{2}\s*[-—–至/]", prefix) else None
        quote = verify_quote(Quote(document_id=document.id, page=page.number, text=context),
                             {document.id: document}).model_dump(mode="json")
        identity = (document.id, page.number, start, end, value, currency, security, scenario)
        # Cover-side fields repeat the same explicitly paired A/H values.
        semantic = (page.number, str(Decimal(value).normalize()), currency, security, scenario, period)
        if security == "not_stated" and any(row["quote"]["page"] == page.number
                and Decimal(row["value"]) == Decimal(value) and row["currency"] == currency
                and row["scenario"] == scenario and row["security_class"] in {"A", "H"} for row in result):
            return
        if semantic in seen:
            return
        seen.add(semantic)
        result.append({"id": "topic-target-" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:18],
            "company": document.meta.company, "topic": "valuation", "metric": "target_price",
            "period": period, "value": value, "upper": None,
            "unit": _CURRENCY_NAMES.get(currency, "元/股（币种未注明）" if currency == "not_stated" else "元/股（币种有歧义）"),
            "currency": currency, "security_class": security, "scenario": scenario,
            "target_role": "scenario_target" if scenario != "main_target" else "main_target",
            "relation": relation, "modality": "cancelled_or_negated" if negated else "planned_or_forecast",
            "quote": quote, "exact_term": exact,
            "comparison_blockers": blockers, "target_price_binding_version": TARGET_BINDING_VERSION,
            "scope": "仅确认研报原文目标价；A/H股、币种与情景分开，不换汇，不代表未来实现。",
            "target_binding": {"method": TARGET_BINDING_VERSION,
                "amount_span": amount_span, "currency_evidence": currency_witness,
                "security_evidence": security_witness, "scenario_evidence": scenario_witness,
                "paired_classes_in_original_order": paired}})

    for page in document.pages:
        if page.status != "text":
            continue
        text = page.text
        # Ordered explicit A/H legs; optional parenthesis contains only the
        # first target's upside/downside, never another target's value.
        pair = (r"(?P<first>A|H)\s*股\s*(?:和|及|、|/)\s*(?P<second>A|H)\s*股"
            r"[^。；;]{0,90}?目标价\s*分别(?:为|是)?\s*"
            r"(?P<c1>" + _CURRENCY + r")\s*(?P<v1>" + _NUMBER + r")\s*(?:元)?"
            r"\s*(?:[（(][^）)]{0,70}[）)])?\s*(?:和|及|、|/)\s*"
            r"(?P<v2>" + _NUMBER + r")\s*(?P<c2>" + _CURRENCY + r")")
        for match in re.finditer(pair, text, re.I):
            if match["first"].upper() == match["second"].upper():
                continue
            for leg in ("1", "2"):
                value, curr = match["v" + leg], match["c" + leg]
                kind = match["first" if leg == "1" else "second"].upper()
                add(page, match.start(), match.end(), value, _currency(curr), security=kind,
                    security_witness=kind + "股（原文分别列示顺序）", currency_witness=curr,
                    amount_span=[match.start("v" + leg), match.end("v" + leg)], paired=True)
        # Currency before the number in a labelled cover field.
        field = r"(?:(?P<security>A|H)\s*股\s*)?目标价\s*[（(]\s*(?P<currency>" + _CURRENCY + r")\s*[）)]\s*[:：]?\s*(?P<value>" + _NUMBER + r")(?![\d.])"
        for match in re.finditer(field, text, re.I):
            add(page, match.start(), match.end(), match["value"], _currency(match["currency"]),
                security=match["security"].upper() if match["security"] else None,
                security_witness=match["security"], currency_witness=match["currency"],
                amount_span=[match.start("value"), match.end("value")])
        inline = (r"目标价\s*(?:为|至|：|:)?\s*(?P<qualifier>(?:约|不低于|不少于|至少|不高于|不超过|至多)\s*)?"
            r"(?P<prefix>" + _CURRENCY + r")?\s*(?P<value>" + _NUMBER + r")\s*"
            r"(?P<suffix>人民币元|港元|港币|美元|元|CNY|RMB|HKD|USD)(?:\s*(?:左右|以上|以下))?")
        for match in re.finditer(inline, text, re.I):
            curr = (match["prefix"] or "") + match["suffix"]
            add(page, match.start(), match.end(), match["value"], _currency(curr),
                currency_witness=curr, amount_span=[match.start("value"), match.end("value")])
    return result


def target_price_label(row):
    """Natural-language identity for display, without inventing unknown fields."""
    security = {"A": "A股", "H": "H股", "ambiguous": "股类有歧义的"}.get(row.get("security_class"), "")
    scenario = row.get("scenario")
    qualifier = (f"{scenario}情景下的" if scenario not in {None, "", "main_target", "scenario_unresolved"}
                 else "情景尚未唯一绑定的" if scenario == "scenario_unresolved" else "")
    return security + qualifier + "目标价"
