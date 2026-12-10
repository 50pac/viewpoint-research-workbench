"""Local, presentation-only styling for the existing Streamlit workbench.

Combines two Kedhareswer visual systems into one cohesive research workbench:
- Entry Hero (from MarkerWordmarkFooter): a huge hand-lettered marker-weight
  SVG wordmark ("Deep Check") with knockout overlaps, staggered stroke-draw
  reveal, damped-spring pointer/drag/kick physics, and four quiet editorial
  metadata columns with a live clock and organic lime status dot.
- Full-Page Architecture (from MosaicPromptTemplate): a living sticky WebGL
  sky (soft light mosaic -> diagonal slate prism -> spectral silk waves,
  re-tiling cell-by-cell on scroll with pointer light), liquid-glass cards
  with pointer-tracked sheen, ice-accent liquid primary buttons, platform
  chips, and crisp tabular financial typography.

The stylesheet uses semantic Streamlit test IDs and explicit container keys. It
does not alter widget visibility, positioning, state, or application behavior.
"""
from __future__ import annotations

import math
from html import escape
from typing import Mapping

import streamlit as st

# ── Hand-lettered marker SVG glyphs (baseline y=0, x-height 112, ascender -196) ──
_SX = 1.48
_STROKE = 30
_KNOCKOUT = 16

_GLYPHS: dict[str, dict[str, object]] = {
    "D": {
        "d": "M14 -184 L6 0 M14 -182 C72 -186 112 -148 110 -90 C108 -30 70 4 6 0",
        "w": 118,
        "asc": True,
        "desc": False,
    },
    "C": {
        "d": "M108 -148 C90 -182 54 -188 30 -174 C6 -158 4 -120 6 -84 C8 -34 32 4 68 2 C92 0 106 -18 114 -42",
        "w": 118,
        "asc": True,
        "desc": False,
    },
    "d": {
        "d": "M96 -60 C96 -98 76 -112 54 -112 C26 -112 8 -90 8 -56 C8 -22 26 0 54 0 C78 0 94 -16 96 -60 M100 -196 L94 0",
        "w": 108,
        "asc": True,
        "desc": False,
    },
    "e": {
        "d": "M12 -58 L96 -68 C96 -104 74 -116 52 -116 C26 -116 8 -92 8 -58 C8 -24 28 0 56 0 C78 0 92 -12 100 -28",
        "w": 108,
        "asc": False,
        "desc": False,
    },
    "p": {
        "d": "M16 -112 L7 74 M18 -60 C20 -96 42 -112 64 -112 C90 -112 104 -88 104 -56 C104 -20 84 0 56 0 C34 0 20 -14 14 -44",
        "w": 110,
        "asc": False,
        "desc": True,
    },
    "c": {
        "d": "M96 -94 C82 -114 60 -118 42 -114 C18 -108 6 -84 8 -54 C10 -20 30 0 58 0 C78 0 92 -10 100 -28",
        "w": 104,
        "asc": False,
        "desc": False,
    },
    "h": {
        "d": "M12 -196 L5 0 M10 -66 C20 -104 44 -114 64 -114 C88 -114 98 -94 96 -58 L93 0",
        "w": 104,
        "asc": True,
        "desc": False,
    },
    "k": {
        "d": "M12 -196 L4 0 M90 -112 L12 -46 M40 -72 L96 0",
        "w": 100,
        "asc": True,
        "desc": False,
    },
}

_HAND: tuple[tuple[int, int, int], ...] = (
    (-7, 6, -8),
    (7, -10, -12),
    (-6, 11, -8),
    (8, -6, -12),
    (-8, 8, -10),
    (10, -11, -12),
    (-7, 7, -10),
    (8, -8, -12),
    (-9, 9, -8),
)

_WORDMARK_LINES: tuple[tuple[str, int], ...] = (
    ("Deep", 0),
    ("Check", 112),
)


def _layout_wordmark(lines: tuple[tuple[str, int], ...] = _WORDMARK_LINES) -> dict[str, object]:
    """Lay out tilted, interlocking marker letters and compute a tight viewBox."""
    letters: list[dict[str, object]] = []
    base = 0.0
    index = 0
    min_x = math.inf
    max_x = -math.inf
    top = math.inf
    bottom = -math.inf

    for line_idx, (text, indent) in enumerate(lines):
        has_asc = any(_GLYPHS[ch]["asc"] for ch in text if ch in _GLYPHS)
        if line_idx > 0:
            base += 224.0 if has_asc else 138.0
        x = float(indent)
        for ch in text:
            glyph = _GLYPHS.get(ch)
            if not glyph:
                continue
            rot, dy, adv = _HAND[index % len(_HAND)]
            width = float(glyph["w"]) * _SX
            y = base + float(dy)
            strokes = ["M" + part.strip() for part in str(glyph["d"]).split("M") if part.strip()]
            letters.append({
                "ch": ch,
                "strokes": strokes,
                "x": x,
                "y": y,
                "w": width,
                "r": rot,
                "cx": x + width / 2.0,
                "cy": y - 60.0,
                "i": index,
            })
            min_x = min(min_x, x)
            max_x = max(max_x, x + width)
            top = min(top, y - (196.0 if glyph["asc"] else 118.0))
            bottom = max(bottom, y + (78.0 if glyph["desc"] else 20.0))
            x += width + float(adv)
            index += 1

    pad = 26.0
    return {
        "letters": letters,
        "vb": {
            "x": min_x - pad,
            "y": top - pad,
            "w": (max_x - min_x) + pad * 2.0,
            "h": (bottom - top) + pad * 2.0,
        },
    }


def _wordmark_svg_markup(label: str = "Deep Check") -> str:
    """Render the stroked SVG wordmark with dark knockout outlines and draw-in paths."""
    layout = _layout_wordmark()
    vb = layout["vb"]
    view_box = f"{vb['x']:.1f} {vb['y']:.1f} {vb['w']:.1f} {vb['h']:.1f}"
    groups: list[str] = []
    for letter in layout["letters"]:
        idx = int(letter["i"])
        lx = float(letter["x"])
        ly = float(letter["y"])
        lw = float(letter["w"])
        lr = int(letter["r"])
        cx = float(letter["cx"])
        cy = float(letter["cy"])
        strokes = letter["strokes"]
        knockouts = "".join(
            f'<path class="dc-dr" d="{d}" pathLength="1" stroke="#08080a" '
            f'stroke-width="{_STROKE + _KNOCKOUT}" style="--j:{j}"/>'
            for j, d in enumerate(strokes)
        )
        inks = "".join(
            f'<path class="dc-dr" d="{d}" pathLength="1" style="--j:{j}"/>'
            for j, d in enumerate(strokes)
        )
        groups.append(
            f'<g transform="translate({lx:.1f} {ly:.1f}) rotate({lr} {lw / 2.0:.1f} -60)">'
            f'<g class="dc-in" style="--i:{idx}">'
            f'<g class="dc-l" data-i="{idx}" data-cx="{cx:.1f}" data-cy="{cy:.1f}">'
            f'<g transform="scale({_SX} 1)">{knockouts}{inks}</g>'
            f"</g></g></g>"
        )
    return (
        f'<svg class="dc-svg" id="dc-wordmark-svg" viewBox="{view_box}" '
        f'preserveAspectRatio="xMidYMid meet" role="img" aria-label="{escape(label)}" '
        f'fill="none" stroke="#efe9dd" stroke-width="{_STROKE}" '
        f'stroke-linecap="round" stroke-linejoin="round">'
        + "".join(groups)
        + "</svg>"
    )


