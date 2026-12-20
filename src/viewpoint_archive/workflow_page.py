"""Three scoped workflows over the existing archive and evidence engines."""
from __future__ import annotations

import dataclasses
import uuid
from datetime import date, datetime, timedelta, timezone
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
TERMINAL = {"complete", "completed", "partial", "cancelled", "failed", "interrupted", "blocked"}
STATUS = {"queued": "等待处理", "running": "正在分析", "completed": "已完成", "complete": "已完成",
          "partial": "部分完成", "cancelled": "已取消", "failed": "失败", "interrupted": "服务中断",
          "blocked": "受阻", "saved": "原件已保存", "parsing": "解析中", "ready": "可用", "saving": "保存中"}
ONLINE_STATUS = {"queued": "等待取材", "running": "正在取材", "completed": "已转入分析",
                 "failed": "取材失败", "partial": "取材部分完成", "cancelled": "已取消取材",
                 "interrupted": "取材中断", "blocked": "取材受阻"}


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


def _progress_snapshot(archive, identifier):
    """The live card never needs the report's full evidence and export payload."""
    method = getattr(archive, "analysis_progress", None)
    if not method:
        return archive.read(identifier)
    from .result_cache import finished_progress
    return finished_progress(archive, identifier, lambda: method(identifier))


def _set_progress_polling(key, active):
    # A single full rerun enables/disables this fragment's timer. The timer itself
    # refreshes only the small live card, not the material checklists or reports.
    widget = key + "-progress-polling"
    previous = st.session_state.get(widget, False)
    st.session_state[widget] = active
    if previous != active:
        st.rerun()


def _focus_current_progress(key):
    """One user-requested scroll; timer fragments never call this helper."""
    if st.session_state.get("workflow-focus-progress") != key:
        return
    st.session_state.pop("workflow-focus-progress", None)
    # This is fixed local navigation code. No company, document, URL or other
    # user-provided content enters executable HTML. The server nonce makes a
    # second deliberate submission trigger a fresh effect at the same location.
    nonce = uuid.uuid4().hex
    st.html("""<script>
    // user-navigation-request-""" + nonce + """
    requestAnimationFrame(() => requestAnimationFrame(() => {
      const target = document.getElementById('wb-current-analysis-progress');
      if (target) {
        target.scrollIntoView({behavior: 'instant', block: 'start'});
        target.focus({preventScroll: true});
      }
    }));
    </script>""", unsafe_allow_javascript=True)


def _validate_progress_scope(snapshot, company, mode):
    if snapshot.get("mode", mode) != mode or (snapshot.get("company") and
            company_key(snapshot["company"]) != company_key(company)):
        raise ValueError("任务公司或分析模式与当前页面不一致")


def _submission_time(value):
    if not value:
        return ""
    try:
        created = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return "时间未能确认"
    if created.tzinfo is None:
        return created.strftime("%Y-%m-%d %H:%M") + "（原记录未注明时区）"
    return created.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M") + "（北京时间）"


def _live_analysis_card(archive, snapshot, key, *, result_button=True):
    from .workflow_progress import render_live_progress

    created = _submission_time(snapshot.get("created_at"))
    st.caption("本次任务：" + str(snapshot["id"])[:10] + " · " +
               STATUS.get(snapshot.get("status"), "处理中") + (" · 提交于 " + created if created else ""))
    if snapshot.get("progress_notice"):
        st.warning(str(snapshot["progress_notice"]))
    render_live_progress(snapshot, key=key + "-live")
    active = snapshot.get("status") not in TERMINAL
    if active:
        st.caption("本次任务在后台继续。切换页面、公司或重新选材不会取消它；刷新后可在这里继续查看。")
    if result_button and st.button("4 · 查看本次结果与复核", disabled=active,
                                  type="primary", key=key + "-progress-result"):
        st.session_state["workflow-next-run"] = snapshot["id"]
        st.rerun()
    if active and not getattr(archive, "read_only", False):
        if st.button("取消本次分析", key=key + "-progress-cancel"):
            archive.cancel(snapshot["id"])
            st.rerun()


def _current_analysis_progress(archive, company, mode, store, key):
    """Follow the submitted task separately from the user's editable draft."""
    draft = store.read(key)
    kind = draft.get("progress_kind")
    identifier = draft.get("progress_run")
    # Restore drafts created before live progress existed without rewriting the
    # selected report or submitting anything on a page refresh.
    if not kind:
        if draft.get("selected_online_job"):
            kind = "online"
        elif draft.get("selected_run"):
            kind, identifier = "analysis", draft["selected_run"]
    if kind == "online":
        _automatic_material_progress(archive, company, mode, store, key)
        return
    if not identifier:
        st.caption("选择下方资料并开始分析后，本区会显示本次任务的阶段、进度和用时。")
        _set_progress_polling(key, False)
        return
    try:
        snapshot = _progress_snapshot(archive, identifier)
        _validate_progress_scope(snapshot, company, mode)
    except Exception as exc:
        st.warning(f"本次进度暂时无法读取：{exc}。原任务和历史结果继续保留，可前往查询结果查看。")
        _set_progress_polling(key, False)
        return
    _set_progress_polling(key, snapshot.get("status") not in TERMINAL)
    _live_analysis_card(archive, snapshot, key)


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
        _set_progress_polling(key, False)
        return
    by_id = {row["id"]: row for row in jobs}
    draft = store.read(key)
    widget = key + "-online-job"
    if st.session_state.get(widget) not in by_id:
        st.session_state[widget] = draft.get("selected_online_job") if draft.get("selected_online_job") in by_id else jobs[0]["id"]
    # A worker may finish between the catalog read and the selected job read.
    # Refresh that row before Streamlit freezes its dropdown label for this render.
    try:
        current_job = manager.get(st.session_state[widget])
        if current_job:
            by_id[current_job["id"]] = current_job
    except Exception:
        pass  # The explicit read below supplies a visible recovery message.

    def label(identifier):
        row = by_id[identifier]
        status = ONLINE_STATUS.get(row.get("status"), "取材状态待刷新")
        return f"{_submission_time(row.get('created_at'))} · {status} · {identifier[:8]}"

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
    intake_active = job.get("status") not in TERMINAL
    run_id = job.get("analysis_run_id")
    snapshot = None
    if run_id:
        try:
            snapshot = _progress_snapshot(archive, run_id)
            _validate_progress_scope(snapshot, company, mode)
        except Exception as exc:
            snapshot = None
            st.warning(f"分析进度暂时无法读取：{exc}。已登记的任务继续保留，可稍后刷新。")
    active = intake_active or bool(snapshot and snapshot.get("status") not in TERMINAL)
    _set_progress_polling(key, active)
    stage = str(job.get("stage") or "等待联网取材")
    if intake_active:
        st.info(stage + "。可切换页面或公司，任务在后台继续；刷新后仍可恢复。")
        from .workflow_progress import build_acquisition_progress
        preparation = build_acquisition_progress(job)
        if preparation["fraction"] is not None:
            st.progress(preparation["fraction"], text=preparation["label"])
        else:
            st.caption(preparation["label"])
        st.caption(preparation["scope"])
    elif job.get("status") == "completed":
        st.success("原文取材与解析已完成，已转入" + MODES[mode] + "。这表示分析任务已创建，结论以该任务结果为准。")
    elif job.get("status") == "cancelled":
        st.info("本次联网取材已取消。已保存的原件和此前分析记录继续保留。")
    else:
        st.warning("本次取材已停止，并非仍在加载：" + str(job.get("error") or stage))
    if run_id:
        if draft.get("auto_open_online_job") == selected and _company_selection_confirmed(company, store):
            store.save(key, auto_open_online_job=None, progress_run=run_id, selected_run=run_id)
        if snapshot:
            _live_analysis_card(archive, snapshot, key + "-online-analysis", result_button=False)
        if st.button("4 · 查看本次结果与复核", disabled=not snapshot or snapshot.get("status") not in TERMINAL,
                     key=key + "-online-result"):
            st.session_state["workflow-next-run"] = run_id
            st.rerun()
    selection = job.get("explicit_selection_summary")
    if selection:
        st.caption(f"你选定网上原文 {selection.get('selected_remote', 0)} 份、本地资料 {selection.get('selected_local', 0)} 份；"
                   f"网上勾选项已满足 {selection.get('remote_ready', 0)} 份、本地已就绪 {selection.get('local_ready', 0)} 份。两类选择可能引用同一原件，不能相加作为独立资料数。")
        if selection.get("unique_document_count") is not None:
            st.caption(f"去重后可用独立原文 {selection['unique_document_count']} 份；"
                       f"其中 {selection.get('covered_by_local', 0)} 项网上选择复用了已有原件。未就绪部分不视为已完成分析。")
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
    _online_selection_recovery(job, store, key)
    _online_date_confirmation(manager, job, store, key)
    with st.expander("查看本次取材过程与来源"):
        for event in (job.get("events") or [])[-20:]:
            st.write(str(event.get("message") or event.get("stage") or "已记录处理进度"))
        for material in job.get("materials") or []:
            candidate = material.get("candidate") or {}
            if candidate.get("source_url"):
                st.link_button("查看来源 · " + str(candidate.get("title") or "原文"), candidate["source_url"])
            if material.get("path") and st.checkbox("复核已保存原件 · " + str(candidate.get("title") or "原文"),
                    key=key + "-saved-original-" + str(candidate.get("id") or "unknown")):
                _online_saved_original(archive, material)
    left, right = st.columns(2)
    if left.button("取消本次联网取材", disabled=not intake_active, key=key + "-online-cancel"):
        manager.cancel(selected)
        store.save(key, auto_open_online_job=None)
        st.rerun()
    explicit_selection = "selected_candidates" in (job.get("spec") or {})
    retryable = job.get("status") in {"failed", "cancelled", "interrupted"}
    if retryable and not explicit_selection:
        st.caption("这份历史任务使用旧版自动选材方式。重新分析请回到新建分析，先搜索清单并勾选资料；历史记录与已保存原件继续保留。")
    if right.button("重试本次联网取材", disabled=not retryable or not explicit_selection, key=key + "-online-retry") and explicit_selection:
        try:
            new_id = manager.retry(selected)
            store.save(key, selected_online_job=new_id, auto_open_online_job=new_id,
                       progress_kind="online", progress_run=None)
            st.session_state["workflow-focus-progress"] = key
            st.session_state.pop(widget, None)
            st.rerun()
        except Exception as exc:
            st.error(f"本次取材暂不能重试：{exc}")
    if st.button("刷新联网进度", key=key + "-online-refresh"):
        st.rerun()


