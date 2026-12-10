"""Local, presentation-only styling for the existing Streamlit workbench.

Combines two React Bits Pro visual languages:
- Browser Window: inset glass application frame, traffic lights, live capsule
  address bar with caret pulse, and thin accent loading hairline.
- ASCII Stream: flowing character glyphs riding ribbons of light in the
  signature indigo-violet-magenta spectrum (#5227FF -> #B550FA -> #FF9FFC),
  rendered as a non-intrusive ambient backdrop and hero ribbon banner.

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
  --wb-canvas: #05060b;
  --wb-window: rgba(11, 13, 21, .87);
  --wb-soft: #05060b;
  --wb-surface: rgba(17, 20, 31, .92);
  --wb-surface-elevated: rgba(24, 28, 44, .94);
  --wb-surface-inset: rgba(7, 9, 15, .92);
  --wb-ink: #f4f5fa;
  --wb-body: #d5d9e7;
  --wb-muted: #8f97ae;
  --wb-subtle: #656d84;
  --wb-stream-start: #5227ff;
  --wb-accent: #b550fa;
  --wb-accent-dark: #7c3aed;
  --wb-stream-end: #ff9ffc;
  --wb-accent-bright: #e0b3ff;
  --wb-accent-soft: rgba(181, 80, 250, .15);
  --wb-accent-border: rgba(181, 80, 250, .46);
  --wb-emerald: #34d399;
  --wb-amber: #fbbf24;
  --wb-rose: #fb7185;
  --wb-line: rgba(255, 255, 255, .09);
  --wb-line-strong: rgba(255, 255, 255, .17);
  --wb-shadow-window: 0 28px 90px rgba(0, 0, 0, .74), 0 0 80px rgba(82, 39, 255, .11), 0 0 0 1px rgba(255, 255, 255, .05);
  --wb-shadow-card: 0 12px 32px rgba(0, 0, 0, .38), inset 0 1px 0 rgba(255, 255, 255, .05);
  --wb-font-sans: "Inter", "SF Pro Display", "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  --wb-font-mono: "JetBrains Mono", "Cascadia Code", "SF Mono", Consolas, monospace;
}

/* ── Ambient Obsidian Canvas & ASCII Stream Backdrop ─────────────── */
.stApp {
  background-color: var(--wb-canvas);
  background-image:
    radial-gradient(ellipse 72% 45% at 18% -4%, rgba(82, 39, 255, .22), transparent 64%),
    radial-gradient(ellipse 62% 40% at 84% 6%, rgba(255, 159, 252, .12), transparent 62%),
    radial-gradient(ellipse 50% 35% at 50% 100%, rgba(181, 80, 250, .10), transparent 66%),
    radial-gradient(rgba(255, 255, 255, .04) 1px, transparent 1px);
  background-size: 100% 100%, 100% 100%, 100% 100%, 24px 24px;
  background-attachment: fixed;
  color: var(--wb-ink);
  font-family: var(--wb-font-sans);
  -webkit-font-smoothing: antialiased;
}
#wb-ascii-stream-canvas {
  position: fixed;
  inset: 0;
  width: 100vw;
  height: 100vh;
  z-index: 0;
  pointer-events: none;
  opacity: .56;
}
[data-testid="stAppViewContainer"],
[data-testid="stMain"] {
  position: relative;
  z-index: 1;
}
[data-testid="stHeader"] {
  background: rgba(5, 6, 11, .70);
  backdrop-filter: blur(14px);
  border-bottom: 1px solid rgba(255, 255, 255, .06);
}

/* ── Browser Window Main Inset Frame ─────────────────────────────── */
[data-testid="stMainBlockContainer"] {
  position: relative;
  z-index: 1;
  max-width: 1420px;
  margin: 1.1rem auto 3rem;
  padding: 1.45rem 2rem 3.5rem;
  background: linear-gradient(180deg, rgba(15, 18, 29, .88) 0%, rgba(10, 12, 20, .93) 100%);
  backdrop-filter: blur(18px);
  -webkit-backdrop-filter: blur(18px);
  border: 1px solid var(--wb-line-strong);
  border-radius: 20px;
  box-shadow: var(--wb-shadow-window), inset 0 1px 0 rgba(255, 255, 255, .07);
}
[data-testid="stSidebar"] {
  background: rgba(8, 10, 17, .94);
  backdrop-filter: blur(16px);
  border-right: 1px solid var(--wb-line);
}

/* ── Typography ──────────────────────────────────────────────────── */
.stApp h1, .stApp h2, .stApp h3, .stApp h4 {
  color: var(--wb-ink);
  font-weight: 650;
  letter-spacing: -.025em;
}
.stApp h1 { font-size: 1.95rem; line-height: 1.3; }
.stApp h2 { font-size: 1.42rem; line-height: 1.4; }
.stApp h3 { font-size: 1.16rem; line-height: 1.48; }
[data-testid="stCaptionContainer"] {
  color: var(--wb-muted);
  line-height: 1.7;
  font-size: .84rem;
}
[data-testid="stMarkdownContainer"] p {
  color: var(--wb-body);
  line-height: 1.75;
}
[data-testid="stMarkdownContainer"] strong { color: var(--wb-ink); }
[data-testid="stMarkdownContainer"] a {
  color: var(--wb-stream-end);
  text-decoration-color: rgba(255, 159, 252, .4);
  text-underline-offset: 3px;
}
[data-testid="stMarkdownContainer"] a:hover { color: #ffd4fd; }
[data-testid="stWidgetLabel"] {
  color: var(--wb-ink);
  font-weight: 500;
}
[data-testid="stText"] {
  color: var(--wb-body);
  font-family: var(--wb-font-sans);
  line-height: 1.72;
}
hr, [data-testid="stDivider"] { border-color: var(--wb-line); }

/* ── Inputs & Select Controls ────────────────────────────────────── */
[data-testid="stTextInput"] input,
[data-testid="stTextArea"] textarea,
[data-testid="stDateInput"] input {
  color: var(--wb-ink);
}
[data-testid="stTextInput"] input::placeholder,
[data-testid="stTextArea"] textarea::placeholder {
  color: var(--wb-subtle);
}
[data-testid="stTextInput"] [data-baseweb="input"],
[data-testid="stTextArea"] [data-baseweb="textarea"],
[data-testid="stDateInput"] [data-baseweb="input"],
[data-testid="stSelectbox"] [data-baseweb="select"] > div,
[data-testid="stMultiSelect"] [data-baseweb="select"] > div {
  background: var(--wb-surface-inset);
  border-color: var(--wb-line);
  border-radius: 10px;
  transition: border-color .18s ease, box-shadow .18s ease, background-color .18s ease;
}
[data-testid="stTextInput"] [data-baseweb="input"]:focus-within,
[data-testid="stTextArea"] [data-baseweb="textarea"]:focus-within,
[data-testid="stDateInput"] [data-baseweb="input"]:focus-within,
[data-testid="stSelectbox"] [data-baseweb="select"] > div:focus-within,
[data-testid="stMultiSelect"] [data-baseweb="select"] > div:focus-within {
  border-color: var(--wb-accent-border);
  box-shadow: 0 0 0 3px rgba(82, 39, 255, .24), 0 0 18px rgba(255, 159, 252, .12);
}

/* ── Buttons (Indigo-Violet-Pink Ribbon Glow) ────────────────────── */
[data-testid="stButton"] button,
[data-testid="stDownloadButton"] button,
[data-testid="stFormSubmitButton"] button,
[data-testid="stLinkButton"] a {
  border-radius: 10px;
  border: 1px solid var(--wb-line-strong);
  min-height: 2.65rem;
  font-weight: 600;
  letter-spacing: -.01em;
  transition: border-color .18s ease, background-color .18s ease, box-shadow .18s ease, transform .15s ease, color .18s ease;
}
[data-testid="stButton"] button[kind="secondary"],
[data-testid="stDownloadButton"] button,
[data-testid="stFormSubmitButton"] button[kind="secondary"],
[data-testid="stLinkButton"] a {
  color: var(--wb-ink);
  background: linear-gradient(180deg, rgba(28, 32, 48, .9) 0%, rgba(17, 20, 32, .95) 100%);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .07);
}
[data-testid="stButton"] button[kind="secondary"]:hover:not(:disabled),
[data-testid="stDownloadButton"] button:hover:not(:disabled),
[data-testid="stFormSubmitButton"] button[kind="secondary"]:hover:not(:disabled),
[data-testid="stLinkButton"] a:hover {
  background: linear-gradient(180deg, rgba(38, 42, 66, .95) 0%, rgba(24, 27, 45, .98) 100%);
  border-color: var(--wb-accent-border);
  color: #ffffff;
  box-shadow: 0 0 0 1px rgba(181, 80, 250, .24), 0 6px 22px rgba(82, 39, 255, .22);
}
[data-testid="stButton"] button[kind="primary"],
[data-testid="stDownloadButton"] button[kind="primary"],
[data-testid="stFormSubmitButton"] button[kind="primary"],
[data-testid="stLinkButton"] a[kind="primary"] {
  background: linear-gradient(135deg, #5227ff 0%, #9b3ef7 56%, #d96ef5 100%);
  border-color: rgba(255, 159, 252, .45);
  color: #ffffff;
  box-shadow: 0 6px 24px rgba(82, 39, 255, .42), inset 0 1px 0 rgba(255, 255, 255, .32);
}
[data-testid="stButton"] button[kind="primary"]:hover:not(:disabled),
[data-testid="stDownloadButton"] button[kind="primary"]:hover:not(:disabled),
[data-testid="stFormSubmitButton"] button[kind="primary"]:hover:not(:disabled) {
  background: linear-gradient(135deg, #643cff 0%, #b052ff 56%, #ff9ffc 100%);
  border-color: rgba(255, 198, 254, .72);
  color: #ffffff;
  box-shadow: 0 8px 30px rgba(181, 80, 250, .52), inset 0 1px 0 rgba(255, 255, 255, .4);
}
.stApp button:focus-visible, .stApp a:focus-visible {
  outline: 2px solid var(--wb-stream-end);
  outline-offset: 2px;
}
.stApp button:disabled { opacity: .45; box-shadow: none; }

/* ── Browser Window Top Tab Strip ────────────────────────────────── */
.st-key-wb-browser-nav {
  padding: .4rem;
  margin: .28rem 0 .85rem;
  background: var(--wb-surface-inset);
  border: 1px solid var(--wb-line);
  border-radius: 13px;
  box-shadow: inset 0 1px 4px rgba(0, 0, 0, .5);
}
.st-key-wb-browser-nav [data-testid="stButton"] button {
  min-height: 2.45rem;
  border-radius: 9px;
  font-size: .9rem;
}
.st-key-wb-browser-nav [data-testid="stButton"] button[kind="secondary"] {
  background: transparent;
  border-color: transparent;
  color: var(--wb-muted);
  box-shadow: none;
}
.st-key-wb-browser-nav [data-testid="stButton"] button[kind="secondary"]:hover:not(:disabled) {
  background: rgba(255, 255, 255, .05);
  border-color: rgba(255, 255, 255, .09);
  color: var(--wb-ink);
  box-shadow: none;
}

/* ── Workflow Mode Segmented Control ─────────────────────────────── */
.st-key-workflow-mode {
  padding: .95rem 1.15rem;
  background: var(--wb-surface);
  border: 1px solid var(--wb-line);
  border-radius: 14px;
  box-shadow: var(--wb-shadow-card);
}
.st-key-workflow-mode [role="radiogroup"] { gap: .6rem; flex-wrap: wrap; }
.st-key-workflow-mode label {
  padding: .48rem 1rem;
  border: 1px solid var(--wb-line);
  border-radius: 999px;
  background: var(--wb-surface-inset);
  min-height: 2.55rem;
  transition: border-color .18s ease, background-color .18s ease, box-shadow .18s ease;
}
.st-key-workflow-mode label:hover {
  border-color: var(--wb-line-strong);
  background: var(--wb-surface-elevated);
}
.st-key-workflow-mode label:has(input:checked) {
  background: linear-gradient(135deg, rgba(82, 39, 255, .24) 0%, rgba(255, 159, 252, .16) 100%);
  border-color: var(--wb-accent-border);
  color: #f6e7ff;
  box-shadow: 0 0 20px rgba(82, 39, 255, .25);
}
[data-testid="stRadio"] [role="radiogroup"] { row-gap: .6rem; }

/* ── Tabs ────────────────────────────────────────────────────────── */
[data-testid="stTabs"] [role="tablist"] {
  gap: .35rem;
  border-bottom: 1px solid var(--wb-line);
}
[data-testid="stTabs"] [role="tab"] {
  color: var(--wb-muted);
  padding: .65rem 1.05rem;
  min-height: 2.85rem;
  border-radius: 8px 8px 0 0;
  transition: color .15s ease, background-color .15s ease;
}
[data-testid="stTabs"] [role="tab"]:hover {
  color: var(--wb-ink);
  background: rgba(255, 255, 255, .03);
}
[data-testid="stTabs"] [role="tab"][aria-selected="true"] {
  color: var(--wb-stream-end);
  font-weight: 650;
}

/* ── Expanders, File Dropzone & Bordered Containers ──────────────── */
[data-testid="stExpander"] {
  background: var(--wb-surface);
  border-radius: 13px;
}
[data-testid="stExpander"] details {
  border: 1px solid var(--wb-line);
  border-radius: 13px;
  background: linear-gradient(180deg, rgba(22, 26, 40, .78) 0%, rgba(15, 18, 28, .92) 100%);
  transition: border-color .18s ease;
}
[data-testid="stExpander"] details:hover { border-color: var(--wb-line-strong); }
[data-testid="stExpander"] summary {
  color: var(--wb-ink);
  padding: .85rem 1.05rem;
  font-weight: 550;
}
[data-testid="stVerticalBlockBorderWrapper"] {
  background: linear-gradient(180deg, rgba(20, 24, 38, .78) 0%, rgba(13, 16, 26, .9) 100%);
  border-color: var(--wb-line);
  border-radius: 14px;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .04);
}
[data-testid="stFileUploaderDropzone"] {
  background: var(--wb-surface-inset);
  border: 1px dashed rgba(181, 80, 250, .38);
  border-radius: 13px;
  padding: 1.4rem;
  transition: border-color .18s ease, background-color .18s ease;
}
[data-testid="stFileUploaderDropzone"]:hover {
  border-color: var(--wb-stream-end);
  background: rgba(82, 39, 255, .08);
}
[data-testid="stDataFrame"], [data-testid="stTable"] {
  border: 1px solid var(--wb-line);
  border-radius: 12px;
  overflow: hidden;
}

/* ── Metrics (Tabular Glass Cards) ───────────────────────────────── */
[data-testid="stMetric"] {
  padding: 1.05rem 1.2rem;
  background: linear-gradient(180deg, rgba(23, 27, 43, .92) 0%, rgba(14, 17, 28, .96) 100%);
  border: 1px solid var(--wb-line);
  border-radius: 13px;
  min-height: 7rem;
  box-shadow: var(--wb-shadow-card);
  transition: border-color .18s ease, box-shadow .18s ease;
}
[data-testid="stMetric"]:hover {
  border-color: rgba(181, 80, 250, .32);
  box-shadow: 0 12px 30px rgba(82, 39, 255, .14), inset 0 1px 0 rgba(255, 255, 255, .07);
}
[data-testid="stMetricLabel"] {
  color: var(--wb-muted);
  font-size: .82rem;
}
[data-testid="stMetricValue"] {
  color: var(--wb-ink);
  font-size: 1.72rem;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  letter-spacing: -.02em;
}

/* ── Progress & Alerts ───────────────────────────────────────────── */
[data-testid="stProgress"] > div > div > div > div {
  background: linear-gradient(90deg, #5227ff 0%, #b550fa 55%, #ff9ffc 100%);
}
[data-testid="stAlert"] {
  border-radius: 12px;
  border: 1px solid var(--wb-line);
}

/* ── Scoped Glass Panels ─────────────────────────────────────────── */
.st-key-wb-downloads, .st-key-wb-results, .st-key-wb-panel {
  padding: 1.35rem 1.45rem;
  border: 1px solid var(--wb-line);
  border-radius: 15px;
  background: linear-gradient(180deg, rgba(22, 26, 40, .9) 0%, rgba(14, 17, 27, .96) 100%);
  box-shadow: var(--wb-shadow-card);
}
.st-key-wb-downloads {
  border-top: 2px solid var(--wb-accent);
  box-shadow: 0 -2px 26px rgba(82, 39, 255, .18), var(--wb-shadow-card);
}

/* ── Browser Window Hero + Integrated ASCII Stream Ribbon ────────── */
@keyframes wb-chrome-scan {
  0% { background-position: 0% 50%; }
  100% { background-position: 200% 50%; }
}
@keyframes wb-caret-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: .22; }
}
@keyframes wb-ascii-drift-a {
  0% { transform: translateX(0); }
  100% { transform: translateX(-50%); }
}
@keyframes wb-ascii-drift-b {
  0% { transform: translateX(-50%); }
  100% { transform: translateX(0); }
}
.wb-hero {
  position: relative;
  overflow: hidden;
  margin-bottom: .55rem;
  background: linear-gradient(180deg, rgba(19, 22, 36, .96) 0%, rgba(11, 13, 22, .98) 100%);
  border: 1px solid var(--wb-line-strong);
  border-radius: 16px;
  box-shadow: 0 18px 48px rgba(0, 0, 0, .48), 0 0 40px rgba(82, 39, 255, .12), inset 0 1px 0 rgba(255, 255, 255, .08);
}
.wb-chrome {
  position: relative;
  z-index: 2;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: .75rem 1rem;
  padding: .68rem 1.05rem;
  background: rgba(7, 9, 15, .92);
  border-bottom: 1px solid var(--wb-line);
}
.wb-chrome-left {
  display: flex;
  align-items: center;
  gap: .85rem;
}
.wb-traffic-lights {
  display: inline-flex;
  align-items: center;
  gap: .42rem;
}
.wb-dot {
  width: .68rem;
  height: .68rem;
  border-radius: 50%;
  display: inline-block;
  box-shadow: inset 0 1px 1px rgba(255, 255, 255, .32);
}
.wb-dot-close { background: #ff5f56; opacity: .9; }
.wb-dot-min { background: #ffbd2e; opacity: .9; }
.wb-dot-max { background: #27c93f; opacity: .9; }
.wb-chrome-nav {
  display: inline-flex;
  align-items: center;
  gap: .35rem;
  color: var(--wb-subtle);
  font-size: .78rem;
  user-select: none;
}
.wb-chrome-nav span {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.45rem;
  height: 1.45rem;
  border-radius: 6px;
  background: rgba(255, 255, 255, .035);
  border: 1px solid rgba(255, 255, 255, .06);
}
.wb-address-bar {
  flex: 1 1 18rem;
  max-width: 34rem;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: .45rem;
  padding: .34rem .82rem;
  background: rgba(15, 18, 29, .94);
  border: 1px solid var(--wb-line);
  border-radius: 999px;
  font-family: var(--wb-font-mono);
  font-size: .76rem;
  color: var(--wb-muted);
  box-shadow: inset 0 1px 2px rgba(0, 0, 0, .5);
  overflow: hidden;
}
.wb-address-lock {
  color: var(--wb-emerald);
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
}
.wb-address-scheme { color: var(--wb-subtle); flex: 0 0 auto; }
.wb-address-path {
  color: var(--wb-ink);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wb-address-caret {
  width: 2px;
  height: .88em;
  border-radius: 1px;
  background: var(--wb-stream-end);
  box-shadow: 0 0 8px var(--wb-stream-end);
  flex: 0 0 auto;
  animation: wb-caret-pulse 1.8s ease-in-out infinite;
}
.wb-chrome-badge {
  display: inline-flex;
  align-items: center;
  gap: .42rem;
  padding: .24rem .64rem;
  border-radius: 999px;
  background: rgba(82, 39, 255, .14);
  border: 1px solid rgba(181, 80, 250, .34);
  color: #f0d6ff;
  font-family: var(--wb-font-mono);
  font-size: .68rem;
  letter-spacing: .06em;
  white-space: nowrap;
}
.wb-chrome-pulse {
  width: .42rem;
  height: .42rem;
  border-radius: 50%;
  background: var(--wb-emerald);
  box-shadow: 0 0 8px rgba(52, 211, 153, .9);
}
.wb-chrome-progress {
  position: relative;
  z-index: 2;
  height: 2px;
  width: 100%;
  background: linear-gradient(90deg, transparent 0%, #5227ff 28%, #b550fa 50%, #ff9ffc 68%, transparent 100%);
  background-size: 200% 100%;
  animation: wb-chrome-scan 6.5s linear infinite;
}
.wb-hero-body {
  position: relative;
  overflow: hidden;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 1.2rem;
  padding: 1.55rem 1.7rem 1.6rem;
}

/* ── Hero ASCII Stream Ribbons of Light ──────────────────────────── */
.wb-ascii-ribbon {
  position: absolute;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  overflow: hidden;
  -webkit-mask-image: linear-gradient(90deg, rgba(0, 0, 0, .18) 0%, rgba(0, 0, 0, .92) 38%, rgba(0, 0, 0, .92) 72%, rgba(0, 0, 0, .12) 100%);
  mask-image: linear-gradient(90deg, rgba(0, 0, 0, .18) 0%, rgba(0, 0, 0, .92) 38%, rgba(0, 0, 0, .92) 72%, rgba(0, 0, 0, .12) 100%);
}
.wb-ascii-ribbon-svg {
  position: absolute;
  inset: -12% -6%;
  width: 112%;
  height: 124%;
  opacity: .72;
}
.wb-ascii-streams {
  position: absolute;
  inset: -10% -4%;
  display: flex;
  flex-direction: column;
  justify-content: space-evenly;
  transform: rotate(-4.5deg);
  font-family: var(--wb-font-mono);
  font-size: .72rem;
  letter-spacing: .16em;
  line-height: 1.25;
  white-space: nowrap;
  user-select: none;
}
.wb-ascii-row {
  display: inline-flex;
  width: max-content;
  background: linear-gradient(90deg, #5227ff 0%, #b550fa 45%, #ff9ffc 82%, #5227ff 100%);
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
  text-shadow: 0 0 18px rgba(181, 80, 250, .28);
}
.wb-ascii-row-1 { opacity: .26; animation: wb-ascii-drift-a 34s linear infinite; }
.wb-ascii-row-2 { opacity: .36; animation: wb-ascii-drift-b 26s linear infinite; }
.wb-ascii-row-3 { opacity: .28; animation: wb-ascii-drift-a 40s linear infinite; }
.wb-ascii-row-4 { opacity: .20; animation: wb-ascii-drift-b 30s linear infinite; }

.wb-hero-copy,
.wb-hero-meta {
  position: relative;
  z-index: 1;
}
.wb-hero-copy { flex: 1 1 24rem; min-width: 0; }
.wb-eyebrow {
  display: inline-flex;
  align-items: center;
  gap: .4rem;
  padding: .22rem .65rem;
  margin-bottom: .58rem;
  border-radius: 999px;
  background: linear-gradient(135deg, rgba(82, 39, 255, .24) 0%, rgba(255, 159, 252, .14) 100%);
  border: 1px solid rgba(255, 159, 252, .34);
  font-family: var(--wb-font-mono);
  font-size: .68rem;
  font-weight: 700;
  letter-spacing: .14em;
  color: #f3c8ff;
  backdrop-filter: blur(8px);
}
.wb-hero h1 {
  margin: 0;
  padding: 0;
  font-size: 1.82rem;
  line-height: 1.32;
  background: linear-gradient(180deg, #ffffff 10%, #e4d4ff 100%);
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
}
.wb-hero p {
  margin: .48rem 0 0;
  color: var(--wb-body);
  font-size: .92rem;
  text-shadow: 0 2px 12px rgba(5, 6, 11, .9);
}
.wb-hero-meta {
  max-width: 100%;
  min-width: 13rem;
  background: rgba(8, 10, 17, .82);
  backdrop-filter: blur(12px);
  border: 1px solid rgba(255, 255, 255, .13);
  padding: .85rem 1.08rem;
  border-radius: 12px;
  box-shadow: 0 10px 26px rgba(0, 0, 0, .42), inset 0 1px 0 rgba(255, 255, 255, .07);
  overflow-wrap: anywhere;
}
.wb-hero-meta span {
  display: block;
  color: var(--wb-muted);
  font-size: .72rem;
  letter-spacing: .04em;
  margin-bottom: .28rem;
}
.wb-hero-meta strong {
  color: var(--wb-ink);
  font-size: .94rem;
  font-weight: 650;
}
.wb-hero-meta .wb-hero-meta-sub {
  margin-top: .34rem;
  margin-bottom: 0;
  color: var(--wb-stream-end);
  font-family: var(--wb-font-mono);
  font-size: .74rem;
}

/* ── Workflow Stepper Strip ──────────────────────────────────────── */
.wb-steps {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: .6rem;
  padding: .15rem 0;
  margin: .25rem 0 .75rem;
  list-style: none;
}
.wb-steps li {
  display: flex;
  align-items: center;
  gap: .62rem;
  padding: .72rem .9rem;
  color: var(--wb-muted);
  border: 1px solid var(--wb-line);
  border-radius: 11px;
  background: var(--wb-surface-inset);
  font-size: .84rem;
  overflow-wrap: anywhere;
  transition: border-color .18s ease, background-color .18s ease;
}
.wb-step-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.6rem;
  height: 1.6rem;
  flex: 0 0 1.6rem;
  border-radius: 50%;
  background: rgba(255, 255, 255, .06);
  border: 1px solid var(--wb-line);
  color: var(--wb-muted);
  font-family: var(--wb-font-mono);
  font-size: .74rem;
  font-weight: 700;
}
.wb-steps li[aria-current="step"] {
  background: linear-gradient(135deg, rgba(82, 39, 255, .24) 0%, rgba(181, 80, 250, .14) 55%, rgba(20, 24, 38, .96) 100%);
  color: var(--wb-ink);
  border-color: var(--wb-accent-border);
  font-weight: 600;
  box-shadow: 0 0 24px rgba(82, 39, 255, .22), inset 0 1px 0 rgba(255, 255, 255, .1);
}
.wb-steps li[aria-current="step"] .wb-step-index {
  background: linear-gradient(135deg, #5227ff 0%, #b550fa 60%, #ff9ffc 100%);
  border-color: rgba(255, 255, 255, .32);
  color: #ffffff;
  box-shadow: 0 0 14px rgba(181, 80, 250, .65);
}

/* ── Section Heading ─────────────────────────────────────────────── */
.wb-section {
  margin: .45rem 0 .85rem;
  padding-bottom: .6rem;
  border-bottom: 1px solid var(--wb-line);
}
.wb-section h2 { font-size: 1.24rem; padding: 0; margin: 0; color: var(--wb-ink); }
.wb-section p { margin: .32rem 0 0; font-size: .88rem; color: var(--wb-muted); }

/* ── Responsive ──────────────────────────────────────────────────── */
@media (max-width: 780px) {
  [data-testid="stMainBlockContainer"] {
    margin: .5rem .45rem 2.2rem;
    padding: 1rem .95rem 2.5rem;
    border-radius: 14px;
  }
  .wb-chrome { padding: .6rem .8rem; }
  .wb-chrome-nav { display: none; }
  .wb-address-bar { order: 3; flex-basis: 100%; max-width: none; }
  .wb-hero-body { padding: 1.15rem 1.05rem; gap: .85rem; }
  .wb-hero h1 { font-size: 1.45rem; }
  .wb-hero-copy { flex-basis: 100%; }
  .wb-steps { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .wb-steps li { font-size: .8rem; padding: .62rem; }
  .st-key-wb-downloads, .st-key-wb-results, .st-key-wb-panel { padding: 1rem; }
  .st-key-workflow-mode { padding: .82rem; }
  .st-key-workflow-mode label { padding: .42rem .72rem; }
}

/* ── Reduced Motion ──────────────────────────────────────────────── */
@media (prefers-reduced-motion: reduce) {
  .wb-chrome-progress,
  .wb-address-caret,
  .wb-ascii-row-1,
  .wb-ascii-row-2,
  .wb-ascii-row-3,
  .wb-ascii-row-4 { animation: none; }
  [data-testid="stButton"] button,
  [data-testid="stDownloadButton"] button,
  [data-testid="stFormSubmitButton"] button,
  [data-testid="stLinkButton"] a,
  [data-testid="stMetric"],
  [data-testid="stExpander"] details,
  .wb-steps li { transition: none; }
}

/* ── Print Readability Override ──────────────────────────────────── */
@media print {
  #wb-ascii-stream-canvas,
  .wb-ascii-ribbon,
  .wb-chrome-progress { display: none !important; }
  .stApp {
    background: #ffffff !important;
    background-image: none !important;
    color: #111827 !important;
  }
  [data-testid="stMainBlockContainer"] {
    max-width: none;
    margin: 0;
    padding: 0;
    background: #ffffff !important;
    backdrop-filter: none !important;
    border: none !important;
    box-shadow: none !important;
  }
  .wb-hero, .st-key-wb-downloads, .st-key-wb-results, .st-key-wb-panel, [data-testid="stMetric"] {
    background: #ffffff !important;
    color: #111827 !important;
    border-color: #d1d5db !important;
    box-shadow: none !important;
  }
  .wb-hero h1 {
    background: none !important;
    -webkit-background-clip: border-box !important;
    background-clip: border-box !important;
    color: #111827 !important;
  }
  .wb-hero p, [data-testid="stMarkdownContainer"] p, [data-testid="stCaptionContainer"] {
    color: #374151 !important;
    text-shadow: none !important;
  }
}
</style>
"""

