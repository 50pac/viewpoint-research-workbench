"""Portable results for financial, single-report and comprehensive tasks."""
from __future__ import annotations

import json


def result_sections(snapshot):
    sections = []
    financial = snapshot.get("financial_result") or {}
    period = financial.get("period_analysis") or {}
    selected_range = financial.get("range_analysis") or {}
    if selected_range:
        sections.append(("资料范围与自动对照", [pair.get("label", "") for pair in selected_range.get("pairs", [])]))
        sections.append(("资料范围待补充依据", list(selected_range.get("gaps", []))))
    if period:
        sections.append(("期间经营分析口径" if selected_range else "年度与季度经营分析口径", [period.get("scope", "")]))
        sections.append(("季度序列", [f"{row['year']}年第{row['quarter']}季度{row['label']}：{row['amount_cny']}元；{row['formula']}"
            for row in period.get("quarterly_series", [])]))
        sections.append(("经营分析待补充依据", [row.get("angle", "") + "：" + row.get("reason", "")
            for row in period.get("gaps", [])]))
    categories = {"confirmed_change": "已确认变化", "possible_change": "可能变化／待核", "unchanged": "未变化对照"}
    for category, label in categories.items():
        rows = [r for r in financial.get("conclusions", []) if r.get("category", "possible_change") == category]
        sections.append(("财报 · " + label, [r.get("title", "") + "：" + r.get("conclusion", "")
                                             + "\n" + r.get("business_meaning", "") for r in rows]))
    for report in financial.get("reports", []):
        details = []
        dimensions = report.get("dimensions") or (report.get("analysis") or {}).get("dimensions") or {}
        details.extend(r.get("name", "") + "：" + r.get("conclusion", "") + "；公式：" + r.get("formula", "")
                       for r in dimensions.get("dimensions", []))
        details.extend(str(x) for x in report.get("issues", []))
        sections.append(("财务维度与缺口 · " + (report.get("filing_id") or report.get("document_id") or "历史资料"), details))
        notes = report.get("notes") or {}
        sections.append(("附注", [str(r.get("conclusion", "")) + "；" + str(r.get("reported_statement", ""))
                                  for r in notes.get("findings", [])]))
    single = snapshot.get("single_report_result") or snapshot.get("research_collection_result") or {}
    for category, label in (("verified_fact", "已核实事实"), ("possible_judgment", "可能判断／待核")):
        rows = []
        for finding in single.get("findings", []):
            if finding.get("category", "possible_judgment") != category:
                continue
            point = finding.get("new") or finding.get("viewpoint") or finding
            quote = point.get("quote") or {}
            source = (snapshot.get("sources") or {}).get(quote.get("document_id"), {})
            location = (source.get("locations") or {}).get(str(quote.get("page")), {})
            locator = location.get("label") or ("PDF 物理页 " if source.get("format", "pdf") == "pdf" else "来源单元 ") + str(quote.get("page", ""))
            rows.append(point.get("topic", "观点") + "：" + point.get("statement", "")
                        + "\n原文：" + quote.get("text", "") + "\n位置：" + locator)
        sections.append((("多篇研报单篇核验" if snapshot.get("research_collection_result") else "单篇研报") + " · " + label, rows))
    if not single and snapshot.get("findings"):
        from .conclusion_groups import group_results
        groups = group_results(snapshot)
        for category, label in categories.items():
            rows = []
            for entry in groups[category]:
                if entry["type"] == "finding":
                    finding = next((f for f in snapshot["findings"] if f["id"] == entry["id"]), {})
                    conclusion = finding.get("conclusion") or {}
                    text = conclusion.get("comparison") or finding.get("explanation", "")
                    text += "\n" + conclusion.get("historical_basis", "")
                    for side, name in (("old", "旧研报"), ("new", "新研报")):
                        point = finding.get(side) or {}
                        if point:
                            text += "\n" + name + "：" + point.get("statement", "")
                    rows.append(text)
                elif entry["type"] in {"forecast", "critical_topic", "chart_conclusion"}:
                    row = entry.get("row") or {}
                    rows.append(row.get("conclusion", row.get("title", "")) + "\n" + row.get("scope", ""))
            sections.append(("研报对比 · " + label, rows))
    from .evidence_gap import confirmation_text, reason_text, snapshot_reasons
    gap_tags = snapshot_reasons(snapshot)
    for label, status in (("一致", "consistent"), ("有冲突", "conflict"), ("证据不足", "insufficient")):
        sections.append(("交叉验证 · " + label, ["\n".join(filter(None, (
            r.get("conclusion", ""), r.get("business_meaning", ""),
            reason_text(gap_tags.get(f"{r.get('finding_id', '')}:{r.get('side', '')}")))))
            for r in (snapshot.get("cross_validation") or {}).get("rows", []) if r.get("status") == status]))
    sections.append(("依据不足补齐 · 用户确认记录", [confirmation_text(row) for row in
                     (snapshot.get("analysis_spec") or {}).get("evidence_gap_confirmations", [])]))
    sections.append(("范围与未完成事项", [str(e) for e in snapshot.get("errors", [])]
                     + [str(e) for e in snapshot.get("limitations", [])] + [str(e) for e in financial.get("issues", [])]))
    sections.append(("原格复核修订", [r.get("reason", "") + "\n" + json.dumps(r.get("outcome", {}), ensure_ascii=False)
                                      for r in snapshot.get("cell_reviews", [])]))
    sections.append(("引用原件", [f"{key} · {row.get('title', '')} · {row.get('published_at', '')}\n"
                      f"来源：{row.get('source_url') or '本地原件'}\n原件指纹：{row.get('sha256', '')}"
                      for key, row in snapshot.get("sources", {}).items()]))
    return [(title, rows) for title, rows in sections if rows]


def _result_title(snapshot):
    mode = snapshot.get("mode")
    if mode == "research" or (not mode and (snapshot.get("old_document_id") or snapshot.get("single_report_result"))):
        if snapshot.get("research_submode") == "synthesis":
            return "多篇研报综合分析"
        comparison = snapshot.get("research_submode") == "comparison" or bool(snapshot.get("old_document_id") and snapshot.get("old_document_id") != snapshot.get("new_document_id"))
        return "研报对比分析" if comparison else "单篇研报分析"
    return {"financial": "财报分析", "comprehensive": "综合分析"}.get(snapshot.get("mode"), "分析结果")


def export_workflow_html(snapshot):
    from .report_exports import export_report_html
    return export_report_html(snapshot)


def export_workflow_pdf(snapshot):
    from .report_exports import export_report_pdf
    return export_report_pdf(snapshot)
