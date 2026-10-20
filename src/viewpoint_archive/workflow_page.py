"""Three scoped workflows over the existing archive and evidence engines."""
from __future__ import annotations

import dataclasses
import uuid
from datetime import date, timedelta
from pathlib import Path

import streamlit as st

from .domain import DocumentMeta
from .evidence_display import (
    display_term,
    format_calculation,
    format_claim,
    format_document,
    format_evidence,
    format_formula,
    format_source_value,
    with_source_documents,
)
from .workflow_state import DraftStore, company_key, scope_key

MODES = {"financial": "财报分析", "research": "研报分析", "comprehensive": "综合分析"}
FINANCIAL_COMPARISONS = {
    "auto": "自动推荐：最新且最近的同类财报",
    "same_annual": "年报—年报：比较完整年度",
    "same_interim": "季报／半年报—同口径同期报告",
    "annual_interim": "年报—当年季报：综合经营分析",
}
TERMINAL = {"complete", "completed", "partial", "cancelled", "failed", "interrupted", "blocked"}
STATUS = {"queued": "等待处理", "running": "正在分析", "completed": "已完成", "complete": "已完成",
          "partial": "部分完成", "cancelled": "已取消", "failed": "失败", "interrupted": "服务中断",
          "blocked": "受阻", "saved": "原件已保存", "parsing": "解析中", "ready": "可用", "saving": "保存中"}


def _dict(value):
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def _aliases(company):
    return {str(company.get(k, "")).strip() for k in ("name", "short_name", "code")} - {""}


def _matches(name, company):
    return str(name).strip() in _aliases(company)


def _company_label(company):
    name = company.get("name") or company.get("short_name") or "未选择公司"
    return f"{name} · {company.get('code') or '代码待匹配'} · {company.get('exchange') or '交易所待匹配'}"


def _library(archive):
    from .materials import MaterialLibrary
    with archive._guard:
        if not hasattr(archive, "_materials"):
            archive._materials = MaterialLibrary(archive)
        return archive._materials


def _document_choices(archive):
    method = getattr(archive, "document_summaries", None)
    return method() if method is not None else archive.documents()


def _task_documents(archive, snapshot):
    spec = snapshot.get("analysis_spec") or {}
    identifiers = list(dict.fromkeys([*snapshot.get("source_ids", []),
        *spec.get("financial_document_ids", []), *spec.get("report_document_ids", []),
        *(row.get("document_id") for row in (snapshot.get("financial_result") or {}).get("reports", [])),
        *spec.get("supporting_document_ids", []), snapshot.get("old_document_id"), snapshot.get("new_document_id")]))
    identifiers = [identifier for identifier in identifiers if identifier]
    # The optional-ids API is available on the real archives. Keep lightweight
    # extensions and test adapters with the former zero-argument API compatible.
    import inspect
    method = archive.documents
    if "ids" in inspect.signature(method).parameters:
        return {doc.id: doc for doc in method(ids=identifiers)}
    return {doc.id: doc for doc in method() if not identifiers or doc.id in identifiers}


def _company_picker(archive, store):
    from .company_sources import CompanyDirectory
    global_draft = store.read("global")
    saved = global_draft.get("company")
    rows = list(global_draft.get("company_candidates") or [])
    if saved:
        rows.insert(0, saved)
    for document in _document_choices(archive):
        if not any(_matches(document.meta.company, row) for row in rows):
            rows.append({"name": document.meta.company, "short_name": document.meta.company,
                         "code": "", "exchange": "", "verified": False})
    with st.form("company-search", border=False):
        query = st.text_input("搜索目标公司", placeholder="输入 A 股公司全称、简称或股票代码",
                              value=global_draft.get("query", ""))
        search = st.form_submit_button("搜索公司")
    if search:
        with st.spinner("正在查询公司名称与交易所…"):
            try:
                result = CompanyDirectory(archive.root / "online-cache").search(query)
                found = [_dict(c) for c in result.companies]
                for warning in result.warnings:
                    st.warning(warning)
                if found:
                    rows = found + rows
                    store.save("global", query=query, company_candidates=found, company=found[0],
                               company_confirmation_required=len(found) > 1,
                               company_search_unresolved=False,
                               confirmed_company_key=company_key(found[0]) if len(found) == 1 else None)
                    saved = found[0]
                    st.session_state.pop("workflow-company", None)
                else:
                    store.save("global", query=query, company_search_unresolved=True)
                    st.info("没有找到匹配的 A 股公司。可以继续使用已有公司资料，或检查代码与名称。")
            except Exception as exc:
                store.save("global", query=query, company_search_unresolved=True)
                st.warning(f"公司目录暂时不可用：{exc}。已有本地公司仍可选择。")
    choices = {}
    for row in rows:
        choices.setdefault(company_key(row), row)
    if not choices:
        st.info("先搜索目标公司，再选择资料。")
        return None
    options = list(choices)
    selected = company_key(saved) if saved else options[0]
    if st.session_state.get("workflow-company") not in options:
        st.session_state["workflow-company"] = selected if selected in options else options[0]
    selected = st.selectbox("目标公司（名称与交易所）", options,
                            format_func=lambda key: _company_label(choices[key]), key="workflow-company")
    company = choices[selected]
    store.save("global", company=company)
    latest = store.read("global")
    if latest.get("company_search_unresolved") or (latest.get("company_confirmation_required") and latest.get("confirmed_company_key") != selected):
        st.warning("这次搜索尚未匹配到公司，上方仍保留此前选择。请重新搜索，或明确确认继续分析当前公司。"
                   if latest.get("company_search_unresolved") else
                   "搜索匹配到多家公司。请核对上方公司全称、股票代码和交易所，再确认目标，避免取错资料。")
        if st.button("确认以上目标公司", key="workflow-confirm-company"):
            store.save("global", confirmed_company_key=selected, company_search_unresolved=False)
            st.rerun()
    if company.get("verified") is False:
        st.caption("当前已匹配公司代码，但公司全称尚未核验。请重新搜索核验后使用一键联网分析。"
                   if company.get("source_url") else "当前公司身份来自本地资料，尚未取得官方目录核验。")
    if not company.get("code"):
        st.caption("当前使用资料库中的公司名称；联网找资料前，请搜索并选择带股票代码的匹配项。")
    return company


def _company_selection_confirmed(company, store):
    draft = store.read("global")
    return not draft.get("company_search_unresolved") and (
        not draft.get("company_confirmation_required") or draft.get("confirmed_company_key") == company_key(company))


def _online_company_ready(company, store):
    identity = bool(company.get("code") and company.get("exchange") and company.get("verified") is not False)
    return identity and _company_selection_confirmed(company, store)


