"""Deterministic Chinese labels for frozen evidence; never rewrites source data.

These functions project existing fields only. Unknown locations stay unknown,
exact amounts and source qualifications remain unchanged, and the JSON evidence
package remains the place for internal fingerprints and object identifiers.
"""
from __future__ import annotations

import re
from functools import lru_cache

_TERMS = {
    "revenue": "营业收入", "total_revenue": "营业总收入", "parent_profit": "归母净利润",
    "parent_profit_ex_nonrecurring": "扣非归母净利润", "net_profit": "净利润",
    "operating_cash_flow": "经营活动现金流量净额", "gross_margin": "毛利率",
    "net_margin": "净利率", "parent_net_margin": "归母净利率", "cost_of_sales": "营业成本",
    "profit_before_tax": "利润总额", "consolidated_net_profit": "合并净利润",
    "dividends": "分红", "buybacks": "回购", "valuation": "估值", "rating": "投资评级",
    "target_price": "目标价", "dividend_ratio": "分红比例", "payout_ratio": "分红比例",
    "dividend_per_share": "每股分红", "buyback_amount": "回购金额", "buyback_price": "回购价格",
    "guidance": "经营指引", "risks": "风险提示", "eps": "每股收益", "pe": "市盈率",
    "point": "明确数值", "range": "区间", "lower_bound": "下限", "upper_bound": "上限",
    "approximate": "约数", "conditional": "附条件", "proposed": "拟议计划",
    "planned_or_forecast": "规划或预测", "reported": "原文披露", "actual": "实际发生",
    "conditional_or_negated": "条件或否定表述", "cancelled_or_negated": "取消或否定表述",
    "forecast": "预测", "fact": "经营事实", "business_judgment": "经营判断", "risk": "风险提示",
    "amount": "金额", "growth_rate": "增速", "ratio": "比率", "qualitative": "定性判断",
    "old": "旧资料", "new": "新资料", "current": "本期", "prior": "上期", "change": "变化",
    "annual": "全年", "cumulative": "累计", "quarterly": "单季", "year_end": "年末",
    "CNY": "人民币", "RMB": "人民币", "USD": "美元", "HKD": "港元", "EUR": "欧元",
    "not_stated": "未说明是否调整", "not_confirmed": "尚未确认", "unknown": "未记录",
    "adjusted": "已调整", "unadjusted": "未调整", "restated": "经重述", "not_applicable": "不适用",
    "supports": "有支持材料", "supported": "证据支持", "conflicts": "存在冲突材料",
    "conflict": "存在冲突", "insufficient": "证据不足", "calculated": "已计算核验",
    "reported_change": "研报表述有变化", "reported_unchanged": "研报表述未变化",
    "matched": "核对相符", "approximate_consistent": "估读区间相符", "verified": "已核验",
    "listed_arithmetic": "同表列示金额的算术比较", "positive": "正值基期比率",
    "zero": "基期为零", "negative": "基期为负", "percentage_point": "百分点",
    "not_comparable": "不可直接比较", "maintained": "维持", "raised": "上调", "lowered": "下调",
    "cash_revenue_ratio": "经营现金流收入比", "cash_profit_ratio": "经营现金流净利润比",
    "working_capital": "营运资金", "trade_working_capital": "贸易营运资金",
    "cash_capex": "购建长期资产支付现金", "cash_after_capex": "扣除购建长期资产现金后的经营现金流",
}
_FIELDS = {
    "subject": "对象", "metric": "指标", "raw_metric": "原词", "period": "期间", "kind": "类别",
    "measure": "量度", "value": "数值", "unit": "单位", "relation": "数值限定", "modality": "发生状态",
    "amount_cny": "折合人民币金额", "amount": "金额", "current": "本期", "prior": "上期",
    "old": "旧值", "new": "新值", "change": "变化", "difference_cny": "差额（人民币元）",
    "difference": "差额", "percent": "变化率（%）", "display_percent": "列示变化率（%）",
    "expression": "计算式", "formula": "计算式", "result": "计算结果", "inputs": "计算输入",
    "numerator": "分子", "denominator": "分母", "status": "核验状态", "reason": "说明",
    "scope": "适用范围", "limitation": "适用限制", "limitations": "适用限制",
    "economic_comparability": "经济口径可比性", "rounding": "舍入方法", "precision": "计算精度",
    "start": "起始日", "end": "截止日", "currency": "币种", "period_basis": "期间口径",
    "adjustment": "调整口径", "share_count": "股数", "growth": "增幅", "year": "年度",
    "explanation": "核验说明", "citations": "引用原文", "follow_up": "后续核查", "remaining": "未决范围",
    "business_meaning": "经营含义", "statement": "原文观点", "conclusion": "结论", "component_status": "分项核验状态",
    "fact_checks": "事实核对", "quote": "原文引句", "text": "原文", "observed": "已读内容",
    "evaluated_as": "本项核查对象", "side": "资料侧", "source": "来源", "sources": "来源清单",
    "page": "原文单元", "physical_page": "PDF物理页", "location": "原文定位", "locator": "原文定位",
    "sheet": "工作表", "cell": "单元格", "table": "表格", "paragraph": "段落", "line": "行",
    "row": "行", "column": "列", "confidence": "置信度", "matches": "核对一致项", "unproven_components": "仍待核查项",
}
_TECHNICAL = {"id", "proof", "derivation_proof", "pdf_sha256", "source_sha256", "sha256", "text_sha256",
              "document_id", "filing_id", "table_id", "row_id", "value_id", "label_ids", "segment_id",
              "seeds", "slot", "chart_id", "finding_id", "created_at", "parser", "schema_version"}