WORKBENCH_CSS = """
<style>
:root {
  --wb-canvas: #050506;
  --wb-soft: #050506;
  --wb-glass: rgba(24, 24, 29, .62);
  --wb-glass-strong: rgba(22, 22, 27, .78);
  --wb-surface: rgba(24, 24, 29, .66);
  --wb-surface-inset: rgba(10, 10, 13, .72);
  --wb-ink: #f5f5f6;
  --wb-bone: #efe9dd;
  --wb-body: rgba(245, 245, 246, .86);
  --wb-muted: #a3a3ab;
  --wb-subtle: #77777f;
  --wb-a1: #e8f6ff;
  --wb-a2: #a9dcff;
  --wb-a3: #5fb2f2;
  --wb-accent: #a9dcff;
  --wb-accent-dark: #5fb2f2;
  --wb-accent-ink: #06233a;
  --wb-glow: rgba(95, 178, 242, .42);
  --wb-lime: #b9f27c;
  --wb-amber: #f4c078;
  --wb-rose: #f38ba0;
  --wb-line: rgba(214, 228, 255, .13);
  --wb-line-strong: rgba(214, 228, 255, .24);
  --wb-shadow-glass: inset 0 0 0 1px rgba(214, 228, 255, .13), inset 0 1px 0 rgba(255, 255, 255, .10), 0 22px 58px rgba(0, 0, 0, .42);
  --wb-font-sans: ui-sans-serif, system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", Roboto, "Helvetica Neue", Arial, sans-serif;
  --wb-font-mono: ui-monospace, "SF Mono", "JetBrains Mono", "Cascadia Code", Consolas, monospace;
}

/* ── Living WebGL Mosaic Sky + Fallback Backdrop ─────────────────── */
.stApp {
  background:
    radial-gradient(62% 52% at 50% 42%, rgba(42, 43, 54, .88), transparent 72%),
    radial-gradient(76% 56% at 82% 108%, rgba(43, 27, 45, .82), transparent 70%),
    #050506;
  color: var(--wb-ink);
  font-family: var(--wb-font-sans);
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
}
#dc-mosaic-sky {
  position: fixed;
  inset: 0;
  width: 100vw;
  height: 100vh;
  z-index: 0;
  pointer-events: none;
  overflow: hidden;
}
#dc-mosaic-sky canvas {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  display: block;
}
#dc-mosaic-sky .dc-sky-grain {
  position: absolute;
  inset: 0;
  background: linear-gradient(180deg, rgba(5, 5, 6, .48), transparent 18%, transparent 72%, rgba(5, 5, 6, .66));
  pointer-events: none;
}
[data-testid="stAppViewContainer"],
[data-testid="stMain"] {
  position: relative;
  z-index: 1;
}
[data-testid="stHeader"] {
  background: rgba(8, 8, 10, .54);
  backdrop-filter: blur(18px) saturate(140%);
  -webkit-backdrop-filter: blur(18px) saturate(140%);
  border-bottom: 1px solid var(--wb-line);
}
[data-testid="stMainBlockContainer"] {
  position: relative;
  z-index: 1;
  max-width: 1260px;
  padding: 1.5rem 2.2rem 4.2rem;
}
[data-testid="stSidebar"] {
  background: rgba(10, 10, 13, .82);
  backdrop-filter: blur(22px) saturate(140%);
  border-right: 1px solid var(--wb-line);
}

/* ── Typography ──────────────────────────────────────────────────── */
.stApp h1, .stApp h2, .stApp h3, .stApp h4 {
  color: var(--wb-ink);
  font-weight: 600;
  letter-spacing: -.02em;
}
.stApp h1 { font-size: 1.85rem; line-height: 1.3; }
.stApp h2 { font-size: 1.4rem; line-height: 1.38; }
.stApp h3 { font-size: 1.12rem; line-height: 1.48; }
[data-testid="stCaptionContainer"] {
  color: var(--wb-muted);
  line-height: 1.7;
  font-size: .84rem;
}
[data-testid="stMarkdownContainer"] p {
  color: var(--wb-body);
  line-height: 1.76;
}
[data-testid="stMarkdownContainer"] strong { color: #ffffff; }
[data-testid="stMarkdownContainer"] a {
  color: var(--wb-a2);
  text-decoration-color: rgba(169, 220, 255, .42);
  text-underline-offset: 3px;
}
[data-testid="stMarkdownContainer"] a:hover { color: var(--wb-a1); }
[data-testid="stWidgetLabel"] { color: var(--wb-ink); font-weight: 500; }
[data-testid="stText"] {
  color: var(--wb-body);
  font-family: var(--wb-font-sans);
  line-height: 1.72;
}
hr, [data-testid="stDivider"] { border-color: var(--wb-line); }

/* ── Liquid Glass Inputs & Selectors ─────────────────────────────── */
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
  backdrop-filter: blur(16px);
  border-color: var(--wb-line);
  border-radius: 12px;
  transition: border-color .22s ease, box-shadow .22s ease;
}
[data-testid="stTextInput"] [data-baseweb="input"]:focus-within,
[data-testid="stTextArea"] [data-baseweb="textarea"]:focus-within,
[data-testid="stDateInput"] [data-baseweb="input"]:focus-within,
[data-testid="stSelectbox"] [data-baseweb="select"] > div:focus-within,
[data-testid="stMultiSelect"] [data-baseweb="select"] > div:focus-within {
  border-color: rgba(169, 220, 255, .42);
  box-shadow: 0 0 0 4px rgba(169, 220, 255, .10);
}

/* ── Ice Liquid Primary & Glass Ghost Buttons ────────────────────── */
[data-testid="stButton"] button,
[data-testid="stDownloadButton"] button,
[data-testid="stFormSubmitButton"] button,
[data-testid="stLinkButton"] a {
  border-radius: 12px;
  border: 1px solid var(--wb-line);
  min-height: 2.65rem;
  font-weight: 560;
  letter-spacing: -.005em;
  transition: background .2s ease, border-color .2s ease, filter .2s ease, transform .22s cubic-bezier(.16, 1, .3, 1), box-shadow .22s ease;
}
[data-testid="stButton"] button[kind="secondary"],
[data-testid="stDownloadButton"] button,
[data-testid="stFormSubmitButton"] button[kind="secondary"],
[data-testid="stLinkButton"] a {
  color: var(--wb-ink);
  background: linear-gradient(180deg, rgba(255, 255, 255, .09), rgba(255, 255, 255, .04));
  backdrop-filter: blur(14px);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .10), 0 8px 20px rgba(0, 0, 0, .28);
}
[data-testid="stButton"] button[kind="secondary"]:hover:not(:disabled),
[data-testid="stDownloadButton"] button:hover:not(:disabled),
[data-testid="stFormSubmitButton"] button[kind="secondary"]:hover:not(:disabled),
[data-testid="stLinkButton"] a:hover {
  background: linear-gradient(180deg, rgba(255, 255, 255, .16), rgba(255, 255, 255, .07));
  border-color: rgba(214, 228, 255, .28);
  color: #ffffff;
}
[data-testid="stButton"] button[kind="primary"],
[data-testid="stDownloadButton"] button[kind="primary"],
[data-testid="stFormSubmitButton"] button[kind="primary"],
[data-testid="stLinkButton"] a[kind="primary"] {
  background: linear-gradient(160deg, var(--wb-a1), var(--wb-a2) 52%, var(--wb-a3));
  border-color: rgba(232, 246, 255, .55);
  color: var(--wb-accent-ink);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .55), 0 6px 22px var(--wb-glow);
}
[data-testid="stButton"] button[kind="primary"] *,
[data-testid="stDownloadButton"] button[kind="primary"] *,
[data-testid="stFormSubmitButton"] button[kind="primary"] *,
[data-testid="stLinkButton"] a[kind="primary"] * {
  color: var(--wb-accent-ink) !important;
}
[data-testid="stButton"] button[kind="primary"]:hover:not(:disabled),
[data-testid="stDownloadButton"] button[kind="primary"]:hover:not(:disabled),
[data-testid="stFormSubmitButton"] button[kind="primary"]:hover:not(:disabled) {
  filter: brightness(1.06);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .65), 0 8px 28px rgba(95, 178, 242, .56);
}
.stApp button:focus-visible, .stApp a:focus-visible {
  outline: 2px solid var(--wb-a2);
  outline-offset: 3px;
}
.stApp button:disabled { opacity: .4; box-shadow: none; }

/* ── Floating Glass Nav Pill Bar (Mosaic Header Feel) ────────────── */
.st-key-wb-browser-nav {
  padding: .42rem;
  margin: .3rem 0 .9rem;
  background: rgba(20, 20, 24, .58);
  backdrop-filter: blur(22px) saturate(150%);
  -webkit-backdrop-filter: blur(22px) saturate(150%);
  border: 1px solid var(--wb-line);
  border-radius: 16px;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .08), 0 14px 36px rgba(0, 0, 0, .34);
}
.st-key-wb-browser-nav [data-testid="stButton"] button {
  min-height: 2.5rem;
  border-radius: 11px;
  font-size: .9rem;
}
.st-key-wb-browser-nav [data-testid="stButton"] button[kind="secondary"] {
  background: transparent;
  border-color: transparent;
  color: rgba(245, 245, 246, .76);
  box-shadow: none;
  backdrop-filter: none;
}
.st-key-wb-browser-nav [data-testid="stButton"] button[kind="secondary"]:hover:not(:disabled) {
  background: rgba(255, 255, 255, .08);
  border-color: rgba(255, 255, 255, .10);
  color: #ffffff;
}

/* ── Mosaic Platform-Chip Mode Selector ──────────────────────────── */
.st-key-workflow-mode {
  padding: 1rem 1.2rem;
  background: var(--wb-glass);
  backdrop-filter: blur(24px) saturate(150%);
  -webkit-backdrop-filter: blur(24px) saturate(150%);
  border-radius: 20px;
  box-shadow: var(--wb-shadow-glass);
}
.st-key-workflow-mode [role="radiogroup"] { gap: .55rem; flex-wrap: wrap; }
.st-key-workflow-mode label {
  padding: .45rem 1rem;
  border-radius: 11px;
  border: 1px solid rgba(255, 255, 255, .07);
  background: linear-gradient(180deg, rgba(255, 255, 255, .085), rgba(255, 255, 255, .04));
  min-height: 2.45rem;
  transition: color .2s ease, background .2s ease, border-color .2s ease, box-shadow .2s ease;
}
.st-key-workflow-mode label:hover {
  background: linear-gradient(180deg, rgba(255, 255, 255, .14), rgba(255, 255, 255, .07));
}
.st-key-workflow-mode label:has(input:checked) {
  background: linear-gradient(180deg, rgba(169, 220, 255, .20), rgba(95, 178, 242, .09));
  border-color: rgba(169, 220, 255, .42);
  color: #ffffff;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .18), 0 0 18px rgba(95, 178, 242, .18);
}
[data-testid="stRadio"] [role="radiogroup"] { row-gap: .6rem; }

/* ── Liquid Glass Cards, Tabs, Expanders, Metrics ────────────────── */
[data-testid="stTabs"] [role="tablist"] {
  gap: .35rem;
  border-bottom: 1px solid var(--wb-line);
}
[data-testid="stTabs"] [role="tab"] {
  color: var(--wb-muted);
  padding: .62rem 1rem;
  min-height: 2.8rem;
}
[data-testid="stTabs"] [role="tab"][aria-selected="true"] {
  color: var(--wb-a2);
  font-weight: 600;
}
[data-testid="stExpander"] {
  background: transparent;
  border-radius: 18px;
}
[data-testid="stExpander"] details {
  border: 1px solid var(--wb-line);
  border-radius: 18px;
  background: linear-gradient(180deg, rgba(255, 255, 255, .065), rgba(255, 255, 255, .025)), rgba(12, 12, 16, .52);
  backdrop-filter: blur(20px) saturate(140%);
  -webkit-backdrop-filter: blur(20px) saturate(140%);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .10), 0 14px 34px rgba(0, 0, 0, .28);
  transition: border-color .22s ease;
}
[data-testid="stExpander"] details:hover { border-color: var(--wb-line-strong); }
[data-testid="stExpander"] summary {
  color: var(--wb-ink);
  padding: .88rem 1.1rem;
  font-weight: 560;
}
[data-testid="stVerticalBlockBorderWrapper"] {
  background: linear-gradient(180deg, rgba(255, 255, 255, .065), rgba(255, 255, 255, .025)), rgba(14, 14, 18, .56);
  backdrop-filter: blur(22px) saturate(145%);
  -webkit-backdrop-filter: blur(22px) saturate(145%);
  border-color: var(--wb-line);
  border-radius: 20px;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .10), 0 18px 46px rgba(0, 0, 0, .32);
}
[data-testid="stFileUploaderDropzone"] {
  background: rgba(12, 12, 16, .56);
  backdrop-filter: blur(18px);
  border: 1px dashed rgba(169, 220, 255, .30);
  border-radius: 16px;
  padding: 1.4rem;
  transition: border-color .2s ease, background-color .2s ease;
}
[data-testid="stFileUploaderDropzone"]:hover {
  border-color: var(--wb-a2);
  background: rgba(169, 220, 255, .06);
}
[data-testid="stDataFrame"], [data-testid="stTable"] {
  border: 1px solid var(--wb-line);
  border-radius: 14px;
  overflow: hidden;
}
[data-testid="stMetric"] {
  padding: 1.1rem 1.25rem;
  background: linear-gradient(180deg, rgba(255, 255, 255, .075), rgba(255, 255, 255, .028)), rgba(14, 14, 18, .54);
  backdrop-filter: blur(20px) saturate(145%);
  -webkit-backdrop-filter: blur(20px) saturate(145%);
  border: 1px solid var(--wb-line);
  border-radius: 18px;
  min-height: 7rem;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .11), 0 16px 38px rgba(0, 0, 0, .28);
  transition: border-color .22s ease, transform .28s cubic-bezier(.16, 1, .3, 1);
}
[data-testid="stMetric"]:hover {
  border-color: rgba(169, 220, 255, .32);
  transform: translateY(-2px);
}
[data-testid="stMetricLabel"] { color: var(--wb-muted); font-size: .8rem; }
[data-testid="stMetricValue"] {
  color: #ffffff;
  font-size: 1.76rem;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  letter-spacing: -.03em;
}
[data-testid="stProgress"] > div > div > div > div {
  background: linear-gradient(90deg, var(--wb-a3), var(--wb-a1));
}
[data-testid="stAlert"] {
  border-radius: 14px;
  border: 1px solid var(--wb-line);
  backdrop-filter: blur(16px);
}
.st-key-wb-downloads, .st-key-wb-results, .st-key-wb-panel {
  padding: 1.45rem 1.55rem;
  border-radius: 22px;
  background: linear-gradient(180deg, rgba(255, 255, 255, .08), rgba(255, 255, 255, .03)), rgba(14, 14, 18, .58);
  backdrop-filter: blur(24px) saturate(150%);
  -webkit-backdrop-filter: blur(24px) saturate(150%);
  box-shadow: var(--wb-shadow-glass);
}
.st-key-wb-downloads {
  box-shadow: inset 0 0 0 1px rgba(169, 220, 255, .24), inset 0 1px 0 rgba(255, 255, 255, .18), 0 24px 64px rgba(0, 0, 0, .38), 0 0 56px -22px var(--wb-glow);
}

/* ── Deep Check Entry Hero (Marker Wordmark over Liquid Glass) ───── */
.wb-hero.dc-root {
  --mx: 50%;
  --my: 0%;
  position: relative;
  isolation: isolate;
  overflow: hidden;
  width: 100%;
  display: flex;
  flex-direction: column;
  padding: clamp(22px, 2.8vw, 38px) clamp(22px, 3vw, 40px) clamp(18px, 2.4vw, 28px);
  margin-bottom: .55rem;
  background:
    radial-gradient(460px circle at var(--mx) var(--my), rgba(255, 255, 255, .07), transparent 58%),
    linear-gradient(180deg, rgba(20, 20, 25, .64), rgba(10, 10, 13, .76));
  backdrop-filter: blur(24px) saturate(145%);
  -webkit-backdrop-filter: blur(24px) saturate(145%);
  color: var(--wb-bone);
  border-radius: 24px;
  box-shadow: var(--wb-shadow-glass);
  touch-action: pan-y;
}
.dc-stage {
  position: relative;
  width: 100%;
  height: clamp(190px, 23vw, 280px);
  display: block;
}
.dc-svg {
  position: absolute;
  left: 0;
  top: 0;
  width: 100%;
  height: 100%;
  max-width: none;
  display: block;
  overflow: visible;
  cursor: default;
  filter: drop-shadow(0 8px 28px rgba(0, 0, 0, .48));
}
.dc-in, .dc-in > g {
  transform-box: fill-box;
  transform-origin: center;
}
@keyframes dc-letter-enter {
  from { opacity: .88; transform: translateY(10px); }
  to { opacity: 1; transform: none; }
}
@keyframes dc-col-rise {
  from { opacity: .92; transform: translateY(6px); }
  to { opacity: 1; transform: none; }
}
.dc-in {
  animation: dc-letter-enter .65s cubic-bezier(.2, .7, .1, 1) both;
  animation-delay: calc(var(--i) * 40ms);
}
.dc-dr {
  stroke-dasharray: none;
  stroke-dashoffset: 0;
}
.dc-l { cursor: grab; touch-action: none; }
.dc-root[data-drag], .dc-root[data-drag] .dc-l { cursor: grabbing; }

/* Four quiet uppercase editorial columns below the wordmark */
.dc-cols {
  position: relative;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 20px 24px;
  padding-top: clamp(18px, 2.2vw, 28px);
  margin-top: clamp(8px, 1.2vw, 14px);
  border-top: 1px solid rgba(214, 228, 255, .14);
  font-size: 11px;
  line-height: 1.5;
  letter-spacing: .09em;
  text-transform: uppercase;
}
.dc-rise {
  animation: dc-col-rise .55s cubic-bezier(.2, .7, .1, 1) both;
  animation-delay: calc(120ms + var(--i) * 50ms);
}
.dc-h {
  color: rgba(239, 233, 221, .46);
  margin: 0 0 8px;
  font-weight: 500;
}
.dc-val {
  color: #f5f5f6;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: .02em;
  text-transform: none;
  margin: 0;
  overflow-wrap: anywhere;
}
.dc-sub {
  color: var(--wb-a2);
  font-size: 11px;
  font-family: var(--wb-font-mono);
  letter-spacing: .03em;
  text-transform: none;
  margin: 4px 0 0;
  overflow-wrap: anywhere;
}
.dc-list { list-style: none; margin: 0; padding: 0; }
.dc-list li + li { margin-top: 3px; }
.dc-link-item {
  position: relative;
  display: inline-block;
  padding: 1px 0;
  color: rgba(245, 245, 246, .84);
  transition: transform .42s cubic-bezier(.2, .7, .1, 1), color .25s ease;
}
.dc-link-item::after {
  content: "";
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 1px;
  background: var(--wb-a2);
  transform: scaleX(0);
  transform-origin: right center;
  transition: transform .45s cubic-bezier(.2, .7, .1, 1);
}
.dc-link-item:hover { transform: translateX(4px); color: #ffffff; }
.dc-link-item:hover::after { transform: scaleX(1); transform-origin: left center; }
.dc-time {
  margin: 6px 0 0;
  color: rgba(245, 245, 246, .76);
  font-family: var(--wb-font-mono);
  font-variant-numeric: tabular-nums;
}
.dc-avail {
  margin: 4px 0 0;
  display: flex;
  align-items: center;
  gap: 8px;
  color: rgba(245, 245, 246, .78);
}
.dc-dot {
  position: relative;
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--wb-lime);
}
.dc-dot::after {
  content: "";
  position: absolute;
  inset: -4px;
  border-radius: 50%;
  border: 1px solid var(--wb-lime);
  opacity: 0;
  animation: dc-ping 2.8s ease-out infinite;
}
@keyframes dc-ping {
  0% { opacity: .72; transform: scale(.5); }
  100% { opacity: 0; transform: scale(1.65); }
}

/* ── Workflow Stepper Strip (Glass Chips with Ice Highlight) ─────── */
.wb-steps {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: .6rem;
  padding: .15rem 0;
  margin: .3rem 0 .85rem;
  list-style: none;
}
.wb-steps li {
  display: flex;
  align-items: center;
  gap: .62rem;
  padding: .72rem .92rem;
  color: var(--wb-muted);
  border: 1px solid var(--wb-line);
  border-radius: 13px;
  background: rgba(16, 16, 20, .54);
  backdrop-filter: blur(18px);
  font-size: .83rem;
  overflow-wrap: anywhere;
  transition: border-color .2s ease, background-color .2s ease, color .2s ease, box-shadow .2s ease;
}
.wb-step-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.55rem;
  height: 1.55rem;
  flex: 0 0 1.55rem;
  border-radius: 8px;
  background: rgba(255, 255, 255, .06);
  border: 1px solid rgba(255, 255, 255, .10);
  color: var(--wb-muted);
  font-family: var(--wb-font-mono);
  font-size: .72rem;
  font-weight: 700;
}
.wb-steps li[aria-current="step"] {
  background: linear-gradient(180deg, rgba(169, 220, 255, .16), rgba(95, 178, 242, .06)), rgba(18, 18, 24, .68);
  color: #ffffff;
  border-color: rgba(169, 220, 255, .44);
  font-weight: 600;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .16), 0 10px 28px rgba(0, 0, 0, .28), 0 0 28px -12px var(--wb-glow);
}
.wb-steps li[aria-current="step"] .wb-step-index {
  background: linear-gradient(160deg, var(--wb-a1), var(--wb-a2) 52%, var(--wb-a3));
  border-color: transparent;
  color: var(--wb-accent-ink);
}

/* ── Mosaic Kicker + Section Heading ─────────────────────────────── */
.wb-section {
  margin: .55rem 0 .9rem;
  padding-bottom: .65rem;
  border-bottom: 1px solid var(--wb-line);
}
.wb-section-kicker {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 24px;
  padding: 0 10px;
  margin-bottom: 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: .08em;
  text-transform: uppercase;
  color: #d8d8dd;
  background: rgba(255, 255, 255, .06);
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, .10);
}
.wb-section-kicker i {
  width: 6px;
  height: 6px;
  border-radius: 1.5px;
  background: var(--wb-a2);
  box-shadow: 0 0 10px var(--wb-a2);
}
.wb-section h2 { font-size: 1.32rem; padding: 0; margin: 0; color: #ffffff; }
.wb-section p { margin: .34rem 0 0; font-size: .88rem; color: var(--wb-muted); }

/* ── Responsive ──────────────────────────────────────────────────── */
@media (max-width: 820px) {
  [data-testid="stMainBlockContainer"] { padding: 1.1rem 1rem 3rem; }
  .dc-cols { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .wb-steps { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .wb-steps li { font-size: .8rem; padding: .62rem; }
  .st-key-wb-downloads, .st-key-wb-results, .st-key-wb-panel { padding: 1.05rem; }
  .st-key-workflow-mode { padding: .85rem; }
}
@media (max-width: 540px) {
  .dc-cols { grid-template-columns: 1fr; gap: 16px; }
}

/* ── Reduced Motion ──────────────────────────────────────────────── */
@media (prefers-reduced-motion: reduce) {
  .dc-in, .dc-rise, .dc-dr { animation: none; opacity: 1; transform: none; stroke-dashoffset: 0; }
  .dc-l { cursor: default; }
  .dc-dot::after { animation: none; }
  .dc-link-item, .dc-link-item::after,
  [data-testid="stMetric"],
  [data-testid="stButton"] button,
  [data-testid="stDownloadButton"] button,
  [data-testid="stFormSubmitButton"] button { transition: none; }
}

/* ── Print Readability Override ──────────────────────────────────── */
@media print {
  #dc-mosaic-sky { display: none !important; }
  .stApp { background: #ffffff !important; color: #111827 !important; }
  [data-testid="stMainBlockContainer"] { max-width: none; padding: 0; }
  .wb-hero.dc-root, .st-key-wb-downloads, .st-key-wb-results, .st-key-wb-panel, [data-testid="stMetric"] {
    background: #ffffff !important;
    backdrop-filter: none !important;
    color: #111827 !important;
    border-color: #d1d5db !important;
    box-shadow: none !important;
  }
  .dc-svg { stroke: #111827 !important; filter: none !important; }
  .dc-svg path[stroke="#08080a"] { stroke: #ffffff !important; }
  .dc-val, .dc-h, .dc-sub, .dc-time, .dc-avail,
  [data-testid="stMarkdownContainer"] p, [data-testid="stCaptionContainer"] {
    color: #374151 !important;
  }
}
</style>
"""