def _automatic_material_progress(archive, company, mode, store, key):
    """Poll only durable job records; rendering never starts network work."""
    from .online_analysis import get_online_analysis_manager

    try:
        manager = get_online_analysis_manager(archive, _library(archive))
        jobs = manager.jobs(company=company, mode=mode)
    except Exception as exc:
        st.warning(f"联网任务记录暂时无法读取：{exc}。仍可自主上传或手动选择资料。")
        return
    if not jobs:
        return
    by_id = {row["id"]: row for row in jobs}
    draft = store.read(key)
    widget = key + "-online-job"
    if st.session_state.get(widget) not in by_id:
        st.session_state[widget] = draft.get("selected_online_job") if draft.get("selected_online_job") in by_id else jobs[0]["id"]

    def label(identifier):
        row = by_id[identifier]
        status = "已转入分析" if row.get("status") == "completed" else STATUS.get(row.get("status"), "处理中")
        return f"{str(row.get('created_at') or '')[:16].replace('T', ' ')} · {status} · {identifier[:8]}"

    selected = st.selectbox("本公司、本模式的联网取材记录", list(by_id), format_func=label, key=widget)
    store.save(key, selected_online_job=selected)
    try:
        job = manager.get(selected)
    except Exception as exc:
        st.warning(f"这份联网取材记录暂时无法读取：{exc}。可刷新后重试。")
        return
    if not job:
        st.warning("这份联网取材记录暂时无法读取，可刷新后重试。")
        return
    active = job.get("status") not in TERMINAL
    if st.session_state.get(key + "-online-polling", False) != active:
        st.session_state[key + "-online-polling"] = active
        st.rerun()
    stage = str(job.get("stage") or "等待联网取材")
    if active:
        st.info(stage + "。可切换页面或公司，任务在后台继续；刷新后仍可恢复。")
    elif job.get("status") == "completed":
        st.success("原文取材与解析已完成，已转入" + MODES[mode] + "。这表示分析任务已创建，结论以该任务结果为准。")
    elif job.get("status") == "cancelled":
        st.info("本次联网取材已取消。已保存的原件和此前分析记录继续保留。")
    else:
        st.warning("本次联网取材未完整完成：" + str(job.get("error") or stage))
    for warning in dict.fromkeys([*(job.get("warnings") or []), *(job.get("gaps") or [])]):
        st.warning(str(warning))
    material_rows = []
    material_status = {"downloaded": "原文已下载", "parsing": "正在解析", "ready": "已入库", "rejected": "核验未通过", "failed": "未完成"}
    for material in job.get("materials") or []:
        candidate = material.get("candidate") or {}
        material_rows.append({"资料": candidate.get("title") or "所选原文", "发布机构": candidate.get("institution") or "原文待核",
            "原文公开日期": (material.get("metadata") or {}).get("published_at") or "原文待核",
            "目录日期": candidate.get("published_at") or "日期未明", "来源": candidate.get("source_name") or "公开来源",
            "状态": material_status.get(material.get("status"), "处理中"), "说明": material.get("message") or ""})
    if material_rows:
        st.dataframe(material_rows, hide_index=True, width="stretch")
    with st.expander("查看本次取材过程与来源"):
        for event in (job.get("events") or [])[-20:]:
            st.write(str(event.get("message") or event.get("stage") or "已记录处理进度"))
        for material in job.get("materials") or []:
            candidate = material.get("candidate") or {}
            if candidate.get("source_url"):
                st.link_button("查看来源 · " + str(candidate.get("title") or "原文"), candidate["source_url"])
    run_id = job.get("analysis_run_id")
    if run_id:
        if draft.get("auto_open_online_job") == selected and _company_selection_confirmed(company, store):
            store.save(key, auto_open_online_job=None)
            st.session_state["workflow-next-run"] = run_id
            st.rerun()
        if st.button("查看本次结果与复核", key=key + "-online-result"):
            st.session_state["workflow-next-run"] = run_id
            st.rerun()
    left, right = st.columns(2)
    if left.button("取消本次联网取材", disabled=not active, key=key + "-online-cancel"):
        manager.cancel(selected)
        store.save(key, auto_open_online_job=None)
        st.rerun()
    if right.button("重试本次联网取材", disabled=job.get("status") not in {"failed", "cancelled", "interrupted", "blocked"}, key=key + "-online-retry"):
        try:
            new_id = manager.retry(selected)
            store.save(key, selected_online_job=new_id, auto_open_online_job=new_id)
            st.session_state.pop(widget, None)
            st.rerun()
        except Exception as exc:
            st.error(f"本次取材暂不能重试：{exc}")
    if st.button("刷新联网进度", key=key + "-online-refresh"):
        st.rerun()


def _material_preferences(draft):
    return {field: draft.get(field) for field in (
        "material_start", "material_end", "financial_comparison_type")}


def _material_range_issues(draft, cutoff):
    start, end = draft.get("material_start"), draft.get("material_end")
    issues = []
    if start and end and start > end:
        issues.append("材料公开日期的开始晚于结束，请调整后再开始分析。")
    if end and end > cutoff.isoformat():
        issues.append("材料公开日期结束日不能晚于本次分析截止日，请调整范围或截止日。")
    return issues


def _analysis_preferences(company, mode, store, key, cutoff):
    draft = store.read(key)
    enabled = st.checkbox("限定本次材料的公开日期范围", value=bool(draft.get("material_start") or draft.get("material_end")),
                          key=key + "-material-range")
    start, end = None, None
    if enabled:
        left, right = st.columns(2)
        default_start = cutoff - timedelta(days=365 if mode == "research" else 1096)
        start = left.date_input("材料公开日期从", value=date.fromisoformat(draft.get("material_start") or default_start.isoformat()),
                               key=key + "-material-start")
        end = right.date_input("材料公开日期至", value=date.fromisoformat(draft.get("material_end") or cutoff.isoformat()),
                              key=key + "-material-end")
        st.caption("此处限定材料的公开日期，不是报表所属会计期间；本地选材、联网取材和参考资料使用同一范围。")
    comparison = draft.get("financial_comparison_type", "auto")
    if mode != "research":
        comparison = st.selectbox("财报对比类型", list(FINANCIAL_COMPARISONS),
            index=list(FINANCIAL_COMPARISONS).index(comparison) if comparison in FINANCIAL_COMPARISONS else 0,
            format_func=FINANCIAL_COMPARISONS.get, key=key + "-financial-comparison-type")
        if comparison == "same_interim":
            st.caption("优先比较相同累计期间，例如一季报与上年一季报、半年报与上年半年报、前三季度与上年前三季度；不将累计额当作单季额。")
        elif comparison == "annual_interim":
            st.info("年报与当年季报属于综合经营分析：结合年度基准、同比和可推导的单季变化观察今年经营。完整季节性判断需要多年的同口径季度证据；缺少季度时保留缺口，不直接拿年度收入和季度收入比较增长率。")
    preferences = {"material_start": start.isoformat() if start else None,
                   "material_end": end.isoformat() if end else None,
                   "financial_comparison_type": comparison}
    store.save(key, **preferences)
    for issue in _material_range_issues(preferences, cutoff):
        st.warning(issue)
    if mode == "financial" and comparison == "annual_interim":
        st.caption("点击下面的按钮，将本次公司、时间范围与已选资料带入综合分析。已有历史结果继续保留。")
        if st.button("按综合经营分析继续", key=key + "-continue-operating"):
            target = scope_key("comprehensive", company)
            current = store.read(key)
            transferred = {field: current[field] for field in (
                "financial_ids", "report_ids", "supporting_ids", "cutoff", "material_start", "material_end",
                "financial_comparison_type") if field in current}
            store.save(target, **transferred, panel="新建分析", online_report_count=0, auto_open_online_job=None)
            store.save("global", mode="comprehensive")
            for suffix in ("-panel", "-material-range", "-material-start", "-material-end", "-financial-comparison-type",
                           "-financial_ids", "-report_ids", "-supporting", "-online-report-count"):
                st.session_state.pop(target + suffix, None)
            st.session_state["workflow-next-mode"] = "comprehensive"
            st.rerun()


def _automatic_materials(archive, company, mode, store, key, cutoff):
    """Explicit one-click consent, bounded selection, and durable background progress."""
    from .online_analysis import get_online_analysis_manager

    draft = store.read(key)
    with st.container(border=True, key=key + "-automatic-materials"):
        st.markdown("**陌生公司也可直接开始：联网获取原文并分析**")
        st.caption("财报从巨潮官方披露获取；研报通过东方财富公开渠道寻找全文，区分转载平台与原始券商，分别核验公司、发布机构与日期。摘要不会冒充全文。")
        st.caption("未限定时间时，检索截止日前近三年财报、近十二个月研报；限定后，本次取材遵守所选公开日期范围。优先选择最新且最近的同类完整报告，摘要不会替代全文。历史证据仍受每篇研报的公开日约束。")
        left, right = st.columns(2)
        financial_count, report_count = 2, 2
        operating = draft.get("financial_comparison_type") == "annual_interim"
        if mode != "research":
            financial_options = [2] if operating else [1, 2]
            selected_count = draft.get("online_financial_count", 2)
            financial_count = left.selectbox("自动获取财报数量", financial_options,
                index=financial_options.index(selected_count) if selected_count in financial_options else len(financial_options) - 1,
                format_func=lambda value: "1 份：主财报" if value == 1 else "2 份：主财报与可比财报", key=key + "-online-financial-count")
        if mode != "financial":
            count_options = [0, 1, 2, 3, 4, 5, 6] if operating and mode == "comprehensive" else [1, 2, 3, 4, 5, 6]
            default_count = 0 if operating and mode == "comprehensive" else 2
            report_count = right.selectbox("自动获取研报数量", count_options,
                index=count_options.index(draft.get("online_report_count", default_count)) if draft.get("online_report_count", default_count) in count_options else count_options.index(default_count),
                format_func=lambda value: "0 份：仅做财报综合经营分析" if value == 0 else f"{value} 份" + ("：单篇解读" if value == 1 else "：比较观点与机构意见"),
                key=key + "-online-report-count")
        identity_ready = _online_company_ready(company, store)
        ready = identity_ready and not _material_range_issues(draft, cutoff) and not (operating and mode == "financial")
        if not identity_ready:
            st.info("先搜索并选定带股票代码和交易所的公司；匹配多家公司时，请先确认准确目标。")
        if st.button("一键联网取材并开始" + MODES[mode], type="primary", disabled=not ready,
                     key=key + "-online-auto-start", width="stretch"):
            spec = {"mode": mode, "company": company, "cutoff": cutoff.isoformat(),
                    "financial_count": financial_count, "report_count": report_count,
                    **_material_preferences(draft)}
            request_id = draft.get("pending_online_request") if draft.get("pending_online_spec") == spec else None
            request_id = request_id or uuid.uuid4().hex
            store.save(key, pending_online_request=request_id, pending_online_spec=spec, online_financial_count=financial_count,
                       online_report_count=report_count, cutoff=cutoff.isoformat())
            try:
                manager = get_online_analysis_manager(archive, _library(archive))
                job_id = manager.submit({"request_id": request_id, **spec})
                store.save(key, selected_online_job=job_id, auto_open_online_job=job_id, pending_online_request=None)
                st.session_state.pop(key + "-online-job", None)
                st.rerun()
            except Exception as exc:
                st.error(f"联网取材任务未能登记：{exc}。可重试同一次请求，尚未启动重复分析。")
        interval = "2s" if st.session_state.get(key + "-online-polling", False) else None
        st.fragment(run_every=interval)(_automatic_material_progress)(archive, company, mode, store, key)