def _online_selection_recovery(job, store, key):
    """Cancel failed selections explicitly; never edit or restart the old job."""
    if job.get("status") not in {"failed", "interrupted", "cancelled"}:
        return
    selected = (job.get("spec") or {}).get("selected_candidates")
    if selected is None:
        return
    ready = {row["candidate"]["id"] for row in job.get("materials", []) if row.get("status") == "ready"}
    unready = {"online:" + row["id"] for rows in selected.values() for row in rows if row["id"] not in ready}
    draft = store.read(key)
    fields = {field: st.session_state.get(key + suffix, draft.get(field, []))
              for field, suffix in (("financial_ids", "-financial_ids"), ("report_ids", "-report_ids"),
                                    ("supporting_ids", "-supporting"))}
    removed = unready.intersection(identifier for values in fields.values() for identifier in values)
    if not removed:
        return
    st.caption(f"有 {len(removed)} 项所选网上原文尚未就绪。取消选择后保留已就绪资料、下载原件和失败记录；不会自动开始分析。")
    if st.button(f"一键取消未就绪资料（{len(removed)}项），返回选材", key=key + "-online-drop-unready"):
        updated = {field: [identifier for identifier in values if identifier not in removed]
                   for field, values in fields.items()}
        for field, suffix in (("financial_ids", "-financial_ids"), ("report_ids", "-report_ids"),
                              ("supporting_ids", "-supporting")):
            st.session_state[key + suffix] = updated[field]
        store.save(key, **updated, selected_online_job=None, auto_open_online_job=None,
                   progress_kind="selection", progress_run=None, pending_online_request=None,
                   pending_online_spec=None, recovery_notice=f"已取消 {len(removed)} 项未就绪选择；已就绪资料继续保留，请确认清单后开始。")
        _set_progress_polling(key, False)
        st.session_state.pop("workflow-focus-progress", None)
        st.session_state.pop(key + "-online-job", None)
        st.rerun(scope="app")


def _online_date_confirmation(manager, job, store, key):
    """An explicit date correction starts a new task, never edits old evidence."""
    corrections_method = getattr(manager, "date_corrections", None)
    confirm_method = getattr(manager, "confirm_dates", None)
    if job.get("status") != "failed" or not callable(corrections_method) or not callable(confirm_method):
        return
    try:
        corrections = corrections_method(job["id"])
    except Exception as exc:
        st.warning(f"原文日期差异暂时无法核验：{exc}。原任务与已保存原件仍保留。")
        return
    if not corrections:
        return
    st.warning("资料目录日期与原文报告日不同。下表原文日期已核验；资料的可证实公开日仍在你的取材范围内。请确认后再继续，系统不会把报告成文日自动视为当时已经公开。")
    st.dataframe([{"资料": row.get("title") or "所选原文", "目录日期": row["listing_date"],
        "原文核实日期": row["verified_date"], "日期依据": row.get("basis") or "已核验原文"}
        for row in corrections], hide_index=True, width="stretch")
    st.caption("确认后会新建任务并记录日期调整依据；这份失败记录、原选材范围和原件继续保留，可随时回查。")
    st.caption("普通重试会保留原选材日期，不会自动接受这项差异；请使用下方日期确认按钮继续。")
    if st.button("确认采用原文日期并继续", key=key + "-online-confirm-dates",
                 help="一次确认上表所列原文日期，并使用已保存的原件继续分析。"):
        try:
            identifier = confirm_method(job["id"])
            store.save(key, selected_online_job=identifier, auto_open_online_job=identifier,
                       progress_kind="online", progress_run=None, panel="新建分析")
            st.session_state["workflow-focus-progress"] = key
            st.session_state.pop(key + "-online-job", None)
            st.rerun()
        except Exception as exc:
            st.error(f"原文日期确认未能完成：{exc}。未覆盖原任务，可稍后重试。")


def _online_saved_original(archive, material):
    """An explicit inspection action, outside the lightweight polling path."""
    import re

    from .limits import MAX_FILE_BYTES, hash_file
    try:
        root = Path(archive.root).resolve()
        path = (root / material["path"]).resolve()
        if (path.suffix.lower() != ".pdf" or not any(path.is_relative_to(root / folder)
                for folder in ("sources", "online-sources")) or not path.is_file()
                or path.stat().st_size > MAX_FILE_BYTES):
            raise ValueError("保存的PDF位置或大小不符合原件记录")
        digest = (material.get("provenance") or {}).get("sha256") or material.get("sha256")
        if not digest or hash_file(path) != digest:
            raise ValueError("保存的PDF与记录指纹不一致，请重新取得原件")
        st.caption("原始PDF仅供人工复核；保存和下载不表示公司、券商、日期或内容已全部核实，未就绪材料不会进入分析。")
        title = str((material.get("candidate") or {}).get("title") or "已保存原件")
        filename = re.sub(r'[\\/:*?"<>|\r\n]', "_", title)[:120] + ".pdf"
        st.download_button("下载已保存原始PDF", path.read_bytes(), file_name=filename, mime="application/pdf",
                           key="online-original-" + str((material.get("candidate") or {}).get("id") or digest), on_click="ignore")
    except (OSError, ValueError, KeyError) as error:
        st.warning("这份已保存原件暂不能下载：" + str(error) + "。原失败记录保留，可稍后重试。")


def _material_preferences(draft):
    return {"material_start": draft.get("material_start"), "material_end": draft.get("material_end"),
            "financial_comparison_type": "range_analysis"}


def _material_range_issues(draft, cutoff):
    start, end = draft.get("material_start"), draft.get("material_end")
    issues = []
    if start and end and start > end:
        issues.append("材料公开日期的开始晚于结束，请调整后再开始分析。")
    if end and end > cutoff.isoformat():
        issues.append("材料公开日期结束日不能晚于本次分析截止日，请调整范围或截止日。")
    if end and end > date.today().isoformat():
        issues.append("材料公开日期不能晚于今天，请选择已经公开的资料。")
    return issues


def _analysis_preferences(store, key):
    draft = store.read(key)
    default_end = date.fromisoformat(draft.get("material_end") or draft.get("cutoff") or date.today().isoformat())
    # Use the same two-calendar-year window in all modes, including leap days.
    first = default_end.replace(year=default_end.year - 2, day=28 if (default_end.month, default_end.day) == (2, 29)
                               else default_end.day)
    default_start = first + timedelta(days=1)
    left, right = st.columns(2)
    start = left.date_input("材料发布日期从", value=date.fromisoformat(draft.get("material_start") or default_start.isoformat()),
                           key=key + "-material-start")
    end = right.date_input("材料发布日期至", value=default_end, key=key + "-material-end")
    st.caption("按公开日期筛选，报告期另列。不同模式分别记住上次选材和日期范围。")
    preferences = {"material_start": start.isoformat(), "material_end": end.isoformat(), "cutoff": end.isoformat()}
    store.save(key, **preferences)
    for issue in _material_range_issues(preferences, end):
        st.warning(issue)
    return end


def _automatic_materials(archive, company, mode, store, key, cutoff):
    """Discovery produces a selectable catalog, never a download or analysis."""
    from .company_sources import MaterialDiscovery

    draft = store.read(key)
    with st.container(border=True, key=key + "-automatic-materials"):
        st.markdown("**巨潮资讯 · 财报公告　／　东方财富 · 券商研报**")
        st.caption("在所选日期内同时查询财报和研报。目录中的摘要仅供查找，须有可核验原文才可参与分析。")
        st.caption("搜索只获取候选清单。勾选并开始分析后，才会下载所选原件。")
        identity_ready = _online_company_ready(company, store)
        ready = identity_ready and not _material_range_issues(draft, cutoff)
        if not identity_ready:
            st.info("先搜索并选定带股票代码和交易所的公司；匹配多家公司时，请先确认准确目标。")
        c_ir, c_ind = st.columns(2)
        include_ir = c_ir.checkbox(
            "同时检索巨潮官方机构调研纪要（投资者关系活动记录表）",
            value=bool(draft.get("include_ir_records", True)),
            key=key + "-include-ir",
        )
        include_industry = c_ind.checkbox(
            "同时检索所属行业研报（东方财富行业研报补充）",
            value=bool(draft.get("include_industry_reports", True)),
            key=key + "-include-industry",
        )
        store.save(key, include_ir_records=include_ir, include_industry_reports=include_industry)
        if st.button("搜索范围内资料", type="primary", disabled=not ready,
                     key=key + "-search-materials", width="stretch"):
            collected, warnings = [], []
            kinds = ["disclosure"] if mode == "financial" else ["report"] if mode == "research" else ["disclosure", "report"]
            discovery = MaterialDiscovery(archive.root / "online-cache")
            for kind in kinds:
                label = "财报与机构调研纪要" if (kind == "disclosure" and include_ir) else (
                    "财报" if kind == "disclosure" else ("券商与行业研报" if include_industry else "券商研报")
                )
                try:
                    with st.spinner(f"正在搜索{label}清单…"):
                        import inspect
                        sig_params = inspect.signature(discovery.search).parameters
                        extra_kwargs = {}
                        if kind == "disclosure" and include_ir and "include_ir_records" in sig_params:
                            extra_kwargs["include_ir_records"] = True
                        if kind == "report" and include_industry and "include_industry_reports" in sig_params:
                            extra_kwargs["include_industry_reports"] = True
                        result = discovery.search(company, kind=kind,
                            start_date=date.fromisoformat(draft["material_start"]), end_date=cutoff, limit=200,
                            **extra_kwargs)
                    collected.extend(_dict(candidate) for candidate in result.candidates)
                    warnings.extend(result.warnings)
                except Exception as exc:
                    warnings.append(f"联网搜索未完成（{label}）：{exc}。已有候选和选择保留，可重试或补充上传。")
            existing = st.session_state.get(key + "-candidates", draft.get("online_candidates", []))
            merged = {candidate["id"]: candidate for candidate in existing}
            selected_ids = set(st.session_state.get(key + "-financial_ids", draft.get("financial_ids", []))) | set(
                st.session_state.get(key + "-report_ids", draft.get("report_ids", [])))
            for candidate in collected:
                if "online:" + candidate["id"] not in selected_ids or candidate["id"] not in merged:
                    merged[candidate["id"]] = candidate
            st.session_state[key + "-candidates"] = list(merged.values())
            st.session_state[key + "-source-warnings"] = warnings
            store.save(key, online_candidates=list(merged.values()), source_warnings=warnings)
            if collected:
                st.success(f"找到 {len(collected)} 份候选。请在下方清单中查看并勾选，尚未下载或分析。")
            elif not warnings:
                st.info("所选范围内暂未找到公开原文候选，可调整日期或补充上传。")