# Fixed local decorative backdrop inspired by React Bits Pro "ASCII Stream":
# streams of glyphs flowing along undulating funnel ribbons of light (#5227FF -> #FF9FFC).
# Contains zero user/company/document input and mounts a single idempotent canvas.
_ASCII_STREAM_SCRIPT = """
<script>
(() => {
  if (document.getElementById('wb-ascii-stream-canvas')) return;
  const host = document.querySelector('.stApp') || document.body;
  if (!host) return;
  const canvas = document.createElement('canvas');
  canvas.id = 'wb-ascii-stream-canvas';
  canvas.setAttribute('aria-hidden', 'true');
  host.insertBefore(canvas, host.firstChild);

  const ctx = canvas.getContext('2d');
  if (!ctx) return;

  const glyphs = ' .:-=+*#%@01/\\|:+=';
  const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let width = 0;
  let height = 0;
  let dpr = 1;
  let cols = 0;
  let rows = 0;
  const cellW = 16;
  const cellH = 20;

  function resize() {
    width = window.innerWidth || 1280;
    height = window.innerHeight || 800;
    dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    cols = Math.ceil(width / cellW) + 2;
    rows = Math.ceil(height / cellH) + 2;
  }
  resize();
  let resizeTimer = null;
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { resize(); if (reduceMotion) draw(0); }, 160);
  });

  function lerp(a, b, t) { return a + (b - a) * t; }
  function ribbonColor(t, alpha) {
    const c = Math.max(0, Math.min(1, t));
    let r, g, b;
    if (c < 0.52) {
      const k = c / 0.52;
      r = Math.round(lerp(82, 181, k));
      g = Math.round(lerp(39, 80, k));
      b = Math.round(lerp(255, 250, k));
    } else {
      const k = (c - 0.52) / 0.48;
      r = Math.round(lerp(181, 255, k));
      g = Math.round(lerp(80, 159, k));
      b = Math.round(lerp(250, 252, k));
    }
    return `rgba(${r},${g},${b},${alpha.toFixed(3)})`;
  }

  function draw(now) {
    ctx.clearRect(0, 0, width, height);
    const t = now * 0.00055;

    // Two undulating light ribbons in a subtle funnel geometry
    const ribbons = [
      { yBase: height * 0.22, amp: height * 0.11, freq: 2.4, phase: 0.4, spread: 74, dir: 1 },
      { yBase: height * 0.78, amp: height * 0.10, freq: 2.1, phase: 2.3, spread: 68, dir: -1 },
    ];

    ctx.font = '600 12px "JetBrains Mono", "Cascadia Code", Consolas, monospace';
    ctx.textBaseline = 'middle';

    for (const rb of ribbons) {
      // Soft ambient ribbon glow band
      const grad = ctx.createLinearGradient(0, rb.yBase - rb.spread, width, rb.yBase + rb.spread);
      grad.addColorStop(0.0, 'rgba(82, 39, 255, 0)');
      grad.addColorStop(0.25, 'rgba(82, 39, 255, 0.12)');
      grad.addColorStop(0.55, 'rgba(181, 80, 250, 0.14)');
      grad.addColorStop(0.82, 'rgba(255, 159, 252, 0.10)');
      grad.addColorStop(1.0, 'rgba(255, 159, 252, 0)');
      ctx.strokeStyle = grad;
      ctx.lineWidth = rb.spread * 0.75;
      ctx.beginPath();
      for (let x = 0; x <= width; x += 48) {
        const nx = x / Math.max(width, 1);
        const y = rb.yBase + Math.sin(nx * Math.PI * rb.freq + t * 1.15 * rb.dir + rb.phase) * rb.amp;
        if (x === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }

    for (let c = 0; c < cols; c++) {
      const x = c * cellW;
      const nx = x / Math.max(width, 1);
      // Funnel pinch near horizontal center, opening outward along edges
      const funnel = 0.55 + Math.abs(nx - 0.5) * 1.15;
      for (let r = 0; r < rows; r++) {
        const y = r * cellH;
        let energy = 0;
        let tint = nx;
        for (const rb of ribbons) {
          const centerY = rb.yBase + Math.sin(nx * Math.PI * rb.freq + t * 1.15 * rb.dir + rb.phase) * rb.amp;
          const dist = Math.abs(y - centerY) / (rb.spread * funnel);
          if (dist < 1.0) {
            const local = Math.pow(1 - dist, 1.85);
            if (local > energy) {
              energy = local;
              tint = (nx * 0.85 + 0.15 * Math.sin(t + r * 0.2));
            }
          }
        }
        if (energy < 0.14) continue;
        const flow = Math.floor(c * 0.65 - now * 0.0085 + r * 1.7 + Math.sin(c * 0.3 + t) * 2.2);
        const idx = Math.abs(Math.floor(energy * (glyphs.length - 1)) + (flow % 3)) % glyphs.length;
        const ch = glyphs[idx];
        if (ch === ' ') continue;
        ctx.fillStyle = ribbonColor(tint, Math.min(0.72, energy * 0.78));
        ctx.fillText(ch, x, y);
      }
    }
  }

  if (reduceMotion) {
    draw(0);
    return;
  }

  let lastFrame = 0;
  function tick(now) {
    if (!document.hidden && now - lastFrame >= 42) {
      lastFrame = now;
      draw(now);
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
})();
</script>
"""