@lru_cache(maxsize=1)
def _labels():
    # Loaded only while formatting, avoiding a second independently maintained
    # accounting dictionary and keeping imports out of every Streamlit rerun.
    from .financial_dimensions import LABELS

    result = {}
    for label, code in LABELS.items():
        result.setdefault(code, label)
    result.update(_TERMS)
    return result


def display_term(value, kind=""):
    """Translate known enum/metric codes without interpreting source prose."""
    del kind  # Optional caller hint; translation never depends on inferred facts.
    if value is None or value == "":
        return "未记录"
    return _labels().get(str(value), str(value))


def format_period(value):
    text = str(value or "")
    match = re.fullmatch(r"(\d{4})(FY|9M|Q[1-4]|H[12])", text, re.I)
    if not match:
        return text or "期间未记录"
    names = {"FY": "全年", "Q1": "第一季度", "Q2": "第二季度", "Q3": "第三季度",
             "Q4": "第四季度", "H1": "上半年", "H2": "下半年", "9M": "前三季度"}
    return match[1] + "年" + names[match[2].upper()]


def _source(snapshot, document_id=None, digest=None):
    sources = (snapshot or {}).get("sources") or {}
    if digest:
        # A nested old-side value can inherit the new-side document ID.
        # Its immutable fingerprint is the stronger binding; unknown hashes
        # must not silently fall back to that inherited document.
        return next((row for row in sources.values() if row.get("sha256") == digest), {})
    if document_id in sources:
        return sources[document_id]
    return {}


def format_document(document_id, snapshot=None):
    source = _source(snapshot, document_id)
    if source.get("title"):
        return str(source["title"])
    text = str(document_id or "")
    match = re.fullmatch(r"financial_(base|comparison)_(\d{4}(?:FY|Q[1-4]|H[12]))", text, re.I)
    if match:
        return ("财务基准资料" if match[1].lower() == "base" else "财务对比资料") + "（" + format_period(match[2]) + "；原件标题未登记）"
    match = re.fullmatch(r"(\d{6})-(\d{4}(?:FY|Q[1-4]|H[12]))", text, re.I)
    if match:
        return f"股票代码 {match[1]} · {format_period(match[2])}财报"
    return "来源文档（标题未记录）"