def _material_rows(archive, company):
    return [d for d in _document_choices(archive) if _matches(d.meta.company, company)]


def _online_original_aliases(documents, candidates, company, available_dates=None):
    """Fold a catalog copy only when it names one unambiguous saved original.

    Titles or a downloaded flag alone never establish identity. Exact source URL,
    company, type, publication date, institution, title and declared period must
    agree. Ambiguous saved versions remain separate for the intake verifier.
    This is picker organization only, not verification of the source's findings.
    """
    from .material_selection import declared_period

    aliases = {}
    for candidate in candidates:
        source = candidate.get("source_url")
        publication = candidate.get("published_at")
        if (not source or not publication or candidate.get("code") != company.get("code")
                or candidate.get("exchange") != company.get("exchange")):
            continue
        candidate_period = declared_period(candidate)
        if candidate.get("kind") == "disclosure" and (not candidate_period or (
                candidate.get("period") and declared_period({"period": str(candidate["period"]).upper().replace("FY", "年度")}) != candidate_period)):
            continue
        matching = [document.id for document in documents if not document.meta.date_conflict
            and _matches(document.meta.company, company)
            and document.meta.source_url == source
            and document.meta.kind == candidate.get("kind")
            and document.meta.published_at is not None
            and publication in {str(document.meta.published_at),
                str((available_dates or {}).get(document.id) or "")}
            and document.meta.institution == candidate.get("institution")
            and "".join(document.meta.title.split()) == "".join(str(candidate.get("title", "")).split())
            and declared_period(document) == candidate_period]
        if len(matching) == 1:
            aliases["online:" + candidate["id"]] = matching[0]
    return aliases


def _canonical_material_choices(identifiers, aliases):
    return list(dict.fromkeys(aliases.get(identifier, identifier) for identifier in identifiers))


def _uploads(archive, company, key):
    from .limits import MAX_BATCH_BYTES, MAX_FILE_BYTES, MAX_FILES
    files = st.file_uploader("自主导入财报、研报或其他资料", type=["pdf", "docx", "xlsx", "csv", "txt"],
                             accept_multiple_files=True, key=key + "-upload")
    st.caption("支持 PDF、DOCX、XLSX、CSV 和 TXT，每份最多 200 MB。单批最多 20 份、合计 1 GB，PDF 限 1200 页。")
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
        st.caption("请先保存原件再切换模式。研报须将发布机构改填为券商，上传日期与原文公开日请分别核对。")
        for number, file in enumerate(files):
            st.markdown("**" + file.name + "**")
            left, right = st.columns(2)
            kind = left.selectbox("资料类型", ["财报／公告／其他证据", "券商研报"], key=f"{key}-kind-{number}-{file.name}")
            published = right.date_input("公开日期", value=date.today(), key=f"{key}-date-{number}-{file.name}")
            institution = st.text_input("原始发布机构", value=company.get("name", ""), help="上传券商研报时请改填券商名称。",
                                        key=f"{key}-issuer-{number}-{file.name}")
            basis = st.text_input("日期依据", placeholder="例如：原文封面日期、官方公告发布日期",
                                  key=f"{key}-basis-{number}-{file.name}")
            entries.append({"name": file.name, "stream": file, "metadata": DocumentMeta(
                company=company.get("short_name") or company["name"], institution=institution, title=file.name,
                kind="report" if kind == "券商研报" else "disclosure", published_at=published,
                date_note=basis or "用户填入日期，尚未独立核实")})
        submitted = st.form_submit_button("保存原件并排队解析")
    if submitted:
        for entry in entries:
            meta = entry["metadata"]
            if meta.kind == "report" and (not meta.institution.strip() or meta.institution.strip() in _aliases(company)):
                st.error("请在研报的原始发布机构栏填入券商名称，不能用目标公司代替。")
                return
        try:
            for file in files:
                file.seek(0)
            jobs = _library(archive).enqueue_batch(entries)
            st.success(f"已保存并登记 {len(jobs)} 份资料。解析结果将在资料库中显示。")
        except Exception as exc:
            st.error(f"资料未能全部进入解析队列：{exc}")


def _merge_wind_catalog_import(
    company,
    store,
    key: str,
    payload: bytes,
    filename: str,
) -> tuple[int, int, list[str]]:
    """Parse a Wind / local catalog file (CSV/XLSX/JSON) and merge into draft candidates."""
    from .two_year_catalog import import_local_catalog

    draft = store.read(key)
    start_d = date.fromisoformat(draft["material_start"]) if draft.get("material_start") else None
    end_d = date.fromisoformat(draft["material_end"]) if draft.get("material_end") else None
    imported, warnings = import_local_catalog(
        payload,
        company,
        filename=filename,
        start_date=start_d,
        end_date=end_d,
    )
    existing = st.session_state.get(key + "-candidates", draft.get("online_candidates", []))
    merged = {candidate["id"]: candidate for candidate in existing}
    selected_ids = set(st.session_state.get(key + "-financial_ids", draft.get("financial_ids", []))) | set(
        st.session_state.get(key + "-report_ids", draft.get("report_ids", []))
    )
    added = 0
    for candidate in imported:
        row = _dict(candidate)
        if row["id"] not in merged:
            merged[row["id"]] = row
            added += 1
        elif "online:" + row["id"] not in selected_ids:
            merged[row["id"]] = row
    all_warnings = list(dict.fromkeys([
        *st.session_state.get(key + "-source-warnings", draft.get("source_warnings", [])),
        *warnings,
    ]))
    st.session_state[key + "-candidates"] = list(merged.values())
    st.session_state[key + "-source-warnings"] = all_warnings
    store.save(key, online_candidates=list(merged.values()), source_warnings=all_warnings)
    return added, len(imported), warnings


def _online(archive, company, mode, key):
    from .company_sources import candidate_from_url

    store = DraftStore(archive)
    draft = store.read(key)
    selection_confirmed = _online_company_ready(company, store)
    if not selection_confirmed:
        st.caption("请先确认带交易所和股票代码的公司，再使用网上原件。本地上传仍可用。")
    st.caption("上方搜索得到的网上候选会与本地资料一起列在下方；只使用你亲自选定的原文。")
    with st.expander("补充官方或公开渠道原文网址"):
        with st.form(key + "-url-form"):
            kinds = ["财报与公告"] if mode == "financial" else ["券商研报"] if mode == "research" else ["财报与公告", "券商研报"]
            if st.session_state.get(key + "-online-kind") not in kinds:
                st.session_state[key + "-online-kind"] = kinds[0]
            kind_label = st.selectbox("网上资料类型", kinds, key=key + "-online-kind")
            kind = "report" if kind_label == "券商研报" else "disclosure"
            url = st.text_input("财报、公告或研报原文网址", key=key + "-url")
            title = st.text_input("资料标题", key=key + "-url-title")
            issued = st.date_input("原文公开日期", value=date.today(), key=key + "-url-date")
            issuer = st.text_input("原始发布机构", key=key + "-url-issuer")
            if st.form_submit_button("加入候选资料", disabled=not selection_confirmed):
                try:
                    candidate = _dict(candidate_from_url(company, url, kind=kind, title=title,
                        published_at=issued, institution=issuer))
                    existing = st.session_state.get(key + "-candidates", draft.get("online_candidates", []))
                    existing = [row for row in existing if row["id"] != candidate["id"]] + [candidate]
                    st.session_state[key + "-candidates"] = existing
                    store.save(key, online_candidates=existing)
                except Exception as exc:
                    st.error(f"网址暂不能使用：{exc}")
    with st.expander("导入 Wind / 本地研报与公告目录（CSV / XLSX / JSON）"):
        st.caption(
            "导入授权导出的 Wind 或本地目录清单，与巨潮／东方财富目录自动合并并在「资料覆盖」第三张表中标出尚缺原件的条目；"
            "仅导入目录不代表已取得可分析原件。"
        )
        uploaded = st.file_uploader(
            "选择 Wind / 本地目录文件",
            type=["csv", "xlsx", "json"],
            key=key + "-wind-catalog-file",
        )
        if st.button(
            "导入目录至候选清单",
            disabled=not selection_confirmed or uploaded is None,
            key=key + "-wind-catalog-import",
        ) and uploaded is not None:
            try:
                added, parsed_total, import_warnings = _merge_wind_catalog_import(
                    company, store, key, uploaded.getvalue(), uploaded.name
                )
                if parsed_total:
                    st.success(
                        f"已解析 {parsed_total} 条目录记录（新增 {added} 条候选）。"
                        "请在下方清单或「查看本次日期范围的资料覆盖」查看缺失原件明细。"
                    )
                else:
                    st.info("未识别到符合当前公司和日期窗口的目录记录，请核对文件列名、股票代码与日期范围。")
                for w in import_warnings:
                    st.warning(w)
            except Exception as exc:
                st.error(f"Wind 目录导入未完成：{exc}")


def _sync_material_polling(jobs, key):
    # Only the queue polls. A completed/failed item refreshes the sibling
    # checklist once; ordinary parsing ticks never rebuild its widgets.
    active = {job["id"] for job in jobs
              if job.get("status") in {"saving", "saved", "queued", "running", "parsing"}}
    pending_key = key + "-material-pending"
    polling_key = key + "-material-polling"
    previous = set(st.session_state.get(pending_key, []))
    previous_polling = st.session_state.get(polling_key, False)
    st.session_state[pending_key] = sorted(active)
    st.session_state[polling_key] = bool(active)
    if previous_polling != bool(active) or previous - active:
        st.rerun()


