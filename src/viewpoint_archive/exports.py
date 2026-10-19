"""Render a saved snapshot without changing it or performing external calls."""

from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from .chart_coverage import build_chart_coverage
from .conclusion_groups import GROUP_LABELS, classify_finding, conclusion_profile, group_results, model_usage

STATUS_LABELS = {
    "queued": "等待处理", "running": "正在处理", "complete": "处理完成", "completed": "处理完成",
    "partial": "部分完成", "cancelled": "已取消", "failed": "处理失败",
    "interrupted": "运行中断", "blocked": "等待补充资料",
}
KIND_LABELS = {
    "changed": "观点变化", "maintained": "观点延续", "new": "新出现的观点",
    "not_mentioned": "未再提及", "uncertain": "可能变化", "fact_update": "经营事实更新",
}
CLAIM_LABELS = {
    "forecast": "盈利预测", "rating": "投资评级", "business_judgment": "经营判断",
    "fact": "经营事实", "risk": "风险提示", "unknown": "类别待核实",
}
PAIRING_DISPOSITION_LABELS = {
    "rejected": "拒绝配对", "downgraded": "保留待核", "normalized": "分类调整",
}
EVIDENCE_LABELS = {
    "supports": "找到支持材料", "conflicts": "存在冲突材料",
    "partial_conflict": "支撑细节存在局部差异，核心判断待复核",
    "insufficient": "证据不足",
}
MEASURE_LABELS = {
    "amount": "金额", "growth_rate": "增速", "ratio": "比率",
    "qualitative": "定性判断", "unknown": "待核",
}


def is_atomic_snapshot(snapshot: dict) -> bool:
    return (snapshot.get("schema_version"), snapshot.get("viewpoint_contract")) in {
        (3, "atomic-v1"), (4, "atomic-v2"),
    }


def can_revise_snapshot(snapshot: dict) -> bool:
    return (snapshot.get("schema_version"), snapshot.get("viewpoint_contract")) == (4, "atomic-v2")


def snapshot_format_note(snapshot: dict) -> str:
    if can_revise_snapshot(snapshot):
        return "新版逐项观点记录：原词、量度与来源分别核对；确认事实、经营解读和条件推断分别注明适用范围。"
    if is_atomic_snapshot(snapshot):
        return "旧版逐项观点记录：保留查看与导出；请从“分析研报”启动新版完整分析后再纠正。"
    if snapshot.get("schema_version", 1) < 3:
        return "旧版混合观点记录，尚未按新版配对规则验证。需纠正时，请从“分析研报”启动新版完整分析。"
    return "观点分类格式尚未确认。需纠正时，请从“分析研报”启动新版完整分析。"


def claim_summary(viewpoint: dict) -> str:
    claim = viewpoint.get("claim") or {}
    if not claim:
        return ""
    parts = [CLAIM_LABELS.get(claim.get("kind"), "类别待核实")]
    for key, label in (("subject", "对象"), ("metric", "指标"), ("period", "期间")):
        value = claim.get(key)
        if value is None or str(value).strip().lower() in {"", "unknown", "n/a"}:
            value = "待核实"
        parts.append(f"{label}：{value}")
    if "raw_metric" in claim:
        raw = claim.get("raw_metric")
        parts.append(f"原词：{raw if raw and str(raw).strip().lower() not in {'unknown', 'n/a'} else '待核'}")
    if "measure" in claim:
        parts.append(f"量度：{MEASURE_LABELS.get(claim.get('measure'), '待核')}")
    return " · ".join(parts)


def number_summary(number: dict, schema_version: int = 1) -> str:
    """Keep source binding and historical trial calculations visible."""
    status = number.get("status")
    if status == "reported_forecast_comparison":
        percent = number.get("percent")
        rate = f"列示修订率{Decimal(percent):.2f}%" if percent is not None else "旧值非正，不计算普通修订率"
        return (f"{number['year']}年正文预测：{number['old']} → {number['new']} {number['unit']}；"
                f"差额{number['difference']}；{rate}。{number['reason']}")
    if status == "needs_source_review":
        lines = ["数值对应关系待复核，暂不计算修订幅度",
                 f"候选原值：旧报告 {number.get('proposed_old', '未提供')}；"
                 f"新报告 {number.get('proposed_new', '未提供')}；单位 {number.get('unit', '未说明')}"]
        if number.get("reason"):
            lines.append(number["reason"])
        return "\n".join(lines)
    if status == "computed":
        if schema_version < 2:
            return ("早期试验计算，数值对应关系未经核验\n"
                    f"旧版候选原值：旧报告 {number.get('old', '未提供')}；"
                    f"新报告 {number.get('new', '未提供')}；单位 {number.get('unit', '未说明')}")
        percentage = number.get("percent")
        ratio = "旧值为零，不计算修订比例" if percentage is None else f"修订比例 {percentage}%"
        return (f"数值核对：{number.get('old')} → {number.get('new')} {number.get('unit', '')}；"
                f"差额 {number.get('difference')}；{ratio}")
    if number.get("reason"):
        return f"数值暂不能比较：{number['reason']}"
    return ""


def finding_for_display(finding: dict) -> dict:
    """A pending correction has no accepted replacement values yet."""
    if finding.get("review_status") != "pending":
        if "shared_fact_checks" in finding:
            return {**finding, "fact_checks": [c for c in finding["shared_fact_checks"] if c.get("status") == "supported"],
                "fact_conflicts": [c for c in finding["shared_fact_checks"] if c.get("status") == "conflict"]}
        return finding
    return {**finding, "old": None, "new": None, "quotes": [], "number": {}, "questions": [],
            "evidence": [], "conclusion": None, "reported_forecast_comparison": None,
            "kind": "uncertain", "verification": "candidate",
            "explanation": "等待按人工意见完成重新判断"}


def _json_default(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"不能导出该类型：{type(value).__name__}")


def _json(value: Any, *, indent: int | None = None) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      indent=indent, default=_json_default)


def export_json(snapshot: dict) -> bytes:
    return _json(snapshot, indent=2).encode("utf-8")


def _classification_fields(classification: dict) -> dict:
    category = classification["category"]
    return {"certainty": "possible" if category == "possible_change" else "confirmed",
            "group": category, "reason": classification["reason"], "scope": classification.get("scope", "")}


def _forecast_classification(comparison: dict) -> dict:
    groups = group_results({"forecast_comparisons": [comparison]})
    return next(item["classification"] for items in groups.values() for item in items)


def _chart_classification(observation: dict) -> dict:
    grounding = observation.get("grounding") or {}
    subclaims = grounding.get("confirmed_subclaims") or []
    if subclaims:
        return {"category": "possible_change", "label": GROUP_LABELS["possible_change"],
                "reason": f"已有{len(subclaims)}项指标与期间完成原格比较；本记录另列尚未覆盖的图形范围，不否定已确认的子结论。",
                "scope": "；".join(grounding.get("unsupported_scope") or []) or "仅确认列明的指标、单位和期间。"}
    if grounding:
        return {"category": "possible_change", "label": GROUP_LABELS["possible_change"],
                "reason": "尚未取得与本图指标和期间对应的原表组合；保留具体缺口与视觉观察。",
                "scope": "；".join(grounding.get("unsupported_scope") or []) or observation.get("scope", "")}
    return {"category": "possible_change", "label": GROUP_LABELS["possible_change"],
            "reason": "图表视觉读数尚未与原格核对，保留为待核线索。",
            "scope": observation.get("scope") or "图表读数可能近似，不作为确定变化或算术证据。"}