# Fixed local script combining:
# 1) MosaicPromptTemplate WebGL Sky (mosaic -> prism -> waves, re-tiling on scroll + pointer light)
# 2) MarkerWordmarkFooter damped-spring physics for "Deep Check" + pointer sheen + live clock
# Zero user/company/document data enters this script; singleton guards prevent duplicate mounts on rerun.
_DEEPCHECK_MOSAIC_SCRIPT = """
<script>
(() => {
  /* ── 1. Living WebGL Mosaic Sky (idempotent singleton) ── */
  function mountMosaicSky() {
    if (document.getElementById('dc-mosaic-sky')) return;
    const host = document.querySelector('.stApp') || document.body;
    if (!host) return;
    const sky = document.createElement('div');
    sky.id = 'dc-mosaic-sky';
    sky.setAttribute('aria-hidden', 'true');
    const grain = document.createElement('div');
    grain.className = 'dc-sky-grain';
    const canvas = document.createElement('canvas');
    sky.appendChild(canvas);
    sky.appendChild(grain);
    host.insertBefore(sky, host.firstChild);

    const gl = canvas.getContext('webgl', { antialias: false, premultipliedAlpha: false, powerPreference: 'low-power' });
    if (!gl) { canvas.remove(); return; }

    const VERT = 'attribute vec2 aPos;void main(){gl_Position=vec4(aPos,0.0,1.0);}';
    const FRAG = `precision highp float;
uniform vec2 uRes;
uniform float uTime;
uniform float uMix;
uniform vec2 uPtr;
uniform float uPtrOn;
uniform vec3 uAccent;

float hash(vec2 p){ p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }
float noise(vec2 p){
  vec2 i = floor(p); vec2 f = fract(p); vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x), mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x), u.y);
}
float fbm(vec2 p){ float v = 0.0; float a = 0.5; for (int i = 0; i < 4; i++){ v += a * noise(p); p = p * 2.03 + 17.0; a *= 0.5; } return v; }
vec3 spectrum(float x){ return 0.5 + 0.5 * cos(6.28318 * (x + vec3(0.0, 0.33, 0.67))); }

vec3 mosaic(vec2 frag){
  float cell = max(uRes.y / 30.0, 9.0);
  vec2 id = floor(frag / cell);
  vec2 f = fract(frag / cell);
  vec2 p = (id + 0.5) * cell / uRes.y;
  float ax = uRes.x / uRes.y;
  float t = uTime * 0.07;
  vec2 l1 = vec2(ax * 0.5 + 0.38 * sin(t * 2.1), 0.56 + 0.14 * cos(t * 1.7));
  vec2 l2 = vec2(ax * 0.5 - 0.55 * cos(t * 1.3), 0.2 + 0.1 * sin(t * 2.3));
  vec2 l3 = vec2(ax * 0.5 + 0.62 * cos(t * 0.9 + 2.0), 0.86 + 0.08 * sin(t * 1.1));
  float L = 0.62 * exp(-2.6 * dot(p - l1, p - l1)) + 0.42 * exp(-3.8 * dot(p - l2, p - l2)) + 0.3 * exp(-5.0 * dot(p - l3, p - l3));
  L += uPtrOn * 0.5 * exp(-14.0 * dot(p - uPtr, p - uPtr));
  float n = fbm(p * 3.0 + vec2(t * 1.6, -t * 1.1));
  L *= 0.45 + n;
  float h = hash(id);
  L *= 0.8 + 0.28 * sin(uTime * (0.5 + h * 1.4) + h * 40.0);
  L = clamp(L, 0.0, 1.0);
  L = floor(L * 8.0 + h * 0.6) / 8.0;
  vec2 q = abs(f - 0.5);
  float tile = smoothstep(0.47, 0.41, max(q.x, q.y));
  vec3 cool = vec3(0.60, 0.70, 0.86);
  vec3 warm = vec3(0.96, 0.88, 0.78);
  vec3 col = mix(cool, warm, smoothstep(0.25, 0.75, n)) * L * 0.6;
  col = mix(col, uAccent * L * 0.75, 0.22 * L);
  col *= tile * (0.82 + 0.36 * f.y);
  return col + vec3(0.010, 0.010, 0.014);
}

vec3 prism(vec2 frag){
  vec2 p = frag / uRes.y;
  float t = uTime * 0.05;
  vec3 col = mix(vec3(0.06, 0.08, 0.13), vec3(0.17, 0.22, 0.31), smoothstep(-0.2, 1.3, p.y + p.x * 0.15));
  float d = dot(p, normalize(vec2(1.0, -0.58)));
  float warp = fbm(vec2(d * 1.2 - t, p.y * 0.8 + t)) * 0.7;
  float bands = d * 2.6 + warp - t * 1.6;
  float s = fract(bands);
  float facet = smoothstep(0.0, 0.03, s) * (1.0 - smoothstep(0.03, 0.6, s));
  vec3 spec = spectrum(bands * 0.31 + p.y * 0.25 + t * 0.5);
  float beam = exp(-pow((d - (0.55 + 0.35 * sin(t * 2.0))) * 2.4, 2.0));
  col += spec * facet * (0.09 + 0.3 * beam);
  col += spec * beam * 0.06;
  float glint = pow(max(0.0, 1.0 - abs(s - 0.02) * 30.0), 3.0) * beam;
  col += vec3(0.9, 0.95, 1.0) * glint * 0.22;
  col += uAccent * 0.03;
  return col;
}

vec3 waves(vec2 frag){
  vec2 p = frag / uRes.y;
  float t = uTime * 0.11;
  vec3 col = mix(vec3(0.07, 0.04, 0.08), vec3(0.20, 0.11, 0.19), smoothstep(0.0, 1.1, p.y));
  for (int i = 0; i < 5; i++){
    float fi = float(i);
    float y = 0.52 + (fi - 2.0) * 0.055
      + 0.16 * sin(p.x * (1.5 + fi * 0.3) + t * (1.0 + fi * 0.22) + fi * 1.7)
      + 0.05 * sin(p.x * 3.7 - t * 1.4 + fi * 2.3);
    float dist = abs(p.y - y);
    vec3 c = spectrum(fi * 0.16 + p.x * 0.12 - t * 0.25);
    col += c * (exp(-dist * 42.0) * 0.28 + exp(-dist * 7.0) * 0.05);
  }
  col *= 0.88 + 0.24 * fbm(p * 2.2 + t);
  return col;
}

void main(){
  vec2 frag = gl_FragCoord.xy;
  float m = clamp(uMix, 0.0, 2.0);
  vec3 a; vec3 b = vec3(0.0); float k;
  if (m < 1.0) { k = m; a = mosaic(frag); if (k > 0.001) b = prism(frag); }
  else { k = m - 1.0; a = prism(frag); if (k > 0.001) b = waves(frag); }
  float cell = max(uRes.y / 30.0, 9.0);
  float thr = hash(floor(frag / cell) + 7.0) * 0.65 + (frag.y / uRes.y) * 0.35;
  float w = smoothstep(thr - 0.06, thr + 0.06, k * 1.12 - 0.06);
  vec3 col = mix(a, b, w);
  vec2 uv = frag / uRes;
  float vig = smoothstep(1.25, 0.25, length((uv - 0.5) * vec2(1.0, 1.15)));
  col *= 0.55 + 0.45 * vig;
  col += (hash(frag + fract(uTime)) - 0.5) / 255.0;
  gl_FragColor = vec4(col, 1.0);
}`;

    function compile(type, src) {
      const sh = gl.createShader(type);
      if (!sh) return null;
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) { gl.deleteShader(sh); return null; }
      return sh;
    }
    const vs = compile(gl.VERTEX_SHADER, VERT);
    const fs = compile(gl.FRAGMENT_SHADER, FRAG);
    const prog = gl.createProgram();
    if (!vs || !fs || !prog) { canvas.remove(); return; }
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) { canvas.remove(); return; }
    gl.useProgram(prog);

    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(prog, 'aPos');
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

    const U = {
      res: gl.getUniformLocation(prog, 'uRes'),
      time: gl.getUniformLocation(prog, 'uTime'),
      mix: gl.getUniformLocation(prog, 'uMix'),
      ptr: gl.getUniformLocation(prog, 'uPtr'),
      ptrOn: gl.getUniformLocation(prog, 'uPtrOn'),
      accent: gl.getUniformLocation(prog, 'uAccent'),
    };
    gl.uniform3f(U.accent, 0.55, 0.78, 1.0);

    const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const state = { ptr: [0.5, 0.5], ptrOn: 0, mix: 0, dirty: true };
    let w = 0, h = 0;

    function resize() {
      const r = sky.getBoundingClientRect();
      const scale = Math.min(window.devicePixelRatio || 1, 1.5) * 0.75;
      w = Math.max(1, Math.round(r.width * scale));
      h = Math.max(1, Math.round(r.height * scale));
      canvas.width = w;
      canvas.height = h;
      gl.viewport(0, 0, w, h);
      state.dirty = true;
    }
    resize();
    new ResizeObserver(resize).observe(sky);

    function readScrollMix() {
      const main = document.querySelector('[data-testid="stAppViewContainer"]') || document.documentElement;
      const top = main.scrollTop || window.scrollY || 0;
      const maxScroll = Math.max(1, (main.scrollHeight || document.documentElement.scrollHeight) - window.innerHeight);
      state.mix = Math.min(2.0, Math.max(0.0, (top / maxScroll) * 2.0));
      state.dirty = true;
    }
    window.addEventListener('scroll', readScrollMix, { passive: true });
    const scroller = document.querySelector('[data-testid="stAppViewContainer"]');
    if (scroller) scroller.addEventListener('scroll', readScrollMix, { passive: true });

    window.addEventListener('pointermove', (e) => {
      const r = sky.getBoundingClientRect();
      state.ptr = [(e.clientX - r.left) / Math.max(1, r.height), (r.bottom - e.clientY) / Math.max(1, r.height)];
      state.ptrOn = 1;
    }, { passive: true });
    window.addEventListener('pointerleave', () => { state.ptrOn = 0; }, { passive: true });

    const t0 = performance.now();
    let ptrOn = 0;
    let smoothMix = 0;
    function frame(now) {
      requestAnimationFrame(frame);
      if (document.hidden) return;
      if (reduce && !state.dirty) return;
      state.dirty = false;
      ptrOn += (state.ptrOn - ptrOn) * 0.08;
      smoothMix += (state.mix - smoothMix) * 0.10;
      gl.uniform2f(U.res, w, h);
      gl.uniform1f(U.time, reduce ? 12.0 : (now - t0) / 1000);
      gl.uniform1f(U.mix, reduce ? state.mix : smoothMix);
      gl.uniform2f(U.ptr, state.ptr[0], state.ptr[1]);
      gl.uniform1f(U.ptrOn, reduce ? 0 : ptrOn);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }
    requestAnimationFrame(frame);
  }

  /* ── 2. Deep Check Marker Wordmark Physics + Clock + Sheen ── */
  const SPRING_K = 70;
  const SPRING_C = 2 * Math.sqrt(SPRING_K) * 0.62;
  function springStep(s, target, k, c, dt) {
    const a = k * (target - s.p) - c * s.v;
    s.v += a * dt;
    s.p += s.v * dt;
  }

  function bindWordmark() {
    const root = document.getElementById('dc-wordmark-root');
    const svg = document.getElementById('dc-wordmark-svg');
    if (!root || !svg || root.dataset.dcBound === '1') return;
    root.dataset.dcBound = '1';

    const clockEl = root.querySelector('[data-dc-clock]');
    if (clockEl) {
      const updateClock = () => {
        try {
          const fmt = new Intl.DateTimeFormat('en-GB', {
            hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Shanghai',
          }).format(new Date());
          clockEl.textContent = fmt + ' CST';
        } catch (e) {
          clockEl.textContent = 'LIVE CST';
        }
      };
      updateClock();
      if (window.__dcClockTimer) clearInterval(window.__dcClockTimer);
      window.__dcClockTimer = setInterval(updateClock, 15000);
    }

    const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)');
    const letterNodes = Array.from(svg.querySelectorAll('.dc-l'));
    const letters = letterNodes.map((g) => ({
      g,
      cx: Number(g.getAttribute('data-cx') || 0),
      cy: Number(g.getAttribute('data-cy') || 0),
    }));
    const springs = letters.map(() => ({
      x: { p: 0, v: 0 },
      y: { p: 0, v: 0 },
      r: { p: 0, v: 0 },
    }));

    const pointer = { x: 0, y: 0, active: false };
    const kick = { x: 0, y: 0, power: 0, at: 0 };
    const drag = { i: -1, gx: 0, gy: 0 };
    let raf = 0;
    let last = 0;

    function toSvg(clientX, clientY) {
      const m = svg.getScreenCTM && svg.getScreenCTM();
      if (!m) return null;
      const pt = svg.createSVGPoint();
      pt.x = clientX;
      pt.y = clientY;
      return pt.matrixTransform(m.inverse());
    }

    function frame(now) {
      if (!document.body.contains(root)) { raf = 0; return; }
      const dt = Math.min(0.033, Math.max(0.001, (now - last) / 1000));
      last = now;
      let busy = false;
      const kickAge = (now - kick.at) / 1000;

      for (let i = 0; i < letters.length; i++) {
        const l = letters[i];
        const s = springs[i];
        let tx = 0, ty = 0, tr = 0, k = SPRING_K, c = SPRING_C;
        if (drag.i === i) {
          tx = Math.max(-320, Math.min(320, pointer.x - drag.gx));
          ty = Math.max(-240, Math.min(200, pointer.y - drag.gy));
          tr = Math.max(-22, Math.min(22, s.x.v * 0.03));
          k = 210;
          c = 2 * Math.sqrt(k) * 0.9;
        } else if (pointer.active && drag.i < 0) {
          const dx = pointer.x - l.cx;
          const dy = pointer.y - l.cy;
          const f = Math.exp(-(dx * dx + dy * dy) / (2 * 230 * 230));
          tr = Math.max(-1, Math.min(1, dx / 260)) * f * 9;
          tx = Math.max(-1, Math.min(1, dx / 260)) * f * 14;
          ty = -f * 20;
        }
        if (kick.power > 0 && kickAge < 0.05) {
          const dx = l.cx - kick.x;
          const dy = l.cy - kick.y;
          const f = Math.exp(-(dx * dx + dy * dy) / (2 * 200 * 200));
          s.y.v += 520 * f * kick.power;
          s.r.v += (dx >= 0 ? 1 : -1) * 260 * f * kick.power;
        }
        springStep(s.x, tx, k, c, dt);
        springStep(s.y, ty, k, c, dt);
        springStep(s.r, tr, k * 0.8, c * 0.9, dt);
        l.g.style.transform =
          'translate(' + s.x.p.toFixed(2) + 'px,' + s.y.p.toFixed(2) + 'px) rotate(' + s.r.p.toFixed(2) + 'deg)';
        if (
          Math.abs(s.x.p) + Math.abs(s.y.p) + Math.abs(s.r.p) +
          Math.abs(s.x.v) + Math.abs(s.y.v) + Math.abs(s.r.v) > 0.02
        ) {
          busy = true;
        }
      }
      kick.power = 0;
      raf = busy || pointer.active || drag.i >= 0 ? requestAnimationFrame(frame) : 0;
    }

    function wake() {
      if ((reduce && reduce.matches) || raf) return;
      last = performance.now();
      raf = requestAnimationFrame(frame);
    }

    root.addEventListener('pointermove', (e) => {
      const rect = root.getBoundingClientRect();
      root.style.setProperty('--mx', ((e.clientX - rect.left) / Math.max(1, rect.width)) * 100 + '%');
      root.style.setProperty('--my', ((e.clientY - rect.top) / Math.max(1, rect.height)) * 100 + '%');
      const p = toSvg(e.clientX, e.clientY);
      if (!p) return;
      pointer.x = p.x;
      pointer.y = p.y;
      pointer.active = true;
      wake();
    });
    root.addEventListener('pointerleave', () => { pointer.active = false; wake(); });
    root.addEventListener('pointerdown', (e) => {
      const p = toSvg(e.clientX, e.clientY);
      if (!p || (reduce && reduce.matches) || e.button > 0) return;
      const target = e.target;
      const hit = target && target.closest ? target.closest('[data-i]') : null;
      pointer.x = p.x;
      pointer.y = p.y;
      pointer.active = true;
      if (hit) {
        const i = Number(hit.getAttribute('data-i'));
        const s = springs[i];
        if (!s) return;
        drag.i = i;
        drag.gx = p.x - s.x.p;
        drag.gy = p.y - s.y.p;
        root.setAttribute('data-drag', '');
        try { root.setPointerCapture(e.pointerId); } catch (err) {}
        e.preventDefault();
      } else if (target && target.closest && target.closest('.dc-stage')) {
        kick.x = p.x;
        kick.y = p.y;
        kick.power = 1;
        kick.at = performance.now();
      }
      wake();
    });
    const endDrag = () => {
      if (drag.i < 0) return;
      drag.i = -1;
      drag.gx = 0;
      drag.gy = 0;
      root.removeAttribute('data-drag');
      wake();
    };
    root.addEventListener('pointerup', endDrag);
    root.addEventListener('pointercancel', endDrag);
  }

  mountMosaicSky();
  bindWordmark();
  requestAnimationFrame(() => { mountMosaicSky(); bindWordmark(); });
})();
</script>
"""