def _queue(archive, company, key):
    jobs = [_dict(j) for j in _library(archive).jobs()]
    jobs = [j for j in jobs if _matches((j.get("metadata") or {}).get("company", j.get("company", "")), company)]
    _sync_material_polling(jobs, key)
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


def _change_material_choice(widget, item_key, identifier, maximum):
    selected = list(st.session_state.get(widget, []))
    if st.session_state[item_key]:
        if identifier not in selected and len(selected) < maximum:
            selected.append(identifier)
    else:
        selected = [value for value in selected if value != identifier]
    st.session_state[widget] = selected


def _material_checklist(title, options, *, widget, maximum, by_id, eligible_ids,
                        unavailable, recommended=()):
    """Visible row checkboxes share the existing durable draft selection."""
    selected = list(st.session_state.get(widget, []))
    st.markdown("**" + title + "**")
    st.caption(f"已勾选 {len(selected)} / {maximum} 份；点击每份资料左侧的方框选择或取消。")
    if len(selected) >= maximum:
        st.caption("已达到本类资料上限；取消一份后可以选择其他资料。")
    if not options:
        st.caption("暂无这一类资料。可搜索公开原文、上传资料，或调整日期范围。")
        return selected
    with st.container(border=True, height=380 if len(options) > 4 else "content"):
        for identifier in options:
            row = by_id[identifier]
            checked = identifier in selected
            item_key = widget + "-check-" + identifier
            # The change callback updates the canonical selection before the
            # next render, so recommendations and restored drafts stay in sync.
            st.session_state[item_key] = checked
            origin = "本地原件" if not row["online"] else "网上原文"
            reason = unavailable.get(identifier, "范围外或日期待核") if identifier not in eligible_ids else ""
            st.checkbox(row["title"] + "〔" + origin + "〕", key=item_key,
                disabled=not checked and (bool(reason) or len(selected) >= maximum),
                help="来源：" + row["source"] + "；日期依据：" + (row["date_basis"] or "开始后核对原文"),
                on_change=_change_material_choice, args=(widget, item_key, identifier, maximum))
            st.caption("期间：" + row["period"] + " · 发布日期：" + (row["published_at"] or "未明")
                + " · 机构：" + (row["institution"] or "原文待核") + " · "
                + ("已下载" if row["downloaded"] else "开始后下载")
                + (" · 建议查看" if identifier in recommended else ""))
            if row.get("reported_at") and row["reported_at"] != row["published_at"]:
                st.caption("可证实公开日：" + row["published_at"] + " · 原文报告日：" + row["reported_at"]
                           + "。日期范围按可证实公开日筛选；原文观点仍按报告日约束其依据。")
            source_name = (row.get("candidate") or {}).get("source_name") or origin
            st.caption("来源：" + source_name + " · 核验状态：" + (reason or row["verification"]))
            if row.get("online_copy_available"):
                st.caption("已匹配清单中的同一网上原件，可直接使用已有原文，无需重复勾选或下载。")
    return selected


def _show_material_coverage(mode, rows, *, start_date=None, end_date=None):
    from .material_coverage import summarize_three_checklists

    st.caption("财报按法定报告期核对初版/更正版与缺期；研报按公开季度、机构及关联事件统计；缺原件清单列出目录已命中但尚未入库的资料。")
    checklists = summarize_three_checklists(list(rows), start_date=start_date, end_date=end_date)
    filings, reports, missing = checklists["filings"], checklists["reports"], checklists["missing_originals"]
    if mode != "research":
        st.markdown("**1. 应有财报与缺期（含初版与更正版）**")
        if filings:
            has_revision = any(row.get("更正版日期") not in ("", "—") for row in filings)
            display_filings = filings if has_revision else [
                {k: row[k] for k in ("报告期", "已入库", "已下载待核", "目录待取", "状态")}
                for row in filings
            ]
            st.dataframe(display_filings, hide_index=True, width="stretch")
        else:
            st.caption("当前清单没有已识别报告期的财报。")
    if mode != "financial":
        st.markdown("**2. 各机构各季度与关联事件研报**")
        if reports:
            st.dataframe(reports, hide_index=True, width="stretch")
        else:
            st.caption("当前清单没有范围内研报。")
    st.markdown("**3. 已有目录但尚缺原件的资料**")
    if missing:
        st.dataframe(
            [{k: row[k] for k in ("资料类型", "标题", "机构", "目录日期", "来源", "当前状态")} for row in missing],
            hide_index=True, width="stretch",
        )
    else:
        st.caption("当前日期范围内目录已命中的资料均已入库。")


def _parse_peer_codes_input(raw: str) -> tuple[list[str], list[str]]:
    """Split comma/space-separated 6-digit A-share peer codes into (valid_codes, invalid_tokens)."""
    import re

    tokens = [tok.strip() for tok in re.split(r"[,，;；\s]+", raw or "") if tok.strip()]
    valid: list[str] = []
    invalid: list[str] = []
    for tok in tokens:
        digits = re.sub(r"\.(?:SH|SZ|BJ)$", "", tok, flags=re.I)
        if re.fullmatch(r"\d{6}", digits):
            if digits not in valid:
                valid.append(digits)
        else:
            invalid.append(tok)
    return valid[:12], invalid


def _modern_layer_options(mode: str, store, key: str) -> tuple[dict, bool]:
    """Collect the top bar choices and render optional valuation, peer and writing controls."""
    draft = store.read(key)
    extras: dict = {}
    has_invalid = False
    from .provider import normalize_model_options

    selected = st.session_state.get("wb-model-provider", draft.get("model_provider") or "antigravity")
    effort = st.session_state.get("wb-reasoning-effort", "auto")
    extras.update(normalize_model_options({"model_provider": selected, "reasoning_effort": effort}))
    store.save(key, model_provider=selected, reasoning_effort=effort)
    with st.expander("高级选项（默认全开：7 大金融技能 · 历史估值联网、可比同行与 AI 综合）", expanded=False, key=key + "-modern-options"):
        if mode in {"financial", "comprehensive"}:
            fetch_val = st.checkbox(
                "分析时自动联网获取两年未复权日行情与同行业可比龙头（默认开启，激活估值对标与情景压力测试）",
                value=bool(draft.get("fetch_valuation_market", True)),
                key=key + "-fetch-valuation",
            )
            peer_raw = st.text_input(
                "可选：自定义可比同行 6 位 A 股代码（留空则自动拉取东财同行业前 5 家龙头）",
                value=str(draft.get("valuation_peer_codes_text") or ""),
                placeholder="留空自动识别同行业龙头；也可手动填写如：002709, 002409",
                key=key + "-valuation-peers",
            )
            valid_peers, invalid_peers = _parse_peer_codes_input(peer_raw)
            if invalid_peers:
                st.warning("以下可比同行代码格式无效（需 6 位数字）：" + "、".join(invalid_peers))
                has_invalid = True
            store.save(key, fetch_valuation_market=fetch_val, valuation_peer_codes_text=peer_raw)
            if fetch_val:
                extras["fetch_valuation_market"] = True
            if valid_peers:
                extras["valuation_peer_codes"] = valid_peers
                if not fetch_val:
                    st.caption("提示：已填写可比同行代码，勾选上方「自动联网获取两年未复权日行情与同行业可比龙头」可在分析时自动拉取同行估值。")
        use_ai_modern = st.checkbox(
            "启用 7 大金融技能 AI 深度综合（两年经营复盘、机构观点回看、估值溢折价归因、调研与行业洞见；默认开启）",
            value=bool(draft.get("use_ai_modern_layers", True)),
            key=key + "-use-ai-modern",
        )
        store.save(key, use_ai_modern_layers=use_ai_modern)
        extras["use_ai_modern_layers"] = use_ai_modern
    return extras, has_invalid


