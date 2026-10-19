"""Read-only projection of persisted workflow progress; no synthetic agent state."""
from __future__ import annotations

import math
from collections import defaultdict
from html import escape

import streamlit as st

_TERMINAL = {"completed", "complete", "partial", "failed", "cancelled", "interrupted", "blocked"}
_LABELS = {"completed": "已完成", "running": "进行中", "pending": "等待处理", "partial": "部分完成",
           "failed": "未完成", "cancelled": "已取消", "unknown": "未记录", "not_required": "无需执行"}
_TASKS = {"select": "原文观点筛选", "extract": "观点抽取", "align": "观点对齐",
          "assess": "证据核验", "revise": "观点复核", "chart": "图表解读"}

_CSS = """
<style>
.wb-flow { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,190px),1fr)); gap:.7rem; margin:.7rem 0; }
.wb-flow-card { background:#fff; border:1px solid #dbe3eb; border-radius:11px; padding:1rem; min-width:0; }
.wb-flow-card-head { display:flex; align-items:center; gap:.5rem; margin-bottom:.65rem; }
.wb-flow-number { color:#65758a; font-size:.75rem; font-weight:700; }
.wb-flow-title { color:#152a43; font-size:.93rem; font-weight:650; }
.wb-flow-state { display:inline-block; padding:.18rem .5rem; border-radius:5px; font-size:.75rem; font-weight:600; background:#eef2f6; color:#52637a; }
.wb-flow-card[data-state="completed"] .wb-flow-state { background:#e7f4ee; color:#1c6244; }
.wb-flow-card[data-state="running"] .wb-flow-state { background:#e7f1fb; color:#1b5790; }
.wb-flow-card[data-state="partial"] .wb-flow-state { background:#fff1d9; color:#855417; }
.wb-flow-card[data-state="failed"] .wb-flow-state { background:#ffebe8; color:#9e3430; }
.wb-flow-detail { color:#52637a; font-size:.8rem; line-height:1.65; margin:.55rem 0 0; overflow-wrap:anywhere; }
.wb-flow-stats { display:flex; flex-wrap:wrap; gap:.65rem 1.5rem; color:#52637a; font-size:.8rem; margin:.65rem 0; }
.wb-flow-stats strong { color:#152a43; }
@media(max-width:600px) { .wb-flow { grid-template-columns:1fr; } }
</style>
"""


def _node(key, label, status, detail):
    return {"key": key, "label": label, "status": status, "detail": detail}


def _missing(snapshot, active=False):
    state = snapshot.get("status", "")
    if state == "queued":
        return "pending"
    if state in {"cancelled", "interrupted", "blocked"}:
        return "cancelled" if state == "cancelled" else "failed"
    if state in _TERMINAL:
        return "unknown" if not snapshot.get("analysis_spec") else "failed"
    return "running" if active else "pending"


def _findings(snapshot):
    return snapshot.get("findings") or (snapshot.get("single_report_result") or {}).get("findings") or []


