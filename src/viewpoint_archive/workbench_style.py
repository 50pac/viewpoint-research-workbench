"""Local, presentation-only styling for the existing Streamlit workbench.

The stylesheet uses semantic Streamlit test IDs and explicit container keys. It
does not alter widget visibility, positioning, state, or application behavior.
"""
from __future__ import annotations

from html import escape
from typing import Mapping

import streamlit as st

WORKBENCH_CSS = """
<style>
:root {
  --wb-ink: #152a43;
  --wb-muted: #52637a;
  --wb-accent: #087d73;
  --wb-accent-dark: #05645d;
  --wb-line: #dbe3eb;
  --wb-surface: #ffffff;
  --wb-soft: #f3f6fa;
}
.stApp {
  background: var(--wb-soft);
  color: var(--wb-ink);
  font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
}
[data-testid="stHeader"] { background: rgba(243, 246, 250, .97); }
[data-testid="stMainBlockContainer"] {
  max-width: 1440px;
  padding: 2rem 2.5rem 4rem;
}
[data-testid="stSidebar"] {
  background: #eef2f7;
  border-right: 1px solid var(--wb-line);
}
.stApp h1, .stApp h2, .stApp h3 {
  color: var(--wb-ink);
  font-weight: 650;
  letter-spacing: -.025em;
}
.stApp h1 { font-size: 2rem; line-height: 1.35; }
.stApp h2 { font-size: 1.5rem; line-height: 1.45; }
.stApp h3 { font-size: 1.22rem; line-height: 1.5; }
[data-testid="stCaptionContainer"] { color: var(--wb-muted); line-height: 1.7; }
[data-testid="stMarkdownContainer"] p { line-height: 1.75; }
[data-testid="stMarkdownContainer"] a { color: var(--wb-accent-dark); }
[data-testid="stWidgetLabel"] { color: var(--wb-ink); }
[data-testid="stTextInput"] input,
[data-testid="stTextArea"] textarea,
[data-testid="stDateInput"] input { color: var(--wb-ink); }
[data-testid="stTextInput"] [data-baseweb="input"],
[data-testid="stTextArea"] [data-baseweb="textarea"],
[data-testid="stDateInput"] [data-baseweb="input"],
[data-testid="stSelectbox"] [data-baseweb="select"] > div,
[data-testid="stMultiSelect"] [data-baseweb="select"] > div {
  background: var(--wb-surface);
  border-color: var(--wb-line);
  border-radius: 9px;
}
[data-testid="stButton"] button,
[data-testid="stDownloadButton"] button,
[data-testid="stFormSubmitButton"] button,
[data-testid="stLinkButton"] a {
  border-radius: 9px;
  border-color: #cbd7e3;
  min-height: 2.65rem;
  font-weight: 600;
  transition: border-color .15s ease, background-color .15s ease;
}
[data-testid="stButton"] button[kind="secondary"],
[data-testid="stDownloadButton"] button,
[data-testid="stFormSubmitButton"] button[kind="secondary"] {
  color: var(--wb-ink);
  background: var(--wb-surface);
}
[data-testid="stButton"] button[kind="primary"],
[data-testid="stDownloadButton"] button[kind="primary"],
[data-testid="stFormSubmitButton"] button[kind="primary"],
[data-testid="stLinkButton"] a[kind="primary"] {
  background: var(--wb-accent);
  border-color: var(--wb-accent);
  color: #fff;
}
[data-testid="stButton"] button[kind="primary"]:hover:not(:disabled),
[data-testid="stDownloadButton"] button[kind="primary"]:hover:not(:disabled),
[data-testid="stFormSubmitButton"] button[kind="primary"]:hover:not(:disabled) {
  background: var(--wb-accent-dark);
  border-color: var(--wb-accent-dark);
  color: #fff;
}
[data-testid="stDownloadButton"] button:hover:not(:disabled),
[data-testid="stButton"] button[kind="secondary"]:hover:not(:disabled) {
  background: #edf8f5;
  border-color: var(--wb-accent);
  color: var(--wb-accent-dark);
}
.stApp button:focus-visible, .stApp a:focus-visible {
  outline: 3px solid #84c9c1;
  outline-offset: 3px;
}
.stApp button:disabled { opacity: .55; }
.st-key-workflow-mode {
  padding: 1rem 1.2rem;
  background: var(--wb-surface);
  border: 1px solid var(--wb-line);
  border-radius: 14px;
  box-shadow: 0 3px 12px rgba(21, 42, 67, .035);
}
.st-key-workflow-mode [role="radiogroup"] { gap: .65rem; flex-wrap: wrap; }
.st-key-workflow-mode label {
  padding: .5rem 1rem;
  border: 1px solid var(--wb-line);
  border-radius: 9px;
  background: #f8fafc;
  min-height: 2.65rem;
}
.st-key-workflow-mode label:has(input:checked) {
  background: #e7f4f1;
  border-color: #78bcb2;
  color: var(--wb-accent-dark);
}
[data-testid="stRadio"] [role="radiogroup"] { row-gap: .65rem; }
[data-testid="stTabs"] [role="tablist"] {
  gap: .3rem;
  border-bottom: 1px solid var(--wb-line);
}
[data-testid="stTabs"] [role="tab"] {
  color: var(--wb-muted);
  padding: .65rem 1rem;
  min-height: 2.9rem;
}
[data-testid="stTabs"] [role="tab"][aria-selected="true"] {
  color: var(--wb-accent-dark);
  font-weight: 650;
}
[data-testid="stExpander"] {
  background: var(--wb-surface);
  border-radius: 12px;
}
[data-testid="stExpander"] details { border-color: var(--wb-line); border-radius: 12px; }
[data-testid="stExpander"] summary { color: var(--wb-ink); padding: .85rem 1rem; }
[data-testid="stFileUploaderDropzone"] {
  background: #f8fbfd;
  border: 1px dashed #a7b9c9;
  border-radius: 12px;
  padding: 1.4rem;
}
[data-testid="stDataFrame"], [data-testid="stTable"] {
  border: 1px solid var(--wb-line);
  border-radius: 10px;
}
[data-testid="stMetric"] {
  padding: 1rem 1.15rem;
  background: var(--wb-surface);
  border: 1px solid var(--wb-line);
  border-radius: 12px;
  min-height: 7rem;
}
[data-testid="stMetricLabel"] { color: var(--wb-muted); }
[data-testid="stMetricValue"] { color: var(--wb-ink); font-size: 1.75rem; }
[data-testid="stAlert"] { border-radius: 10px; }
.st-key-wb-downloads, .st-key-wb-results, .st-key-wb-panel {
  padding: 1.35rem;
  border: 1px solid var(--wb-line);
  border-radius: 14px;
  background: var(--wb-surface);
  box-shadow: 0 3px 16px rgba(21, 42, 67, .035);
}
.st-key-wb-downloads { border-top: 3px solid var(--wb-accent); }
.wb-hero {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 1.2rem;
  padding: 1.7rem 1.8rem;
  margin-bottom: .35rem;
  background: var(--wb-surface);
  border: 1px solid var(--wb-line);
  border-left: 4px solid var(--wb-accent);
  border-radius: 14px;
  box-shadow: 0 4px 20px rgba(21, 42, 67, .04);
}
.wb-hero-copy { flex: 1 1 24rem; min-width: 0; }
.wb-eyebrow {
  font-size: .7rem;
  font-weight: 700;
  letter-spacing: .17em;
  color: var(--wb-accent-dark);
  margin-bottom: .45rem;
}
.wb-hero h1 { margin: 0; padding: 0; font-size: 1.85rem; line-height: 1.4; }
.wb-hero p { margin: .55rem 0 0; color: var(--wb-muted); font-size: .95rem; }
.wb-hero-meta {
  max-width: 100%;
  background: #f4f8fb;
  border: 1px solid #e2e9ef;
  padding: .85rem 1rem;
  border-radius: 10px;
  overflow-wrap: anywhere;
}
.wb-hero-meta span { display: block; color: var(--wb-muted); font-size: .75rem; margin-bottom: .3rem; }
.wb-hero-meta strong { color: var(--wb-ink); font-size: .9rem; font-weight: 600; }
.wb-steps {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: .6rem;
  padding: .1rem 0;
  margin: .2rem 0 .5rem;
  list-style: none;
}
.wb-steps li {
  display: flex;
  align-items: center;
  gap: .6rem;
  padding: .7rem .85rem;
  color: var(--wb-muted);
  border: 1px solid var(--wb-line);
  border-radius: 9px;
  background: #f8fafc;
  font-size: .85rem;
  overflow-wrap: anywhere;
}
.wb-step-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.6rem;
  height: 1.6rem;
  flex: 0 0 1.6rem;
  border-radius: 50%;
  background: #e7edf3;
  color: var(--wb-muted);
  font-size: .75rem;
  font-weight: 700;
}
.wb-steps li[aria-current="step"] { background: #eaf6f3; color: var(--wb-accent-dark); border-color: #a0d0c8; font-weight: 600; }
.wb-steps li[aria-current="step"] .wb-step-index { background: var(--wb-accent); color: white; }
.wb-section { margin: .4rem 0 .8rem; }
.wb-section h2 { font-size: 1.25rem; padding: 0; margin: 0; }
.wb-section p { margin: .3rem 0 0; font-size: .9rem; color: var(--wb-muted); }
@media (max-width: 780px) {
  [data-testid="stMainBlockContainer"] { padding: 1.2rem 1rem 3rem; }
  .wb-hero { padding: 1.25rem; gap: .85rem; }
  .wb-hero h1 { font-size: 1.5rem; }
  .wb-hero-copy { flex-basis: 100%; }
  .wb-steps { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .wb-steps li { font-size: .8rem; padding: .65rem; }
  .st-key-wb-downloads, .st-key-wb-results, .st-key-wb-panel { padding: 1rem; }
  .st-key-workflow-mode { padding: .85rem; }
  .st-key-workflow-mode label { padding: .45rem .65rem; }
}
@media (prefers-reduced-motion: reduce) {
  [data-testid="stButton"] button,
  [data-testid="stDownloadButton"] button,
  [data-testid="stFormSubmitButton"] button { transition: none; }
}
@media print {
  .stApp { background: white; }
  [data-testid="stMainBlockContainer"] { max-width: none; padding: 0; }
  .wb-hero, .st-key-wb-downloads, .st-key-wb-results, .st-key-wb-panel { box-shadow: none; }
}
</style>
"""