def _select_documents(archive, company, mode, store, key, cutoff=None):
    from .material_availability import source_available_dates
    from .material_selection import declared_period, distinct_broker_picks, recommend_document_ids

    docs = _material_rows(archive, company)
    available_dates = source_available_dates(archive, docs)
    draft = store.read(key)
    if draft.get("recovery_notice"):
        st.info(draft["recovery_notice"])
    cutoff = cutoff or date.fromisoformat(draft.get("material_end") or draft.get("cutoff") or date.today().isoformat())
    st.caption("先在清单中选定资料，再开始分析。网上原件只在点击开始后下载解析；研报观点的证据另外受该篇报告公开日约束。")
    online = st.session_state.get(key + "-candidates", draft.get("online_candidates", []))
    aliases = _online_original_aliases(docs, online, company, available_dates)
    if aliases:
        st.caption(f"已将 {len(aliases)} 项网上候选与来源、日期及版本一致的本地原件合并展示；原件与历史记录均保留。")
    by_id = {document.id: {"value": document, "kind": document.meta.kind,
        "title": document.meta.title, "published_at": str(available_dates.get(document.id) or ""),
        "reported_at": str(document.meta.published_at or ""),
        "institution": document.meta.institution, "source": document.meta.source_url or "本地原件",
        "downloaded": True, "date_basis": document.meta.date_note,
        "verification": "日期冲突" if document.meta.date_conflict else "可选，分析时核对原文",
        "date_conflict": document.meta.date_conflict, "online": False,
        "online_copy_available": document.id in aliases.values()} for document in docs}
    for candidate in online:
        identifier = "online:" + candidate["id"]
        if identifier in aliases:
            continue
        by_id[identifier] = {"value": {**candidate, "id": identifier}, "candidate": candidate,
            "kind": candidate["kind"], "title": candidate["title"],
            "published_at": candidate.get("published_at", ""), "institution": candidate.get("institution", ""),
            "source": candidate.get("source_url", ""),
            "downloaded": bool(candidate.get("downloaded")), "date_basis": candidate.get("date_basis", ""),
            "verification": candidate.get("verification", "原文待下载核验"), "date_conflict": False, "online": True}
    periods = {}
    eligible_ids, range_ids, unavailable = set(), set(), {}
    for identifier, row in by_id.items():
        period = declared_period(row["value"])
        periods[identifier] = period
        row["period"] = (f"{period[0]}年" + {"FY": "年报", "Q1": "第一季度", "H1": "上半年", "Q3": "前三季度"}[period[1]]) if period else "见原文"
        if row["online"] and row["candidate"].get("fulltext_available") is False:
            unavailable[identifier] = "无可下载全文，仅有摘要或目录，不能代替原文分析"
        elif row["online"] and row["kind"] == "disclosure" and not period:
            unavailable[identifier] = "报告期待核，暂不能确认为完整财报"
        try:
            published = date.fromisoformat(row["published_at"])
        except (ValueError, TypeError):
            continue
        if not row["date_conflict"] and published <= cutoff and (
                not draft.get("material_start") or row["published_at"] >= draft["material_start"]) and (
                not draft.get("material_end") or row["published_at"] <= draft["material_end"]):
            range_ids.add(identifier)
            if identifier not in unavailable:
                eligible_ids.add(identifier)
    known_ids = set(by_id)
    financial_widget = key + "-financial_ids"
    if mode != "research" and not draft.get("range_financial_selection"):
        old_financial = st.session_state.get(financial_widget, draft.get("financial_ids", []))
        old_supporting = st.session_state.get(key + "-supporting", draft.get("supporting_ids", []))
        st.session_state[financial_widget] = list(dict.fromkeys([*old_financial,
            *(identifier for identifier in old_supporting if identifier in by_id and by_id[identifier]["kind"] == "disclosure")]))
        store.save(key, range_financial_selection=True)
    restored_duplicates = False
    for field in ("financial_ids", "report_ids", "supporting_ids"):
        widget = key + ("-supporting" if field == "supporting_ids" else "-" + field)
        original = st.session_state.get(widget, draft.get(field, []))
        canonical = _canonical_material_choices(original, aliases)
        if canonical != original:
            st.session_state[widget] = canonical
            restored_duplicates = True
    if restored_duplicates:
        st.info("此前选择中同一原件的网上、本地记录已合并为一项，保留你的材料选择；本次将按独立原件分析，避免重复统计。")
    recommendations = {kind: recommend_document_ids([row["value"] for identifier, row in by_id.items() if identifier in eligible_ids],
        comparison_type="range_analysis", count=14 if kind == "disclosure" else 2, kind=kind)
        for kind in ("disclosure", "report")}

    # 推荐用于激活第 4/5 章（调研纪要 + 行业研报 + 催化日历）的补充资料：最多 3 份调研 + 5 份行业研报
    def _pick_recommended_supporting(candidate_ids: list[str]) -> list[str]:
        ir_ids: list[str] = []
        ind_ids: list[str] = []
        ordered = sorted(
            candidate_ids,
            key=lambda ident: str(by_id[ident].get("published_at") or ""),
            reverse=True,
        )
        for ident in ordered:
            title = str(by_id[ident].get("title") or "")
            if any(k in title for k in ("投资者关系", "调研", "业绩说明会", "路演")):
                if len(ir_ids) < 3:
                    ir_ids.append(ident)
            elif any(k in title for k in ("行业", "周报", "月报", "策略", "深度", "跟踪")):
                if len(ind_ids) < 5:
                    ind_ids.append(ident)
        return (ir_ids + ind_ids)[:8]

    pre_supporting_pool = [
        identifier for identifier, row in by_id.items()
        if identifier in eligible_ids
        and ((not row["online"] and (mode == "research" or row["kind"] != "disclosure"))
             or (row["online"] and row["kind"] == "supporting"))
    ]
    recommended_supporting_all = _pick_recommended_supporting(pre_supporting_pool)
    if mode == "comprehensive" and (recommendations["disclosure"] or recommendations["report"] or recommended_supporting_all):
        all_rec_summary = (
            f"财报 {len(recommendations['disclosure'])} 份 + 研报 {len(recommendations['report'])} 份"
            f" + 调研/行业补充 {len(recommended_supporting_all)} 份"
        )
        if st.button(
            f"一键采用全套推荐资料（{all_rec_summary}，激活 7/7 金融技能）",
            key=key + "-recommend-all-seven-skills",
            type="secondary",
        ):
            if recommendations["disclosure"]:
                st.session_state[financial_widget] = recommendations["disclosure"]
            if recommendations["report"]:
                st.session_state[key + "-report_ids"] = recommendations["report"]
            if recommended_supporting_all:
                picked_main = set(recommendations["disclosure"]) | set(recommendations["report"])
                st.session_state[key + "-supporting"] = [
                    ident for ident in recommended_supporting_all if ident not in picked_main
                ]
    selected_before = set(st.session_state.get(financial_widget, draft.get("financial_ids", []))) | set(
        st.session_state.get(key + "-report_ids", draft.get("report_ids", []))) | set(
        st.session_state.get(key + "-supporting", draft.get("supporting_ids", [])))
    shown = [identifier for identifier in by_id if identifier in range_ids or identifier in selected_before]
    with st.expander("查看本次日期范围的资料覆盖", key=key + "-coverage", on_change="rerun") as coverage:
        if coverage.open:
            _show_material_coverage(mode, (by_id[identifier] for identifier in by_id if identifier in range_ids))
    financial_ids, report_ids = [], []
    for kind, field, label, visible, maximum in (
        ("disclosure", "financial_ids", "选定本次分析的财报（最多十四份）", mode != "research", 14),
        ("report", "report_ids", "选定研报（最多六份，可选择不同机构）", mode != "financial", 6),
    ):
        if not visible:
            continue
        widget = key + "-" + field
        selected = st.session_state.get(widget, draft.get(field, []))
        st.session_state[widget] = [identifier for identifier in selected if identifier in known_ids]
        options = [identifier for identifier in shown if by_id[identifier]["kind"] == kind]
        options += [identifier for identifier in st.session_state[widget] if identifier not in options]
        recommended = recommendations[kind]
        if recommended:
            st.caption(f"清单内推荐 {len(recommended)} 份" + ("财报" if kind == "disclosure" else "研报") + "，仅作选材建议，不会自动勾选或开始分析。")
        if st.button("采用范围内财报" if kind == "disclosure" else "采用研报推荐资料",
                     key=key + "-recommend-" + field, disabled=not recommended):
            st.session_state[widget] = recommended
        if kind == "report":
            peers = distinct_broker_picks([
                {"id": ident, "kind": kind, "institution": by_id[ident]["institution"],
                 "published_at": by_id[ident]["published_at"]}
                for ident in options if ident in eligible_ids
            ])
            if peers:
                institutions = "、".join(by_id[ident]["institution"] for ident in peers)
                st.caption(f"跨机构选材建议 · {institutions}。按最新研报往前 30 天，各取最新一篇。")
                if st.button(f"改选 {len(peers)} 家机构各一篇", key=key + "-pick-brokers",
                             help="替换当前研报勾选。选材只依据日期与机构，分析时另核对预测指标、期间和口径。"):
                    st.session_state[widget] = peers
        values = _material_checklist(label, options, widget=widget, maximum=maximum,
            by_id=by_id, eligible_ids=eligible_ids, unavailable=unavailable, recommended=recommended)
        if kind == "disclosure":
            financial_ids = values
        else:
            report_ids = sorted(values, key=lambda identifier: by_id[identifier]["published_at"])
    if report_ids:
        reports = [by_id[identifier] for identifier in report_ids]
        pair = len(reports) == 2 and len({row["institution"] for row in reports}) == 1 and reports[0]["published_at"] != reports[1]["published_at"]
        if len(reports) > 1 and not pair:
            st.info("本次按多篇研报综合分析：先分别读取，再归纳共同认识、原文分歧及口径差异，不会用多数意见替代事实核验。")
        elif pair:
            st.caption("本次按同机构前后两篇比较，继续保留已确认变化、可能变化和未变化对照。")
    main_ids = set(financial_ids + report_ids)
    supporting = [identifier for identifier, row in by_id.items() if identifier in eligible_ids and identifier not in main_ids
                  and ((not row["online"] and (mode == "research" or row["kind"] != "disclosure"))
                       or (row["online"] and row["kind"] == "supporting"))]
    extra_key = key + "-supporting"
    previous = st.session_state.get(extra_key, draft.get("supporting_ids", []))
    st.session_state[extra_key] = [
        identifier for identifier in previous
        if identifier in known_ids and identifier not in main_ids
        and (not by_id[identifier]["online"] or by_id[identifier]["kind"] == "supporting")
    ]
    supporting += [identifier for identifier in st.session_state[extra_key] if identifier not in supporting]
    recommended_supporting = _pick_recommended_supporting([i for i in supporting if i in eligible_ids])
    if recommended_supporting:
        st.caption(f"清单内推荐 {len(recommended_supporting)} 份调研纪要与行业研报（激活第 4 章调研/行业洞察与第 5 章催化日历）。")
        if st.button("采用推荐调研纪要与行业研报（激活 7 技能）", key=key + "-recommend-supporting"):
            st.session_state[extra_key] = recommended_supporting
    extra = _material_checklist("其他参考资料（含机构调研纪要与行业研报，可选，最多十二份）", supporting, widget=extra_key,
        maximum=12, by_id=by_id, eligible_ids=eligible_ids, unavailable=unavailable, recommended=recommended_supporting)
    store.save(key, financial_ids=financial_ids, report_ids=report_ids, supporting_ids=extra, cutoff=cutoff.isoformat())
    if mode == "comprehensive" and financial_ids and not report_ids:
        st.info("当前已选财报，但没有可用研报。可以补选研报继续综合分析，也可以保留财报改用财报分析。")
        if st.button("保留已选财报，改为财报分析", key=key + "-use-financial-only"):
            target = scope_key("financial", company)
            store.save(target, financial_ids=financial_ids, report_ids=[], supporting_ids=[],
                       online_candidates=online,
                       cutoff=cutoff.isoformat(), **_material_preferences(draft), range_financial_selection=True,
                       panel="新建分析", progress_kind="selection", progress_run=None,
                       selected_online_job=None, pending_request=None, pending_online_request=None,
                       recovery_notice="已保留财报选择；确认清单后点击“开始财报分析”。")
            for suffix in ("-financial_ids", "-report_ids", "-supporting", "-panel", "-candidates",
                           "-material-start", "-material-end"):
                st.session_state.pop(target + suffix, None)
            st.session_state["workflow-next-mode"] = "financial"
            store.save("global", mode="financial")
            st.rerun(scope="app")
    ready = bool(financial_ids) if mode == "financial" else bool(report_ids) if mode == "research" else bool(financial_ids and report_ids)
    outside = [identifier for identifier in [*financial_ids, *report_ids, *extra] if identifier not in eligible_ids]
    if any(identifier not in unavailable for identifier in outside):
        st.warning("已选材料中有公开日期超出本次范围、日期未明或存在日期冲突的项目。原选择已保留；请移除这些项目或放宽日期范围后再开始。")
    for identifier in outside:
        if identifier in unavailable:
            st.warning(f"《{by_id[identifier]['title']}》：{unavailable[identifier]}。原选择已保留；请取消这项选择或补充完整原文后再开始。")
    if financial_ids:
        st.caption(f"已选 {len(financial_ids)} 份财报。系统将年报、季度及中期财报分别组织，按各组报告期从早到晚分析；最终以原文核实的期间为准。")
        with st.expander("本次财报分组预览"):
            for title, subset in (
                ("年报", [identifier for identifier in financial_ids if periods[identifier] and periods[identifier][1] == "FY"]),
                ("季度及中期财报", [identifier for identifier in financial_ids if periods[identifier] and periods[identifier][1] != "FY"]),
                ("待识别期间", [identifier for identifier in financial_ids if not periods[identifier]])):
                if subset:
                    st.markdown("**" + title + "**")
                    for identifier in sorted(subset, key=lambda value: ((periods[value] or (9999, ""))[0],
                            {"Q1": 1, "H1": 2, "Q3": 3, "FY": 4}.get((periods[value] or (9999, ""))[1], 5), by_id[value]["published_at"])):
                        st.write(by_id[identifier]["title"] + " · " + by_id[identifier]["period"] + " · 公开日 " + by_id[identifier]["published_at"])
    over_limit = len(financial_ids) > 14 or len(report_ids) > 6 or len(extra) > 12
    if over_limit:
        st.warning("原选择超过本次资料上限，已完整保留；请取消部分勾选后再开始。")
    ready = ready and not outside and not over_limit and not _material_range_issues(draft, cutoff)
    if not shown:
        st.info("所选范围内暂无资料。请先搜索公开原文、上传资料，或调整日期范围。")
    if mode == "comprehensive" and report_ids:
        _evidence_gap_step(archive, company, store, key, by_id, eligible_ids, report_ids, financial_ids, financial_widget)
    modern_extras, modern_invalid = _modern_layer_options(mode, store, key)
    ready = ready and not modern_invalid
    if any(by_id[doc_id]["online"] for doc_id in [*financial_ids, *report_ids, *extra]) and not _online_company_ready(company, store):
        st.warning("网上原件需先确认公司代码与交易所。也可取消网上原件，仅使用已上传的资料。")
        ready = False
    if ready and st.session_state.get("wb-cli-found") is False:
        st.warning("本机未检测到所选模型的命令行工具。需要模型的环节可能受阻，可切换顶栏模型或检查安装与登录。")
    if st.button("开始" + MODES[mode], type="primary", width="stretch", disabled=not ready or not _company_selection_confirmed(company, store), key=key + "-start"):
        store.save(key, recovery_notice=None)
        selected_candidates = {kind: [by_id[identifier]["candidate"] for identifier in identifiers if by_id[identifier]["online"]]
            for kind, identifiers in (("disclosure", financial_ids), ("report", report_ids))}
        online_supporting = [by_id[identifier]["candidate"] for identifier in extra if by_id[identifier]["online"]]
        if online_supporting:
            selected_candidates["supporting"] = online_supporting
        spec = {"mode": mode, "company": company, "cutoff": cutoff.isoformat(),
            "financial_document_ids": [identifier for identifier in financial_ids if not by_id[identifier]["online"]],
            "report_document_ids": [identifier for identifier in report_ids if not by_id[identifier]["online"]],
            "supporting_document_ids": [identifier for identifier in extra if not by_id[identifier]["online"]],
            **_material_preferences(draft), **modern_extras}
        if mode == "comprehensive":
            from .evidence_gap import confirmations_for
            confirmed = confirmations_for(draft.get("evidence_gap_decisions"), financial_ids)
            if confirmed:
                spec["evidence_gap_confirmations"] = confirmed
        if any(selected_candidates.values()):
            from .online_analysis import get_online_analysis_manager
            spec["selected_candidates"] = selected_candidates
            request = draft.get("pending_online_request") if draft.get("pending_online_spec") == spec else None
            request = request or uuid.uuid4().hex
            store.save(key, pending_online_request=request, pending_online_spec=spec)
            try:
                manager = get_online_analysis_manager(archive, _library(archive))
                job_id = manager.submit({"request_id": request, **spec})
                store.save(key, selected_online_job=job_id, auto_open_online_job=job_id, pending_online_request=None,
                           progress_kind="online", progress_run=None, panel="新建分析")
                st.session_state["workflow-focus-progress"] = key
                st.session_state.pop(key + "-online-job", None)
                st.session_state.pop(key + "-panel", None)
                st.rerun()
            except Exception as exc:
                st.error(f"本次任务未能登记：{exc}。可重试同一次请求，尚未启动重复分析。")
        else:
            pending = store.read(key)
            request = pending.get("pending_request") if pending.get("pending_spec") == spec else None
            request = request or uuid.uuid4().hex
            store.save(key, pending_request=request, pending_spec=spec)
            try:
                run_id = archive.submit_analysis({"request_id": request, **spec})
                store.save(key, selected_run=run_id, progress_kind="analysis", progress_run=run_id,
                           panel="新建分析", pending_request=None)
                st.session_state["workflow-focus-progress"] = key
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
    from .analysis_workflow import financial_card_not_applicable, project_financial_dimensions
    context = with_source_documents(snapshot or {}, documents)
    report_views = {report.get("document_id"): project_financial_dimensions(report)
                    for report in result.get("reports", [])}
    banking = [view for view in report_views.values() if view["profile"].get("kind") == "bank"]
    if banking:
        st.info("本次有财报经原文识别为银行业务口径。工业流动性、贸易周转和OCF/利润等维度单独标为不适用；不等于数据缺失或经营异常。")
        angles = [*((result.get("period_analysis") or {}).get("not_applicable") or []),
                  *((((snapshot or {}).get("financial_interpretation") or {}).get("not_applicable")) or [])]
        if angles:
            with st.expander("银行口径下本次未采用的工业分析角度"):
                st.dataframe([{"分析角度": item.get("title", ""), "适用性说明": item.get("reason", "")} for item in angles],
                             hide_index=True, width="stretch")
    material_range = result.get("range_analysis") or {}
    if material_range:
        count = len(result.get("reports", [])) + len(result.get("supporting_reports", []))
        groups = material_range.get("comparison_groups", [])
        st.caption(f"本次已分析 {count} 份财报，自动组织 {len(groups)} 组期间对照；各组实际可比范围与未完成事项分别保留。")
        if material_range.get("material_groups"):
            from .material_selection import declared_period
            with st.expander("本次财报的分组与分析顺序"):
                for group in material_range["material_groups"]:
                    st.markdown("**" + group.get("label", "财报") + "**")
                    for identifier in group.get("document_ids", []):
                        document = (documents or {}).get(identifier)
                        period = declared_period(document) if document else None
                        period_label = (f"{period[0]}年" + {"FY": "年报", "Q1": "第一季度", "H1": "上半年", "Q3": "前三季度"}[period[1]]) if period else "期间见原文"
                        published = str(document.meta.published_at or "未明") if document else "见原文"
                        st.write(format_document(identifier, context) + " · " + period_label + " · 公开日 " + published)
        if material_range.get("gaps"):
            with st.expander("本次材料范围与比较缺口"):
                for gap in material_range["gaps"]:
                    st.write(str(gap))
    period = result.get("period_analysis") or {}
    if period:
        st.markdown("**期间经营观察**")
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
    reports = {report.get("document_id"): report for report in result.get("reports", [])}
    conclusions = [row for row in result.get("conclusions", [])
                   if not financial_card_not_applicable(reports.get(row.get("document_id"), {}), row)]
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
        projection = report_views[report.get("document_id")]
        if projection["not_applicable"]:
            st.caption(format_document(report.get("document_id"), context)
                + f"：{len(projection['dimensions'])}项适用维度另核，{len(projection['not_applicable'])}项工业维度不适用；"
                  f"原始{projection['original_count']}项维度及原格保留于JSON底稿。")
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
            if projection["not_applicable"]:
                with st.expander("不适用的工业维度（不计为数据缺口）"):
                    st.dataframe([{"维度": item["title"], "状态": "不适用", "原因": item["reason"]}
                                  for item in projection["not_applicable"]], hide_index=True, width="stretch")
            for row in projection["dimensions"]:
                st.markdown("**" + row.get("name", "财务维度") + "**")
                st.write(row.get("conclusion", ""))
                st.caption(format_formula(row.get("formula", "")))
                for issue in row.get("gaps", []):
                    st.caption(issue)
            if report.get("notes"):
                from .financial_analysis_page import _notes_panel
                _notes_panel(report["notes"], key=key + "-" + report.get("document_id", "") + "-notes",
                             document=(documents or {}).get(report.get("document_id")))
            business = report.get("business_segments") or {}
            if business:
                st.markdown("**业务分类收入、成本与毛利**")
                st.caption(business.get("scope", ""))
                for item in business.get("rows", []):
                    st.write(item.get("classification_label", "业务") + " · " + item.get("label", ""))
                    st.write(item.get("conclusion", ""))
                    st.caption("出处：" + format_evidence(context, {"document_id": report.get("document_id"),
                        "source_sha256": report.get("source_sha256"), "proof": item.get("proof", [])}))
                for gap in business.get("gaps", []):
                    st.caption("本表未核范围：" + gap.get("reason", ""))
            if report.get("business_segment_gap"):
                st.warning(report["business_segment_gap"])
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