def _export_groups(snapshot: dict) -> dict:
    # Legacy exports tolerate a missing result identifier without changing history.
    view = {**snapshot, "findings": [{**finding, "id": finding.get("id", f"export-finding-{i}")}
                                    for i, finding in enumerate(snapshot.get("findings", []), 1)]}
    groups = group_results(view)
    # This also supports snapshots produced before chart grouping was introduced.
    review = snapshot.get("chart_review") or {}
    if (not review.get("grounding") and "chart_conclusions" not in review
            and not any(item.get("type") == "chart" for items in groups.values() for item in items)):
        for index, observation in enumerate((snapshot.get("chart_review") or {}).get("observations", []), 1):
            groups["possible_change"].append({"type": "chart", "id": observation.get("chart_id", f"chart-{index}"),
                "row": observation, "classification": _chart_classification(observation)})
    return groups


def _financial_entries(groups: dict) -> list[dict]:
    return [item for category in ("confirmed_change", "possible_change", "unchanged")
            for item in groups[category] if item.get("type") == "financial"]


def _chart_conclusion_entries(groups: dict) -> list[dict]:
    return [item for category in ("confirmed_change", "possible_change", "unchanged")
            for item in groups[category] if item.get("type") == "chart_conclusion"]


def _financial_source(row: dict) -> dict:
    return {key: row.get(key, "") for key in ("filing_id", "document_id", "pdf_sha256", "cutoff")}


def export_csv(snapshot: dict) -> bytes:
    """One finding per row; even an empty partial run retains its metadata."""
    columns = [
        "快照ID", "状态", "状态代码", "创建时间", "模型", "旧资料ID", "新资料ID", "记录说明",
        "模型尝试次数", "结果ID", "变化类型", "引用核验", "变化说明", "旧观点",
        "旧解释", "新观点", "新解释", "旧判断分类", "新判断分类", "旧判断要素", "新判断要素",
        "数值说明", "数字比较", "追问", "原文引用", "证据核查", "配对校验说明",
        "人工纠正", "复核状态", "旧版数值说明", "旧版记录", "快照版本", "来源目录", "导出校验",
        "覆盖记录", "来源口径校验", "错误", "能力边界", "比较结论", "历史依据结论", "下一步",
        "certainty", "group", "reason", "scope", "图表观察",
        "经营含义", "财务原格", "计算依据", "财务来源", "经营财务结论",
        "条件推断", "图表结论", "图点一致性", "关联图表",
        "type", "图表经营解读",
    ]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    common = {
        "快照ID": snapshot.get("id", ""),
        "状态": STATUS_LABELS.get(snapshot.get("status"), snapshot.get("status", "")),
        "状态代码": snapshot.get("status", ""),
        "创建时间": snapshot.get("created_at", ""),
        "模型": snapshot.get("model", ""),
        "旧资料ID": snapshot.get("old_document_id", ""),
        "新资料ID": snapshot.get("new_document_id", ""),
        "记录说明": snapshot_format_note(snapshot),
        "配对校验说明": _json(snapshot.get("pairing_rejections", [])),
        "模型尝试次数": snapshot.get("budget_used", 0),
        "快照版本": snapshot.get("schema_version", 1),
        "来源目录": _json(snapshot.get("sources", {})),
        "导出校验": _json(snapshot.get("export_provenance", {})),
        "覆盖记录": _json(snapshot.get("coverage", {})),
        "来源口径校验": _json(snapshot.get("source_checks", [])),
        "错误": _json(snapshot.get("errors", [])),
        "能力边界": _json(snapshot.get("limitations", [])),
    }
    groups = _export_groups(snapshot)
    financial_entries = _financial_entries(groups)
    chart_entries = _chart_conclusion_entries(groups)
    for entry in [i for items in groups.values() for i in items if i["type"] == "critical_topic"]:
        row = entry["row"]
        writer.writerow({**common, **_classification_fields(entry["classification"]), "结果ID": entry["id"],
            "type": "critical_topic", "变化类型": entry["topic"], "比较结论": row["conclusion"],
            "数字比较": _json(row), "原文引用": _json([row[s]["quote"] for s in ("old", "new")]),
            "历史依据结论": row["scope"]})
    chart_readouts = (snapshot.get("chart_review") or {}).get("value_readouts", [])
    for entry in financial_entries:
        row = entry["row"]
        writer.writerow({**common, **_classification_fields(entry["classification"]),
            "结果ID": entry["id"], "变化类型": "经营财务结论", "变化说明": row.get("title", ""),
            "比较结论": row.get("conclusion", ""), "历史依据结论": row.get("scope", ""),
            "经营含义": row.get("business_meaning", ""), "数字比较": _json(row),
            "财务原格": _json(row.get("values", [])), "原文引用": _json(row.get("values", [])),
            "计算依据": _json(row.get("calculations", [])), "财务来源": _json(_financial_source(row)),
            "经营财务结论": _json(row), "引用核验": "原格与计算来源已绑定",
            "条件推断": _json(row.get("conditional_implication")) if row.get("conditional_implication") else "",
            "关联图表": _json(row.get("chart_references", row.get("chart_refs", []))),
            "能力边界": _json([*snapshot.get("limitations", []), *row.get("limitations", [])]),
        })
    for entry in chart_entries:
        row = entry["row"]
        writer.writerow({**common, **_classification_fields(entry["classification"]),
            "结果ID": entry["id"], "变化类型": "图表原格比较结论", "变化说明": row.get("title", ""),
            "比较结论": row.get("conclusion", ""), "历史依据结论": row.get("scope", ""),
            "经营含义": row.get("business_meaning", ""), "数字比较": _json(row.get("values", [])),
            "财务原格": _json(row.get("source_values", [])), "原文引用": _json(row.get("source_pieces", [])),
            "计算依据": _json(row.get("calculations", [])), "财务来源": _json(_financial_source(row)),
            "图表结论": _json(row), "图点一致性": _json(row.get("chart_consistency", {})),
            "关联图表": _json(row.get("chart_references", row.get("chart_refs", [row.get("chart_source", {})]))),
            "条件推断": _json(row.get("conditional_implication")) if row.get("conditional_implication") else "",
            "引用核验": "列明指标和期间的原格计算已核对，图形全历史范围另列",
            "能力边界": _json([*snapshot.get("limitations", []), *row.get("limitations", [])]),
        })
    for readout in chart_readouts:
        writer.writerow({**common, "type": "chart_value_readout", "结果ID": readout["id"],
            "变化类型": "图表经营解读（补充，不重复计数）", "变化说明": readout.get("title", ""),
            "比较结论": readout.get("conclusion", ""), "经营含义": readout.get("business_meaning", ""),
            "历史依据结论": readout.get("scope", ""), "scope": readout.get("scope", ""),
            "引用核验": "原表计算的补充经营解读，不认证全图，不另计主结论",
            "财务原格": _json(readout.get("source_values", [])),
            "原文引用": _json(readout.get("source_pieces", readout.get("evidence", []))),
            "计算依据": _json(readout.get("calculations", [])), "财务来源": _json(_financial_source(readout)),
            "图表经营解读": _json(readout),
            "条件推断": _json(readout.get("conditional_implication")) if readout.get("conditional_implication") else "",
            "能力边界": _json([*snapshot.get("limitations", []), *readout.get("limitations", [])]),
        })
    for index, comparison in enumerate(snapshot.get("forecast_comparisons", []), 1):
        writer.writerow({**common, **_classification_fields(_forecast_classification(comparison)),
            "结果ID": f"forecast-{index}", "变化类型": "正文预测逐年对照",
            "比较结论": comparison["conclusion"], "历史依据结论": comparison["basis"],
            "下一步": comparison["next_step"], "数字比较": _json(comparison),
            "原文引用": _json([comparison[s]["quote"] for s in ("old", "new") if comparison.get(s)])})
    has_results = bool(snapshot.get("forecast_comparisons") or snapshot.get("findings")
                       or financial_entries or chart_entries or chart_readouts
                       or (snapshot.get("chart_review") or {}).get("observations"))
    for saved_finding in snapshot.get("findings", []) or ([] if has_results else [{}]):
        finding = finding_for_display(saved_finding)
        old, new = finding.get("old") or {}, finding.get("new") or {}
        previous = finding.get("previous_version") or {}
        previous_schema = finding.get("previous_schema_version", previous.get("schema_version", 1))
        writer.writerow({
            **common,
            **_classification_fields(classify_finding(finding, snapshot.get("forecast_comparisons", []))),
            "结果ID": finding.get("id", ""),
            "变化类型": KIND_LABELS.get(finding.get("kind"), finding.get("kind", "")),
            "引用核验": finding.get("verification", ""),
            "变化说明": finding.get("explanation", ""),
            "比较结论": (finding.get("conclusion") or {}).get("comparison", "旧记录未生成该结论"),
            "历史依据结论": (finding.get("conclusion") or {}).get("historical_basis", ""),
            "下一步": (finding.get("conclusion") or {}).get("next_step", ""),
            "旧观点": old.get("statement", ""), "旧解释": old.get("rationale", ""),
            "新观点": new.get("statement", ""), "新解释": new.get("rationale", ""),
            "旧判断分类": claim_summary(old), "新判断分类": claim_summary(new),
            "旧判断要素": _json(old.get("claim", {})), "新判断要素": _json(new.get("claim", {})),
            "数值说明": number_summary(finding.get("number") or {}, snapshot.get("schema_version", 1)),
            "数字比较": _json(finding.get("number", {})),
            "追问": _json(finding.get("questions", [])),
            "原文引用": _json(finding.get("quotes", [])),
            "证据核查": _json(finding.get("evidence", [])),
            "人工纠正": finding.get("correction", ""),
            "复核状态": finding.get("review_status", ""),
            "旧版数值说明": number_summary(previous.get("number") or {}, previous_schema),
            "旧版记录": _json(previous),
        })
    for index, observation in enumerate((snapshot.get("chart_review") or {}).get("observations", []), 1):
        classification = _chart_classification(observation)
        source = observation.get("source") or {}
        grounding = observation.get("grounding") or {}
        grounded = bool(grounding.get("confirmed_subclaims"))
        writer.writerow({**common, **_classification_fields(classification),
            "结果ID": observation.get("chart_id", f"chart-{index}"),
            "变化类型": "图表核对范围" if grounding else "图表读数待核",
            "变化说明": observation.get("reading", ""), "比较结论": classification["reason"],
            "历史依据结论": classification["scope"],
            "数值说明": ("已核对的原格比较与未覆盖的视觉范围分列保存；未读取的历史点不作精确算术。"
                         if grounded else "视觉读数仅供待核，不作为算术证据。"),
            "数字比较": "{}", "图表观察": _json(observation),
            "图表结论": _json(grounding.get("confirmed_subclaims", [])),
            "下一步": ("；".join(grounding.get("unsupported_scope") or []) if grounding
                      else "核对图表原件、坐标轴、单位、期间和原始数据格。"),
            "原文引用": _json({"title": observation.get("title", ""), "source": source}),
        })
    return output.getvalue().encode("utf-8-sig")


