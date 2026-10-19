"""Render financial review receipts; never calculate amounts or access financial sources."""

from __future__ import annotations

import csv
import io
import json
import threading
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

_FONT = "STSong-Light"
_FONT_LOCK = threading.Lock()
_METRICS = {
    "revenue": "营业收入", "total_revenue": "营业总收入", "parent_profit": "归母净利润",
    "parent_profit_ex_nonrecurring": "扣非归母净利润", "operating_cash_flow": "经营活动现金流量净额",
}
_SCOPES = {"consolidated": "合并报表", "company": "母公司报表"}
_ADJUSTMENTS = {
    "adjusted": "调整后", "unadjusted": "调整前", "restated": "经重列", "not_stated": "调整状态未说明",
}
_DECISIONS = {
    "selected": "该时点可用，人工待核", "company_mismatch": "非本次所选公司",
    "byte_link_unproven": "原件与官方版本的字节关系待核", "unknown_publication_day": "登记披露日未知",
    "not_yet_published": "该截止日尚未披露", "same_day_order_unknown": "同日先后未知，暂不可用",
    "coverage_unproven": "该截止日的公告覆盖尚未证明", "version_day_unknown": "相关版本日期未知",
    "version_relation_unproven": "存在相关版本或变更，适用关系待核",
}
_EVIDENCE_ROLES = {
    "value": "金额原文", "label": "指标原文", "header": "表头原文", "unit": "单位原文",
    "period": "期间依据", "scope": "报表主体依据", "adjustment": "调整状态依据", "continuation": "续页依据",
}
_NO_RATIO = {"zero_prior": "基期为零，不提供比例", "negative_prior": "基期为负，不按普通增长率表述"}
_PENDING = "人工确认：待完成。程序回放与机械绑定不能替代金融人工审核。"
_ARITHMETIC_LIMIT = "仅为本披露列示金额的算术结果，经济口径可比性未确认。"


def metric_label(value: str | None) -> str:
    return _METRICS.get(value, "指标待核")


def scope_label(value: str | None) -> str:
    return _SCOPES.get(value, "报表主体待核")


def adjustment_label(value: str | None) -> str:
    return _ADJUSTMENTS.get(value, "调整状态待核")


def decision_label(value: str | None) -> str:
    return _DECISIONS.get(value, "资格待核")


def _mapping(value: Any) -> dict:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    if not isinstance(value, dict):
        raise ValueError("财务展示对象须为结构化记录")
    return value


def _shown(value: Any, missing: str = "未提供") -> str:
    return missing if value is None or value == "" else str(value)


def _interval(value: Any) -> str:
    if not isinstance(value, dict) or not value.get("start") or not value.get("end"):
        return "期间待核"
    return f"{value['start']} 至 {value['end']}"


def value_label(value: Any) -> str:
    """Describe a selector option without exposing an amount before submission."""
    data = _mapping(value)
    pages = sorted({item["physical_page"] for item in data.get("evidence", [])
                    if item.get("physical_page") is not None and item.get("role") == "value"})
    page_label = "金额页待核" if not pages else "物理页 " + "/".join(map(str, pages))
    state = "表格关系已绑定，人工待核" if data.get("state") == "mechanically_bound" else "对应关系待核"
    return " · ".join((metric_label(data.get("metric")), _interval(data.get("interval")),
                       scope_label(data.get("scope")), page_label, state))


def outcome_summary(outcome: Any) -> str:
    """Use the saved result and ratio verbatim; this function performs no arithmetic."""
    data = _mapping(outcome)
    kind = data.get("kind")
    if kind == "listed_arithmetic":
        ratio = data.get("ratio") or {}
        ratio_text = (f"列示比例变化 {_shown(ratio.get('display_percent'))}%"
                      if ratio.get("kind") == "positive" else
                      _NO_RATIO.get(ratio.get("reason"), "比例暂不提供"))
        return (f"本披露列示金额差额：{_shown(data.get('difference_cny'))} 元；{ratio_text}。"
                f"{_shown(data.get('limitation'), _ARITHMETIC_LIMIT)}")
    if kind == "refused":
        return "暂不能计算：" + _shown(data.get("detail"), "比较条件尚未满足")
    if kind == "incomplete":
        return "尚未完成选择：" + _shown(data.get("detail"), "请选齐两侧财务观测")
    raise ValueError("未知的财务核对结果类型")


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    raise TypeError(f"财务收据含不支持的类型：{type(value).__name__}")


def _json(value: Any, *, indent: int | None = None) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      indent=indent, default=_json_default)