_ASCII_TRACK_1 = (
    "· : - = + * # % @  VIEWPOINT // SOURCE-BACKED // EVIDENCE // FILING // DELTA // "
)
_ASCII_TRACK_2 = (
    ":: == ++ ** ## %% @@  FINANCIAL // RESEARCH // SYNTHESIS // AUDIT // TRACE // "
)
_ASCII_TRACK_3 = (
    ". . : - = + * # @  01 10 // VERIFIED // CITATION // GROUNDING // ARCHIVE // "
)
_ASCII_TRACK_4 = (
    "- - = + * # % @ :  RIBBON // STREAM // PERIOD // METRIC // CLAIM // REPORT // "
)

STEPS = ("选择分析与公司", "准备并选定资料", "开始分析", "结果、复核与报告")
_VIEW_ROUTES = {
    "新建分析": "workspace",
    "查询结果": "archive/results",
    "报告下载与打印": "archive/reports",
}
_MODE_SLUGS = {
    "financial": "financial",
    "research": "research",
    "comprehensive": "comprehensive",
}
_MODE_BADGES = {
    "financial": "FINANCIAL · VERIFIED",
    "research": "RESEARCH · VERIFIED",
    "comprehensive": "SYNTHESIS · VERIFIED",
}


def apply_workbench_style() -> None:
    """Apply once near the page root, after ``st.set_page_config``."""
    st.markdown(WORKBENCH_CSS, unsafe_allow_html=True)
    st.html(_ASCII_STREAM_SCRIPT, unsafe_allow_javascript=True)