def format_formula(value):
    """Translate identifiers in saved formulas; preserve operators/numbers."""
    if isinstance(value, dict):
        if value.get("expression") or value.get("formula"):
            expression = format_formula(value.get("expression") or value["formula"])
            extra = _details({key: item for key, item in value.items() if key not in {"expression", "formula"}})
            return expression + ("；" + extra if extra else "")
        return _details(value)
    text = str(value or "")
    replacements = {**_labels(), **_FIELDS, "current": "本期", "prior": "上期", "percent": "变化率（%）",
                    "difference_cny": "差额（人民币元）", "ROUND_HALF_UP": "四舍五入",
                    "display_percent": "列示变化率", "decimal": "小数", "places": "位",
                    "if": "当", "and": "且", "else": "否则"}
    text = re.sub(r"display_percent:\s*(\d+) decimal places", r"列示变化率保留\1位小数", text)
    def translate(match):
        token = match[0]
        if token in replacements:
            return replacements[token]
        for suffix, label in (("_prior", "上期"), ("_current", "本期"), ("_begin", "期初"), ("_end", "期末")):
            if token.endswith(suffix) and token[:-len(suffix)] in replacements:
                return label + replacements[token[:-len(suffix)]]
        return token
    return re.sub(r"\b[A-Za-z_][A-Za-z_0-9]*\b", translate, text)


def format_issue(value):
    """Explain saved failures in Chinese; the untouched error stays in JSON."""
    labels = {"budget_exhausted": "本任务的模型尝试次数已用完", "provider_error": "模型服务响应异常",
              "timeout": "处理时间达到上限", "cancelled": "本次处理已取消", "unavailable": "模型服务暂时不可用",
              "schema_error": "模型响应未通过格式校验", "invalid_response": "模型响应格式不完整",
              "ValueError": "资料或结果校验未通过", "RuntimeError": "本次步骤未完成",
              "FileNotFoundError": "所需文件未找到", "PermissionError": "文件访问受限",
              "ConnectionError": "网络连接未成功", "TimeoutError": "处理时间达到上限"}
    text = re.sub(r"\b(?:" + "|".join(map(re.escape, labels)) + r")\b", lambda m: labels[m[0]], str(value or ""))
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return format_formula(text).replace("\ufffd", "〔无法识别字符〕")


def _details(value):
    if isinstance(value, (list, tuple)):
        return "；".join(filter(None, (_details(v) for v in value)))
    if not isinstance(value, dict):
        if isinstance(value, bool):
            return "是" if value else "否"
        return display_term(value)
    parts = []
    for key, item in value.items():
        if key in _TECHNICAL or item is None or item == "":
            continue
        name = _FIELDS.get(key) or _labels().get(key) or "补充记录"
        if key in {"formula", "expression", "rounding"}:
            text = format_formula(item)
        elif key == "period":
            text = format_period(item)
        else:
            text = _details(item)
        if text:
            parts.append(f"{name}：{text}")
    return "；".join(parts)


def format_claim(claim):
    """Display accepted/candidate claims as labelled text, retaining all values."""
    return _details(claim) if claim else "未记录结构化口径"


def _position(value):
    """Only display documented coordinates, never Python container syntax."""
    if isinstance(value, dict):
        for key in ("address", "coordinate", "range", "cell", "number", "index"):
            if value.get(key) is not None:
                return _position(value[key])
        return "定位结构待核（详细字段见JSON证据包）"
    if isinstance(value, (list, tuple)):
        return "、".join(_position(item) for item in value)
    return str(value)


def natural_location_label(value):
    """Translate Office container names while retaining the saved locator."""
    label = _position(value)
    label = re.sub(r"word/header(\d+)\.xml", r"页眉（第\1部分）", label)
    label = re.sub(r"word/footer(\d+)\.xml", r"页脚（第\1部分）", label)
    for technical, chinese in (("word/footnotes.xml", "脚注"), ("word/endnotes.xml", "尾注"), ("word/comments.xml", "批注")):
        label = label.replace(technical, chinese)
    return label