def _material_rows(archive, company):
    return [d for d in _document_choices(archive) if _matches(d.meta.company, company)]


def _uploads(archive, company, key):
    from .limits import MAX_BATCH_BYTES, MAX_FILE_BYTES, MAX_FILES
    files = st.file_uploader("自主导入财报、研报或其他资料", type=["pdf", "docx", "xlsx", "csv", "txt"],
                             accept_multiple_files=True, key=key + "-upload")
    st.caption("PDF / DOCX / XLSX / CSV / TXT；DOC、XLS 请先转换。单份 200 MB，每批 1 GB，最多 20 份；PDF 最多 1200 页。")
    if not files:
        return
    total = sum(f.size for f in files)
    st.caption(f"本批 {len(files)} 份，共 {total / 1024 / 1024:.1f} MB。原件先保存，随后逐份解析。")
    valid = len(files) <= MAX_FILES and total <= MAX_BATCH_BYTES and all(f.size <= MAX_FILE_BYTES for f in files)
    if not valid:
        st.error("本批超过容量或数量上限，请减少文件后重新提交。")
        return
    entries = []
    with st.form(key + "-upload-metadata"):
        st.caption("逐份填写资料类型和公开日期。日期依据将随原件保留；填入日期不会自动成为已核实披露日。")
        for number, file in enumerate(files):
            st.markdown("**" + file.name + "**")
            left, right = st.columns(2)
            kind = left.selectbox("资料类型", ["财报／公告／其他证据", "券商研报"], key=f"{key}-kind-{number}-{file.name}")
            published = right.date_input("公开日期", value=date.today(), key=f"{key}-date-{number}-{file.name}")
            institution = st.text_input("原始发布机构", value=company.get("name", "") if kind != "券商研报" else "",
                                        key=f"{key}-issuer-{number}-{file.name}")
            basis = st.text_input("日期依据", placeholder="例如：原文封面日期、官方公告发布日期",
                                  key=f"{key}-basis-{number}-{file.name}")
            entries.append({"name": file.name, "stream": file, "metadata": DocumentMeta(
                company=company.get("short_name") or company["name"], institution=institution, title=file.name,
                kind="report" if kind == "券商研报" else "disclosure", published_at=published,
                date_note=basis or "用户填入日期，尚未独立核实")})
        submitted = st.form_submit_button("保存原件并排队解析")
    if submitted:
        try:
            for file in files:
                file.seek(0)
            jobs = _library(archive).enqueue_batch(entries)
            st.success(f"已保存并登记 {len(jobs)} 份资料。解析结果将在资料库中显示。")
        except Exception as exc:
            st.error(f"资料未能全部进入解析队列：{exc}")


def _online(archive, company, mode, key):
    from .company_sources import MaterialDiscovery, candidate_from_url, download_candidate
    store = DraftStore(archive)
    draft = store.read(key)
    selection_confirmed = _company_selection_confirmed(company, store)
    if not company.get("code"):
        st.info("先在上方搜索并选定有股票代码的公司，即可查找网上资料。")
        return
    left, right = st.columns(2)
    kind_label = left.selectbox("网上资料类型", ["财报与公告", "券商研报"],
                                index=1 if mode == "research" else 0, key=key + "-online-kind")
    kind = "report" if kind_label == "券商研报" else "disclosure"
    today = date.today()
    cutoff = date.fromisoformat(draft.get("cutoff") or today.isoformat())
    if draft.get("material_start") and draft.get("material_end"):
        start, end = date.fromisoformat(draft["material_start"]), date.fromisoformat(draft["material_end"])
        st.caption(f"本次联网查找沿用所选公开日期范围：{start} 至 {end}。")
    else:
        start = left.date_input("发布日期从", value=cutoff - timedelta(days=365 if kind == "report" else 365 * 3),
                               key=key + "-online-start-" + kind)
        end = right.date_input("发布日期至", value=min(cutoff, today), key=key + "-online-end-" + kind)
    range_ready = start <= end <= cutoff and not _material_range_issues(draft, cutoff)
    if not range_ready:
        st.warning("请将公开资料检索日期调整为有效范围，且不晚于本次分析截止日。")
    if st.button("查找公开资料", disabled=not selection_confirmed or not range_ready, key=key + "-search-online"):
        try:
            with st.spinner("正在查找公开原文候选…"):
                result = MaterialDiscovery(archive.root / "online-cache").search(
                    company, kind=kind, start_date=start, end_date=end)
            st.session_state[key + "-candidates"] = [_dict(c) for c in result.candidates]
            st.session_state[key + "-source-warnings"] = result.warnings
            store.save(key, online_candidates=st.session_state[key + "-candidates"], source_warnings=result.warnings)
        except Exception as exc:
            st.session_state[key + "-source-warnings"] = [f"联网查询未完成：{exc}"]
    with st.expander("补充官方或公开渠道原文网址"):
        with st.form(key + "-url-form"):
            url = st.text_input("财报、公告或研报原文网址", key=key + "-url")
            title = st.text_input("资料标题", key=key + "-url-title")
            issued = st.date_input("原文公开日期", value=today, key=key + "-url-date")
            issuer = st.text_input("原始发布机构", key=key + "-url-issuer")
            if st.form_submit_button("加入候选资料", disabled=not selection_confirmed):
                try:
                    candidate = _dict(candidate_from_url(company, url, kind=kind, title=title,
                                                         published_at=issued, institution=issuer))
                    existing = st.session_state.get(key + "-candidates", draft.get("online_candidates", []))
                    existing = [c for c in existing if c["id"] != candidate["id"]] + [candidate]
                    st.session_state[key + "-candidates"] = existing
                    store.save(key, online_candidates=existing)
                except Exception as exc:
                    st.error(f"网址暂不能使用：{exc}")
    for warning in st.session_state.get(key + "-source-warnings", draft.get("source_warnings", [])):
        st.warning(warning)
    candidates = st.session_state.get(key + "-candidates", draft.get("online_candidates", []))
    if not candidates:
        return
    st.caption("网上候选与本地资料在下方共用资料表中合并展示。")
    by_id = {c["id"]: c for c in candidates}
    if key + "-download-choices" not in st.session_state:
        st.session_state[key + "-download-choices"] = [i for i in draft.get("download_choices", []) if i in by_id]
    else:
        st.session_state[key + "-download-choices"] = [i for i in st.session_state[key + "-download-choices"] if i in by_id]
    chosen = st.multiselect("选定网上候选后下载到共用资料库", list(by_id),
                            format_func=lambda k: f"{by_id[k].get('published_at', '')} · {by_id[k].get('institution', '')} · {by_id[k]['title']}",
                            key=key + "-download-choices")
    store.save(key, download_choices=chosen)
    outside = [identifier for identifier in chosen if not by_id[identifier].get("published_at") or not (
        (not draft.get("material_start") or by_id[identifier]["published_at"] >= draft["material_start"]) and
        by_id[identifier]["published_at"] <= (draft.get("material_end") or cutoff.isoformat()))]
    if outside:
        st.warning("所选网上资料有公开日期未明或超出本次范围的项目。选择仍保留，请取消这些项目或调整范围后再下载。")
    st.caption("追踪观点变化可选同一券商的连续研报；比较机构意见可选不同券商的报告。转载平台与原始发布机构分别记录，正文分析使用完整原文。")
    if st.button("下载选定资料并解析", disabled=not chosen or not selection_confirmed or bool(outside) or not range_ready, key=key + "-download"):
        if len(chosen) > 20:
            st.error("单批最多 20 份，请减少选择。")
            return
        paths = []
        try:
            from .limits import MAX_BATCH_BYTES
            size = 0
            for identifier in chosen:
                with st.spinner("正在获取原文：" + by_id[identifier]["title"]):
                    downloaded = download_candidate(by_id[identifier], archive.root / "downloads", cache_dir=archive.root / "online-cache")
                paths.append(downloaded)
                size += downloaded.path.stat().st_size
                if size > MAX_BATCH_BYTES:
                    raise ValueError("选定下载资料合计超过 1 GB，请分批选择；已获取原件仍保留。")
            entries = [{"name": downloaded.path.name, "path": downloaded.path,
                        "metadata": downloaded.metadata, "provenance": downloaded.provenance} for downloaded in paths]
            _library(archive).enqueue_batch(entries)
            for identifier in chosen:
                by_id[identifier]["downloaded"] = True
            store.save(key, online_candidates=list(by_id.values()))
            st.success("所选原件已保存，正在逐份解析。解析完成后可在下方选材。")
        except Exception as exc:
            st.error(f"本批下载未完成：{exc}。可以重试或自主上传原件，摘要不会替代全文。")