def _text(value: Any) -> str:
    return escape(str(value)).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")


def quote_location(snapshot: dict, quote: dict) -> str:
    """Resolve the immutable native locator attached to an exported source."""
    source = (snapshot.get("sources") or {}).get(quote.get("document_id")) or {}
    number = quote.get("page", "?")
    location = (source.get("locations") or {}).get(str(number)) or {}
    if location.get("label"):
        return str(location["label"])
    format_name = source.get("format", "pdf")
    if format_name != "pdf":
        names = {"docx": "Word", "xlsx": "Excel", "csv": "CSV", "txt": "文本"}
        return f"{names.get(format_name, format_name)} 原文单元 {number}（详细定位未记录）"
    return f"第 {number} 页"


def export_pdf(snapshot: dict) -> bytes:
    """Create a Chinese PDF from exactly the supplied snapshot."""
    font = "STSong-Light"
    if font not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(font))
    body = ParagraphStyle("body", fontName=font, fontSize=10, leading=16,
                          textColor=colors.HexColor("#24354A"), wordWrap="CJK",
                          spaceAfter=6, alignment=TA_LEFT)
    title = ParagraphStyle("title", parent=body, fontSize=20, leading=28,
                           spaceAfter=16, textColor=colors.HexColor("#173452"))
    heading = ParagraphStyle("heading", parent=body, fontSize=13, leading=20,
                             spaceBefore=13, spaceAfter=8, keepWithNext=True)
    small = ParagraphStyle("small", parent=body, fontSize=8, leading=12,
                           textColor=colors.HexColor("#607086"))
    story = []
    sources = snapshot.get("sources") or {}
    groups = _export_groups(snapshot)

    def paragraph(value: Any, style: ParagraphStyle = body) -> None:
        story.append(Paragraph(_text(value), style))

    def quote(value: Any) -> None:
        data = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
        document_id = data.get("document_id", "")
        source = sources.get(document_id) or {}
        if source.get("title"):
            paragraph(f"{source['title']} · 公开日期 {source.get('published_at') or '未知'}", small)
        paragraph(f"资料 {document_id} · {quote_location(snapshot, data)}", small)
        paragraph(data.get("text", ""))
        if data.get("source_sha256"):
            paragraph(f"来源 SHA-256：{data['source_sha256']}", small)

    def forecast(comparison: dict) -> None:
        paragraph(comparison["conclusion"])
        paragraph(comparison["basis"], small)
        seen = set()
        for side, label in (("old", "旧研报"), ("new", "新研报")):
            candidates = comparison.get("candidates", {}).get(side, [])
            if comparison.get(side) and not candidates:
                candidates = [comparison[side]]
            for candidate in candidates:
                forecast_quote = candidate.get("quote")
                if candidate.get("constraint_reason"):
                    paragraph(f"{label}约束：{candidate['constraint_reason']}", small)
                if not forecast_quote:
                    continue
                key = (side, forecast_quote.get("document_id"), forecast_quote.get("page"),
                       forecast_quote.get("start"), forecast_quote.get("end"), forecast_quote.get("text"))
                if key not in seen:
                    seen.add(key)
                    paragraph(label, small)
                    quote(forecast_quote)
        paragraph("下一步：" + comparison["next_step"], small)

    def chart(observation: dict) -> None:
        classification = _chart_classification(observation)
        source = observation.get("source") or {}
        grounding = observation.get("grounding") or {}
        subclaims = grounding.get("confirmed_subclaims") or []
        paragraph(observation.get("title") or "图表核对记录", heading)
        paragraph("确定性原因：" + classification["reason"])
        paragraph(f"{source.get('title') or '来源研报'} · 资料 {source.get('document_id', '')} · "
                  f"PDF第{source.get('page', '?')}页", small)
        paragraph("视觉读取：" + (observation.get("reading") or "图表不可清晰读取，等待核对原件。"))
        paragraph(f"指标：{observation.get('metric') or '待核'}；单位：{observation.get('unit') or '待核'}；"
                  f"期间：{observation.get('period') or '待核'}", small)
        for point in observation.get("points", []):
            precision = "近似读数" if point.get("approximate") else "视觉读数，尚未核对原格"
            paragraph(f"{point.get('period', '')}：{point.get('value', '')} {observation.get('unit', '')}（{precision}）", small)
        if subclaims:
            paragraph("已完成的原格比较（与主结论关联，不重复计数）", heading)
            for subclaim in subclaims:
                paragraph(subclaim.get("conclusion", ""))
                if subclaim.get("business_meaning"):
                    paragraph("经营含义：" + subclaim["business_meaning"])
                if subclaim.get("conditional_implication"):
                    implication(subclaim["conditional_implication"])
                consistency(subclaim.get("chart_consistency") or {})
            paragraph("超出已核对范围：" + classification["scope"], small)
        elif grounding:
            paragraph("当前原表取证缺口：" + classification["scope"], small)
        else:
            paragraph("读数仅待核，不作算术证据。" + classification["scope"], small)
        for series in observation.get("series", []):
            paragraph(f"图例系列：{series.get('name', series.get('metric', '未记录'))}；"
                      f"单位：{series.get('unit', '未记录')}；坐标轴：{series.get('axis', '未记录')}；"
                      f"期间口径：{series.get('period_basis', '未记录')}", small)
            for point in series.get("points", []):
                bounds = (f"；估计范围 {point.get('lower')} 至 {point.get('upper')}"
                          if point.get("lower") is not None or point.get("upper") is not None else "")
                paragraph(f"{point.get('period', '')}：{point.get('value', '不可读')} {series.get('unit', '')}"
                          f"；读取方式：{point.get('read_method', '视觉读取')}{bounds}", small)
        for key, label in (("pdf_sha256", "原件 SHA-256"), ("image_sha256", "图页 SHA-256")):
            if source.get(key):
                paragraph(f"{label}：{source[key]}", small)

    def implication(value: Any) -> None:
        if isinstance(value, dict):
            labels = {"assumption": "条件假设", "conclusion": "条件含义", "calculation": "测算公式",
                      "limitation": "推断范围", "trigger": "验证条件", "next_indicator": "后续观察指标"}
            for key, item in value.items():
                paragraph(f"{labels.get(key, key)}：{item}", small if key in {"calculation", "limitation"} else body)
        else:
            paragraph("条件推断：" + (_json(value) if isinstance(value, list) else str(value)))

    def consistency(value: dict) -> None:
        labels = {"matched": "列明图点与原格相符", "approximate_consistent": "原格落在图点估计范围内",
                  "conflict": "列明图点与原格存在差异", "not_read": "未以图像读数认证原格数值"}
        paragraph("图点核对：" + labels.get(value.get("status"), value.get("status", "未记录")), small)
        for point in value.get("points", []):
            paragraph(f"{point.get('period', '')}：原格 {point.get('source_value', '未记录')} "
                      f"{point.get('unit', '')}；图像读数 {point.get('visual_value', '未记录')}；"
                      f"状态 {point.get('status', '未记录')}", small)
        if value.get("scope"):
            paragraph("图点核对范围：" + value["scope"], small)
        if value.get("definition_status"):
            paragraph("图中泛称净利率的分子定义未证明；独立计算的合并或归母净利率不认证该曲线。", small)

    def chart_references(row: dict) -> None:
        references = row.get("chart_references", row.get("chart_refs", []))
        if not references:
            return
        paragraph("关联图表（同一经营结论不重复计数）", heading)
        for reference in references:
            if not isinstance(reference, dict):
                paragraph(reference, small)
                continue
            source = reference.get("chart_source") or reference.get("source") or reference
            paragraph(f"{reference.get('chart_id', '')} · {reference.get('title') or source.get('title', '研报图表')} · "
                      f"PDF第{source.get('page', '?')}页；资料 {source.get('document_id', '')}", small)
            if reference.get("scope"):
                paragraph(reference["scope"], small)

    def financial(row: dict, classification: dict) -> None:
        paragraph(row.get("title") or "经营财务结论", heading)
        paragraph("确定性原因：" + classification["reason"])
        if row.get("business_meaning"):
            paragraph("经营含义：" + row["business_meaning"])
        if row.get("scope"):
            paragraph("适用范围：" + row["scope"], small)
        source = sources.get(row.get("document_id")) or {}
        paragraph(f"财报来源：{source.get('title') or row.get('filing_id', '未记录')}；"
                  f"资料编号：{row.get('document_id', '')}；历史截止日：{row.get('cutoff', '未记录')}", small)
        if row.get("pdf_sha256"):
            paragraph("原件 SHA-256：" + row["pdf_sha256"], small)
        seen_pieces = set()
        for i, value in enumerate(row.get("values", []), 1):
            period = value.get("side") or value.get("period")
            label = {"prior": "上年同期", "current": "本期"}.get(period, str(period or "对应期"))
            metric = value.get("name") or value.get("metric") or "原格金额"
            original = (f"；原值 {value['raw_value']} {value.get('scale') or value.get('original_scale') or ''}"
                        if value.get("raw_value") is not None else "")
            paragraph(f"原格{i}：{label} · {metric}；人民币金额 {value.get('amount_cny', '未记录')} 元{original}", small)
            interval = value.get("interval") or {}
            if interval:
                paragraph(f"期间：{interval.get('start', '')} 至 {interval.get('end', '')}；"
                          f"范围：{value.get('scope', '未记录')}；币种：{value.get('currency', '未记录')}；"
                          f"调整口径：{value.get('adjustment', '未记录')}", small)
            if value.get("row"):
                paragraph("原格定位：" + _json(value["row"]), small)
            evidence = value.get("evidence", [])
            for piece in evidence:
                if piece.get("role") == "continuation" or piece.get("id") in seen_pieces:
                    continue
                seen_pieces.add(piece.get("id"))
                paragraph(f"PDF第{piece.get('physical_page', '?')}页 · {piece.get('role', '')}："
                          f"{piece.get('exact_text', '')}", small)
                paragraph(f"原格标识：{piece.get('id', '')}；坐标：{_json(piece.get('bbox', []))}", small)
            if not evidence and value.get("physical_pages"):
                paragraph("物理页：" + "、".join(map(str, value["physical_pages"])), small)
            if any(p.get("role") == "continuation" for p in evidence):
                pages = sorted({p["physical_page"] for p in evidence if p.get("role") == "continuation"})
                paragraph(f"续页衔接证明覆盖物理页 {pages}；完整逐字片段与坐标保留在JSON及CSV计算依据。", small)
        for i, calculation in enumerate(row.get("calculations", []), 1):
            paragraph(f"计算依据{i}：{calculation.get('formula', '已保存的原格计算')}", small)
            paragraph("完整计算记录：" + _json(calculation), small)
        for limitation in row.get("limitations", []):
            if limitation:
                paragraph("口径与解释边界：" + limitation, small)
        if row.get("conditional_implication"):
            implication(row["conditional_implication"])
        chart_references(row)

    def chart_conclusion(row: dict, classification: dict) -> None:
        paragraph(row.get("title") or "图表原格比较结论", heading)
        paragraph(row.get("conclusion", classification.get("reason", "")))
        if row.get("business_meaning"):
            paragraph("经营含义：" + row["business_meaning"])
        if row.get("conditional_implication"):
            implication(row["conditional_implication"])
        for value in row.get("values", []):
            unit = value.get("unit", "")
            amount = Decimal(value["value"])
            display = f"{amount / Decimal(100000000):.2f}亿元" if unit == "CNY" else f"{amount:.4f}{unit}"
            paragraph(f"原表比较结果：{value.get('period', '')} · {display}", small)
        paragraph("计算依据与原格位置", heading)
        for calculation in row.get("calculations", []):
            if isinstance(calculation, dict) and any(key in calculation for key in ("prior", "current", "change")):
                for key, label in (("prior", "基期公式"), ("current", "本期公式"), ("change", "差额公式")):
                    if calculation.get(key):
                        paragraph(f"{label}：{calculation[key]}", small)
            else:
                paragraph(_json(calculation), small)
        for value in row.get("source_values", []):
            interval = value.get("interval") or {}
            period = value.get("period") or f"{interval.get('start', '')} 至 {interval.get('end', '')}"
            pieces = value.get("evidence", [])
            name = "".join(p.get("exact_text", "") for p in pieces if p.get("role") == "label") or value.get("metric", "原格金额")
            cells = [p for p in pieces if p.get("role") == "value"]
            pages = sorted({p["physical_page"] for p in cells})
            paragraph(f"{period} · {name}：{value.get('raw_value', value.get('amount_cny', '未记录'))} "
                      f"{value.get('scale', value.get('unit', '元'))} · PDF物理页 {pages}", small)
            paragraph("原格标识：" + "、".join(p.get("id", "") for p in cells), small)
        paragraph(f"原表：{row.get('filing_id', '')}；资料编号：{row.get('document_id', '')}；"
                  f"原件 SHA-256：{row.get('pdf_sha256', '')}", small)
        paragraph("完整逐字原格、表头、坐标及期间证明保留在CSV和JSON的图表结论记录中。", small)
        source = row.get("chart_source") or {}
        paragraph(f"发起比较的图表：{row.get('chart_id', '')} · {source.get('title', '研报图表')} · "
                  f"PDF第{source.get('page', '?')}页；资料 {source.get('document_id', '')}", small)
        consistency(row.get("chart_consistency") or {})
        chart_references(row)
        if row.get("scope"):
            paragraph("适用范围：" + row["scope"], small)
        for limitation in row.get("limitations", []):
            paragraph("口径与解释边界：" + limitation, small)

    def value_readout(row: dict) -> None:
        paragraph(row.get("title") or "图表经营解读", heading)
        paragraph(row.get("conclusion", ""))
        if row.get("business_meaning"):
            paragraph("经营含义：" + row["business_meaning"])
        if row.get("conditional_implication"):
            implication(row["conditional_implication"])
        for calculation in row.get("calculations", []):
            paragraph(f"原表计算：{calculation.get('formula', '')} = {calculation.get('result', '')} "
                      f"{calculation.get('unit', '')}", small)
        pieces = row.get("source_pieces", row.get("evidence", []))
        pages = sorted({p["physical_page"] for p in pieces if p.get("role") == "value"})
        paragraph(f"财报原表：{row.get('filing_id', '')}；PDF物理页 {pages}；"
                  f"资料编号：{row.get('document_id', '')}", small)
        if row.get("scope"):
            paragraph("适用范围：" + row["scope"], small)
        for limitation in row.get("limitations", []):
            paragraph("解释边界：" + limitation, small)

    paragraph("观点变迁档案", title)
    paragraph(f"快照：{snapshot.get('id', '')}", small)
    snapshot_hash = (snapshot.get("export_provenance") or {}).get("snapshot_sha256")
    if snapshot_hash:
        paragraph(f"存档快照 SHA-256：{snapshot_hash}", small)
    status = snapshot.get("status", "")
    paragraph(f"处理状态：{STATUS_LABELS.get(status, status)}")
    paragraph(f"创建时间：{snapshot.get('created_at', '')} · 模型：{snapshot.get('model', '')}", small)
    usage = model_usage(snapshot)
    paragraph(f"新增模型调用：{usage['new_attempts']}；缓存复用：{usage['cache_reuses'] if usage['cache_reuses'] is not None else '历史未记录'}；"
              f"共享额度：{snapshot.get('budget_used', 0)} / 8")
    paragraph(f"旧资料：{snapshot.get('old_document_id', '')}", small)
    paragraph(f"新资料：{snapshot.get('new_document_id', '')}", small)
    paragraph("引文核对只证明原文存在，观点判断与解释证据需要分别复核。")
    paragraph(snapshot_format_note(snapshot))
    if status not in {"complete", "completed"}:
        paragraph("本记录包含未完成的工作，不能视为完整分析。")
    if any(key in snapshot for key in ("critical_topic_review", "fact_registry", "investment_research")):
        paragraph("新机制研究摘要", heading)
        paragraph("先阅读经营变化、主题覆盖与判断缺口；后文保留原有完整底稿，新增主题逐字证据另见同快照JSON。", small)
        for section_title, section_lines in _summary_sections(snapshot):
            paragraph(section_title, heading)
            for line in section_lines:
                paragraph(line)
    if (snapshot.get("financial_analysis") or {}).get("readout"):
        paragraph("自动经营研判", heading)
        for note in snapshot["financial_analysis"]["readout"]:
            paragraph(note["title"] + "：" + note["conclusion"])
    chart_readouts = (snapshot.get("chart_review") or {}).get("value_readouts", [])
    if chart_readouts:
        paragraph("图表经营解读", heading)
        paragraph("以下把原格计算组织成经营问题的答案；属于补充解读，不重复计入主结论数量。", small)
        for readout in chart_readouts:
            value_readout(readout)
    paragraph("结论分类", heading)
    for category in ("confirmed_change", "possible_change"):
        paragraph(f"{GROUP_LABELS[category]}：{len(groups[category])}项", heading)
        if not groups[category]:
            paragraph("当前没有该类结果。", small)
        for item in groups[category]:
            classification = item["classification"]
            if item.get("type") in {"financial", "chart_conclusion"}:
                row = item["row"]
                paragraph(f"{row.get('title') or item['id']}：{classification['reason']}", small)
                if row.get("business_meaning"):
                    paragraph("经营含义：" + row["business_meaning"], small)
            else:
                paragraph(f"{item['id']}：{classification['reason']}", small)
    paragraph(f"已确认未变化：{len(groups['unchanged'])}项，完整对照列于附录。", small)
    if snapshot.get("coverage"):
        paragraph("抽取覆盖记录", heading)
        for document_id, coverage in snapshot["coverage"].items():
            if not isinstance(coverage, dict) or "pages_sent" not in coverage:
                paragraph(_json(coverage), small)
                continue
            title = sources.get(document_id, {}).get("title", "研报")
            paragraph(title)
            native = sources.get(document_id, {}).get("format", "pdf") != "pdf"
            def location_list(numbers):
                return "、".join(quote_location(snapshot, {"document_id": document_id, "page": n})
                                 for n in numbers) if native else "、".join(map(str, numbers))
            pages = location_list(coverage["pages_sent"]) or "未记录"
            paragraph(f"送入分析的{'原文位置' if native else '物理页'}：{pages}；"
                      f"文件共{coverage.get('total_pages', '?')}{'个原文单元' if native else '页'}。", small)
            if coverage.get("pages_not_sent"):
                paragraph(("未送入的原文位置：" if native else "未送入的物理页：")
                          + location_list(coverage["pages_not_sent"]), small)
            if coverage.get("truncated_pages"):
                paragraph(("文字截断的原文位置：" if native else "文字截断的物理页：")
                          + location_list(coverage["truncated_pages"]), small)
            labels = {"narrative": "经营与区域", "financial": "财务事实", "outlook": "预测与评级", "risks": "风险"}
            coverage_groups = [f"{labels.get(name, name)}：核对保留{counts.get('accepted', '?')}条，上限{counts.get('limit', '?')}条"
                               for name, counts in coverage.get("groups", {}).items()]
            if coverage_groups:
                paragraph("；".join(coverage_groups), small)
            paragraph("已提供全文文本页。" if coverage.get("complete") else "尚未提供全部文字。", small)
            if not coverage.get("extraction_complete"):
                paragraph("核心观点抽取有条数上限，未证明穷尽；未选择不代表未披露。", small)
        paragraph("模型覆盖记录只说明其候选选择，不能证明观点已穷尽。", small)
    if snapshot.get("source_checks"):
        paragraph("来源与口径校验", heading)
        for check in snapshot["source_checks"]:
            paragraph(f"资料 {check.get('document_id', '')} · 观点 {check.get('viewpoint_id', '')}", small)
            for note in check.get("notes", []):
                paragraph(note)
            paragraph("原候选：" + _json(check.get("proposed_claim", {})), small)
            paragraph("校验后：" + _json(check.get("accepted_claim", {})), small)
    for label, key in (("错误与未完成事项", "errors"), ("能力与资料边界", "limitations")):
        if snapshot.get(key):
            paragraph(label, heading)
            items = dict.fromkeys(snapshot[key]) if key == "limitations" else snapshot[key]
            for item in items:
                paragraph(item)
    if snapshot.get("pairing_rejections"):
        paragraph("配对校验说明", heading)
        paragraph("逐项记录拒绝配对、保留待核与分类调整。原文是否存在相关内容仍需分别核对。")
        for index, rejection in enumerate(snapshot["pairing_rejections"], 1):
            disposition = PAIRING_DISPOSITION_LABELS.get(rejection.get("disposition", "rejected"), "待核说明")
            paragraph(f"{index}. {disposition}：{rejection.get('reason') or '请结合原文复核配对依据'}")
            paragraph(f"旧判断编号：{rejection.get('old_id') or '无'}；"
                      f"新判断编号：{rejection.get('new_id') or '无'}", small)

    findings = snapshot.get("findings", [])
    if not any(groups.values()):
        paragraph("尚无可展示的观点结果。未完成或失败不能解释为没有变化。", heading)
    finding_lookup = {finding.get("id", f"export-finding-{i}"): finding for i, finding in enumerate(findings, 1)}
    entries = []
    for category in ("confirmed_change", "possible_change", "unchanged"):
        entries.append({"type": "group", "category": category})
        entries.extend(groups[category])
    index = 0
    for entry in entries:
        if entry["type"] == "group":
            category = entry["category"]
            label = "附录：已确认未变化（对照）" if category == "unchanged" else GROUP_LABELS[category] + "详情"
            paragraph(f"{label}（{len(groups[category])}项）", heading)
            continue
        if entry["type"] == "forecast":
            paragraph("正文预测逐年对照", heading)
            paragraph("确定性原因：" + entry["classification"]["reason"])
            paragraph("适用范围：" + entry["classification"].get("scope", ""), small)
            forecast(entry["row"])
            continue
        if entry["type"] == "financial":
            financial(entry["row"], entry["classification"])
            continue
        if entry["type"] == "chart_conclusion":
            chart_conclusion(entry["row"], entry["classification"])
            continue
        if entry["type"] == "critical_topic":
            row = entry["row"]
            paragraph(entry["topic"] + "原文列示对照", heading)
            paragraph(row["conclusion"])
            paragraph(row["scope"], small)
            for side in ("old", "new"):
                topic_quote = row[side]["quote"]
                paragraph(("旧研报：" if side == "old" else "新研报：") + topic_quote["text"])
                paragraph(f"原文资料{topic_quote['document_id']}，{quote_location(snapshot, topic_quote)}", small)
            continue
        if entry["type"] == "chart":
            chart(entry["row"])
            continue
        index += 1
        saved_finding = finding_lookup[entry["id"]]
        finding = finding_for_display(saved_finding)
        pending = finding.get("review_status") == "pending"
        kind = "等待重判" if pending else KIND_LABELS.get(finding.get("kind"), finding.get("kind", "待复核"))
        paragraph(f"{index}. {kind}", heading)
        classification = entry["classification"]
        paragraph("确定性原因：" + classification["reason"])
        if classification.get("scope"):
            paragraph("适用范围：" + classification["scope"], small)
        if finding.get("conclusion"):
            paragraph(finding["conclusion"]["comparison"])
            paragraph(finding["conclusion"]["historical_basis"])
            paragraph("下一步：" + finding["conclusion"]["next_step"])
        if finding.get("kind") == "fact_update":
            paragraph("本条是不同观察期间的经营事实更新，不表示预测修订或同期间数值修订。")
        if pending:
            paragraph("本条纠正尚未完成重新判断，当前没有更新后的观点结果。旧版仅供对照。")
        checked = finding.get("verification") == "quoted"
        paragraph("引文已核对，判断待复核" if checked else "候选结果，尚待核对", small)
        paragraph(f"结果编号：{finding.get('id', '')}", small)
        paragraph(finding.get("explanation", ""))
        for label, key in (("旧研报观点", "old"), ("新研报观点", "new")):
            paragraph(label, heading)
            viewpoint = finding.get(key)
            if viewpoint is None:
                paragraph("等待重新判断，当前没有更新值。" if pending else "未配对到对应观点，不能据此推断撤回。")
            else:
                summary = claim_summary(viewpoint)
                if summary:
                    paragraph(summary, small)
                paragraph(viewpoint.get("statement", ""))
                if viewpoint.get("rationale"):
                    paragraph(f"研报解释：{viewpoint['rationale']}")
        if finding.get("quotes"):
            paragraph("研报原文与证据位置", heading)
            for item in finding["quotes"]:
                quote(item)
        number = finding.get("number") or {}
        numeric_text = number_summary(number, snapshot.get("schema_version", 1))
        if numeric_text:
            paragraph(numeric_text)
        if finding.get("questions"):
            paragraph("仍需追问", heading)
            for question in finding["questions"]:
                paragraph(question)
        paragraph("解释的证据核查", heading)
        if not finding.get("evidence"):
            paragraph("尚无证据核查结果，不能据此认定解释正确或错误。")
        for evidence in finding.get("evidence", []):
            side = "旧研报解释" if evidence.get("side") == "old" else "新研报解释"
            verdict = EVIDENCE_LABELS.get(evidence.get("status"), "尚未核查")
            paragraph(f"{side}：{verdict}")
            paragraph(evidence.get("explanation", ""))
            for citation in evidence.get("citations", []):
                quote(citation)
            for question in evidence.get("follow_up", []):
                paragraph(f"待追问：{question}")
        if finding.get("correction"):
            paragraph("本次人工纠正", heading)
            paragraph(finding["correction"])
            if finding.get("review_status") == "pending":
                paragraph("纠正已保存，尚未完成重判。下方旧版记录不能视为已经按本次意见更新。")
            elif finding.get("review_status") == "reassessed":
                paragraph("受本次纠正影响的观点与解释已重新判断，仍需人工复核。")
        previous = finding.get("previous_version")
        if previous:
            paragraph("纠正前旧版，仅供对照，非当前结果", heading)
            paragraph(KIND_LABELS.get(previous.get("kind"), "旧版判断"), small)
            paragraph(previous.get("explanation", ""))
            for label, key in (("旧版旧研报观点", "old"), ("旧版新研报观点", "new")):
                viewpoint = previous.get(key) or {}
                paragraph(label, heading)
                summary = claim_summary(viewpoint)
                if summary:
                    paragraph(summary, small)
                paragraph(viewpoint.get("statement", "未配对到对应观点"))
                if viewpoint.get("rationale"):
                    paragraph(f"旧版解释：{viewpoint['rationale']}")
            for item in previous.get("quotes", []):
                quote(item)
            if previous.get("questions"):
                paragraph("旧版追问", heading)
                for question in previous["questions"]:
                    paragraph(question)
            previous_schema = finding.get("previous_schema_version", previous.get("schema_version", 1))
            numeric_text = number_summary(previous.get("number") or {}, previous_schema)
            if numeric_text:
                paragraph(numeric_text)
            for evidence in previous.get("evidence", []):
                side = "旧研报解释" if evidence.get("side") == "old" else "新研报解释"
                verdict = EVIDENCE_LABELS.get(evidence.get("status"), "尚未核查")
                paragraph(f"旧版{side}：{verdict}")
                paragraph(evidence.get("explanation", ""))
                for citation in evidence.get("citations", []):
                    quote(citation)
                for question in evidence.get("follow_up", []):
                    paragraph(f"旧版待追问：{question}")
        story.append(Spacer(1, 4 * mm))

    if snapshot.get("forecast_comparisons"):
        paragraph("附录：正文预测逐年对照与完整绑定记录", heading)
        paragraph("此处保留全部年度候选、限定条件、引用位置和计算字段；重复记录不另计为新的变化。", small)
        for comparison in snapshot["forecast_comparisons"]:
            forecast(comparison)
            paragraph("完整预测记录：" + _json(comparison), small)

    review = snapshot.get("chart_review") or {}
    if review.get("grounding") or "chart_conclusions" in review:
        rendered_charts = {entry["row"].get("chart_id") for items in groups.values()
                           for entry in items if entry.get("type") == "chart"}
        remaining = [observation for observation in review.get("observations", [])
                     if observation.get("chart_id") not in rendered_charts]
        if remaining:
            paragraph("附录：图表核对记录", heading)
            paragraph("本附录保留原图观察、已核对子期间和未覆盖的范围；与主结论关联的记录不另计结论。", small)
            for observation in remaining:
                chart(observation)

    paragraph("引用来源目录", heading)
    if not sources:
        paragraph("此快照未保存来源目录。请结合引文中的资料编号与文件摘要核查来源。")
    for document_id, source in sorted(sources.items()):
        paragraph(source.get("title") or "标题未提供", heading)
        paragraph(f"资料编号：{document_id}", small)
        paragraph(f"公司：{source.get('company') or '未提供'}；"
                  f"发布机构：{source.get('institution') or '未提供'}", small)
        paragraph(f"公开日期：{source.get('published_at') or '未知'}", small)
        paragraph(f"原始 URL：{source.get('source_url') or '未提供'}", small)
        paragraph(f"文件 SHA-256：{source.get('sha256') or '未提供'}", small)
        if source.get("text_sha256"):
            paragraph(f"冻结文本 SHA-256：{source['text_sha256']}", small)
        if source.get("acquired_at"):
            paragraph(f"取得时间：{source['acquired_at']}", small)

    output = io.BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, rightMargin=18 * mm,
                                 leftMargin=18 * mm, topMargin=18 * mm, bottomMargin=20 * mm,
                                 title="观点变迁档案", author="观点变迁档案")

    def footer(canvas, doc) -> None:
        canvas.saveState()
        canvas.setFont(font, 8)
        canvas.setFillColor(colors.HexColor("#607086"))
        canvas.drawString(18 * mm, 11 * mm, f"观点变迁档案 | {str(snapshot.get('id', ''))[:16]}")
        canvas.drawRightString(A4[0] - 18 * mm, 11 * mm, f"第 {doc.page} 页")
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()