def _native_location(item, source):
    number = item.get("physical_page", item.get("page"))
    location = item.get("location") or item.get("locator") or {}
    if isinstance(location, str):
        return natural_location_label(location)
    if not isinstance(location, dict):
        return "定位结构待核（详细字段见JSON证据包）"
    native = (source.get("locations") or {}).get(str(number)) or {}
    if not isinstance(native, dict):
        native = {}
    direct = {key: item[key] for key in
              ("sheet", "worksheet", "cell", "cells", "paragraph", "table", "row", "column", "line", "line_start", "line_end") if key in item}
    # Financial values contain an internal RowLocator object, not a printed row
    # number. Its physical location comes from the attached EvidencePiece list.
    if isinstance(direct.get("row"), dict) and {"row_id", "value_id"} & direct["row"].keys():
        direct.pop("row")
    data = {**native, **location, **direct}
    if data.get("label"):
        return natural_location_label(data["label"])
    number = number if number is not None else data.get("physical_page", data.get("page"))
    explicit_native = any(key in data for key in ("sheet", "worksheet", "cell", "paragraph", "line", "line_start", "line_end"))
    if source.get("format") == "pdf" and not explicit_native:
        # PDF proof graphs also contain internal table/row descriptors and
        # zero-based cell indexes. They are not Word table numbers. Native
        # physical pages and the appended exact value/bbox remain inspectable.
        return "第 " + str(number) + " 页（PDF物理页）" if number is not None else ""
    parts = []
    sheet = data.get("sheet") or data.get("worksheet")
    if sheet:
        parts.append("工作表 " + _position(sheet))
    if data.get("cell"):
        parts.append("单元格 " + _position(data["cell"]))
    elif data.get("cells") and isinstance(data["cells"], list):
        cells = [cell.get("address") or cell.get("coordinate") or cell.get("cell")
                 for cell in data["cells"] if isinstance(cell, dict)]
        if any(cells):
            parts.append("单元格 " + "、".join(_position(cell) for cell in cells if cell))
    if data.get("paragraph") is not None:
        parts.append("Word 段落 " + _position(data["paragraph"]))
    if data.get("table") is not None:
        parts.append("Word 表格 " + _position(data["table"]))
    if data.get("row") is not None:
        parts.append("第 " + _position(data["row"]) + " 行")
    if data.get("column") is not None:
        parts.append("第 " + _position(data["column"]) + " 列")
    line = data.get("line", data.get("line_start", data.get("start") if data.get("kind") in {"line", "text"} else None))
    if line is not None:
        end = data.get("line_end", data.get("end") if data.get("kind") in {"line", "text"} else None)
        parts.append("文本第 " + _position(line) + ("—" + _position(end) if end is not None and end != line else "") + " 行")
    if parts:
        return " · ".join(parts)
    if number is not None:
        fmt = source.get("format", "pdf")
        if fmt == "pdf":
            return "第 " + str(number) + " 页（PDF物理页）"
        names = {"docx": "Word", "xlsx": "Excel", "csv": "CSV", "txt": "文本"}
        return f"{names.get(fmt, fmt)}原文单元 {number}（详细定位未记录）"
    return ""