def _queue(archive, company, key):
    jobs = [_dict(j) for j in _library(archive).jobs()]
    jobs = [j for j in jobs if _matches((j.get("metadata") or {}).get("company", j.get("company", "")), company)]
    if not jobs:
        return
    st.markdown("**资料保存与解析状态**")
    st.dataframe([{"文件": j.get("name", j.get("filename", "")), "状态": STATUS.get(j.get("status"), j.get("status")),
                   "说明": j.get("error") or j.get("message") or "",
                   "任务": j.get("id", "")[:8]} for j in jobs], hide_index=True, width="stretch")
    for job in jobs:
        if job.get("gaps"):
            with st.expander(job.get("name", "资料") + " · 解析缺口"):
                for gap in job["gaps"]:
                    st.write(gap)
    pending = [j for j in jobs if j.get("status") in {"queued", "running", "saved", "parsing", "failed", "cancelled", "interrupted"}]
    if pending:
        by_id = {j["id"]: j for j in pending}
        selected = st.selectbox("资料队列任务", list(by_id),
                                format_func=lambda k: by_id[k].get("name", k) + " · " + STATUS.get(by_id[k]["status"], by_id[k]["status"]),
                                key=key + "-queue-selected")
        left, right = st.columns(2)
        if left.button("取消所选解析", key=key + "-queue-cancel", disabled=by_id[selected]["status"] in TERMINAL):
            _library(archive).cancel(selected)
            st.rerun()
        if right.button("重试失败或取消的解析", key=key + "-queue-retry", disabled=by_id[selected]["status"] not in TERMINAL):
            _library(archive).retry(selected)
            st.rerun()
    if st.button("刷新资料状态", key=key + "-refresh-library"):
        st.rerun()


def _select_documents(archive, company, mode, store, key, cutoff=None):
    from .material_selection import declared_period, recommend_document_ids

    docs = _material_rows(archive, company)
    draft = store.read(key)
    if cutoff is None:
        cutoff = st.date_input("本次分析截止日", value=date.fromisoformat(draft.get("cutoff", date.today().isoformat())), key=key + "-cutoff")
    st.caption("研报观点的证据另外受该篇报告公开日约束；后来的财报不会用于证明此前研报已经知道的事实。")
    labels = {d.id: f"{d.meta.published_at or '日期未明'} · {d.meta.institution} · {d.meta.title}" for d in docs}
    period_labels = {}
    for document in docs:
        period = declared_period(document)
        period_labels[document.id] = (f"{period[0]}年" + {"FY": "年报", "Q1": "第一季度", "H1": "上半年", "Q3": "前三季度"}[period[1]]) if period else "见原文"
    online = st.session_state.get(key + "-candidates", draft.get("online_candidates", []))
    if docs or online:
        local_rows = [{"标题": d.meta.title, "类型": "研报" if d.meta.kind == "report" else "财报／公告／证据", "期间": period_labels[d.id],
                       "发布日期": str(d.meta.published_at or "未明"), "来源": d.meta.source_url or "本地原件",
                       "已下载": "是", "日期依据": d.meta.date_note, "核验状态": "日期冲突" if d.meta.date_conflict else "可选，分析时核对原文"}
                      for d in docs]
        source_urls = {d.meta.source_url for d in docs if d.meta.source_url}
        online_rows = [{"标题": c["title"], "类型": "研报" if c["kind"] == "report" else "财报／公告", "期间": c.get("period", ""),
                        "发布日期": c.get("published_at", ""), "来源": c.get("source_name", ""),
                        "已下载": "是" if c.get("downloaded") else "否", "日期依据": c.get("date_basis", ""),
                        "核验状态": c.get("verification", "原文待核")} for c in online if c.get("source_url") not in source_urls]
        st.dataframe(local_rows + online_rows, hide_index=True, width="stretch")
    eligible = [d for d in docs if d.meta.published_at and d.meta.published_at <= cutoff and not d.meta.date_conflict
                and (not draft.get("material_start") or d.meta.published_at.isoformat() >= draft["material_start"])
                and (not draft.get("material_end") or d.meta.published_at.isoformat() <= draft["material_end"])]
    eligible_ids = {d.id for d in eligible}
    known_ids = {d.id for d in docs}
    comparison_type = draft.get("financial_comparison_type") or "auto"
    financial_ids, report_ids = [], []
    for kind, field, label, visible, maximum in (
        ("disclosure", "financial_ids", "选定主财报及可选对比财报（顺序为主、对比）", mode != "research", 2),
        ("report", "report_ids", "选定研报（最多六份，可选择不同机构）", mode != "financial", 6),
    ):
        if not visible:
            continue
        options = [d.id for d in eligible if d.meta.kind == kind]
        widget = key + "-" + field
        if widget not in st.session_state:
            st.session_state[widget] = [i for i in draft.get(field, []) if i in known_ids]
        else:
            st.session_state[widget] = [i for i in st.session_state[widget] if i in known_ids]
        options += [i for i in st.session_state[widget] if i not in options]
        recommended = recommend_document_ids(eligible, comparison_type=comparison_type,
            count=2, kind=kind)
        if recommended:
            st.caption(("财报推荐：" if kind == "disclosure" else "研报推荐：") + "；".join(labels.get(i, i) for i in recommended)
                       + "。推荐只作选材建议，不会自动替换你的选择。")
            if len(recommended) < 2:
                st.caption("范围内尚不足两份符合偏好的完整资料；保留实际可用材料，不用不同累计期间凑成同比比较。" if kind == "disclosure"
                           else "范围内可用研报不足两份，单篇分析不会制造前后变化。")
        if st.button("采用财报推荐资料" if kind == "disclosure" else "采用研报推荐资料",
                     key=key + "-recommend-" + field, disabled=not recommended):
            st.session_state[widget] = recommended
        values = st.multiselect(label, options, format_func=lambda identifier: labels.get(identifier, identifier) + (
            "〔范围外或日期待核〕" if identifier not in eligible_ids else ""), key=widget, max_selections=maximum)
        if field == "financial_ids":
            financial_ids = values
        else:
            report_ids = sorted(values, key=lambda i: next(d.meta.published_at or date.min for d in docs if d.id == i))
    if report_ids:
        reports = [next(document for document in docs if document.id == identifier) for identifier in report_ids]
        pair = len(reports) == 2 and len({document.meta.institution for document in reports}) == 1 and (
            reports[0].meta.published_at != reports[1].meta.published_at)
        if len(reports) > 1 and not pair:
            limit = min(24, max(8, len(reports) * 4))
            st.info(f"本次按多篇研报综合分析：先分别读取，再归纳共同认识、原文分歧及口径差异。"
                    f"最多{limit}次模型尝试（含失败和后续局部纠正），不会用多数意见替代事实核验。")
        elif pair:
            st.caption("本次按同机构前后两篇比较，继续保留已确认变化、可能变化和未变化对照。")
    main_ids = set(financial_ids + report_ids)
    supporting = [d.id for d in eligible if d.id not in main_ids and d.meta.kind == "disclosure"]
    extra_key = key + "-supporting"
    if extra_key not in st.session_state:
        st.session_state[extra_key] = [i for i in draft.get("supporting_ids", []) if i in known_ids and i not in main_ids]
    else:
        st.session_state[extra_key] = [i for i in st.session_state[extra_key] if i in known_ids and i not in main_ids]
    supporting += [i for i in st.session_state[extra_key] if i not in supporting]
    extra = st.multiselect("其他参考资料（可选，最多十二份）", supporting, format_func=lambda identifier: labels.get(identifier, identifier) + (
        "〔范围外或日期待核〕" if identifier not in eligible_ids else ""), key=extra_key, max_selections=12)
    store.save(key, financial_ids=financial_ids, report_ids=report_ids, supporting_ids=extra, cutoff=cutoff.isoformat())
    operating = comparison_type == "annual_interim"
    ready = bool(financial_ids) if mode == "financial" else bool(report_ids) if mode == "research" else bool(financial_ids and (report_ids or operating))
    outside = [i for i in [*financial_ids, *report_ids, *extra] if i not in eligible_ids]
    if outside:
        st.warning("已选材料中有公开日期超出本次范围、日期未明或存在日期冲突的项目。原选择已保留；请移除这些项目或放宽日期范围后再开始。")
    if operating and mode == "financial":
        ready = False
    if mode == "comprehensive" and operating:
        st.caption("本次为年报与当年季报的综合经营分析，研报可以不选；可增加历年季度参考资料支持季节性判断。")
    ready = ready and not outside and not _material_range_issues(draft, cutoff)
    if not docs:
        st.info("该公司尚无已解析的资料。可从上方上传，或联网选定原文。")
    if st.button("开始" + MODES[mode], type="primary", disabled=not ready or not _company_selection_confirmed(company, store), key=key + "-start"):
        request = store.read(key).get("pending_request") or uuid.uuid4().hex
        store.save(key, pending_request=request)
        try:
            run_id = archive.submit_analysis({"mode": mode, "company": company, "cutoff": cutoff.isoformat(),
                "financial_document_ids": financial_ids, "report_document_ids": report_ids,
                "supporting_document_ids": extra, "request_id": request, **_material_preferences(draft)})
            store.save(key, selected_run=run_id, panel="结果与复核", pending_request=None)
            st.session_state.pop(key + "-panel", None)
            st.rerun()
        except Exception as exc:
            store.save(key, pending_request=None)
            st.error(f"分析未能开始：{exc}")


