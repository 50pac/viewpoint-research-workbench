"""One visible, lazy report centre shared by all task result panels."""
from __future__ import annotations

import streamlit as st

from .report_exports import FORMATS, content_digest, export_report, export_report_html, report_filename
from .report_presentation import REPORT_TEMPLATE_VERSION

_CACHE_KEY = "_report_center_files_v5"
_CACHE_MAX_BYTES = 24 * 1024 * 1024
_CACHE_MAX_ITEMS = 4


def _snapshot_digest(snapshot):
    # export_snapshot adds a verified source catalogue; compare the underlying
    # immutable analysis payload, not those export-only fields.
    return content_digest({key: value for key, value in snapshot.items()
                           if key not in {"sources", "export_provenance"}})


def _remember(cache, key, record, *, max_bytes=_CACHE_MAX_BYTES, max_items=_CACHE_MAX_ITEMS):
    """A session-wide FIFO byte cap covers both reports and print previews.

    Oversized files are offered for the current download only, never retained in
    session state. Streamlit still holds the selected file to serve that click.
    """
    cache.pop(key, None)
    size = len(record["data"])
    if size > max_bytes:
        return False
    while cache and (len(cache) >= max_items or sum(len(row["data"]) for row in cache.values()) + size > max_bytes):
        cache.pop(next(iter(cache)))
    cache[key] = record
    return True


def render_report_center(archive, snapshot, *, key_prefix):
    st.subheader("报告下载与打印")
    st.caption("阅读版选列核心结论、重要分歧与必要缺口；完整附录版保留全部分类、附注线索和精确引文。PDF、Word与打印预览同步；Excel、CSV、JSON始终保留全部记录。")
    if snapshot.get("status") not in {"complete", "completed"}:
        st.warning("本次分析尚未完整完成，下载及打印的是已保存的阶段结果，未完成事项会一并标明。")
    base_identity = f"{key_prefix}-{snapshot['id']}-v{snapshot.get('result_version', 1)}-{REPORT_TEMPLATE_VERSION}"
    selection, generate, printing = st.columns([2, 1, 1])
    with selection:
        label = st.selectbox("选择报告格式", list(FORMATS), key=base_identity + "-format")
        profile_label = st.selectbox("报告篇幅", ["阅读版（核心结论与重要缺口）", "完整附录版（全部结论与原文）"],
                                     key=base_identity + "-profile",
                                     help="阅读版明确列出选入数量和底稿总数，保留重要分歧、缺口及选中结论的来源位置；全部分类、长原文与完整证据索引请选完整附录版。Excel、CSV、JSON不受篇幅选择影响。")
    profile = "reading" if profile_label.startswith("阅读版") else "full"
    controls = base_identity + "-" + profile
    extension, mime = FORMATS[label]
    cache = st.session_state.get(_CACHE_KEY, {})
    with generate:
        requested = st.button("生成下载文件", key=controls + "-generate", type="primary", width="stretch")
    with printing:
        print_requested = st.button("打开打印预览", key=controls + "-print", width="stretch")
    # Most page switches never request a report. Sorting and serializing the
    # full financial snapshot here used to block each of those switches.
    # Cached files still require a fresh content digest before being offered;
    # task ID/version alone is never accepted as proof of unchanged content.
    suffixes = ("-" + profile + "-generated-" + extension, "-" + profile + "-print-preview")
    has_candidate = any(key.startswith(base_identity + "-") and key.endswith(suffixes) for key in cache)
    digest = _snapshot_digest(snapshot) if requested or print_requested or has_candidate else None
    identity = base_identity + "-" + (digest or "unprepared") + "-" + profile
    cache_key = identity + "-generated-" + extension
    print_key = identity + "-print-preview"
    prepared = cache.get(cache_key)
    preview = cache.get(print_key)
    if requested or print_requested:
        try:
            with st.spinner("正在核验原件并整理本次报告…"):
                verified = archive.export_snapshot(snapshot["id"])
                if _snapshot_digest(verified) != digest:
                    # Never attach a later stage/version to the older result
                    # currently rendered above the report centre.
                    for stale in list(cache):
                        if stale.startswith(base_identity + "-"):
                            cache.pop(stale)
                    st.session_state[_CACHE_KEY] = cache
                    st.warning("分析结果刚刚更新，本次未生成文件。请刷新本次结果后重新生成，以确保页面与报告一致。")
                    return
                if requested:
                    prepared = {"data": export_report(verified, extension, profile=profile),
                        "filename": report_filename(verified, extension, profile=profile), "digest": content_digest(verified)}
                    if not _remember(cache, cache_key, prepared):
                        st.caption("完整证据文件较大，已准备本次下载；切换页面后需要重新生成。")
                if print_requested:
                    preview = {"data": export_report_html(verified, profile=profile)}
                    _remember(cache, print_key, preview)
                st.session_state[_CACHE_KEY] = cache
        except Exception as exc:
            st.error(f"报告生成未完成：{exc}")
            st.caption("来源核验失败时不会用旧文件替代本次结果。可先查看证据缺口，修复后重新生成。")
            for stale in list(cache):
                if stale.startswith(base_identity + "-"):
                    cache.pop(stale)
            prepared = None
            preview = None
            st.session_state[_CACHE_KEY] = cache
    if prepared:
        st.download_button("下载 " + label, prepared["data"], file_name=prepared["filename"], mime=mime,
                           key=identity + "-download-" + extension, type="primary", width="stretch", on_click="ignore")
    else:
        st.caption("点击“生成下载文件”即可取得所选格式，无需离开工作台。")
    if preview:
        st.caption("请点击预览中的“打印报告 或另存为 PDF”。浏览器会打开打印窗口；若当前内嵌浏览器限制打印，可下载 HTML 后用普通浏览器打开，或直接下载 PDF。")
        st.iframe(preview["data"].decode("utf-8"), height=600, alt="本次分析报告打印预览")