STEPS = ("选择分析与公司", "准备并选定资料", "开始分析", "结果、复核与报告")


def apply_workbench_style() -> None:
    """Apply once near the page root, after ``st.set_page_config``."""
    st.markdown(WORKBENCH_CSS, unsafe_allow_html=True)


def _hero_markup(company: Mapping[str, object] | None = None) -> str:
    if company:
        label = str(company.get("short_name") or company.get("name") or "目标公司")
        details = " · ".join(str(company[k]) for k in ("code", "exchange") if company.get(k))
        meta = (f'<div class="wb-hero-meta"><span>当前研究对象</span><strong>{escape(label)}</strong>'
                + (f'<span style="margin-top:.35rem;margin-bottom:0">{escape(details)}</span>' if details else "")
                + "</div>")
    else:
        meta = '<div class="wb-hero-meta"><span>研究工作流</span><strong>分析 · 复核 · 留档</strong></div>'
    return ('<section class="wb-hero" aria-label="投研工作台">'
            '<div class="wb-hero-copy"><div class="wb-eyebrow">EVIDENCE-BASED RESEARCH</div>'
            '<h1>观点变迁 · 投研工作台</h1>'
            '<p>从原始资料到研究结论，让每一次判断有据可查。</p></div>' + meta + '</section>')


def render_hero(company: Mapping[str, object] | None = None) -> None:
    """Compact page identity; optional company text is HTML-escaped."""
    st.markdown(_hero_markup(company), unsafe_allow_html=True)


def render_steps(active: int | str = 0) -> None:
    """Show the four workflow steps. Highlight indicates location, not success."""
    if isinstance(active, str):
        active = STEPS.index(active) if active in STEPS else 0
    active = min(max(active, 0), len(STEPS) - 1)
    items = []
    for index, label in enumerate(STEPS):
        current = ' aria-current="step"' if index == active else ""
        items.append(f'<li{current}><span class="wb-step-index">{index + 1}</span><span>{label}</span></li>')
    st.markdown('<ol class="wb-steps" aria-label="分析流程">' + "".join(items) + '</ol>', unsafe_allow_html=True)


def render_section_heading(title: str, description: str = "") -> None:
    """Optional section heading for a result or report-download panel."""
    detail = f"<p>{escape(description)}</p>" if description else ""
    st.markdown(f'<div class="wb-section"><h2>{escape(title)}</h2>{detail}</div>', unsafe_allow_html=True)