def _reading_receipt_summary(report):
    reading = report.get("reading") or {}
    if reading:
        labels = {"pages": "读取页／原文单元", "source_glyphs": "原文字符", "assigned_glyphs": "已保留字符",
                  "unassigned_glyphs": "未分配字符", "duplicate_assignments": "重复分配字符"}
        st.caption("阅读记录：" + "；".join(f"{label} {reading[name]}" for name, label in labels.items() if reading.get(name) is not None))
        for name, label in (("review_pages", "阅读待复核位置"), ("ocr_pages", "扫描／图片待识别位置"),
                            ("numeric_boundary_pages", "数字边界待核位置"), ("column_pages", "分栏待核位置")):
            if reading.get(name):
                st.caption(label + "：" + "、".join(map(str, reading[name])))
        st.caption("字符保留情况不代表金额、单位和会计口径均已核实。")
    receipt = report.get("receipt") or {}
    if receipt:
        outcome = receipt.get("outcome") or {}
        if isinstance(outcome, dict) and outcome.get("detail"):
            st.caption("核对回执：" + str(outcome["detail"]))
        selection = receipt.get("selection") or {}
        if selection.get("company"):
            st.caption("核对对象：" + str(selection["company"]) + "；历史截止日：" + str(selection.get("cutoff") or "未记录"))
        if receipt.get("human_confirmation") == "pending":
            st.caption("回执中的人工复核尚未完成；不影响分别查看已保存的原格和缺口。")
    if reading or receipt:
        st.caption("完整阅读回执和追溯记录保留在本次 JSON 证据包中。")


def _financial_results(result, key, documents=None, *, snapshot=None):
    context = with_source_documents(snapshot or {}, documents)
    period = result.get("period_analysis") or {}
    if period:
        st.markdown("**年度与季度经营观察**")
        st.caption(period.get("scope", ""))
        quarterly = period.get("quarterly_series", [])
        if quarterly:
            with st.expander("查看单季表现与计算依据"):
                st.dataframe([{"期间": f"{row['year']}年第{row['quarter']}季度", "指标": row["label"],
                    "金额（元）": row["amount_cny"], "取数方式": "同口径累计差分" if row.get("derived") else "原文单季数值",
                    "计算依据": row.get("formula", "原文列示金额")} for row in quarterly], hide_index=True, width="stretch")
        if period.get("gaps"):
            with st.expander("本次经营分析的资料覆盖与缺口"):
                for gap in period["gaps"]:
                    st.write(gap.get("angle", "分析角度") + "：" + gap.get("reason", ""))
                st.caption("补充同期间季报或完整年度材料后，可新建分析；原有历史结果继续保留。")
    conclusions = result.get("conclusions", [])
    labels = {"已确认变化": "confirmed_change", "可能变化／待核": "possible_change", "未变化对照": "unchanged"}
    counts = {label: sum(c.get("category", "possible_change") == value for c in conclusions) for label, value in labels.items()}
    category_key = key + "-financial-category"
    if category_key not in st.session_state:
        st.session_state[category_key] = next((label for label in labels if counts[label]), next(iter(labels)))
    st.caption(" · ".join(f"{label} {count} 条" for label, count in counts.items()))
    category = st.radio("财报结论分类", list(labels), horizontal=True, key=category_key)
    target = labels[category]
    selected = [c for c in conclusions if c.get("category", "possible_change") == target]
    for row in selected:
        with st.expander(row.get("title", "财报结论"), expanded=True):
            st.write(row.get("conclusion", ""))
            st.caption(row.get("business_meaning", ""))
            with st.expander("原值、计算依据与适用范围"):
                for value in row.get("values", row.get("source_values", [])):
                    st.text(format_source_value(value, context))
                for calculation in row.get("calculations", []):
                    st.text(format_calculation(calculation, context))
                if row.get("formula"):
                    st.caption("计算式：" + format_formula(row["formula"]))
                for limitation in row.get("limitations", []):
                    st.caption(str(limitation))
                if row.get("scope"):
                    st.caption(row["scope"])
                location = format_evidence(context, row)
                if location:
                    st.caption("出处：" + location)
    if not selected:
        st.info("本次没有该分类下的财报结论。请结合下面的分析维度与缺口查看。")
    for number, report in enumerate(result.get("reports", [])):
        panel = st.expander("财报阅读、财务指标、附注与原格 · " + format_document(report.get("document_id") or report.get("filing_id"), context),
            key=key + f"-financial-detail-{number}", on_change="rerun")
        if not panel.open:
            continue
        with panel:
            analysis = report.get("analysis") or {}
            for row in analysis.get("comparisons", []):
                value = row.get("result", {})
                st.write(value.get("conclusion", ""))
                st.caption(value.get("basis", ""))
            dimensions = report.get("dimensions") or analysis.get("dimensions") or {}
            for row in dimensions.get("dimensions", []):
                st.markdown("**" + row.get("name", "财务维度") + "**")
                st.write(row.get("conclusion", ""))
                st.caption(format_formula(row.get("formula", "")))
                for issue in row.get("gaps", []):
                    st.caption(issue)
            if report.get("notes"):
                from .financial_analysis_page import _notes_panel
                _notes_panel(report["notes"], key=key + "-" + report.get("document_id", "") + "-notes",
                             document=(documents or {}).get(report.get("document_id")))
            for issue in report.get("issues", []):
                st.warning(str(issue))
            _reading_receipt_summary(report)
    for issue in result.get("issues", []):
        st.warning(str(issue))