def build_workflow_progress(snapshot):
    """Describe saved execution and coverage separately from conclusion accuracy.

    Missing historical fields stay unknown. A prepared chart image and a source
    calculation are never treated as proof that the visual reading completed.
    """
    mode = snapshot.get("mode")
    if mode not in {"financial", "research", "comprehensive"}:
        mode = "research" if snapshot.get("new_document_id") or snapshot.get("findings") else "financial" if snapshot.get("financial_result") else "unknown"
    state = snapshot.get("status", "")
    current = str(snapshot.get("stage") or "")
    stages = snapshot.get("stages") or {}
    terminal = state in _TERMINAL
    findings = _findings(snapshot)
    artifacts = bool(findings or snapshot.get("financial_result") or snapshot.get("extractions") or snapshot.get("chart_review"))
    sources = snapshot.get("source_ids") or []
    source_status = "completed" if artifacts or state == "running" and sources else _missing(snapshot, active=state == "running")
    source_detail = f"本任务绑定 {len(sources)} 份来源。" if sources else "历史记录未保存完整来源计数。"
    if source_status == "completed":
        source_detail += "原件可追溯不等于全文全部识别。"
    elif state == "queued":
        source_detail = "材料已选定，等待后台核验所选版本。"
    nodes = [_node("sources", "资料读取与版本核验", source_status, source_detail)]

    if mode in {"financial", "comprehensive"}:
        result = snapshot.get("financial_result") or {}
        reports = result.get("reports") or []
        issues = result.get("issues") or []
        recorded = stages.get("financial")
        status = "partial" if issues or recorded == "partial" else "completed" if recorded in {"complete", "completed"} else _missing(snapshot, active="财报" in current or "财务" in current)
        if reports and not recorded:
            status = "partial" if terminal else "running"
        detail = f"已保留 {len(reports)} 份财报结果、{len(result.get('conclusions') or [])} 条结论。"
        relations = (snapshot.get("financial_interpretation") or {}).get("conclusions") or []
        if relations:
            detail += f"形成 {len(relations)} 条收入、利润、现金流等关系研判。"
        if issues:
            detail += f"{len(issues)} 项处理缺口仍需补齐。"
        elif not reports:
            detail = "原格核对、财务指标与附注分析按所选财报执行。"
        nodes.append(_node("financial", "财报阅读与财务分析", status, detail))

    if mode in {"research", "comprehensive"}:
        coverage = snapshot.get("coverage") or {}
        extract = snapshot.get("extractions") or {}
        expected = (snapshot.get("analysis_spec") or {}).get("report_document_ids") or list(dict.fromkeys(x for x in (snapshot.get("old_document_id"), snapshot.get("new_document_id")) if x))
        extracted = sum(bool(extract.get(identifier)) for identifier in expected) if expected else len(extract)
        coverage_gaps = sum(isinstance(row, dict) and row.get("complete") is False for row in coverage.values())
        if extract or findings:
            status = "partial" if coverage_gaps or expected and extracted < len(expected) and extract else "completed"
            detail = f"已保留 {len(findings)} 条观点结果。"
            if coverage_gaps:
                detail += f"{coverage_gaps} 份资料存在页面或文本覆盖缺口。"
            detail += "核心观点筛选不承诺穷尽全文。"
        else:
            status = _missing(snapshot, active=any(x in current for x in ("抽取", "对齐", "观点", "select", "extract")))
            detail = "单篇提取观点与依据；同机构双篇比较变化；多机构并列分析共识与分歧。"
        nodes.append(_node("research", "研报观点抽取与综合" if snapshot.get("research_submode") == "synthesis" else "研报观点抽取与比较", status, detail))
        synthesis = snapshot.get("research_synthesis") or {}
        if snapshot.get("research_submode") == "synthesis":
            if synthesis:
                detail = (f"机构共同认识 {len(synthesis.get('consensus') or [])} 项，分歧 {len(synthesis.get('disagreements') or [])} 项，"
                          f"口径或时点待对齐 {len(synthesis.get('not_comparable') or [])} 项。意见一致不等于事实已证实。")
                status = "completed" if extracted == len(expected) and not coverage_gaps else "partial"
            else:
                status = _missing(snapshot, active="综合" in current)
                detail = "按机构、目标期间和口径对齐，保留各家原文与验证条件。"
            nodes.append(_node("institution_synthesis", "机构共识与分歧分析", status, detail))

        evidence = [row for finding in findings for row in finding.get("evidence", [])]
        unfinished = sum(any(term in str(row.get("explanation", "")) for term in ("未完成", "等待核查", "尚未核查")) for row in evidence)
        eligible_sides = sum(bool(finding.get(side)) for finding in findings for side in ("old", "new"))
        if evidence:
            status = "partial" if unfinished or len(evidence) < eligible_sides else "completed"
            unresolved = sum(row.get("status") == "insufficient" for row in evidence)
            conflict = sum(row.get("status") == "conflicts" for row in evidence)
            detail = f"已有 {len(evidence)} 项依据判断；证据不足 {unresolved} 项、冲突 {conflict} 项。"
            if unfinished:
                detail += f"其中 {unfinished} 项核查未完成。"
        else:
            status = _missing(snapshot, active=any(x in current for x in ("证据", "检索公告", "assess")))
            detail = "按公司、期间及发表时点核验引文和财务事实。"
        nodes.append(_node("evidence", "事实与证据核验", status, detail))

        chart = snapshot.get("chart_review") or {}
        chart_status = chart.get("status")
        charts = chart.get("charts") or []
        observations = chart.get("observations") or []
        unreviewed = chart.get("unreviewed_chart_ids") or []
        unreadable = sum(row.get("readable") is False for row in observations)
        omissions = chart.get("omitted") or []
        chart_errors = [str(error) for error in snapshot.get("errors", []) if "图表" in str(error) or "chart" in str(error).lower()]
        if chart_status == "unreviewed" or chart_errors:
            status = "partial" if any(row.get("readable") is True for row in observations) else "failed"
            detail = "图表读取未完成；已保留的原图或原表计算不等于图像已读完。"
        elif chart_status == "not_required":
            status = "not_required"
            detail = "本次可读 PDF 中未登记需视觉读取的图表；不代表其他格式图片已被分析。"
        elif chart_status == "completed" and not unreviewed and not unreadable and not omissions:
            status = "completed"
            detail = f"本次登记 {len(charts)} 幅图；读取完成不代表全部图点均已与原格核准。"
        elif chart_status == "partial" or unreviewed or unreadable or omissions:
            status = "partial"
            detail = f"登记 {len(charts)} 幅图；未读 {len(unreviewed)} 幅、不可读 {unreadable} 幅、范围外记录 {len(omissions)} 项。"
        else:
            status = _missing(snapshot, active="图表" in current or chart_status == "prepared")
            detail = "等待读取已登记图表。" if status in {"pending", "running"} else "此记录没有可证明图表读取已完成的状态。"
        nodes.append(_node("charts", "图表解读与原格支撑", status, detail))

    if mode == "comprehensive":
        cross = snapshot.get("cross_validation")
        rows = (cross or {}).get("rows") or []
        recorded = stages.get("cross_validation")
        if recorded in {"complete", "completed"}:
            status = "completed"
        elif cross:
            status = "partial"  # The failure handler can create a partial fallback.
        else:
            status = _missing(snapshot, active="交叉验证" in current)
        counts = (cross or {}).get("counts") or {}
        detail = (f"一致 {counts.get('consistent', 0)}、冲突 {counts.get('conflict', 0)}、未决 {counts.get('insufficient', 0)}。"
                  if cross else "把财报事实与研报观点在同一历史时点逐项交叉验证。")
        if cross and not rows:
            status = "partial"
            detail = "尚无可交叉验证的观点记录，不能据此判断一致或无冲突。"
        nodes.append(_node("cross_validation", "综合交叉验证", status, detail))

    if state in {"completed", "complete"}:
        status = "completed"
        detail = "已保存本次结果；结论可信范围仍以各节点覆盖与逐条证据为准。"
    elif state == "partial":
        status = "partial"
        detail = "已保留完成部分，可查结果、下载报告并创建复核修订。"
    else:
        status = _missing(snapshot, active="汇总" in current)
        detail = "分析结束后保存独立结果与复核历史。" if not terminal else "本次流程未完整结束；已保存内容以当前结果为准。"
    nodes.append(_node("summary", "结果汇总与归档", status, detail))
    return nodes