def _summary_sections(snapshot: dict) -> list[tuple[str, list[str]]]:
    """Short first-read content; full evidence remains in the existing exports.

    This function only renders mechanisms saved in this snapshot. In particular,
    historical snapshots are never retroactively presented as new-model runs.
    """
    sections = []
    profile = conclusion_profile(snapshot)
    sections.append(("结论性质与统计口径", [
        *[f"{row['label']}：已确认变化{row['confirmed']}条，未变对照{row['unchanged']}条。" for row in profile["categories"]],
        profile["scope"]]))
    chain = snapshot.get("investment_research") or {}
    financial = snapshot.get("financial_analysis") or {}
    operating = chain.get("operating") or financial.get("readout") or []
    if not operating:
        operating = [r for r in financial.get("conclusions", [])
                     if r.get("status") == "calculated"]
    seen, lines = set(), []
    for item in operating:
        text = item.get("conclusion", "")
        if text and text not in seen:
            seen.add(text)
            lines.append(f"{item.get('title') or '经营变化'}：{text}")
    if not lines:
        lines.append("本快照未保存自动经营摘要；可在完整底稿查看已有结论，不据此声称新分析机制已经运行。")
    elif len(lines) > 8:
        lines = [*lines[:8], f"另有{len(lines)-8}项经营解读，完整内容保留在证据底稿。"]
    sections.append(("关键经营变化", lines))

    topics = snapshot.get("critical_topic_review")
    lines = []
    if topics is None:
        lines.append("本快照未生成重要主题必检记录；旧记录不自动补记为已经检查。")
    else:
        state_labels = {"compared": "已比较原文列示项", "identified_unpaired": "已识别，未形成严格可比项",
                        "not_mentioned": "两份资料未识别到该主题"}
        modality_labels = {"planned_or_forecast": "计划/预测", "broker_forecast": "券商预测",
            "reported_market_multiple": "研报列示倍数", "stated_rating": "研报明示评级",
            "proposed": "拟议/预案", "implemented": "原文称已实施",
            "conditional_or_negated": "条件或否定表述", "cancelled_or_negated": "撤销或否定表述"}
        relation_labels = {"gte": "不低于", "lte": "不超过", "range": "区间", "lower_bound": "不低于", "upper_bound": "不超过"}
        for topic in topics.get("topics", []):
            title = topic.get("label") or topic.get("key", "主题")
            lines.append(f"{title}：{state_labels.get(topic.get('status'), topic.get('status', '未记录'))}。")
            rows = (topic.get("observations") or {}).get("new") or []
            concrete = [r for r in rows if r.get("value") is not None]
            selected = concrete[:8]
            if not selected and rows:
                selected = rows[:1]
            for row in selected:
                amount = str(row["value"]) if row.get("value") is not None else row.get("exact_term", "已定位原文")
                if row.get("upper") is not None:
                    amount += "—" + str(row["upper"])
                term = row.get("metric") or title
                term = {"dividend_per_share": "每股分红", "dividend_payout_ratio": "现金分红率",
                    "dividend_yield": "原句股息率", "buyback_budget": "拟回购预算", "investment_rating": "评级",
                    "eps": "EPS", "pe": "PE", "target_price": "目标价"}.get(term, term)
                quote = row.get("quote") or {}
                unit = {"CNY/share": "元/股", "CNY_100m": "亿元", "multiple": "倍"}.get(row.get("unit"), row.get("unit") or "")
                relation = relation_labels.get(row.get("relation"), "")
                nature = modality_labels.get(row.get("modality"), row.get("modality") or "仅为研报表述")
                note = f"{row.get('period') or '原句期间未单独明确'} · {term} {relation}{amount}{unit}；{nature}"
                if row.get("purpose"):
                    note += "；" + row["purpose"]
                if quote.get("page") is not None:
                    note += "；" + quote_location(snapshot, quote)
                lines.append(note + "。")
            if len(concrete) > len(selected):
                lines.append(f"{title}其余{len(concrete)-len(selected)}条具体列示项见同快照JSON，摘要未逐条重复。")
            for comparison in topic.get("comparisons", [])[:3]:
                if comparison.get("conclusion"):
                    lines.append(comparison["conclusion"])
        if not lines:
            lines.append("本快照保存了必检字段，但未保存逐主题检查结果。")
        lines.append("已识别或已比较仅确认研报表述；未来分红计划、回购预算与券商预测不当作实际完成。")
    sections.append(("重要主题检查", lines))

    lines = []
    registry = snapshot.get("shared_fact_ledger") or snapshot.get("fact_registry")
    if registry is None:
        lines.append("本快照未生成统一事实注册；不宣称历史模块之间已自动复用证据。")
    else:
        lines.append(f"保存{len(registry.get('facts') or [])}条可追溯事实记录；事实条数不等于独立投资结论数。")
        checks = [c for f in snapshot.get("findings", []) for c in f.get("shared_fact_checks", f.get("fact_checks", []))]
        for check in checks[:6]:
            lines.append(check.get("conclusion", "已复用原格数字水平。"))
            if check.get("unproven_components"):
                lines.append("该句其余范围：" + "；".join(map(str, check["unproven_components"])))
        if len(checks) > 6:
            lines.append(f"另有{len(checks)-6}条数字复用记录保留在完整底稿。")
        if not checks:
            lines.append("本快照没有研报句子可复用的数字水平记录；未将原格金额扩展成原因、同比或投资判断。")
    sections.append(("事实与证据复用", lines))

    lines = []
    if not chain:
        lines.append("本快照未生成预测估值链；不以已确认变化数推断买入或卖出。")
    else:
        view = chain.get("investment_view") or {}
        if view.get("label"):
            lines.append(view["label"])
        if view.get("reason"):
            lines.append(view["reason"])
        if chain.get("research_focus"):
            lines.append("研究重点：" + chain["research_focus"])
        for forecast in chain.get("broker_forecasts", [])[:5]:
            if forecast.get("conclusion"):
                lines.append(f"券商预测比较（非实际结果）：{forecast['conclusion']}")
        if chain.get("scope"):
            lines.append(chain["scope"])
    if not snapshot.get("analysis_spec") or chain:
        sections.append(("预测、估值与研究判断", lines))
    else:
        reported = [row.get("conclusion", "") for row in snapshot.get("forecast_comparisons", [])
                    if row.get("conclusion")]
        if reported:
            sections.append(("研报原文盈利预测比较", reported + ["仅比较券商报告列示预测，不表示预测已经实现。 "]))

    coverage = build_chart_coverage(snapshot.get("chart_review"))
    if coverage["summary"]["charts_observed"]:
        count = coverage["summary"]
        sections.append(("图表核对范围", [
            f"目录共{count['catalogued_charts']}图，已读{count['charts_read']}图；未读目录图{count['unreviewed_charts']}幅；预算外图{count['omitted_charts']}幅。至少一个最新端点读点已核对{count['charts_latest_endpoint_supported']}图。",
            f"唯一已读数值点{count['unique_read_points']}个；互斥状态为：" + "；".join(f"{key} {value}个" for key, value in coverage["point_status_counts"].items()) + "。",
            f"无有效同口径对照{count['uncompared_points']}个，其中完全没有数值对照{count['raw_uncompared_points']}个。同口径对照{count['source_compared_points']}个；仅有数值对照{count['numeric_source_compared_points']}个是另一口径，不能与未核准数相加；差异{count['conflicting_points']}个只描述已经比较的范围。",
            coverage["counting_note"], coverage["scope_note"]]))

    risks = [r.get("text", "") if isinstance(r, dict) else str(r) for r in chain.get("risks", [])]
    if not risks:
        for finding in snapshot.get("findings", []):
            point = finding.get("new") or {}
            if (point.get("claim") or {}).get("kind") == "risk":
                risks.append(point.get("statement", ""))
    risks = list(dict.fromkeys(r for r in risks if r))
    sections.append(("关键风险与触发条件", risks[:6] or [
        "本快照未保存独立风险触发器；请结合具体经营驱动设定观察指标、日期与证伪条件，不将缺少风险条目理解为没有风险。"] ))
    missing = list(map(str, chain.get("missing", [])))
    unread = (topics or {}).get("unread_pages") or {}
    for side, pages in unread.items():
        if pages:
            missing.append(f"{'新' if side == 'new' else '旧'}资料不可直接读文本的页面：" + "、".join(map(str, pages)))
    if snapshot.get("status") not in {"complete", "completed"}:
        missing.append("本次任务尚未完整完成，部分环节不可视作已验收。")
    sections.append(("缺口与下一步", missing or [
        "本快照未集中登记具体缺口；这不等于所有研究维度均已完成，请查完整证据底稿中的未覆盖范围。"] ))
    return sections