def _single_results(archive, snapshot, show_quote, show_chart_observation, *, documents=None, key_suffix=""):
    result = snapshot.get("single_report_result") or {}
    task_id = snapshot["id"]
    key = task_id + key_suffix
    documents = _task_documents(archive, snapshot) if documents is None else documents
    context = with_source_documents(snapshot, documents)
    labels = {"已核实事实": "verified_fact", "可能判断／待核": "possible_judgment"}
    counts = {label: sum(f.get("category", "possible_judgment") == value for f in result.get("findings", [])) for label, value in labels.items()}
    if key + "-single-category" not in st.session_state:
        st.session_state[key + "-single-category"] = next((label for label in labels if counts[label]), next(iter(labels)))
    st.caption(" · ".join(f"{label} {count} 条" for label, count in counts.items()))
    selected = st.radio("单篇研报结论分类", list(labels), horizontal=True, key=key + "-single-category")
    st.caption(result.get("scope", "单篇解读保留原文观点和证据状态，不制造前后变化。"))
    rows = [f for f in result.get("findings", []) if f.get("category", "possible_judgment") == labels[selected]]
    if not rows:
        st.info("本次没有该分类下的观点。")
    for finding in rows:
        point = finding.get("new") or finding.get("viewpoint") or finding
        with st.expander(point.get("topic", "原文观点"), expanded=True):
            if finding.get("category") == "verified_fact":
                from .result_editorial import verified_fact_statement

                st.write(verified_fact_statement(finding)["text"])
                with st.expander("研报原文与原因表述（未整段核实）"):
                    st.text(point.get("statement", finding.get("explanation", "")))
                    st.caption(point.get("rationale", ""))
            else:
                st.write(point.get("statement", finding.get("explanation", "")))
                st.caption(point.get("rationale", ""))
            if point.get("quote"):
                show_quote(point["quote"], documents, key_prefix=key + "-single-" + finding["id"])
            for check in finding.get("shared_fact_checks", finding.get("fact_checks", [])):
                st.write(check.get("conclusion", ""))
            with st.expander("证据状态及未决范围"):
                evidence = finding.get("evidence")
                if evidence:
                    st.text(format_claim(evidence))
                    location = format_evidence(context, evidence)
                    if location:
                        st.caption("出处：" + location)
                else:
                    st.caption("尚未登记独立的解释证据评价；上方保留原文观点和引句。")
                for gap in finding.get("evidence_gaps", []):
                    st.caption("待补依据：" + format_claim(gap))
            if snapshot.get("status") in TERMINAL and not getattr(archive, "read_only", False):
                correction = st.text_area("本条观点的具体纠正意见", key=key + "-single-correction-" + finding["id"])
                if st.button("纠正这条观点并另存修订", disabled=not correction.strip(), key=key + "-single-revise-" + finding["id"]):
                    try:
                        new_id = archive.fork(task_id, finding["id"], correction, uuid.uuid4().hex)
                        st.session_state["workflow-next-run"] = new_id
                        st.rerun()
                    except Exception as exc:
                        st.error(f"本条复核未能开始：{exc}")
    topics = result.get("important_topics") or {}
    if topics:
        panel = st.expander("分红、回购、盈利预测、评级与目标价等重要主题",
            key=key + "-single-topics", on_change="rerun")
        if panel.open:
            with panel:
                for topic, observations in topics.items():
                    st.markdown("**" + display_term(topic) + "**")
                    for number, row in enumerate(observations if isinstance(observations, list) else []):
                        if row.get("quote"):
                            show_quote(row["quote"], documents, key_prefix=key + "-topic-" + str(topic) + f"-{number}")
    review = snapshot.get("chart_review") or {}
    if review:
        from .research_layers_page import show_research_layers
        show_research_layers({"chart_review": review})
        panel = st.expander("图表原图与逐点核验", key=key + "-chart-details", on_change="rerun")
        if panel.open:
            with panel:
                for observation in review.get("observations", []):
                    show_chart_observation(archive, snapshot, observation, documents)


def _collection_results(archive, snapshot, callbacks, documents):
    collection = snapshot.get("research_collection_result") or {}
    reports = {row["document_id"]: row for row in collection.get("reports", [])}
    if not reports:
        st.info("本次尚无完成读取的研报材料，已保存的结果和缺口仍可查看。")
        return
    selected = st.selectbox("逐机构查看原文观点与核验", list(reports), key=snapshot["id"] + "-institution-report",
        format_func=lambda identifier: " · ".join(str(reports[identifier].get(field) or "未登记")
            for field in ("institution", "published_at", "title")))
    rows = [finding for finding in collection.get("findings", []) if
        ((finding.get("new") or {}).get("verified_quote") or (finding.get("new") or {}).get("quote") or {}).get("document_id") == selected]
    view = {**snapshot, "chart_review": {}, "single_report_result": {"findings": rows,
        "important_topics": (collection.get("important_topics") or {}).get(selected, {}),
        "scope": "以下仅是当前所选机构原文及其核验结果；机构间共同认识与分歧见上方综合结论。"}}
    _single_results(archive, view, callbacks["show_quote"], callbacks["show_chart_observation"],
        documents=documents, key_suffix="-institution-" + selected)
    review = snapshot.get("chart_review") or {}
    if review:
        from .research_layers_page import show_research_layers
        show_research_layers({"chart_review": review})
        panel = st.expander("本次多篇研报的图表原图与核验", key=snapshot["id"] + "-collection-charts", on_change="rerun")
        if panel.open:
            with panel:
                for observation in review.get("observations", []):
                    callbacks["show_chart_observation"](archive, snapshot, observation, documents)


def _cross_results(result, snapshot=None):
    names = {"consistent": "一致", "conflict": "有冲突", "insufficient": "证据不足"}
    st.subheader("综合结论与交叉验证")
    counts = result.get("counts", {})
    for col, (status, label) in zip(st.columns(3), names.items(), strict=True):
        col.metric(label, counts.get(status, sum(r.get("status") == status for r in result.get("rows", []))))
    for row in result.get("rows", []):
        with st.expander(names.get(row.get("status"), "证据不足") + " · " + row.get("conclusion", "观点核验")):
            st.write(row.get("business_meaning", ""))
            for remaining in row.get("remaining", []):
                st.caption("尚未闭合的依据：" + str(remaining))
            if row.get("statement"):
                st.text("原文观点：" + row["statement"])
            if row.get("report_cutoff"):
                st.caption("研报核验截止日：" + row["report_cutoff"])
            for quote in row.get("citations", []):
                st.text(quote.get("text", ""))
                st.caption("出处：" + (format_evidence(snapshot or {}, quote) or "未记录可显示的原文位置"))
            if row.get("scope"):
                st.caption(row["scope"])
    if not result.get("rows"):
        st.info("交叉验证尚未形成可展示结果，已完成的财报或研报步骤仍保留在下方。")
    if result.get("scope"):
        st.caption(result["scope"])


def _evidence(archive, snapshot):
    from .materials import source_location_label
    docs = _task_documents(archive, snapshot)
    if not docs:
        return
    with st.expander("证据复核：原文阅读、表格与原格位置", expanded=True):
        selected = st.selectbox("本次引用原件", list(docs), format_func=lambda k: docs[k].meta.title,
                                key=snapshot["id"] + "-source")
        doc = docs[selected]
        if not doc.pages:
            st.warning("该原件没有可读文字单元。")
            return
        number = st.selectbox("证据位置", [p.number for p in doc.pages],
                              format_func=lambda n: source_location_label(doc, n), key=snapshot["id"] + "-location-" + selected)
        page = next(p for p in doc.pages if p.number == number)
        st.text(page.text or "该位置没有可提取文字。图片或扫描内容仍是缺口。")
        if archive.source_path(doc).suffix.lower() == ".pdf":
            reading = archive.reading_record(doc.id)
            if reading:
                from .pdf_reading import packet_page
                packet = packet_page(archive.root / "readings", reading, number)
                for warning in packet.get("warnings", []):
                    st.caption("阅读缺口：" + str(warning))
                if packet.get("tables"):
                    st.markdown("**原表格格槽（空白格保留，不补零）**")
                    for table in packet["tables"]:
                        st.caption("原页坐标：" + str(table.get("bbox")))
                        cells = table.get("cells")
                        if cells is None:
                            st.caption("该表的格槽结构尚未提取。")
                        else:
                            st.dataframe(cells, hide_index=True, width="stretch")
            if st.checkbox("查看原页图像", key=snapshot["id"] + "-image-" + selected):
                import pypdfium2
                with pypdfium2.PdfDocument(str(archive.source_path(doc))) as pdf:
                    physical = pdf[number - 1]
                    bitmap = physical.render(scale=1.2)
                    try:
                        st.image(bitmap.to_pil(), caption=source_location_label(doc, number), width="stretch")
                    finally:
                        bitmap.close()
                        physical.close()
        st.caption(f"原件：{doc.meta.title} · 获取时间：{doc.acquired_at} · 日期依据：{doc.meta.date_note}")
        st.caption("文件指纹和内部追溯编号保留在可下载的 JSON 证据包中。")
        if doc.meta.source_url:
            st.link_button("查看原始来源网址", doc.meta.source_url)
        path = archive.source_path(doc)
        st.download_button("下载本次原件", data=lambda: path.read_bytes(), file_name=doc.meta.title if doc.meta.title.lower().endswith(path.suffix) else doc.meta.title + path.suffix,
                           key=snapshot["id"] + "-original-" + selected, on_click="ignore")


def _result_panel(archive, company, mode, store, key, callbacks):
    rows = archive.analysis_runs(company=company, mode=mode)
    if not rows:
        st.info("当前公司与分析模式还没有记录。可在顶部“查询结果”查看其他模式、公司和试运行记录，或开始一次新分析。")
        return
    by_id = {r["id"]: r for r in rows}
    draft = store.read(key)
    widget = key + "-selected-run"
    if st.session_state.get(widget) not in by_id:
        st.session_state[widget] = draft.get("selected_run") if draft.get("selected_run") in by_id else rows[0]["id"]
    chosen = st.selectbox("本公司、本模式的任务与历史修订", list(by_id),
                          format_func=lambda k: f"{by_id[k].get('created_at', '')} · {STATUS.get(by_id[k].get('status'), by_id[k].get('status'))} · {k[:10]}",
                          key=widget)
    store.save(key, selected_run=chosen)
    try:
        snapshot = archive.read(chosen)
    except Exception as exc:
        st.error(f"这份结果暂时无法读取：{exc}。可选择其他历史记录。")
        return
    polling = snapshot["status"] not in TERMINAL
    if st.session_state.get(key + "-polling", False) != polling:
        st.session_state[key + "-polling"] = polling
        st.rerun()
    _display_result(archive, snapshot, key, callbacks, rows, store=store)