def _cross_results(result, snapshot=None, *, reasons=None):
    from .evidence_gap import REASONS
    names = {"consistent": "一致", "conflict": "有冲突", "insufficient": "证据不足"}
    tags = {tag["claim_id"]: tag for tag in (reasons or {}).get("tags", [])}
    st.subheader("综合结论与交叉验证")
    counts = result.get("counts", {})
    for col, (status, label) in zip(st.columns(3), names.items(), strict=True):
        col.metric(label, counts.get(status, sum(r.get("status") == status for r in result.get("rows", []))))
    for row in result.get("rows", []):
        with st.expander(names.get(row.get("status"), "证据不足") + " · " + row.get("conclusion", "观点核验")):
            st.write(row.get("business_meaning", ""))
            tag = tags.get(f"{row.get('finding_id', '')}:{row.get('side', '')}") or {}
            if tag.get("insufficient_reason"):
                st.caption("依据不足原因：" + REASONS[tag["insufficient_reason"]] + " · " + tag["detail"])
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
    snapshot = None
    try:
        derived = None
        if by_id[chosen].get("status") in TERMINAL:
            from .result_cache import read_finished_result
            snapshot, derived = read_finished_result(archive, chosen)
            progress = snapshot
        else:
            progress = _progress_snapshot(archive, chosen)
    except Exception as exc:
        st.error(f"这份结果暂时无法读取：{exc}。可选择其他历史记录。")
        return
    polling = progress["status"] not in TERMINAL
    if st.session_state.get(key + "-polling", False) != polling:
        st.session_state[key + "-polling"] = polling
        st.rerun()
    if polling:
        _live_analysis_card(archive, progress, key + "-history", result_button=False)
        return
    try:
        snapshot = snapshot if snapshot is not None else archive.read(chosen)
    except Exception as exc:
        st.error(f"这份结果暂时无法读取：{exc}。可选择其他历史记录。")
        return
    _display_result(archive, snapshot, key, callbacks, rows, store=store, derived=derived)