def _review(value: Any) -> dict:
    data = json.loads(_json(_mapping(value)))
    fields = {"id", "selection", "facts_ref", "ledger_sha256", "history", "values", "witnesses",
              "outcome", "steps", "human_confirmation"}
    if data.get("schema_version") != "financial-review-v1" or not fields.issubset(data):
        raise ValueError("不是完整的financial-review-v1核对收据")
    if data["human_confirmation"] != "pending":
        raise ValueError("本阶段财务核对收据的人工确认必须保持待完成")
    outcome_summary(data["outcome"])
    return data


def _walk(value: Any, path: str = ""):
    """Preserve every scalar and empty container using unambiguous JSON pointer paths."""
    if isinstance(value, dict):
        yield "对象", path or "/", {}
        for key in sorted(value):
            escaped = str(key).replace("~", "~0").replace("/", "~1")
            yield from _walk(value[key], path + "/" + escaped)
    elif isinstance(value, list):
        yield "列表", path or "/", []
        for index, item in enumerate(value):
            yield from _walk(item, path + "/" + str(index))
    else:
        kind = "空值" if value is None else "布尔" if isinstance(value, bool) else (
            "文本" if isinstance(value, str) else "数字"
        )
        yield kind, path or "/", value


def _csv_safe(value: str) -> str:
    if value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + value
    return value


def _csv(data: dict) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("记录类型", "字段路径", "值(JSON)"))
    summary = (("导出说明", "/导出说明/人工确认", _PENDING),
               ("导出说明", "/导出说明/结果", outcome_summary(data["outcome"])),
               ("导出说明", "/导出说明/结构", "正文按JSON路径完整保留，分散原文片段分别存放。"))
    for kind, path, value in (*summary, *_walk(data)):
        writer.writerow(tuple(_csv_safe(text) for text in (kind, path, _json(value))))
    return output.getvalue().encode("utf-8-sig")