def _active_route(
    company: Mapping[str, object] | None = None,
    *,
    view: str | None = None,
    mode: str | None = None,
) -> tuple[str, str]:
    """Build a display-only Browser Window address path and status badge."""
    active_view = view if view is not None else st.session_state.get("workflow-view")
    active_mode = mode if mode is not None else st.session_state.get("workflow-mode")
    base = _VIEW_ROUTES.get(str(active_view or ""), "workspace")
    mode_slug = _MODE_SLUGS.get(str(active_mode or ""), "")
    segments = ["viewpoint.local", base]
    if base == "workspace" and mode_slug:
        segments.append(mode_slug)
    if company:
        identifier = str(company.get("code") or company.get("short_name") or company.get("name") or "").strip()
        if identifier:
            segments.append(identifier)
    badge = _MODE_BADGES.get(mode_slug, "LOCAL · VERIFIED")
    return "/".join(segments), badge


def _ascii_ribbon_markup() -> str:
    """Pure CSS + SVG ASCII Stream ribbon layer inside the Browser Window hero."""
    svg = (
        '<svg class="wb-ascii-ribbon-svg" viewBox="0 0 1200 220" preserveAspectRatio="none" '
        'xmlns="http://www.w3.org/2000/svg">'
        '<defs>'
        '<linearGradient id="wb-ribbon-grad-a" x1="0%" y1="0%" x2="100%" y2="0%">'
        '<stop offset="0%" stop-color="#5227ff" stop-opacity="0"/>'
        '<stop offset="28%" stop-color="#5227ff" stop-opacity="0.34"/>'
        '<stop offset="60%" stop-color="#b550fa" stop-opacity="0.28"/>'
        '<stop offset="86%" stop-color="#ff9ffc" stop-opacity="0.22"/>'
        '<stop offset="100%" stop-color="#ff9ffc" stop-opacity="0"/>'
        '</linearGradient>'
        '<linearGradient id="wb-ribbon-grad-b" x1="0%" y1="0%" x2="100%" y2="0%">'
        '<stop offset="0%" stop-color="#ff9ffc" stop-opacity="0"/>'
        '<stop offset="32%" stop-color="#b550fa" stop-opacity="0.24"/>'
        '<stop offset="72%" stop-color="#5227ff" stop-opacity="0.30"/>'
        '<stop offset="100%" stop-color="#5227ff" stop-opacity="0"/>'
        '</linearGradient>'
        '<filter id="wb-ribbon-blur"><feGaussianBlur stdDeviation="16"/></filter>'
        '</defs>'
        '<path d="M-40,165 C220,55 460,185 760,92 C940,36 1080,82 1240,38" '
        'fill="none" stroke="url(#wb-ribbon-grad-a)" stroke-width="58" filter="url(#wb-ribbon-blur)"/>'
        '<path d="M-40,56 C240,145 520,38 820,128 C990,178 1110,124 1240,152" '
        'fill="none" stroke="url(#wb-ribbon-grad-b)" stroke-width="44" filter="url(#wb-ribbon-blur)"/>'
        '</svg>'
    )
    rows = (
        f'<div class="wb-ascii-row wb-ascii-row-1"><span>{_ASCII_TRACK_1 * 2}</span></div>'
        f'<div class="wb-ascii-row wb-ascii-row-2"><span>{_ASCII_TRACK_2 * 2}</span></div>'
        f'<div class="wb-ascii-row wb-ascii-row-3"><span>{_ASCII_TRACK_3 * 2}</span></div>'
        f'<div class="wb-ascii-row wb-ascii-row-4"><span>{_ASCII_TRACK_4 * 2}</span></div>'
    )
    return (
        '<div class="wb-ascii-ribbon" aria-hidden="true">'
        + svg
        + '<div class="wb-ascii-streams">'
        + rows
        + '</div></div>'
    )