def _claim_reasons(archive, snapshot, documents):
    """Self-RAG tags for this result; candidates are this company's other local filings."""
    from .evidence_gap import decompose_claims, filing_versions, summarize

    company = snapshot.get("company") or {}
    selected = [identifier for identifier, document in documents.items() if document.meta.kind == "disclosure"]
    try:
        library = [document for document in _material_rows(archive, company) if document.meta.kind == "disclosure"]
    except Exception:
        library = []
    merged = {document.id: document for document in [*library, *documents.values()]}
    identity = (snapshot.get("id"), snapshot.get("result_version"), tuple(sorted(merged)), tuple(sorted(selected)))
    return _memo("evidence-gap-result", identity, lambda: summarize(
        decompose_claims(snapshot["cross_validation"], documents, company.get("name", "")),
        filing_versions(merged.values(), selected_ids=selected)))


def _memo(name, identity, build):
    """One cached value per view across Streamlit reruns; inputs are immutable ids and metadata."""
    slot = st.session_state.setdefault(name, {})
    if slot.get("identity") != identity:
        slot.update(identity=identity, value=build())
    return slot["value"]


def _evidence_gap_step(archive, company, store, key, by_id, eligible_ids, report_ids, financial_ids, widget):
    """FLARE-style gap check after selection; suggestions only, user confirms."""
    from .evidence_gap import filing_versions, summarize
    from .evidence_gap_page import first_pass_claims, show_gap_fill

    # Report text is immutable per document id; read the first pages once per session.
    texts = st.session_state.setdefault("evidence-gap-report-text", {})
    missing = [identifier for identifier in report_ids if not by_id[identifier]["online"] and identifier not in texts]
    for document in archive.documents(ids=missing) if missing else []:
        texts[document.id] = "\n".join(page.text for page in document.pages[:2])
    reports = {}
    for identifier in report_ids:
        row = by_id[identifier]
        text = texts.get(identifier, "")
        reports[identifier] = {"title": row["title"], "text": row["title"] + "\n" + text,
                               "published_at": row.get("reported_at") or row["published_at"]}
    claims, origin, verified = first_pass_claims(archive, company, report_ids, reports)
    if not claims:
        return
    candidates = [{"id": identifier, "kind": "disclosure", "title": row["title"], "published_at": row["published_at"],
                   **{field: (row.get("candidate") or {}).get(field) for field in ("first_announced_at", "corrected_at")
                      if (row.get("candidate") or {}).get(field)}}
                  for identifier, row in by_id.items() if row["kind"] == "disclosure" and identifier in eligible_ids]
    summary = _memo("evidence-gap-selection", (origin, repr(claims), repr(candidates), tuple(financial_ids), tuple(verified)),
                    lambda: summarize(claims, filing_versions(candidates, selected_ids=financial_ids, verified_ids=verified)))
    show_gap_fill(summary, key=key, widget=widget, maximum=14, origin=origin, store=store)


def _display_result(archive, snapshot, key, callbacks, rows=None, *, store=None, derived=None):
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
    from .result_cache import documents_token
    if not render_result_brief(context, key_prefix=chosen, cache=derived, documents=documents,
                               cache_token=documents_token(documents) if derived is not None else None,
                               archive=archive):
        return
    if snapshot.get("cross_validation"):
        reasons = _claim_reasons(archive, snapshot, documents)
        _cross_results(snapshot["cross_validation"], context, reasons=reasons)
        if reasons:
            from .evidence_gap_page import show_claim_reasons
            show_claim_reasons(reasons)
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
    snapshot = None
    try:
        derived = None
        if row.get("status") in TERMINAL:
            from .result_cache import read_finished_result
            snapshot, derived = read_finished_result(owner, row["id"])
            progress = snapshot
        else:
            progress = _progress_snapshot(owner, row["id"])
    except Exception as exc:
        st.error(f"这份结果暂时无法读取：{exc}。可选择其他结果或历史版本。")
        return
    polling = progress.get("status") not in TERMINAL
    if st.session_state.get(scope + "-polling", False) != polling:
        st.session_state[scope + "-polling"] = polling
        st.rerun()
    if polling:
        _live_analysis_card(owner, progress, scope, result_button=False)
        return
    try:
        snapshot = snapshot if snapshot is not None else owner.read(row["id"])
    except Exception as exc:
        st.error(f"这份结果暂时无法读取：{exc}。可选择其他结果或历史版本。")
        return
    # Use the selected archive for immutable evidence; UI preferences stay in the user's main archive.
    _display_result(owner, snapshot, scope, callbacks,
                    [item for candidate, item in entries if candidate is owner], store=store, derived=derived)


def _top_settings(store):
    """Each browser chooses defaults for new work. Existing jobs retain their own spec."""
    import os

    from .provider import resolve_antigravity_executable, resolve_codex_executable

    available = {"codex": bool(resolve_codex_executable()),
                 "antigravity": bool(resolve_antigravity_executable())}
    labels = {
        "codex": "Codex · " + (os.getenv("VIEWPOINT_MODEL") or "gpt-6-astra"),
        "antigravity": "Antigravity · " + (os.getenv("VIEWPOINT_AGY_MODEL")
            or os.getenv("VIEWPOINT_MODEL") or "gemini-4-neon"),
    }
    default = (os.getenv("VIEWPOINT_PROVIDER") or "").strip().lower()
    if default not in labels:
        default = "codex" if available["codex"] and not available["antigravity"] else "antigravity"
    efforts = {"auto": "自动", "low": "低", "medium": "中", "high": "高"}
    view = st.session_state.get("workflow-view")
    in_history = view in ("查询结果", "报告下载与打印") and st.session_state.get("workflow-entered")
    with st.container(key="wb-top"):
        models, thinking, nav = st.columns([2.2, 1.25, 1], vertical_alignment="bottom")
        chosen = models.selectbox(
            "分析模型", list(labels), format_func=labels.get,
            index=list(labels).index(default), key="wb-model-provider",
            help="使用本机已登录的命令行工具。更改只影响下一次分析，文件导入复核沿用本机配置。",
        )
        thinking.selectbox("思考程度", list(efforts), format_func=efforts.get,
                           key="wb-reasoning-effort", help="自动沿用任务策略，具体支持档位取决于模型。")
        if in_history:
            if nav.button("新建分析", key="workflow-go-新建分析", width="stretch"):
                st.session_state["workflow-entered"] = False
                st.session_state["workflow-view"] = "新建分析"
                st.session_state.pop("landing-candidates", None)
                store.save("global", view="新建分析")
                st.rerun()
        elif nav.button("历史记录", key="workflow-go-查询结果", width="stretch"):
            st.session_state["workflow-entered"] = True
            st.session_state["workflow-view"] = "查询结果"
            store.save("global", view="查询结果")
            st.rerun()
    st.session_state["wb-cli-found"] = available[chosen]


def _enter_target(store, chosen):
    # A fresh search from the landing screen clears stale process/cache state
    # for this company while keeping all finished runs and PDFs in History.
    store.save("global", company=chosen, company_confirmation_required=False,
               company_search_unresolved=False, confirmed_company_key=company_key(chosen), view="新建分析")
    for mode_name in MODES:
        mode_key = scope_key(mode_name, chosen)
        store.save(
            mode_key,
            panel="新建分析",
            progress_kind=None,
            progress_run=None,
            selected_online_job=None,
            selected_run=None,
            auto_open_online_job=None,
            recovery_notice=None,
            source_warnings=[],
            online_candidates=[],
            financial_ids=[],
            report_ids=[],
            supporting_ids=[],
        )
        for suffix in (
            "-panel",
            "-selected-run",
            "-online-job",
            "-candidates",
            "-financial_ids",
            "-report_ids",
            "-supporting_ids",
            "-progress-polling",
            "-polling",
        ):
            st.session_state.pop(mode_key + suffix, None)
    st.session_state["workflow-view"] = "新建分析"
    st.session_state["workflow-entered"] = True
    st.session_state.pop("workflow-company", None)
    st.session_state.pop("landing-candidates", None)
    st.session_state.pop("landing-local", None)
    st.session_state["wb-prepare-target"] = company_key(chosen)
    st.rerun()