def _pdf(data: dict) -> bytes:
    with _FONT_LOCK:
        if _FONT not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(UnicodeCIDFont(_FONT))
    ink, muted = colors.HexColor("#21344B"), colors.HexColor("#596B80")
    body = ParagraphStyle("financial-body", fontName=_FONT, fontSize=10, leading=15,
                          textColor=ink, spaceAfter=5, wordWrap="CJK", splitLongWords=True)
    small = ParagraphStyle("financial-small", parent=body, fontSize=8.3, leading=12,
                           textColor=muted, spaceAfter=4)
    heading = ParagraphStyle("financial-heading", parent=body, fontSize=13, leading=19,
                             spaceBefore=12, spaceAfter=7, keepWithNext=True)
    title = ParagraphStyle("financial-title", parent=body, fontSize=21, leading=28, spaceAfter=13)
    result_style = ParagraphStyle("financial-result", parent=body, backColor=colors.HexColor("#EDF4F8"),
                                  borderPadding=8, spaceBefore=6, spaceAfter=10)
    story = []

    def markup(value: Any) -> str:
        return escape(str(value)).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")

    def paragraph(value: Any, style: ParagraphStyle = body) -> None:
        story.append(Paragraph(markup(value), style))

    def fields(value: Any, prefix: str = "") -> None:
        for kind, path, item in _walk(value):
            if kind not in {"对象", "列表"}:
                paragraph(f"{prefix}{path}：{_shown(item, '空值')}", small)

    paragraph("财务金额核对记录", title)
    selection = data["selection"]
    paragraph(f"公司：{_shown(selection.get('company'))} · 历史截止日：{_shown(selection.get('cutoff'))}")
    paragraph("收据编号：" + str(data["id"]), small)
    paragraph(_PENDING)
    paragraph(outcome_summary(data["outcome"]), result_style)
    if data["outcome"]["kind"] == "listed_arithmetic":
        paragraph(_ARITHMETIC_LIMIT)
        paragraph("公式：" + _shown(data["outcome"].get("formula")), small)
        paragraph(f"计算精度：{_shown(data['outcome'].get('precision'))}；"
                  f"舍入方式：{_shown(data['outcome'].get('rounding'))}", small)
        fields(data["outcome"].get("proof", {}), "同行证明")
    else:
        paragraph("本记录未形成可用的比较计算；下列已核值仅供各自原文复核。", small)
        if data["outcome"].get("code"):
            paragraph("拒绝代码：" + str(data["outcome"]["code"]), small)

    paragraph("本次选择与来源", heading)
    for key, label in (("prior", "基期侧"), ("current", "本期侧")):
        pick = selection.get(key)
        if pick:
            paragraph(f"{label}：{_shown(pick.get('filing_id'))}；观测 {_shown(pick.get('observation_id'))}", small)
        else:
            paragraph(f"{label}：尚未选择", small)
    fields(data["facts_ref"], "财务证据包")
    paragraph("历史资格台账摘要：" + str(data["ledger_sha256"]), small)
    chosen = {pick["filing_id"] for key in ("prior", "current")
              if (pick := selection.get(key)) and pick.get("filing_id")}
    for material in data["history"].get("materials", []):
        source = material.get("source") or {}
        if source.get("filing_id") in chosen:
            paragraph("原件来源：" + str(source["filing_id"]), small)
            fields(material)

    paragraph("所选金额与原文片段", heading)
    if not data["values"]:
        paragraph("本次没有可作为历史依据展示的已核金额；具体原因见核对结果及资格清单。")
    for index, value in enumerate(data["values"], 1):
        paragraph(f"{index}. {metric_label(value.get('metric'))} · {_shown(value.get('filing_id'))}")
        paragraph("观测编号：" + _shown(value.get("observation_id")), small)
        paragraph(f"原串：{_shown(value.get('raw_value'))}；"
                  f"原单位尺度：{_shown(value.get('scale'), '待核')}；"
                  f"原始数值：{_shown(value.get('original_decimal'))}")
        currency = "人民币" if value.get("currency") == "CNY" else "币种待核"
        paragraph(f"换算金额：{_shown(value.get('amount_cny'), '未换算')} 元；{currency}；"
                  f"{scope_label(value.get('scope'))}")
        paragraph(f"期间：{_interval(value.get('interval'))}；{adjustment_label(value.get('adjustment'))}")
        if value.get("state") != "mechanically_bound":
            paragraph("该值的完整对应关系仍待核：" + "；".join(value.get("reasons", [])))
        else:
            paragraph("表格对应关系已机械绑定；金融含义与调整可比性仍需人工复核。", small)
        paragraph("原PDF摘要：" + _shown(value.get("pdf_sha256")), small)
        fields(value.get("row"), "行列定位")
        for piece_index, piece in enumerate(value.get("evidence", []), 1):
            role = _EVIDENCE_ROLES.get(piece.get("role"), "原文依据")
            paragraph(f"片段 {piece_index} · {role} · PDF物理第 {_shown(piece.get('physical_page'), '?')} 页", small)
            paragraph(_shown(piece.get("exact_text"), "空片段"))
            paragraph(f"原文编号：{_shown(piece.get('id'))}；类型：{_shown(piece.get('kind'))}；"
                      f"坐标：{_json(piece.get('bbox'))}", small)
        paragraph("以上片段分别定位，不表示它们在原文中连续相邻。", small)

    paragraph("全部材料的历史资格", heading)
    decisions = data["history"].get("decisions", [])
    if decisions:
        rows = [[Paragraph(markup(label), small) for label in ("财报编号", "登记日", "本次截止日的资格与说明")]]
        for decision in decisions:
            text = decision_label(decision.get("code"))
            if decision.get("detail"):
                text += "。" + str(decision["detail"])
            rows.append([Paragraph(markup(value), small) for value in (
                _shown(decision.get("filing_id")), _shown(decision.get("day"), "未知"), text,
            )])
        table = LongTable(rows, colWidths=(35 * mm, 25 * mm, 114 * mm), repeatRows=1, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EDF4F8")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, 0), .5, colors.HexColor("#C3D1DE")),
            ("LINEBELOW", (0, 1), (-1, -1), .25, colors.HexColor("#E2E8EF")),
            ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(table)
    else:
        paragraph("本收据没有材料资格决定记录。")

    paragraph("原件回放与核对步骤", heading)
    for index, witness in enumerate(data["witnesses"], 1):
        paragraph(f"原件回放记录 {index}", small)
        fields(witness)
    state_labels = {"passed": "通过", "refused": "保留拒绝", "failed": "失败", "pending": "待核"}
    for step in data["steps"]:
        paragraph(f"{_shown(step.get('name'))} · {state_labels.get(step.get('state'), '已记录')}")
        paragraph(_shown(step.get("detail")), small)
    paragraph(_PENDING)
    paragraph("完整规范收据保存在同编号JSON与CSV中；本PDF保留本次选择、金额、原文和资格决定供复核。", small)
    story.append(Spacer(1, 4 * mm))
    output = io.BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                                 topMargin=17 * mm, bottomMargin=18 * mm, invariant=1,
                                 title="财务金额核对记录", author="观点变迁档案")

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(_FONT, 8)
        canvas.setFillColor(muted)
        canvas.drawString(18 * mm, 10 * mm, f"财务核对 · 第 {doc.page} 页 · 人工待核")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, str(data["id"])[:18])
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()


def render_financial(review: Any, format: Literal["pdf", "csv", "json"]) -> bytes:
    """Format exactly the supplied receipt; source verification belongs to the workspace."""
    if format not in {"pdf", "csv", "json"}:
        raise ValueError("财务核对仅支持PDF、CSV或JSON导出")
    data = _review(review)
    if format == "json":
        return (_json(data, indent=2) + "\n").encode("utf-8")
    if format == "csv":
        return _csv(data)
    return _pdf(data)