def _summary_appendix_link(value: str | None) -> str | None:
    """Allow ordinary links and relative companion files, never active schemes."""
    from urllib.parse import urlsplit
    if not value or any(ord(c) < 32 for c in value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"", "http", "https"} or value.startswith("//"):
        return None
    return value


def export_summary_html(snapshot: dict, *, appendix_href: str | None = None) -> bytes:
    """Compact Chinese research readout, separate from the full evidence export."""
    from html import escape as html_escape

    def esc(value):
        return html_escape(str(value), quote=True)

    sections = _summary_sections(snapshot)
    source = (snapshot.get("sources") or {}).get(snapshot.get("new_document_id")) or {}
    body = "".join("<section><h2>" + esc(title) + "</h2>" + "".join("<p>" + esc(line) + "</p>" for line in lines) + "</section>" for title, lines in sections)
    link = _summary_appendix_link(appendix_href)
    appendix = (f'<a href="{esc(link)}">打开同快照完整证据附录</a>。' if link else "")
    appendix += "在工作台“结果与复核”页下载同一快照的完整证据底稿PDF、CSV及JSON；摘要省略的原格、引文、公式和逐项待核范围均以该附录为准。"
    document = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>研究摘要</title><style>body{{font:16px/1.8 "Microsoft YaHei",sans-serif;color:#203248;background:#eff4f8;margin:0}}main{{max-width:960px;margin:32px auto;background:white;padding:36px;border-radius:12px}}h1{{font-size:30px}}h2{{font-size:20px;border-bottom:1px solid #d7e3eb;padding-bottom:6px;margin-top:28px}}.meta{{color:#63768b;font-size:13px;overflow-wrap:anywhere}}.appendix{{background:#eef5f8;padding:16px}}a{{color:#12679e}}p{{overflow-wrap:anywhere}}@media(max-width:600px){{main{{margin:0;padding:20px}}}}</style></head><body><main><h1>研究摘要</h1><p>{esc(source.get('title') or '观点变迁投研工作台')}</p><p class="meta">快照 {esc(snapshot.get('id', '未记录'))} · 创建时间 {esc(snapshot.get('created_at', '未记录'))} · 来源公开日期 {esc(source.get('published_at') or '未记录')}</p><p>事实、经营解读、前瞻预测和投资判断分别阅读；本摘要保留关键结论与缺口，完整查证材料另附。</p>{body}<section class="appendix"><h2>证据附录下载入口</h2><p>{appendix}</p></section></main></body></html>'''
    return document.encode("utf-8")


def export_summary_pdf(snapshot: dict, *, appendix_href: str | None = None) -> bytes:
    """Short research PDF; export_pdf remains the compatible full workpaper."""
    font = "STSong-Light"
    if font not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(font))
    body = ParagraphStyle("summary-body", fontName=font, fontSize=10, leading=16,
                          wordWrap="CJK", spaceAfter=7, textColor=colors.HexColor("#203248"))
    heading = ParagraphStyle("summary-heading", parent=body, fontSize=14, leading=21,
                             spaceBefore=16, spaceAfter=9, keepWithNext=True)
    title = ParagraphStyle("summary-title", parent=body, fontSize=23, leading=31, spaceAfter=16)
    small = ParagraphStyle("summary-meta", parent=body, fontSize=8, leading=12,
                           textColor=colors.HexColor("#63768B"))
    source = (snapshot.get("sources") or {}).get(snapshot.get("new_document_id")) or {}
    story = [Paragraph("研究摘要", title), Paragraph(_text(source.get("title") or "观点变迁投研工作台"), body),
        Paragraph(_text(f"快照 {snapshot.get('id', '未记录')} · 创建时间 {snapshot.get('created_at', '未记录')} · 来源公开日期 {source.get('published_at') or '未记录'}"), small),
        Paragraph("事实、经营解读、前瞻预测和投资判断分别阅读；完整查证材料另附。", body)]
    for name, lines in _summary_sections(snapshot):
        story.append(Paragraph(_text(name), heading))
        story.extend(Paragraph(_text(line), body) for line in lines)
    story.append(Paragraph("证据附录下载入口", heading))
    link = _summary_appendix_link(appendix_href)
    if link:
        safe_href = escape(link, {'"': '&quot;', "'": '&apos;'})
        story.append(Paragraph(f'<link href="{safe_href}" color="#12679E">打开同快照完整证据附录</link>', body))
    story.append(Paragraph("在工作台“结果与复核”页下载同一快照的完整证据底稿PDF、CSV及JSON；原格、引文、公式和逐项待核范围以该附录为准。", body))
    output = io.BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, rightMargin=18*mm, leftMargin=18*mm,
        topMargin=18*mm, bottomMargin=19*mm, title="研究摘要", author="观点变迁投研工作台")

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(font, 8)
        canvas.setFillColor(colors.HexColor("#63768B"))
        canvas.drawString(18*mm, 10*mm, f"研究摘要 | {str(snapshot.get('id', ''))[:16]}")
        canvas.drawRightString(A4[0]-18*mm, 10*mm, f"第{doc.page}页")
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()