STEPS = ("选择分析与公司", "准备并选定资料", "开始分析", "结果、复核与报告")
_MODE_LABELS = {
    "financial": "财报分析 · FINANCIAL",
    "research": "研报分析 · RESEARCH",
    "comprehensive": "综合分析 · SYNTHESIS",
}


def apply_workbench_style() -> None:
    """Apply once near the page root, after ``st.set_page_config``."""
    st.markdown(WORKBENCH_CSS, unsafe_allow_html=True)
    st.html(_DEEPCHECK_MOSAIC_SCRIPT, unsafe_allow_javascript=True)


def _hero_markup(
    company: Mapping[str, object] | None = None,
    *,
    view: str | None = None,
    mode: str | None = None,
) -> str:
    active_view = str(view if view is not None else (st.session_state.get("workflow-view") or "新建分析"))
    active_mode = str(mode if mode is not None else (st.session_state.get("workflow-mode") or "financial"))
    mode_label = _MODE_LABELS.get(active_mode, "财报分析 · FINANCIAL")

    if company:
        company_name = str(company.get("short_name") or company.get("name") or "目标公司")
        company_details = " · ".join(str(company[k]) for k in ("code", "exchange") if company.get(k))
    else:
        company_name = "观点变迁 · 投研工作台"
        company_details = "从原始资料到研究结论，让每一次判断有据可查"

    wordmark = _wordmark_svg_markup("Deep Check")
    return (
        '<section class="wb-hero dc-root dc-on" id="dc-wordmark-root" aria-label="Deep Check 投研工作台">'
        f'<div class="dc-stage">{wordmark}</div>'
        '<div class="dc-cols">'
        '<div class="dc-rise" style="--i:0">'
        '<p class="dc-h">Research Target</p>'
        f'<p class="dc-val">{escape(company_name)}</p>'
        + (f'<p class="dc-sub">{escape(company_details)}</p>' if company_details else "")
        + "</div>"
        '<div class="dc-rise" style="--i:1">'
        '<p class="dc-h">Active Scope</p>'
        '<ul class="dc-list">'
        f'<li><span class="dc-link-item">{escape(active_view)}</span></li>'
        f'<li><span class="dc-link-item">{escape(mode_label)}</span></li>'
        "</ul></div>"
        '<div class="dc-rise" style="--i:2">'
        '<p class="dc-h">Discipline</p>'
        '<ul class="dc-list">'
        '<li><span class="dc-link-item">原格核对 · 留档可溯</span></li>'
        '<li><span class="dc-link-item">未再提及不等于撤回</span></li>'
        "</ul></div>"
        '<div class="dc-rise" style="--i:3">'
        '<p class="dc-h">Workbench Status</p>'
        '<p class="dc-time" data-dc-clock>LOCAL ARCHIVE</p>'
        '<p class="dc-avail"><span class="dc-dot" aria-hidden="true"></span><span>Source-backed ready</span></p>'
        "</div>"
        "</div>"
        "</section>"
    )