def _hero_markup(
    company: Mapping[str, object] | None = None,
    *,
    view: str | None = None,
    mode: str | None = None,
) -> str:
    route_path, badge_label = _active_route(company, view=view, mode=mode)
    if company:
        label = str(company.get("short_name") or company.get("name") or "目标公司")
        details = " · ".join(str(company[k]) for k in ("code", "exchange") if company.get(k))
        meta = (
            f'<div class="wb-hero-meta"><span>当前研究对象</span><strong>{escape(label)}</strong>'
            + (f'<span class="wb-hero-meta-sub">{escape(details)}</span>' if details else "")
            + "</div>"
        )
    else:
        meta = (
            '<div class="wb-hero-meta"><span>研究工作流</span>'
            '<strong>分析 · 复核 · 留档</strong>'
            '<span class="wb-hero-meta-sub">SOURCE-BACKED ARCHIVE</span></div>'
        )
    chrome = (
        '<div class="wb-chrome" aria-hidden="true">'
        '<div class="wb-chrome-left">'
        '<div class="wb-traffic-lights">'
        '<span class="wb-dot wb-dot-close"></span>'
        '<span class="wb-dot wb-dot-min"></span>'
        '<span class="wb-dot wb-dot-max"></span>'
        '</div>'
        '<div class="wb-chrome-nav"><span>‹</span><span>›</span><span>↻</span></div>'
        '</div>'
        '<div class="wb-address-bar">'
        '<span class="wb-address-lock">'
        '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="3" y="11" width="18" height="11" rx="2"></rect>'
        '<path d="M7 11V7a5 5 0 0 1 10 0v4"></path></svg></span>'
        '<span class="wb-address-scheme">https://</span>'
        f'<span class="wb-address-path">{escape(route_path)}</span>'
        '<span class="wb-address-caret"></span>'
        '</div>'
        f'<div class="wb-chrome-badge"><span class="wb-chrome-pulse"></span><span>{escape(badge_label)}</span></div>'
        '</div>'
        '<div class="wb-chrome-progress" aria-hidden="true"></div>'
    )
    return (
        '<section class="wb-hero" aria-label="投研工作台">'
        + chrome
        + '<div class="wb-hero-body">'
        + _ascii_ribbon_markup()
        + '<div class="wb-hero-copy"><div class="wb-eyebrow">EVIDENCE-BASED RESEARCH</div>'
        '<h1>观点变迁 · 投研工作台</h1>'
        '<p>从原始资料到研究结论，让每一次判断有据可查。</p></div>'
        + meta
        + '</div></section>'
    )


def render_hero(
    company: Mapping[str, object] | None = None,
    *,
    view: str | None = None,
    mode: str | None = None,
) -> None:
    """Compact browser-window page identity with ASCII Stream ribbons; all text is HTML-escaped."""
    st.markdown(_hero_markup(company, view=view, mode=mode), unsafe_allow_html=True)


def render_steps(active: int | str = 0) -> None:
    """Show the four workflow steps. Highlight indicates location, not success."""
    if isinstance(active, str):
        active = STEPS.index(active) if active in STEPS else 0
    active = min(max(active, 0), len(STEPS) - 1)
    items = []
    for index, label in enumerate(STEPS):
        current = ' aria-current="step"' if index == active else ""
        items.append(f'<li{current}><span class="wb-step-index">{index + 1}</span><span>{label}</span></li>')
    st.markdown('<ol class="wb-steps" aria-label="分析流程">' + "".join(items) + "</ol>", unsafe_allow_html=True)


def render_section_heading(title: str, description: str = "") -> None:
    """Optional section heading for a result or report-download panel."""
    detail = f"<p>{escape(description)}</p>" if description else ""
    st.markdown(f'<div class="wb-section"><h2>{escape(title)}</h2>{detail}</div>', unsafe_allow_html=True)