def format_evidence(snapshot, value, *, source_aliases=None):
    """Resolve source-bound native locators without exposing object dictionaries."""
    found = []

    def visit(item, document_id=None, digest=None):
        if isinstance(item, (list, tuple)):
            for child in item:
                visit(child, document_id, digest)
        elif isinstance(item, dict):
            document_id = item.get("document_id") or document_id
            digest = item.get("pdf_sha256") or item.get("source_sha256") or digest
            source = _source(snapshot, document_id, digest)
            location = _native_location(item, source)
            if location:
                title = ("来源文档（指纹未匹配）" if digest and not source else
                         source.get("title") or item.get("title") or format_document(document_id, snapshot))
                if source_aliases is not None:
                    registered_sources = (snapshot or {}).get("sources") or {}
                    identities = ([key for key, registered in registered_sources.items() if registered.get("sha256") == digest]
                                  if digest else [document_id] if document_id in registered_sources else [])
                    aliases = {source_aliases[key] for key in identities if key in source_aliases}
                    if len(aliases) == 1:
                        title = next(iter(aliases)) + " · " + str(title)
                    elif source:
                        title = "来源文档（身份映射缺失或不唯一） · " + str(title)
                    elif not digest:
                        title = "来源文档（身份未绑定） · " + str(title)
                text = str(title) + " · " + location
                if item.get("role") == "value" and item.get("exact_text") is not None:
                    text += " · 原格值 " + str(item["exact_text"])
                    coords = item.get("bbox")
                    if isinstance(coords, (list, tuple)) and len(coords) == 4:
                        try:
                            text += " · 页内坐标 " + ",".join(f"{float(v):.2f}" for v in coords)
                        except (TypeError, ValueError):
                            text += " · 页内坐标格式待核"
                found.append(text)
            for key, child in item.items():
                if key not in {"text", "statement", "conclusion", "location", "locator", "locations"} and isinstance(child, (dict, list, tuple)):
                    visit(child, document_id, digest)

    visit(value)
    return "\n".join(dict.fromkeys(found))


def format_source_value(value, snapshot=None):
    """Present a saved financial value, its exact period and its native evidence."""
    if not isinstance(value, dict):
        return str(value)
    metric = display_term(value.get("metric") or value.get("name") or "财务数值")
    amount = value.get("amount_cny", value.get("value"))
    unit = "人民币元" if value.get("amount_cny") is not None else str(value.get("unit") or "单位未记录")
    parts = [f"{metric}：{amount if amount is not None else '金额未记录'} {unit}"]
    interval = value.get("interval") or {}
    if interval.get("start") or interval.get("end"):
        parts.append(f"期间：{interval.get('start') or '起始日未记录'} 至 {interval.get('end') or '截止日未记录'}")
    elif value.get("period"):
        parts.append("期间：" + format_period(value["period"]))
    for key, name in (("period_basis", "期间口径"), ("adjustment", "调整口径")):
        if value.get(key):
            parts.append(name + "：" + display_term(value[key]))
    evidence = format_evidence(snapshot, value)
    if evidence:
        parts.append("出处：" + evidence)
    else:
        pages = value.get("physical_pages")
        if pages:
            parts.append("PDF物理页：" + "、".join(map(str, pages)))
        else:
            parts.append("出处：未记录可显示的原文定位，完整追溯字段见JSON证据包")
    return "；".join(parts)


def format_calculation(calculation, snapshot=None):
    """Render frozen calculations and limitations without evaluating code."""
    if not isinstance(calculation, dict):
        return format_formula(calculation)
    parts = []
    for key, item in calculation.items():
        if key in _TECHNICAL or item is None or item == "":
            continue
        label = _FIELDS.get(key) or _labels().get(key) or "补充计算"
        text = format_formula(item) if key in {"formula", "expression", "rounding", "prior", "current", "change"} else _details(item)
        if text:
            parts.append(label + "：" + text)
    evidence = format_evidence(snapshot, calculation)
    if evidence:
        parts.append("计算出处：" + evidence)
    if not parts:
        return "已保存计算取证记录；该记录只有内部定位标识，详细追溯字段见JSON证据包。"
    return "\n".join(parts)


def with_source_documents(snapshot, documents):
    """Attach native display metadata to a shallow projection of a saved task."""
    sources = dict((snapshot or {}).get("sources") or {})
    for identifier, document in (documents or {}).items():
        sources[identifier] = {**sources.get(identifier, {}), "title": document.meta.title,
            "company": document.meta.company, "sha256": document.sha256, "format": document.format,
            "locations": {str(page.number): page.location for page in document.pages if page.location}}
    return {**(snapshot or {}), "sources": sources}