def render_hero(
    company: Mapping[str, object] | None = None,
    *,
    view: str | None = None,
    mode: str | None = None,
) -> None:
    """Deep Check marker-wordmark hero over liquid glass; all dynamic text is HTML-escaped."""
    st.markdown(_hero_markup(company, view=view, mode=mode), unsafe_allow_html=True)


def render_steps(active: int | str = 0) -> None:
    """Show the four workflow steps. Highlight indicates location, not success."""
    if isinstance(active, str):
        active = STEPS.index(active) if active in STEPS else 0
    active = min(max(active, 0), len(STEPS) - 1)
    items = []
    for index, label in enumerate(STEPS):
        current = ' aria-current="step"' if index == active else ""
        items.append(f'<li{current}><span class="wb-step-index">{index + 1:02d}</span><span>{label}</span></li>')
    st.markdown('<ol class="wb-steps" aria-label="分析流程">' + "".join(items) + "</ol>", unsafe_allow_html=True)


def render_section_heading(title: str, description: str = "") -> None:
    """Optional section heading with Mosaic kicker pill for result or download panels."""
    detail = f"<p>{escape(description)}</p>" if description else ""
    st.markdown(
        '<div class="wb-section">'
        '<span class="wb-section-kicker"><i></i>Deep Check</span>'
        f"<h2>{escape(title)}</h2>{detail}</div>",
        unsafe_allow_html=True,
    )