def model_timing_summary(snapshot):
    """Aggregate only recorded call durations, never infer stage durations."""
    groups = defaultdict(lambda: {"calls": 0, "seconds": 0.0})
    for record in snapshot.get("call_timings") or []:
        if not isinstance(record, dict):
            continue
        try:
            value = float(record["elapsed_seconds"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(value) or value < 0:
            continue
        task = str(record.get("task", "unknown"))
        groups[task]["calls"] += 1
        groups[task]["seconds"] += value
    return [{"模型调用任务": _TASKS.get(task, task), "记录次数": value["calls"],
             "模型调用耗时（秒）": round(value["seconds"], 2)} for task, value in groups.items()]


def _seconds(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "未记录"
    return f"{value:.1f} 秒" if math.isfinite(value) and value >= 0 else "未记录"


def render_workflow_progress(snapshot, key):
    """Render actual saved progress inside any result panel or polling fragment."""
    st.markdown(_CSS, unsafe_allow_html=True)
    st.markdown("#### 本次分析流程")
    st.caption("这是同一研究流程的处理阶段。节点来自已保存任务记录；完成表示该步已处理，不代表全部内容已核实。")
    cards = []
    for index, node in enumerate(build_workflow_progress(snapshot), start=1):
        state = node["status"]
        cards.append(f'<article class="wb-flow-card" data-state="{state}">'
            f'<div class="wb-flow-card-head"><span class="wb-flow-number">{index:02}</span>'
            f'<span class="wb-flow-title">{escape(node["label"])}</span></div>'
            f'<span class="wb-flow-state">{_LABELS[state]}</span>'
            f'<p class="wb-flow-detail">{escape(node["detail"])}</p></article>')
    st.markdown('<section class="wb-flow" aria-label="本次真实处理流程">' + "".join(cards) + '</section>', unsafe_allow_html=True)
    calls = snapshot.get("model_new_attempts", "未记录")
    hits = snapshot.get("model_cache_hits", "未记录")
    st.markdown('<div class="wb-flow-stats">'
        f'<span>整体已记录耗时 <strong>{_seconds(snapshot.get("elapsed_seconds"))}</strong></span>'
        f'<span>本次模型尝试 <strong>{escape(str(calls))}</strong></span>'
        f'<span>缓存复用 <strong>{escape(str(hits))}</strong></span></div>', unsafe_allow_html=True)
    timings = model_timing_summary(snapshot)
    if timings:
        with st.expander("查看模型调用耗时"):
            st.dataframe(timings, hide_index=True, width="stretch", key=str(key) + "-call-timings")
            st.caption("仅汇总已有调用日志的耗时，可能包含失败调用；不是各流程节点耗时。缓存复用单独统计，没有虚构调用时长。")
