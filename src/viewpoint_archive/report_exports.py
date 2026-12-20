"""Portable, source-bound reports for every workflow, without optional Office dependencies."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

from .chart_coverage import build_chart_coverage
from .evidence_display import format_calculation, format_evidence, format_formula, format_issue
from .exports import STATUS_LABELS
from .report_presentation import REPORT_TEMPLATE_VERSION as REPORT_TEMPLATE_VERSION
from .report_presentation import report_company
from .workflow_exports import _result_title, result_sections

FORMATS = {
    "PDF 报告": ("pdf", "application/pdf"),
    "Word 可编辑报告": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "Excel 分析台账": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "CSV 结论清单": ("csv", "text/csv"),
    "HTML 网页报告": ("html", "text/html"),
    "JSON 完整证据包": ("json", "application/json"),
}
HEADERS = ("模块", "结论分类", "主题", "结论与原文", "期间", "证据定位", "适用范围与缺口")
_LABELS = {"confirmed_change": "已确认变化", "possible_change": "可能变化／待核", "unchanged": "未变化对照",
           "verified_fact": "已核实事实", "possible_judgment": "可能判断／待核", "consistent": "一致",
           "conflict": "有冲突", "insufficient": "证据不足", "reported_change": "研报表述变化",
           "reported_unchanged": "研报表述未变化", "identified_unpaired": "已识别未配对",
           "not_mentioned": "未见明确原文", "compared": "已形成严格对照", "calculated": "已计算核验",
           "computed": "已计算", "missing": "证据缺失", "insufficient_data": "数据不足", "supported": "证据支持",
           "needs_evidence": "待补证据", "needs_context": "上下文待核", "reported_absence": "原文披露未发生／不适用",
           "reported_adverse": "原文披露不利事项", "reported_fact": "原文事项陈述",
           "reported_disclosure": "研报原文披露", "observed": "原记录列示观察"}
_TOPICS = {"dividends": "分红规划", "buybacks": "股份回购", "valuation": "评级与估值", "guidance": "盈利预测与经营指引", "risks": "风险提示"}
_QUALIFIERS = {"point": "明确数值", "range": "区间", "lower_bound": "下限", "upper_bound": "上限",
               "approximate": "约数", "conditional": "附条件", "proposed": "拟议计划", "planned_or_forecast": "规划或预测",
               "reported": "原文披露", "actual": "实际发生", "conditional_or_negated": "条件或否定", "cancelled_or_negated": "取消或否定"}


def _text(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "；".join(_text(item) for item in value)
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


def _formula_text(value):
    return format_formula(value)


def _point_text(point):
    """Use complete frozen quotations instead of a truncated model excerpt."""
    quote = point.get("verified_quote") or point.get("quote") or {}
    return _text(quote.get("text") or point.get("statement") or point.get("value"))


def _qualified_statement(point):
    statement = _text(point.get("statement"))
    quotation = _point_text(point)
    qualifiers = re.findall(r"不低于|不少于|不超过|不高于|不大于|至少|至多|约为|大约|左右|如果|若|假设|预计|预期|有望|可能|拟|尚未|未能|不代表", quotation)
    return quotation if any(term not in statement for term in qualifiers) else statement or quotation


def content_digest(snapshot):
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def report_filename(snapshot, extension, *, profile="full"):
    name = report_company(snapshot)
    name = re.sub(r'[\\/:*?"<>|\r\n]', "_", name)[:60]
    suffix = (
        "_买方深度研究报告" if profile == "research" and extension in {"pdf", "html", "docx"}
        else ("_精炼简报版" if profile == "deep" and extension in {"pdf", "html", "docx"}
              else ("_阅读版" if profile == "reading" and extension in {"pdf", "html", "docx"} else ""))
    )
    return f"{name}_{_result_title(snapshot)}_{snapshot.get('id', 'result')[:8]}_v{snapshot.get('result_version', 1)}{suffix}.{extension}"


def _citations(snapshot, value, *, source_aliases=None):
    """Keep native locators and cells, never relabel non-PDF material as a page."""
    return format_evidence(snapshot, value, source_aliases=source_aliases)


def report_rows(snapshot, *, presentation=False):
    from .analysis_workflow import financial_card_not_applicable, project_financial_dimensions
    rows = []
    source_aliases = None
    if presentation:
        from .report_presentation import _source_catalog

        _, source_aliases = _source_catalog(snapshot)

    def add(module, category, topic, conclusion, period="", proof=None, scope="", *, kind="", primary="", highlight_identity="", fact_period="", primary_verbatim=False):
        row = dict(zip(HEADERS, map(_text, (module, _LABELS.get(category, category), topic, conclusion,
                                           period, _citations(snapshot, proof or {}, source_aliases=source_aliases), scope)), strict=True))
        if presentation:
            from .core_findings import finding_metadata

            row.update(_kind=kind, _primary_text=_text(primary), _highlight_identity=highlight_identity,
                       _primary_verbatim=primary_verbatim)
            row["_fact"] = finding_metadata(proof or {}, module, snapshot, kind=kind, period=period, inherited_period=fact_period)
        rows.append(row)
        return row

    from .result_editorial import shared_numeric_conflict_rows
    for row in shared_numeric_conflict_rows(snapshot):
        add("数字交叉核对", "有冲突", row["title"], row["conclusion"], row["period"], row["proof"], row["scope"],
            kind="shared_numeric_conflict", primary=row["primary"])
    financial = snapshot.get("financial_result") or {}
    reports_by_id = {report.get("document_id"): report for report in financial.get("reports", [])}
    selected_range = financial.get("range_analysis") or {}
    if selected_range:
        spec = snapshot.get("analysis_spec") or {}
        add("范围与未完成事项", "范围说明", "资料范围与自动对照",
            "资料范围与自动对照：材料发布日期从" + str(spec.get("material_start") or "未限定起日") + "至"
            + str(spec.get("material_end") or snapshot.get("cutoff", "")) + "；已读取"
            + str(len(financial.get("reports", []))) + "份财报；自动组织"
            + str(len(selected_range.get("pairs", []))) + "组期间对照。")
        for group in selected_range.get("material_groups", []):
            titles = [((snapshot.get("sources") or {}).get(identifier) or {}).get("title", "期间待识别的财报")
                      for identifier in group.get("document_ids", [])]
            add("范围与未完成事项", "范围说明", "自动整理", group["label"] + "（按报告期从早到晚）：" + "；".join(titles))
        for gap in selected_range.get("gaps", []):
            add("范围与未完成事项", "待补充", "资料范围缺口", gap)
        period = financial.get("period_analysis") or {}
        if period:
            add("范围与未完成事项", "范围说明", "期间经营分析口径", "期间经营分析口径：" + period.get("scope", ""))
    for gap in (financial.get("period_analysis") or {}).get("gaps", []):
        add("范围与未完成事项", "待补充", "期间经营分析缺口",
            str(gap.get("angle", "经营分析")) + "：" + str(gap.get("reason", "证据尚未齐备")))
    dimension_rows = {(report.get("document_id"), row.get("name"), row.get("conclusion"), row.get("status"))
                      for report in financial.get("reports", [])
                      for row in project_financial_dimensions(report)["dimensions"]}
    for row in financial.get("conclusions", []):
        if financial_card_not_applicable(reports_by_id.get(row.get("document_id"), {}), row):
            continue
        if (row.get("fact_type") == "financial_level" and row.get("document_id")
                and row.get("status") == "needs_evidence" and not row.get("values")
                and (row["document_id"], row.get("title"), row.get("conclusion"), row.get("status")) in dimension_rows):
            # The workflow card is a projection of this exact dimension, not a
            # second finding. The complete saved JSON keeps both source forms.
            continue
        intervals = [value.get("interval") or {"start": value.get("start", ""), "end": value.get("end", "")}
                     for value in row.get("values", []) if value.get("interval") or value.get("end")]
        periods = list(dict.fromkeys(f"{period.get('start', '')} 至 {period.get('end', '')}" for period in intervals if period))
        formulas = list(dict.fromkeys(_formula_text(calculation.get("formula")) for calculation in row.get("calculations", []) if calculation.get("formula")))
        scope = "\n".join(filter(None, (row.get("scope"), row.get("business_meaning"), _text(row.get("limitations")),
                                      "公式：" + "；".join(formulas) if formulas else "")))
        add("财报分析", row.get("category", "possible_change"), row.get("title") or row.get("metric", "财务指标"),
            row.get("conclusion", ""), row.get("current_period") or row.get("period") or "；".join(periods), row, scope,
            kind="financial_interpretation" if row.get("fact_type") == "financial_operating_context" else "")
    for report in financial.get("reports", []):
        if snapshot.get("legacy") and not financial.get("conclusions"):
            analysis = report.get("analysis") or {}
            comparisons = analysis.get("comparisons") or []
            for angle in analysis.get("angles") or []:
                ids = set(angle.get("observation_ids") or [])
                values = [value for comparison in comparisons for side in ("prior", "current")
                          if isinstance((value := comparison.get(side)), dict)
                          and value.get("observation_id") in ids]
                proof = {**angle, "source_values": values, "filing_id": report.get("filing_id", "")}
                scope = "历史记录只读展示，沿用原来的列示观察或待补状态；未重新核实经济可比性，也不据此新增已确认经营变化。"
                if angle.get("next_checks"):
                    scope += "\n原记录后续检查：" + _text(angle["next_checks"])
                add("历史财务分析", angle.get("status") or "needs_evidence", angle.get("name") or "历史财务观察",
                    angle.get("conclusion", ""), report.get("filing_id", ""), proof, scope,
                    kind="legacy_angle", primary=angle.get("conclusion", ""))
        for row in project_financial_dimensions(report)["dimensions"]:
            add("财务维度", row.get("status", ""), row.get("name", ""), row.get("conclusion", ""),
                row.get("period") or report.get("filing_id"), row, "公式：" + _formula_text(row.get("formula")) + "\n" + _text(row.get("limitations")),
                fact_period=report.get("filing_id", ""))
        for row in (report.get("notes") or {}).get("findings", []):
            displayed = add("附注分析", row.get("status", ""), row.get("name") or row.get("topic_label") or row.get("topic", "附注"),
                row.get("conclusion", "") + "\n" + row.get("reported_statement", ""), row.get("period"), row, row.get("scope"),
                kind="note", primary=row.get("conclusion", ""))
            if presentation and row.get("topic") in {"shareholder_return", "operating_explanation"}:
                displayed["_financial_disclosure"] = {**row, "filing_id": report.get("filing_id", ""),
                    "document_id": report.get("document_id", "")}
        business = report.get("business_segments") or {}
        for row in business.get("rows", []):
            period = row.get("period") or {}
            proof = {**row, "document_id": report.get("document_id"),
                     "current_period": period.get("start", "") + " 至 " + period.get("end", ""),
                     "source_sha256": report.get("source_sha256")}
            category = {"calculated": "已核实财务关系", "conflict": "有冲突",
                        "needs_evidence": "可能判断／待核"}.get(row.get("status"), "原文事项陈述")
            add("业务分类分析", category, row.get("classification_label", "业务") + "业务毛利：" + row.get("label", ""),
                row.get("conclusion", ""), period.get("start", "") + " 至 " + period.get("end", ""), proof,
                business.get("scope", ""), kind="financial_interpretation", primary=row.get("conclusion", ""))
        for gap in business.get("gaps", []):
            pages = gap.get("physical_pages") or ([gap["physical_page"]] if gap.get("physical_page") else [])
            location = format_evidence(snapshot, [{"document_id": report.get("document_id"), "physical_page": page} for page in pages])
            message = gap.get("reason", "") + (" 来源：" + location.replace("\n", "；") if location else "")
            add("范围与未完成事项", "待补充", "业务分类原格缺口", message,
                report.get("filing_id", ""), {"document_id": report.get("document_id"), "physical_pages": pages})
        if report.get("business_segment_gap"):
            add("范围与未完成事项", "待补充", "业务分类分析未完成", report["business_segment_gap"])
    for row in (snapshot.get("financial_interpretation") or {}).get("conclusions", []):
        calculations = [format_formula(item.get("formula")) + " = " + str(item.get("display_value") or item.get("result", ""))
                        for item in row.get("calculations", [])]
        scope = "\n".join(filter(None, (row.get("business_meaning"), _text(row.get("limitations")), "；".join(calculations))))
        category = ("有冲突" if row.get("category") == "conflict" or row.get("status") == "conflict" else
                    "披露精度容差内一致" if row.get("status") == "rounded" else
                    "已确认变化" if row.get("category") == "confirmed_change" else "已核实财务关系")
        add("财务关系研判", category,
            row.get("title", "财务关系"), row.get("conclusion", ""), row.get("period"), row, scope,
            kind="financial_interpretation", primary=row.get("conclusion", ""))
    collection = snapshot.get("research_collection_result") or {}
    single = snapshot.get("single_report_result") or collection
    if single:
        for row in single.get("findings", []):
            point = row.get("new") or row.get("viewpoint") or row
            quote = point.get("verified_quote") or point.get("quote") or {}
            primary = _qualified_statement(point)
            conclusion = point.get("statement", "") + "\n原文：" + quote.get("text", "")
            scope = row.get("scope") or row.get("explanation", "")
            if row.get("category") == "verified_fact":
                from .result_editorial import verified_fact_statement

                verified = verified_fact_statement(row)
                primary = verified["text"]
                statement = point.get("statement") or quote.get("text") or ""
                conclusion = primary + "\n研报原文（非整句认证）：" + statement
                if quote.get("text") and quote["text"] != statement:
                    conclusion += "\n完整引文：" + quote["text"]
                scope = verified["scope"]
            add("多篇研报单篇核验" if collection else "单篇研报", row.get("category", "possible_judgment"), point.get("topic", "观点"),
                conclusion, (point.get("claim") or {}).get("period"), row, scope, primary=primary,
                primary_verbatim=bool(quote.get("text") and primary == quote["text"]))
    elif snapshot.get("findings") or snapshot.get("chart_review") or snapshot.get("forecast_comparisons") or (snapshot.get("financial_analysis") or {}).get("conclusions"):
        from .conclusion_groups import group_results
        lookup = {f["id"]: f for f in snapshot.get("findings", [])}
        financial_ids = {row.get("id") for row in financial.get("conclusions", []) if row.get("id")}
        financial_texts = {(row.get("title"), row.get("conclusion")) for row in financial.get("conclusions", [])}
        for category, entries in group_results(snapshot).items():
            for entry in entries:
                row = lookup.get(entry["id"], {}) if entry["type"] == "finding" else entry.get("row") or {}
                if entry["type"] == "financial" and (row.get("id") in financial_ids or (row.get("title"), row.get("conclusion")) in financial_texts):
                    # The workflow result and its compatibility bundle point at
                    # the same immutable financial facts, not two conclusions.
                    continue
                conclusion = row.get("conclusion") or row.get("explanation") or row.get("reading", "")
                if isinstance(conclusion, dict):
                    conclusion = "\n".join(_text(conclusion.get(k)) for k in ("comparison", "historical_basis", "business_meaning") if conclusion.get(k))
                pending = row.get("pending_review") or {}
                if entry["type"] == "chart" and pending:
                    conclusion = (entry.get("classification") or {}).get("reason") or pending.get("reason") or conclusion
                primary = conclusion
                for side, label in (("old", "旧研报"), ("new", "新研报")):
                    point = row.get(side) or {}
                    if point:
                        conclusion += "\n" + label + "原文：" + _point_text(point)
                formulas = list(dict.fromkeys(_formula_text(c.get("formula")) for c in row.get("calculations", []) if c.get("formula")))
                scope = "\n".join(filter(None, ((entry.get("classification") or {}).get("scope", ""), row.get("scope"),
                    row.get("business_meaning"), _text(row.get("limitations")), "公式：" + "；".join(formulas) if formulas else "")))
                add("研报对比", category, row.get("title") or (row.get("new") or row.get("old") or {}).get("topic") or entry.get("topic") or entry["type"],
                    conclusion, row.get("current_period") or row.get("period") or row.get("year"), row, scope,
                    kind=entry["type"], primary=primary)
    if single and snapshot.get("chart_review"):
        from .conclusion_groups import group_results

        for category, entries in group_results(snapshot).items():
            for entry in entries:
                row = entry.get("row") or {}
                if entry["type"] != "chart" or not row.get("pending_review"):
                    continue
                pending = row["pending_review"]
                reason = (entry.get("classification") or {}).get("reason") or pending.get("reason") or "图表尚有未核范围。"
                add("图表核验", category, row.get("title") or "图表待核范围", reason, row.get("period"), row,
                    (entry.get("classification") or {}).get("scope") or pending.get("scope") or "",
                    kind="chart", primary=reason)
    synthesis = snapshot.get("research_synthesis") or {}
    if synthesis.get("mode") != "cross_institution":
        synthesis = {}  # Single/same-broker source views are already listed above.
    for key, category in (("consensus", "机构共同认识"), ("disagreements", "机构分歧"),
                          ("not_comparable", "口径或时点待对齐"), ("unique_views", "独家关注")):
        for row in synthesis.get(key, []):
            primary = row.get("conclusion", "")
            originals = []
            for source in row.get("observations") or row.get("sources") or []:
                quote = source.get("quote") or {}
                text = quote.get("text", "") if isinstance(quote, dict) else str(quote)
                if text:
                    originals.append(f"{source.get('institution') or '机构未登记'} · {source.get('published_at') or '日期未登记'}原文：{text}")
            variables = row.get("verification_variables") or []
            causes = row.get("inferred_causes") or []
            scope = "\n".join(filter(None, (_text(row.get("scope")),
                "区分观点需要跟踪：" + _text(variables) if variables else "",
                "可能原因（待验证）：" + _text(causes) if causes else "")))
            add("机构观点综合", category, row.get("title") or row.get("topic") or "机构观点",
                "\n".join([primary, *dict.fromkeys(originals)]), row.get("period"), row, scope,
                kind="institution_synthesis", primary=primary,
                highlight_identity="institution-source:" + row["id"] if row.get("id") else "")
    finding_topics = {item.get("id"): (item.get("new") or item.get("old") or item.get("viewpoint") or {}).get("topic") or item.get("title")
                      for item in [*snapshot.get("findings", []), *single.get("findings", [])]}
    from .evidence_gap import confirmation_text, reason_text, snapshot_reasons
    gap_tags = snapshot_reasons(snapshot)
    for row in (snapshot.get("cross_validation") or {}).get("rows", []):
        topic = row.get("topic") or finding_topics.get(row.get("finding_id")) or "研报观点核验"
        period = _text(row.get("claim_period")).strip() or "期间未明确"
        report_context = "研报日期：" + (_text(row.get("report_cutoff")).strip() or "未记录") + "（资料时点，不代表业绩期间）"
        if row.get("report_title") or row.get("institution"):
            report_context += "\n研报来源：" + _text(row.get("institution")) + (
                "《" + _text(row["report_title"]) + "》" if row.get("report_title") else "")
        reason = reason_text(gap_tags.get(f"{row.get('finding_id', '')}:{row.get('side', '')}"))
        add("综合交叉验证", row.get("status", "insufficient"), topic,
            row.get("conclusion", "") + "\n" + row.get("business_meaning", ""), period, row,
            "\n".join(filter(None, (_text(row.get("remaining", [])), report_context, reason))))
    for row in (snapshot.get("analysis_spec") or {}).get("evidence_gap_confirmations", []):
        add("依据不足补齐", "用户确认补入", row["title"], confirmation_text(row), row["period"], {},
            "补齐建议只提示，由用户确认后加入；本次分析对补入财报重新核验，预计条数不是核验结果。")
    for row in (snapshot.get("comprehensive_interpretation") or {}).get("conclusions", []):
        add("综合证据研判", row.get("category_label") or row.get("category") or "综合研判",
            row.get("title", "综合结论"), row.get("conclusion", ""), row.get("period"), row,
            "\n".join(filter(None, (row.get("business_meaning"), _text(row.get("limitations")),
                "后续验证：" + _text(row.get("verification_variables")) if row.get("verification_variables") else ""))),
            kind="comprehensive_interpretation", primary=row.get("conclusion", ""),
            highlight_identity="institution-source:" + row["id"].removeprefix("comprehensive-reports-")
                if row.get("status") == "reported_difference" and str(row.get("id", "")).startswith("comprehensive-reports-") else "")
    for topic in (snapshot.get("critical_topic_review") or {}).get("topics", []):
        unpaired_materials = (snapshot.get("critical_topic_review") or {}).get("review_mode") in {"single", "collection"}
        for disclosure in topic.get("disclosures") or []:
            side = "该研报" if unpaired_materials else {"new": "新研报", "old": "旧研报"}.get(disclosure.get("side"), "研报")
            add("重要主题披露", "reported_disclosure", topic.get("label") or _TOPICS.get(topic.get("topic"), "重要主题"),
                disclosure.get("conclusion") or "", disclosure.get("period") or "", disclosure,
                "\n".join(filter(None, (side + "原文披露；不等于实际发生、计划执行或新增经营变化。",
                                            disclosure.get("scope"), _text(disclosure.get("unresolved"))))),
                kind="reported_disclosure", primary=disclosure.get("conclusion") or "")
        comparisons = topic.get("comparisons") or []
        observations = []
        for side, label in (("old", "旧研报"), ("new", "新研报")):
            label = "该研报" if unpaired_materials else label
            for observation in (topic.get("observations") or {}).get(side, []):
                quote = observation.get("quote") or {}
                if quote.get("text"):
                    observations.append(label + "已识别原文：" + quote["text"])
        details = [c.get("conclusion", "") for c in comparisons] or [topic.get("note", "未形成严格比较。")]
        primary = "\n".join(details)
        details.extend(dict.fromkeys(observations))
        add("重要主题", topic.get("status", ""), topic.get("label", ""),
            "\n".join(details),
            proof=topic, scope=topic.get("scope") or (snapshot.get("critical_topic_review") or {}).get("scope", ""), primary=primary)
    topic_seen = set()
    for topic, observations in (single.get("important_topics") or {}).items():
        for row in observations if isinstance(observations, list) else []:
            identity = (topic, _text(row.get("quote")), row.get("period"), row.get("relation"), row.get("modality"), row.get("scope"))
            if identity in topic_seen:
                continue
            topic_seen.add(identity)
            add("重要主题原文", "已识别原文", _TOPICS.get(topic, topic), (row.get("quote") or {}).get("text", ""), row.get("period"), row,
                "限定：" + _QUALIFIERS.get(row.get("relation"), _text(row.get("relation"))) + "；状态："
                + _QUALIFIERS.get(row.get("modality"), _text(row.get("modality"))) + "；" + _text(row.get("scope")),
                primary=_text(row.get("exact_term")) or "已识别本主题原文及限定语；完整内容见附录。")
    for index, review in enumerate(snapshot.get("cell_reviews") or [], 1):
        add("原格复核修订", "已保存复核", "原格复核 " + str(index), review.get("reason", "") + "\n" + format_calculation(review.get("outcome", {}), snapshot),
            proof=review, scope="本次历史复核记录，不替换原任务结论。")
    for error in dict.fromkeys(_text(value) for value in [*snapshot.get("errors", []), *snapshot.get("limitations", []), *financial.get("issues", [])]):
        add("范围与未完成事项", "待补充", "缺口", format_issue(error))
    return rows


def chart_rows(snapshot):
    review = snapshot.get("chart_review") or {}
    if not review:
        return [], None
    coverage = build_chart_coverage(review)
    rows = [{"图表": c.get("title"), "最新期间": c.get("latest_period"),
             "已读取": "是" if c.get("readable") else "否", "局部原格支撑": "是" if c.get("partially_supported") else "否",
             "最新端点支撑": "是" if c.get("latest_endpoint_supported") else "否",
             "已读图点": sum(p.get("read", False) for p in c.get("points", [])),
             "证据定位": _citations(snapshot, c.get("source", {})),
             "未覆盖范围": _text(c.get("unsupported_scope")) or "未列明残余范围，全图未认证", "全图准确认证": "未认证"} for c in coverage.get("charts", [])]
    for item in coverage.get("inventory", {}).get("omitted", []):
        rows.append({"图表": "、".join(item.get("titles") or []), "已读取": "否", "未覆盖范围": item.get("reason", "本轮未读"),
                     "证据定位": _citations(snapshot, item), "全图准确认证": "未认证"})
    return rows, coverage


def source_rows(snapshot):
    return [{"资料标识": key, "资料标题": row.get("title", ""), "公司": row.get("company", ""),
             "发布机构": row.get("institution", ""), "发布日期": row.get("published_at", ""),
             "文件格式": row.get("format", "pdf"), "来源网址": row.get("source_url") or "本地原件",
             "获取时间": row.get("acquired_at", ""), "文件指纹": row.get("sha256", ""),
             "识别缺口": _text(row.get("gaps") or [])} for key, row in (snapshot.get("sources") or {}).items()]


def report_sections(snapshot):
    """Narrative sections plus the evidence details omitted by older summary exporters."""
    sections = result_sections(snapshot)
    rows = report_rows(snapshot)
    for module, title in (("重要主题", "重要主题必检"), ("重要主题原文", "重要主题与限定词")):
        values = [f"{r['主题']} · {r['结论分类']}\n{r['结论与原文']}\n{r['证据定位']}\n{r['适用范围与缺口']}"
                  for r in rows if r["模块"] == module]
        if values:
            sections.append((title, values))
    chart_table, coverage = chart_rows(snapshot)
    if coverage:
        s = coverage["summary"]
        sections.append(("图表核验覆盖", [f"目录图表 {s.get('catalogued_charts', s.get('charts_observed', 0))} 幅；"
            f"已读取 {s.get('charts_read', 0)} 幅；最新端点已有支撑 {s.get('charts_latest_endpoint_supported', 0)} 幅；"
            f"已读数值点 {s.get('unique_read_points', 0)} 个；已核读点 {s.get('certified_read_points', 0)} 个。",
            coverage["scope_note"], *["；".join(f"{k}：{_text(v)}" for k, v in r.items()) for r in chart_table]]))
    evidence = [f"{r['模块']} · {r['主题']}\n{r['证据定位']}\n{r['适用范围与缺口']}" for r in rows if r["证据定位"]]
    if evidence:
        sections.append(("结论证据定位与适用范围", evidence))
    gaps = [f"{r['资料标题']}：{r['识别缺口']}" for r in source_rows(snapshot) if r["识别缺口"] not in {"", "[]"}]
    if gaps:
        sections.append(("原件解析缺口", gaps))
    if not sections:
        sections.append(("本次分析范围", ["本记录尚无可导出的结论；请查看任务状态和未完成事项。完成上传不等于完成分析。 "]))
    return sections


def metadata_lines(snapshot):
    name = report_company(snapshot)
    cutoff = (snapshot.get("analysis_spec") or {}).get("cutoff") or snapshot.get("cutoff", "未设置")
    counts = Counter(r["结论分类"] for r in report_rows(snapshot) if r["模块"] in {"财报分析", "研报对比", "单篇研报", "综合交叉验证"})
    lines = [f"目标公司：{name}", f"状态：{STATUS_LABELS.get(snapshot.get('status'), snapshot.get('status', '未知'))} · 结果版本：{snapshot.get('result_version', 1)}",
            f"分析任务：{snapshot.get('id', '')} · 历史截止日：{cutoff}",
            "本报告呈现选定资料的分析结论、证据位置与未决范围；分类条目可能描述同一变化，不能作为独立投资机会数量。",
            "结论分类：" + "；".join(f"{label} {count}项" for label, count in counts.items())]
    created_at = snapshot.get("created_at")
    if created_at:
        try:
            created = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
            display = (created.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S") + "（北京时间）"
                       if created.tzinfo else str(created_at) + "（原记录未注明时区）")
        except ValueError:
            display = str(created_at)
        lines.insert(3, "任务创建时间：" + display)
    if snapshot.get("parent"):
        lines.append("父任务：" + _text(snapshot["parent"]))
    if snapshot.get("revision_reason"):
        lines.append("本次修订原因：" + _text(snapshot["revision_reason"]))
    acquisition_notes = (snapshot.get("online_acquisition") or {}).get("notes") or []
    if acquisition_notes:
        lines.append("联网取材范围：" + _text(acquisition_notes[0]))
    from .analysis_workflow import project_financial_dimensions
    profiles = [project_financial_dimensions(report) for report in (snapshot.get("financial_result") or {}).get("reports", [])]
    banks = [profile for profile in profiles if profile["profile"].get("kind") == "bank"]
    if banks:
        lines.append(f"行业适用性：{len(banks)}份选定财报依据原文按银行业务口径解读；工业流动/速动比率、贸易周转及OCF/利润等工业维度不适用，"
                     "不计为缺证、冲突或独立核心发现；仍适用的财务维度与真实缺口另行保留。完整原始维度及原格仍可在JSON底稿查看。")
    return lines


def _visual_model(snapshot, profile):
    from .report_presentation import build_report_model
    if profile not in {"research", "deep", "reading", "full"}:
        raise ValueError("不支持的报告篇幅")
    model = build_report_model(snapshot)
    model["report_profile"] = profile
    model["include_full_excerpts"] = profile == "full"
    if profile == "deep":
        from .buy_side_brief import build_buy_side_brief
        model["buy_side_brief"] = build_buy_side_brief(model, snapshot)
    if profile == "reading":
        from .reading_brief import build_reading_brief

        model["reading_brief"] = build_reading_brief(model)
    return model


def export_report_html(snapshot, *, print_button=True, profile="full"):
    if profile == "deep":
        from .buy_side_layout import render_preview
        return render_preview(_visual_model(snapshot, profile), print_button)
    from .report_document_templates import render_html
    return render_html(_visual_model(snapshot, profile), print_button=print_button)


def export_report_pdf(snapshot, *, profile="full"):
    from .report_pdf_template import render_pdf
    return render_pdf(_visual_model(snapshot, profile))


def _xmltext(text):
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", _text(text)))


def _zip(parts):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data.encode("utf-8") if isinstance(data, str) else data)
    return stream.getvalue()


def export_report_docx(snapshot, *, profile="full"):
    from .report_document_templates import render_docx
    return render_docx(_visual_model(snapshot, profile))


def _spreadsheet_value(value):
    # Spreadsheet downloads must never evaluate text originating in source materials.
    value = _text(value)
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r")) else value


def export_report_csv(snapshot):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=HEADERS)
    writer.writeheader()
    for row in report_rows(snapshot):
        writer.writerow({key: _spreadsheet_value(row[key]) for key in HEADERS})
    return output.getvalue().encode("utf-8-sig")


def export_report_xlsx(snapshot):
    rows = report_rows(snapshot)
    charts, _ = chart_rows(snapshot)
    sheets = [("报告概览", [{"项目": str(i+1), "内容": line} for i, line in enumerate(metadata_lines(snapshot))]),
              ("分析结论", rows), ("重要主题", [r for r in rows if r["模块"].startswith("重要主题")]),
              ("图表覆盖", charts), ("资料来源", source_rows(snapshot)),
              ("证据与缺口", [r for r in rows if r["证据定位"] or r["适用范围与缺口"] or r["模块"] == "范围与未完成事项"])]
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    parts = {}
    for index, (_, data) in enumerate(sheets, 1):
        headers = list(dict.fromkeys(key for row in data for key in row)) or ["说明"]
        matrix = [headers] + [[row.get(key, "") for key in headers] for row in data]
        if not data:
            matrix.append(["本次分析没有此类记录；不表示已经完成该项核验。"])
        xmlrows = []
        for row_index, values in enumerate(matrix, 1):
            cells = ''.join(f'<c r="{chr(65+col)}{row_index}" t="inlineStr" s="{1 if row_index == 1 else 0}"><is><t xml:space="preserve">{_xmltext(value)}</t></is></c>' for col, value in enumerate(values))
            xmlrows.append(f'<row r="{row_index}">{cells}</row>')
        cols = ''.join(f'<col min="{i}" max="{i}" width="{52 if any(word in h for word in ("结论", "内容", "范围", "缺口", "定位")) else 25}" customWidth="1"/>' for i, h in enumerate(headers, 1))
        parts[f"xl/worksheets/sheet{index}.xml"] = f'<worksheet xmlns="{ns}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>{cols}</cols><sheetData>{"".join(xmlrows)}</sheetData><autoFilter ref="A1:{chr(64+len(headers))}{len(matrix)}"/></worksheet>'
    parts["xl/styles.xml"] = f'<styleSheet xmlns="{ns}"><fonts count="2"><font><sz val="11"/><name val="Microsoft YaHei"/></font><font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Microsoft YaHei"/></font></fonts><fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF173D65"/><bgColor indexed="64"/></patternFill></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="2"><xf numFmtId="49" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf><xf numFmtId="49" fontId="1" fillId="2" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
    parts["xl/workbook.xml"] = f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>' + ''.join(f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>' for i, (name, _) in enumerate(sheets, 1)) + '</sheets></workbook>'
    rels = ''.join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets)+1))
    parts["xl/_rels/workbook.xml.rels"] = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + rels + '<Relationship Id="styles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>'
    parts["_rels/.rels"] = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    overrides = ''.join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, len(sheets)+1))
    parts["[Content_Types].xml"] = '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>' + overrides + '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>'
    return _zip(parts)


def export_report(snapshot, extension, *, profile="full"):
    exporters = {"pdf": export_report_pdf, "docx": export_report_docx, "xlsx": export_report_xlsx,
                 "csv": export_report_csv, "html": export_report_html,
                 "json": lambda s: json.dumps(s, ensure_ascii=False, indent=2, default=str).encode("utf-8")}
    if extension not in exporters:
        raise ValueError("不支持的报告格式")
    if profile not in {"research", "deep", "reading", "full"}:
        raise ValueError("不支持的报告篇幅")
    if extension in {"pdf", "html", "docx"} and profile != "full":
        return exporters[extension](snapshot, profile=profile)
    return exporters[extension](snapshot)