def _display_result(archive, snapshot, key, callbacks, rows=None, *, store=None):
    """One result renderer for scoped history, global search, and readonly trials."""
    chosen = snapshot["id"]
    mode = snapshot.get("mode") or "research"
    read_only = getattr(archive, "read_only", False)
    preference_key = "result-detail:" + ("trial:" if read_only else "production:") + chosen
    preferences = store.read(preference_key) if store else {}
    for suffix in ("-result-view", "-single-category", "-financial-category"):
        if chosen + suffix not in st.session_state and suffix in preferences:
            st.session_state[chosen + suffix] = preferences[suffix]
    is_pair = bool(snapshot.get("old_document_id") and snapshot.get("new_document_id")
                   and snapshot["old_document_id"] != snapshot["new_document_id"])
    st.caption(f"任务编号：{chosen} · 结果版本：{snapshot.get('result_version', 1)} · {STATUS.get(snapshot['status'], snapshot['status'])}")
    if snapshot.get("parent"):
        st.caption("父任务：" + snapshot["parent"] + "；原结果仍可查看与导出。")
    if snapshot.get("revision_reason"):
        st.caption("本次修订原因：" + snapshot["revision_reason"])
    acquisition_notes = (snapshot.get("online_acquisition") or {}).get("notes") or []
    if acquisition_notes:
        st.caption("联网取材范围：" + acquisition_notes[0])
        if len(acquisition_notes) > 1:
            with st.expander("本次联网取材的限制与原文范围"):
                for note in acquisition_notes[1:]:
                    st.write(note)
    from .research_review import ANALYSIS_VERSION
    saved_version = (snapshot.get("analysis_revision") or {}).get("version")
    if saved_version and saved_version != ANALYSIS_VERSION:
        st.info("这是一份历史分析，原结论继续保留。当前页面采用新版阅读排版；使用新增分析能力需另建分析或展开底稿重新核对。")
    if read_only:
        st.info("试运行记录 · 可查看结论、定位原文、下载和打印；保留为独立只读记录。")
    if snapshot["status"] not in TERMINAL:
        st.info("后台正在处理：" + str(snapshot.get("stage", "等待处理")) + "。切换页面或公司不会取消任务。")
        a, b = st.columns(2)
        if a.button("刷新本次进度", key=chosen + "-refresh"):
            st.rerun()
        if not read_only and b.button("取消本次分析", key=chosen + "-cancel-workflow"):
            archive.cancel(chosen)
            st.rerun()
    errors = snapshot.get("errors", [])
    if errors:
        from .evidence_display import format_issue
        st.warning(f"本次有 {len(errors)} 项处理未完成，已完成的结论和证据仍保留。")
        with st.expander("查看未完成原因与重试范围"):
            for error in dict.fromkeys(format_issue(value) for value in errors):
                st.write(error)
    from .report_center import render_report_center
    from .workflow_exports import _result_title
    st.subheader(_result_title(snapshot))
    with st.container(key="wb-downloads"):
        render_report_center(archive, snapshot, key_prefix=key + "-reports")
    detail = st.radio("结果查看", ["结论与复核", "证据原文", "分析流程"], horizontal=True,
                      key=chosen + "-result-view")
    if store:
        store.save(preference_key, **{"-result-view": detail})
    if detail == "证据原文":
        _evidence(archive, snapshot)
        return
    if detail == "分析流程":
        from .workflow_progress import render_workflow_progress
        render_workflow_progress(snapshot, key=chosen)
        return
    documents = _task_documents(archive, snapshot)
    context = with_source_documents(snapshot, documents)
    from .result_brief_page import render_result_brief
    if not render_result_brief(context, key_prefix=chosen):
        return
    if snapshot.get("cross_validation"):
        _cross_results(snapshot["cross_validation"], context)
    if snapshot.get("financial_result"):
        st.subheader("财报分析结果与复核")
        _financial_results(snapshot["financial_result"], chosen, documents, snapshot=snapshot)
    if snapshot.get("single_report_result"):
        st.subheader("单篇研报结果与复核")
        _single_results(archive, snapshot, callbacks["show_quote"], callbacks["show_chart_observation"], documents=documents)
    if snapshot.get("research_collection_result"):
        st.subheader("逐机构观点、原文及复核")
        _collection_results(archive, snapshot, callbacks, documents)
    if is_pair:
        st.subheader("两篇研报比较结果与复核")
        callbacks["pair_results"](archive, selected_run=chosen, scoped_rows=rows or [snapshot], managed_exports=True)
    if store:
        store.save(preference_key, **{suffix: st.session_state[chosen + suffix]
                   for suffix in ("-single-category", "-financial-category") if chosen + suffix in st.session_state})
    if snapshot["status"] in TERMINAL and snapshot.get("analysis_spec") and not read_only:
        from .workflow_reviews import cell_choices
        choices = cell_choices(snapshot)
        if len(choices) >= 2:
            with st.expander("原格试算（另存本次复核修订）"):
                def label(identifier):
                    value = choices[identifier]["value"]
                    interval = value.get("interval") or {"start": value.get("start"), "end": value.get("end")}
                    location = format_evidence(context, value)
                    return f"{display_term(value['metric'])} · {interval.get('start')} 至 {interval.get('end')} · {value.get('raw_value')} {value.get('scale', '')} · {location or '详细位置未记录'}"
                left, right = st.columns(2)
                before = left.selectbox("基准原格", list(choices), format_func=label, key=chosen + "-cell-before")
                after = right.selectbox("对照原格", list(choices), index=1, format_func=label, key=chosen + "-cell-after")
                reason = st.text_input("本次原格复核原因", key=chosen + "-cell-reason")
                st.caption("仅使用本次已绑定来源的原格；指标、主体或期间不一致时保留拒算原因。")
                if st.button("试算并保存新修订", key=chosen + "-cell-submit", disabled=not reason.strip()):
                    try:
                        new_id = archive.record_analysis_review(chosen, {"prior": before, "current": after}, reason, uuid.uuid4().hex)
                        st.session_state["workflow-next-run"] = new_id
                        st.rerun()
                    except Exception as exc:
                        st.error(f"原格复核未完成：{exc}")
    for index, review in enumerate(snapshot.get("cell_reviews", []), start=1):
        with st.expander(f"已保存的原格复核 {index} · {review.get('reason', '')}"):
            st.text(format_calculation(review, context))
    if snapshot["status"] in TERMINAL and not read_only:
        with st.expander("重新核对／纠正并保留新修订"):
            if snapshot.get("legacy") and mode == "financial":
                st.info("此项为旧版财务回执或阅读包。完整原件及旧结果保留；请从新建分析选材后开始新版任务。")
            reason = st.text_area("复核原因与需更正的内容", key=chosen + "-revision-reason")
            st.caption("提交后生成新任务，原记录及其他任务保持可追溯。")
            if st.button("创建本次复核修订", disabled=not reason.strip() or bool(snapshot.get("legacy") and mode == "financial"), key=chosen + "-revise"):
                try:
                    new_id = archive.revise_analysis(chosen, reason, uuid.uuid4().hex)
                    st.session_state["workflow-next-run"] = new_id
                    st.rerun()
                except Exception as exc:
                    st.error(f"复核未能开始：{exc}")


def _result_label(row):
    company = row.get("company") or {}
    name = company.get("short_name") or company.get("name") or "未知公司" if isinstance(company, dict) else str(company)
    source = "试运行" if row.get("result_source") == "trial" else "我的分析"
    title = row.get("scenario") or MODES.get(row.get("mode"), "历史分析")
    submode = {"single": " · 单篇", "comparison": " · 对比", "synthesis": " · 多篇综合"}.get(row.get("research_submode"), "")
    return f"{name} · {title}{submode} · {STATUS.get(row.get('status'), row.get('status', '未记录'))} · {str(row.get('created_at') or '')[:16].replace('T', ' ')} · {source} · {row['id'][:10]}"