def _share_catalog(store, company, mode, source):
    """Copy candidate metadata to sibling modes, never their selections or run IDs."""
    rows = source.get("online_candidates", [])
    if not rows:
        return
    for other in MODES:
        if other == mode:
            continue
        target = scope_key(other, company)
        draft = store.read(target)
        merged = {row["id"]: row for row in draft.get("online_candidates", [])}
        protected = set(draft.get("financial_ids", [])) | set(draft.get("report_ids", []))
        for row in rows:
            if row["id"] not in merged or "online:" + row["id"] not in protected:
                merged[row["id"]] = row
        changes = {"online_candidates": list(merged.values())}
        if not any(draft.get(k) for k in ("material_start", "material_end", "cutoff")):
            changes.update(_material_preferences(source), cutoff=source.get("cutoff"))
        store.save(target, **changes)
        st.session_state.pop(target + "-candidates", None)


def _landing_company_search(archive, store):
    """Initial minimal entry screen: only Deep Check hero + target company search box."""
    from .company_sources import CompanyDirectory

    def _local_matches(query_text: str) -> list[dict]:
        needle = query_text.strip().lower()
        if not needle:
            return []
        matched: list[dict] = []
        seen: set[str] = set()
        for document in _document_choices(archive):
            name = str(document.meta.company or "").strip()
            if not name or name.lower() in seen:
                continue
            if needle in name.lower():
                seen.add(name.lower())
                matched.append({
                    "name": name,
                    "short_name": name,
                    "code": "",
                    "exchange": "",
                    "verified": False,
                })
        return matched

    with st.container(key="wb-landing-search"):
        with st.form("company-search", border=False):
            field, action = st.columns([4, 1], vertical_alignment="bottom")
            query = field.text_input(
                "搜索目标公司", placeholder="输入公司全称、简称或 A 股代码",
                value=st.session_state.get("landing-query", ""),
            )
            with action:
                search = st.form_submit_button("搜索公司", type="primary", width="stretch")
        if search:
            st.session_state.pop("landing-candidates", None)
            st.session_state.pop("landing-local", None)
            cleaned = query.strip()
            st.session_state["landing-query"] = cleaned
            if not cleaned:
                st.info("请输入目标公司名称、简称或股票代码。")
                return
            found: list[dict] = []
            warnings: list[str] = []
            with st.spinner("正在查询公司名称与交易所…"):
                try:
                    result = CompanyDirectory(archive.root / "online-cache").search(cleaned)
                    found = [_dict(c) for c in result.companies]
                    warnings = list(result.warnings)
                except Exception as exc:
                    warnings.append(f"公司目录暂时不可用：{exc}。")
            for warning in warnings:
                st.warning(warning)
            if not found:
                found = _local_matches(cleaned)
            if len(found) == 1:
                store.save("global", query=cleaned, company_candidates=found)
                _enter_target(store, found[0])
            elif len(found) > 1:
                store.save(
                    "global",
                    query=cleaned,
                    company_candidates=found,
                    company=found[0],
                    company_confirmation_required=True,
                    company_search_unresolved=False,
                    confirmed_company_key=None,
                )
                st.session_state["landing-candidates"] = found
            else:
                store.save("global", query=cleaned, company_search_unresolved=True)
                st.session_state.pop("landing-candidates", None)
                st.info("目录没有匹配项。可更正后重新搜索，或使用公司名称建立仅供上传的本地项目。")
                if not cleaned.isdigit() and len(cleaned) <= 80:
                    st.session_state["landing-local"] = cleaned

        local = st.session_state.get("landing-local")
        if local and st.button(f"以「{local}」继续本地上传", key="landing-local-entry"):
            chosen = {"name": local, "short_name": local, "code": "", "exchange": "", "verified": False}
            store.save("global", company_candidates=[chosen])
            _enter_target(store, chosen)

        candidates = st.session_state.get("landing-candidates") or []
        if candidates:
            choices = {}
            for row in candidates:
                choices.setdefault(company_key(row), row)
            options = list(choices)
            selected = st.selectbox(
                "目标公司（名称与交易所）",
                options,
                format_func=lambda key: _company_label(choices[key]),
                key="landing-company-select",
            )
            if st.button("进入工作台", type="primary", key="landing-enter-company"):
                _enter_target(store, choices[selected])


def workflow_page(archive, callbacks):
    store = DraftStore(archive)
    next_mode = st.session_state.pop("workflow-next-mode", None)
    if next_mode in MODES:
        st.session_state["workflow-mode"] = next_mode
    pending = st.session_state.pop("workflow-next-run", None)
    if pending:
        st.session_state["workflow-entered"] = True
        snapshot = _progress_snapshot(archive, pending)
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
        if snapshot.get("status") not in TERMINAL:
            store.save(key, selected_run=pending, panel="新建分析", progress_kind="analysis", progress_run=pending)
            if snapshot.get("status") in {"queued", "running"}:
                st.session_state["workflow-focus-progress"] = key
        else:
            store.save(key, selected_run=pending, panel="结果与复核")
        for suffix in ("-panel", "-selected-run"):
            st.session_state.pop(key + suffix, None)
    from .workbench_style import render_hero, render_steps

    global_draft = store.read("global")
    views = ("新建分析", "查询结果", "报告下载与打印")
    if st.session_state.get("workflow-view") not in views:
        restored = global_draft.get("view")
        st.session_state["workflow-view"] = restored if restored in views else views[0]
    _top_settings(store)
    if not st.session_state.get("workflow-entered"):
        render_hero()
        _landing_company_search(archive, store)
        return
    view = st.session_state["workflow-view"]
    if view != "新建分析":
        label = "报告下载与打印" if view == "查询结果" else "查询结果"
        if st.button(label, key="workflow-go-" + label):
            st.session_state["workflow-view"] = label
            store.save("global", view=label)
            st.rerun()
        with st.expander("版本与反馈"):
            project = "https://github.com/50pac/viewpoint-research-workbench"
            st.caption("本地课程版 · 公司优先选材、跨机构比较、任务级模型选择。上游主分支可能与本地版本不同。")
            st.markdown(f"[提交反馈]({project}/issues/new)　·　[查看上游更新]({project}/commits/main/)"
                        f"　·　[下载上游源码]({project}/archive/refs/heads/main.zip)")
            st.caption("提交前请删除账号、授权资料和本地路径。下载后解压到新目录，保留原资料与数据库。")
        interval = "3s" if st.session_state.get("result-query-polling", False) else None
        st.fragment(run_every=interval)(_query_results)(archive, store, callbacks, view == "报告下载与打印")
        return
    if st.session_state.get("workflow-mode") not in MODES:
        initial = global_draft.get("mode")
        st.session_state["workflow-mode"] = initial if initial in MODES else "financial"
    mode = st.session_state["workflow-mode"]
    store.save("global", mode=mode)
    with st.expander("搜索或更换目标公司", expanded=not global_draft.get("company")):
        company = _company_picker(archive, store)
    if not company:
        return
    key = scope_key(mode, company)
    if st.session_state.pop("wb-prepare-target", None) == company_key(company):
        store.save(key, panel="新建分析")
        st.session_state.pop(key + "-panel", None)
    draft = store.read(key)
    if key + "-panel" not in st.session_state:
        st.session_state[key + "-panel"] = draft.get("panel", "新建分析")
    title, switch = st.columns([1.65, 1], vertical_alignment="center")
    title.subheader(_company_label(company))
    if not _company_selection_confirmed(company, store):
        st.warning("请展开上方的公司搜索，确认要分析的目标公司。")
    panel = switch.radio(MODES[mode], ["新建分析", "结果与复核"], horizontal=True, key=key + "-panel",
                         label_visibility="collapsed")
    store.save(key, panel=panel)
    if panel == "结果与复核":
        render_steps(3)
        st.radio("分析模式", list(MODES), format_func=MODES.get, horizontal=True, key="workflow-mode")
        interval = "3s" if st.session_state.get(key + "-polling", False) else None
        st.fragment(run_every=interval)(_result_panel)(archive, company, mode, store, key, callbacks)
        return
    has_task = bool(draft.get("progress_kind") or draft.get("selected_run") or draft.get("selected_online_job"))
    render_steps(2 if has_task or draft.get("online_candidates") else 1)
    if has_task:
        with st.container(border=True, key=key + "-current-analysis"):
            st.html('<div id="wb-current-analysis-progress" tabindex="-1" aria-label="本次分析进度" style="scroll-margin-top:64px"></div>')
            st.subheader("3 · 本次分析进度")
            interval = "3s" if st.session_state.get(key + "-progress-polling", False) else None
            st.fragment(run_every=interval)(_current_analysis_progress)(archive, company, mode, store, key)
        _focus_current_progress(key)
    st.subheader("1 · 准备资料")
    cutoff = _analysis_preferences(store, key)
    online_tab, upload_tab, extra_tab = st.tabs(["联网搜索", "上传 PDF 或其他文件", "补充原文与 Wind 目录"])
    with online_tab:
        _automatic_materials(archive, company, "comprehensive", store, key, cutoff)
    with upload_tab:
        _uploads(archive, company, scope_key("uploads", company))
    with extra_tab:
        _online(archive, company, "comprehensive", key)
    current = store.read(key)
    for warning in current.get("source_warnings", []):
        st.warning(warning)
    previous = {row["id"]: row for row in draft.get("online_candidates", [])}
    added = [row for row in current.get("online_candidates", []) if row != previous.get(row["id"])]
    if added:
        _share_catalog(store, company, mode, {**current, "online_candidates": added})
    interval = "3s" if st.session_state.get(key + "-material-polling", False) else None
    st.fragment(run_every=interval)(_queue)(archive, company, key)
    st.subheader("2 · 选择分析模式与原件")
    def prepare_mode():
        target_key = scope_key(st.session_state["workflow-mode"], company)
        store.save(target_key, panel="新建分析")
        st.session_state.pop(target_key + "-panel", None)

    with st.container(key="wb-mode"):
        st.radio("分析模式", list(MODES), format_func=MODES.get, horizontal=True, key="workflow-mode",
                 label_visibility="collapsed", on_change=prepare_mode)
        st.caption({
            "financial": "按报告期核对财务指标、现金流和附注。最多选 14 份财报。",
            "research": "选 1 至 6 份研报，追踪同一机构的修订，或比较不同机构的判断。",
            "comprehensive": "同时选择财报和研报，逐条核对机构判断与当时已披露的事实。",
        }[mode])
    _select_documents(archive, company, mode, store, key, cutoff=cutoff)