def _all_result_entries(archive):
    from .results_catalog import load_trial_catalog
    entries = [(archive, dict(row, result_source="production")) for row in archive.analysis_runs()]
    try:
        entries.extend(load_trial_catalog(Path(__file__).resolve().parents[2]))
    except Exception as exc:
        st.warning(f"试运行记录暂时无法读取：{exc}。你的日常分析仍可查询。")
    # Trials are a separate collection, never imported into the main archive.
    return entries


def _query_results(archive, store, callbacks, reports_only=False):
    from .workbench_style import render_section_heading, render_steps
    render_steps(3)
    render_section_heading("报告下载与打印" if reports_only else "查询结果与复核",
                           "跨公司、跨分析模式查看历史。选择一份结果，即可查看分类结论、证据原文、分析流程及报告。")
    entries = _all_result_entries(archive)
    if not entries:
        st.info("目前还没有分析记录。点击顶部“新建分析”，完成选材后开始分析。")
        return
    own = sum(row.get("result_source") == "production" for _, row in entries)
    trial = len(entries) - own
    running = sum(row.get("status") not in TERMINAL for _, row in entries)
    for col, label, count in zip(st.columns(3), ("我的分析与历史修订", "试运行记录（只读）", "正在处理的任务"), (own, trial, running), strict=True):
        col.metric(label, count)
    scope = "result-query"
    draft = store.read(scope)
    companies = sorted({(row.get("company") or {}).get("name") or "未知公司" for _, row in entries})
    choices = {"source": ["全部记录", "我的分析", "试运行记录"], "mode": ["全部模式", *MODES.values()],
               "company": ["全部公司", *companies], "status": ["全部状态", "已完成", "部分完成", "正在分析", "等待处理", "失败", "已取消", "服务中断", "受阻"]}
    labels = {"source": "记录来源", "company": "公司筛选", "mode": "分析模式筛选", "status": "任务状态"}
    selected = {}
    with st.container(key="wb-results"):
        for col, field in zip(st.columns(4), choices, strict=True):
            widget = scope + "-" + field
            if st.session_state.get(widget) not in choices[field]:
                st.session_state[widget] = draft.get(field) if draft.get(field) in choices[field] else choices[field][0]
            selected[field] = col.selectbox(labels[field], choices[field], key=widget)
        search_key = scope + "-text"
        if search_key not in st.session_state:
            st.session_state[search_key] = draft.get("text", "")
        query = st.text_input("搜索任务", placeholder="公司名称、股票代码、日期、任务编号或修订原因", key=search_key).strip()
        if st.button("清空筛选，显示全部结果", key=scope + "-reset"):
            store.save(scope, **{field: values[0] for field, values in choices.items()}, text="")
            for field in [*choices, "text"]:
                st.session_state.pop(scope + "-" + field, None)
            st.rerun()
    store.save(scope, **selected, text=query)
    filtered = []
    for owner, row in entries:
        if selected["source"] != "全部记录" and (row["result_source"] == "trial") != (selected["source"] == "试运行记录"):
            continue
        if selected["mode"] != "全部模式" and MODES.get(row.get("mode")) != selected["mode"]:
            continue
        if selected["company"] != "全部公司" and (row.get("company") or {}).get("name") != selected["company"]:
            continue
        if selected["status"] != "全部状态" and STATUS.get(row.get("status")) != selected["status"]:
            continue
        if query and query.casefold() not in (_result_label(row) + " " + row["id"] + " " + str(row.get("company", {})) + " " + str(row.get("revision_reason") or "")).casefold():
            continue
        filtered.append((owner, row))
    st.caption(f"符合筛选的结果 {len(filtered)} 份，共 {len(entries)} 份。历史修订逐份保留；数量不代表结论正确率。")
    if not filtered:
        st.info("当前筛选没有匹配结果，可清空筛选或切换记录来源。")
        return
    indexed = {row["result_source"] + ":" + row["id"]: (owner, row) for owner, row in filtered}
    widget = scope + "-selected"
    if st.session_state.get(widget) not in indexed:
        st.session_state[widget] = draft.get("selected") if draft.get("selected") in indexed else next(iter(indexed))
    selected_id = st.selectbox("选择结果／历史版本", list(indexed), format_func=lambda key: _result_label(indexed[key][1]), key=widget)
    store.save(scope, selected=selected_id)
    owner, row = indexed[selected_id]
    try:
        snapshot = owner.read(row["id"])
    except Exception as exc:
        st.error(f"这份结果暂时无法读取：{exc}。可选择其他结果或历史版本。")
        return
    polling = snapshot.get("status") not in TERMINAL
    if st.session_state.get(scope + "-polling", False) != polling:
        st.session_state[scope + "-polling"] = polling
        st.rerun()
    # Use the selected archive for immutable evidence; UI preferences stay in the user's main archive.
    _display_result(owner, snapshot, scope, callbacks,
                    [item for candidate, item in entries if candidate is owner], store=store)


def workflow_page(archive, callbacks):
    store = DraftStore(archive)
    next_mode = st.session_state.pop("workflow-next-mode", None)
    if next_mode in MODES:
        st.session_state["workflow-mode"] = next_mode
    pending = st.session_state.pop("workflow-next-run", None)
    if pending:
        snapshot = archive.read(pending)
        company = snapshot.get("company")
        if not isinstance(company, dict):
            docs = {d.id: d for d in archive.documents()}
            doc = docs.get(snapshot.get("new_document_id"))
            company = {"name": doc.meta.company if doc else str(company or ""), "code": "", "exchange": ""}
        mode = snapshot.get("mode") or "research"
        store.save("global", company=company, mode=mode, view="新建分析")
        st.session_state["workflow-view"] = "新建分析"
        st.session_state["workflow-mode"] = mode
        st.session_state.pop("workflow-company", None)
        key = scope_key(mode, company)
        store.save(key, selected_run=pending, panel="结果与复核")
        for suffix in ("-panel", "-selected-run"):
            st.session_state.pop(key + suffix, None)
    global_draft = store.read("global")
    views = ("新建分析", "查询结果", "报告下载与打印")
    if st.session_state.get("workflow-view") not in views:
        st.session_state["workflow-view"] = global_draft.get("view") if global_draft.get("view") in views else views[0]
    for column, view_name in zip(st.columns(3), views, strict=True):
        if column.button(view_name, key="workflow-go-" + view_name, type="primary" if st.session_state["workflow-view"] == view_name else "secondary", width="stretch"):
            st.session_state["workflow-view"] = view_name
            store.save("global", view=view_name)
            if view_name == "新建分析" and global_draft.get("company"):
                active_key = scope_key(global_draft.get("mode", "financial"), global_draft["company"])
                store.save(active_key, panel="新建分析")
                st.session_state.pop(active_key + "-panel", None)
            st.rerun()
    view = st.session_state["workflow-view"]
    if view != "新建分析":
        interval = "2s" if st.session_state.get("result-query-polling", False) else None
        st.fragment(run_every=interval)(_query_results)(archive, store, callbacks, view == "报告下载与打印")
        return
    if st.session_state.get("workflow-mode") not in MODES:
        st.session_state["workflow-mode"] = global_draft.get("mode", "financial")
    mode = st.radio("分析模式", list(MODES), format_func=MODES.get, horizontal=True, key="workflow-mode")
    store.save("global", mode=mode)
    company = _company_picker(archive, store)
    if not company:
        return
    key = scope_key(mode, company)
    draft = store.read(key)
    if key + "-panel" not in st.session_state:
        st.session_state[key + "-panel"] = draft.get("panel", "新建分析")
    panel = st.radio(MODES[mode], ["新建分析", "结果与复核"], horizontal=True, key=key + "-panel")
    store.save(key, panel=panel)
    if panel == "结果与复核":
        from .workbench_style import render_steps
        render_steps(3)
        interval = "2s" if st.session_state.get(key + "-polling", False) else None
        st.fragment(run_every=interval)(_result_panel)(archive, company, mode, store, key, callbacks)
        return
    from .workbench_style import render_steps
    render_steps(1)
    st.subheader("资料准备")
    st.caption("上传资料与网上原文共用资料库；每次分析只使用本次选定的材料与版本。")
    cutoff = st.date_input("本次分析截止日", value=date.fromisoformat(draft.get("cutoff", date.today().isoformat())), key=key + "-cutoff")
    store.save(key, cutoff=cutoff.isoformat())
    _analysis_preferences(company, mode, store, key, cutoff)
    _automatic_materials(archive, company, mode, store, key, cutoff)
    upload_tab, online_tab = st.tabs(["自主上传", "联网找资料"])
    with upload_tab:
        _uploads(archive, company, key)
    with online_tab:
        _online(archive, company, mode, key)
    _queue(archive, company, key)
    st.subheader("选定资料并开始分析")
    _select_documents(archive, company, mode, store, key, cutoff=cutoff)
