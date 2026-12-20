"""A reusable, source-preserving presentation layer for research PDF reports.

The input is a presentation model, not a mutable analysis snapshot. This module
performs no analysis, file lookup, network request, or result classification.
"""
from __future__ import annotations

import html
import io
import json
import os
import re
import threading
from pathlib import Path

from reportlab.graphics.shapes import Drawing, Line, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Frame,
    KeepTogether,
    LongTable,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.tableofcontents import TableOfContents

from .research_notes import visible_research_notes
from .result_editorial import reading_result_rows

_RENDER_LOCK = threading.RLock()
_FONT_NAMES: tuple[str, str] | None = None
_WIDTH = A4[0] - 36 * mm
_NAVY = colors.HexColor("#152B45")
_TEAL = colors.HexColor("#087F79")
_GRAY = colors.HexColor("#536578")
_LIGHT = colors.HexColor("#F3F6F9")
_LINE = colors.HexColor("#DCE4EB")
_AMBER = colors.HexColor("#93631C")
_DASHES = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-"})


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        result = value
    elif isinstance(value, (list, tuple)):
        result = "；".join(_text(item) for item in value)
    elif isinstance(value, dict):
        result = json.dumps(value, ensure_ascii=False, default=str)
    else:
        result = str(value)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", result).translate(_DASHES)


def _font_names() -> tuple[str, str]:
    """Register embedded TrueType fonts from bytes once, with a portable fallback."""
    global _FONT_NAMES
    with _RENDER_LOCK:
        if _FONT_NAMES is not None:
            return _FONT_NAMES
        windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        pairs = [
            (windows / "msyh.ttc", windows / "msyhbd.ttc"),
            (windows / "msyh.ttf", windows / "msyhbd.ttf"),
            (Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"), None),
            (Path("/usr/share/fonts/truetype/arphic/uming.ttc"), None),
            (Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"), None),
        ]
        for regular_path, bold_path in pairs:
            if not regular_path.is_file():
                continue
            try:
                regular = TTFont("WorkbenchReport", io.BytesIO(regular_path.read_bytes()), subfontIndex=0)
                bold = (TTFont("WorkbenchReportBold", io.BytesIO(bold_path.read_bytes()), subfontIndex=0)
                        if bold_path and bold_path.is_file() else None)
                pdfmetrics.registerFont(regular)
                if bold is not None:
                    pdfmetrics.registerFont(bold)
                normal_name, bold_name = regular.fontName, bold.fontName if bold else regular.fontName
                pdfmetrics.registerFontFamily(normal_name, normal=normal_name, bold=bold_name,
                                              italic=normal_name, boldItalic=bold_name)
                _FONT_NAMES = (normal_name, bold_name)
                return _FONT_NAMES
            except Exception:
                # Some platforms ship CFF-based TTCs which ReportLab cannot embed.
                continue
        fallback = "STSong-Light"
        if fallback not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(UnicodeCIDFont(fallback))
        pdfmetrics.registerFontFamily(fallback, normal=fallback, bold=fallback,
                                      italic=fallback, boldItalic=fallback)
        _FONT_NAMES = (fallback, fallback)
        return _FONT_NAMES


def _styles():
    normal, bold = _font_names()
    common = {"fontName": normal, "textColor": _NAVY, "wordWrap": "CJK", "splitLongWords": 1,
              "allowWidows": 1, "allowOrphans": 1}
    return {
        "body": ParagraphStyle("report-body", fontSize=9, leading=15, spaceAfter=6, **common),
        "small": ParagraphStyle("report-small", fontSize=7.8, leading=12.2, spaceAfter=4,
                                **{**common, "textColor": _GRAY}),
        "cell": ParagraphStyle("report-cell", fontSize=8.1, leading=13.1, **common),
        "tiny": ParagraphStyle("report-tiny", fontSize=7, leading=10.5,
                               **{**common, "textColor": _GRAY}),
        "head": ParagraphStyle("report-head", fontSize=8.1, leading=13,
                               **{**common, "fontName": bold, "textColor": colors.white}),
        "h1": ParagraphStyle("report-h1", fontSize=18, leading=26, spaceAfter=11,
                             keepWithNext=True, **{**common, "fontName": bold}),
        "h2": ParagraphStyle("report-h2", fontSize=11.5, leading=18, spaceBefore=10, spaceAfter=7,
                             keepWithNext=True, **{**common, "fontName": bold, "textColor": _TEAL}),
        "cover": ParagraphStyle("report-cover", fontSize=28, leading=39, spaceAfter=9,
                                **{**common, "fontName": bold}),
        "subtitle": ParagraphStyle("report-subtitle", fontSize=15, leading=23, spaceAfter=12,
                                   **{**common, "textColor": _TEAL}),
        "metric": ParagraphStyle("report-metric", fontSize=27, leading=35, alignment=TA_CENTER,
                                 **{**common, "fontName": bold, "textColor": _TEAL}),
        "metric-label": ParagraphStyle("report-metric-label", fontSize=8.8, leading=15,
                                       alignment=TA_CENTER, **common),
        "toc": ParagraphStyle("report-toc", fontSize=9.5, leading=16, spaceBefore=3, **common),
    }


def _p(value, styles, style="body"):
    # Never interpret model/source strings as Paragraph XML or active links.
    return Paragraph(html.escape(_text(value), quote=False).replace("\n", "<br/>"), styles[style])


class _PageTable(LongTable):
    """Keep continuation fragments on the next page, with one header per page."""

    def split(self, availWidth, availHeight):
        parts = super().split(availWidth, availHeight)
        # ReportLab may fit a second tiny fragment into the same frame after
        # splitting at a row boundary, which repeats the header near the foot.
        return [parts[0], PageBreak(), *parts[1:]] if len(parts) > 1 else parts


def _table(headers, rows, widths, styles, *, style="cell", padding=5.5):
    cells = [[_p(value, styles, "head") for value in headers]]
    cells.extend([[_p(value, styles, style) for value in row] for row in rows])
    table = _PageTable(cells, colWidths=[_WIDTH * part for part in widths], repeatRows=1,
                       splitByRow=1, splitInRow=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), _NAVY),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, _LIGHT]),
        ("LINEBELOW", (0, 0), (-1, 0), .7, _TEAL),
        ("LINEBELOW", (0, 1), (-1, -1), .35, _LINE),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), padding),
        ("BOTTOMPADDING", (0, 0), (-1, -1), padding),
    ]))
    return table


def _note(value, styles, *, amber=False):
    table = _table(["阅读提示"], [[value]], [1], styles, style="small", padding=8)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), _AMBER if amber else _TEAL),
        ("BACKGROUND", (0, 1), (-1, -1), _LIGHT),
    ]))
    return table


class _Report(BaseDocTemplate):
    def __init__(self, stream, model, styles):
        super().__init__(stream, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                         topMargin=20 * mm, bottomMargin=19 * mm,
                         title=_text(model.get("title") or "投研分析报告"),
                         author="投研工作台", subject=_text(model.get("subtitle")))
        self.model = model
        self.styles = styles
        self.addPageTemplates(PageTemplate("report", [Frame(self.leftMargin, self.bottomMargin,
            self.width, self.height, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)],
            onPage=self._decoration))

    def _decoration(self, canvas, document):
        normal, _ = _font_names()
        canvas.saveState()
        if document.page > 1:
            canvas.setStrokeColor(_LINE)
            canvas.line(self.leftMargin, A4[1] - 14.5 * mm, A4[0] - self.rightMargin, A4[1] - 14.5 * mm)
            canvas.setFont(normal, 7.2)
            canvas.setFillColor(_GRAY)
            canvas.drawString(self.leftMargin, A4[1] - 12 * mm, "Deep Check · 投研工作台")
            canvas.drawRightString(A4[0] - self.rightMargin, A4[1] - 12 * mm,
                                  _text(self.model.get("status_label") or "分析记录"))
        canvas.setStrokeColor(_LINE)
        canvas.line(self.leftMargin, 15 * mm, A4[0] - self.rightMargin, 15 * mm)
        canvas.setFont(normal, 7)
        canvas.setFillColor(_GRAY)
        identifier = _text(self.model.get("run_id"))[:12]
        version = _text(self.model.get("version", ""))
        canvas.drawString(self.leftMargin, 10.5 * mm, f"{identifier}  /  结果版本 {version}")
        canvas.drawRightString(A4[0] - self.rightMargin, 10.5 * mm, f"第 {document.page} 页")
        canvas.restoreState()

    def afterFlowable(self, flowable):
        key = getattr(flowable, "section_key", None)
        if key:
            self.canv.bookmarkPage(key)
            self.canv.addOutlineEntry(flowable.getPlainText(), key, 0, False)
            if key not in {"report-summary", "report-navigation"}:
                self.notify("TOCEntry", (0, flowable.getPlainText(), self.page, key))


def _short_refs(refs):
    values = list(dict.fromkeys(_text(value) for value in (refs or []) if _text(value)))
    return "、".join(values[:3]) + (f"\n另 {len(values) - 3} 项见附录" if len(values) > 3 else "") or "未登记完整证据"


def _row_table(rows, styles, context_title=""):
    values = []
    categories = {_text(row.get("category")) for row in rows}
    modules = {_text(row.get("module")) for row in rows}
    category_in_title = len(categories) == 1 and next(iter(categories)) in context_title
    for row in rows:
        topic = _text(row.get("topic")) or "未标注主题"
        # A section already names its shared module/category. Repeating these
        # labels on every row wastes the space needed by the actual conclusion.
        keys = ("module", "period") if len(modules) > 1 else ("period",)
        subline = " · ".join(_text(row.get(key)) for key in keys if _text(row.get(key)))
        if subline:
            topic += "\n" + subline
        conclusion = _text(row.get("display_conclusion") or row.get("conclusion")) or "本记录未登记结论正文。"
        if not category_in_title and row.get("category"):
            conclusion = _text(row["category"]) + "\n" + conclusion
        values.append([row.get("ref", ""), topic, conclusion, _short_refs(row.get("evidence_refs"))])
    return _table(["编号", "主题与期间", "结论与口径", "证据号"], values,
                  [.075, .205, .57, .15], styles, padding=5)


def _chart_metrics(summary):
    known = [
        ("catalogued_charts", "目录图表"), ("charts_observed", "观察图表"),
        ("charts_read", "已读取"), ("charts_partially_supported", "局部原格支撑"),
        ("charts_latest_endpoint_supported", "最新端点支撑"),
        ("unique_read_points", "已读数值点"), ("certified_read_points", "已核读点"),
    ]
    return [{"label": label, "count": summary[key]} for key, label in known if key in summary]


def _metrics(items, styles):
    result = []
    for start in range(0, len(items), 4):
        chunk = items[start:start + 4]
        table = Table([[_p(item.get("count", "未记录"), styles, "metric") for item in chunk],
                       [_p(item.get("label", ""), styles, "metric-label") for item in chunk]],
                      colWidths=[_WIDTH / len(chunk)] * len(chunk), hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), _LIGHT), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, 0), 10), ("BOTTOMPADDING", (0, 1), (-1, 1), 11),
            ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ]))
        result.extend([table, Spacer(1, 3 * mm)])
    return result


def _materials(items, styles):
    """Compact cover cards for the actual selected materials, in supplied order."""
    result = []
    shown = items[:4]
    for start in range(0, len(shown), 2):
        chunk = shown[start:start + 2]
        headers = [" · ".join(_text(item.get(key)) for key in ("label", "ref") if _text(item.get(key)))
                   or "选定资料" for item in chunk]
        bodies = []
        for item in chunk:
            parts = [_text(item.get("title")) or "未标注标题"]
            metadata = "  |  ".join(_text(item.get(key)) for key in ("published_at", "institution")
                                    if _text(item.get(key)))
            if metadata:
                parts.append(metadata)
            bodies.append("\n".join(parts))
        result.extend([_table(headers, [bodies], [1 / len(chunk)] * len(chunk), styles,
                              style="small", padding=5), Spacer(1, 2.5 * mm)])
    if len(items) > 4:
        result.append(_p(f"另 {len(items) - 4} 份选定资料见附录 A 原件目录。", styles, "tiny"))
    return result


_DEPTH_LABELS = {
    "full_three_layers": "披露事实＋管理层解释＋AI推论",
    "facts_and_management": "披露事实＋管理层解释",
    "facts_and_inference": "披露事实＋财务联动推论（缺管理层原句）",
    "facts_only": "仅披露事实",
}


def _render_buy_side_blocks(blocks, styles):
    """Render structured blocks from buy_side_brief using the full report's native styling."""
    out = []
    for block in blocks or ():
        kind = block.get("kind")
        if kind == "chart":
            continue
        if kind == "table":
            headers = block.get("headers") or []
            rows = block.get("rows") or []
            widths = block.get("widths") or []
            if headers and rows and widths:
                total = sum(widths) or 100
                out.append(_table(headers, rows, [w / total for w in widths], styles, style="small", padding=4))
                out.append(Spacer(1, 2 * mm))
        elif kind == "h":
            out.append(_p(_text(block.get("text")), styles, "h2"))
        elif kind == "note":
            out.append(_p(_text(block.get("text")), styles, "tiny"))
        elif kind == "warn":
            out.append(_note(_text(block.get("text")), styles, amber=True))
        elif block.get("text"):
            out.append(_p(_text(block.get("text")), styles, "small"))
    return out


def _source_aliases_map(sources):
    aliases = {}
    for s in sources or ():
        ref = s.get("ref")
        if not ref:
            continue
        for doc_id in s.get("aliases") or ():
            aliases[doc_id] = ref
    return aliases


def _three_statement_audit_flowables(skills_exec, styles):
    """Render 3-statement-model tie-out & earnings quality table inside Chapter 1."""
    if not isinstance(skills_exec, dict):
        return []
    audit = skills_exec.get("three_statement_audit")
    if not isinstance(audit, dict) or not audit.get("period_checks"):
        return []
    out = [_p("三表联动勾稽与盈利质量体检（3-statement-model）", styles, "h2")]
    if audit.get("summary"):
        out.append(_p(_text(audit["summary"]), styles, "small"))
    rows = [
        [
            _text(r.get("period")),
            _text(r.get("revenue_yi")),
            f"{_text(r.get('recomputed_gm_pct'))}\n({_text(r.get('gm_tie_out'))})",
            _text(r.get("core_profit_share_pct")),
            _text(r.get("ocf_to_ni_ratio")),
            _text(r.get("ocf_to_rev_pct")),
            _text(r.get("simple_fcf_yi")),
            _text(r.get("quality_flag")),
        ]
        for r in audit["period_checks"]
    ]
    out.append(_table(
        ["期间", "营收", "重算毛利", "扣非占比", "净现比", "收现比", "简化FCF", "三表体检结论"],
        rows,
        [.10, .11, .12, .10, .09, .09, .11, .28],
        styles,
        style="small",
        padding=4,
    ))
    return out


def _skills_ledger_flowables(skills_exec, styles):
    """Render the transparent 7-skill real execution ledger on the TOC page."""
    if not isinstance(skills_exec, dict) or not skills_exec.get("skill_ledger"):
        return []
    executed = int(skills_exec.get("executed_count") or 0)
    total = int(skills_exec.get("total_skills") or len(skills_exec["skill_ledger"]))
    status_map = {"executed": "已执行", "partial": "部分执行", "skipped": "未触发"}
    mode_map = {"deterministic": "确定性引擎", "ai_synthesized": "AI 合成", "hybrid": "引擎+AI协同", "none": "—"}
    out = [_p(f"7 大金融投研技能真实执行审计（已完整激活 {executed}/{total} 项）", styles, "h2")]
    rows = [
        [
            f"{_text(r.get('skill_name'))}\n({_text(r.get('skill_id'))})",
            _text(r.get("chapter_ref")),
            f"{status_map.get(r.get('status'), _text(r.get('status')))}\n{mode_map.get(r.get('mode'), '')}".strip(),
            _text(r.get("output_summary")),
        ]
        for r in skills_exec["skill_ledger"]
    ]
    out.append(_table(["金融投研技能", "对应章节", "执行状态", "真实产出统计"], rows, [.28, .12, .14, .46], styles, style="small", padding=4))
    return out


def _two_year_review_flowables(review, styles, *, compact=False, sources=None, skills_exec=None):
    if not isinstance(review, dict) or not review.get("headline"):
        return []
    out = []
    out.append(_note(review["headline"], styles))
    periods = " / ".join(_text(p) for p in (review.get("periods_covered") or []) if _text(p)) or "待补充"
    depth = _DEPTH_LABELS.get(review.get("evidence_depth_reached"), _text(review.get("evidence_depth_reached")))
    out.append(_p(f"覆盖期间：{periods}  |  证据支撑层级：{depth}", styles, "small"))
    how = review.get("how_it_makes_money") or {}
    if isinstance(how, dict) and how.get("summary"):
        out.append(_p("靠什么赚钱：" + _text(how["summary"]), styles))
    if not compact:
        from .buy_side_brief import _operations, _segments

        aliases = _source_aliases_map(sources)
        q = list(review.get("quarterly_metrics") or [])
        period_rows = [
            dict(r, _ref=aliases.get(r.get("document_id"), ""))
            for r in (review.get("period_metrics") or [])
        ]
        if q or period_rows:
            ops_page = {"blocks": []}
            _operations(ops_page, q, period_rows, review)
            out.extend(_render_buy_side_blocks(ops_page["blocks"], styles))
        seg_row = next((r for r in reversed(period_rows) if r.get("segments")), None)
        if seg_row is not None:
            seg_page = {"blocks": []}
            _segments(seg_page, seg_row)
            out.extend(_render_buy_side_blocks(seg_page["blocks"], styles))
        out.extend(_three_statement_audit_flowables(skills_exec, styles))
    limit = 4 if compact else 20
    for heading, field in (
        ("披露事实", "disclosed_facts"),
        ("管理层解释", "management_explanations"),
        ("AI 推论", "ai_inferences"),
    ):
        items = review.get(field) or []
        if not items:
            continue
        out.append(_p(heading, styles, "h2"))
        rows = []
        for item in items[:limit]:
            labels = " · ".join(_text(v) for v in (item.get("evidence_labels") or []) if _text(v)) or "见完整证据索引"
            rows.append([_text(item.get("topic")) or heading, _text(item.get("statement")), labels])
        out.append(_table(["主题", f"{heading}要点", "原文证据"], rows, [.18, .60, .22], styles, style="small", padding=4))
        if len(items) > limit:
            out.append(_p(f"其余 {len(items) - limit} 条{heading}保留在完整附录版中。", styles, "tiny"))
    uncertainties = review.get("uncertainties") or []
    if uncertainties:
        out.append(_p("还有什么不确定", styles, "h2"))
        for note in uncertainties[: (4 if compact else 12)]:
            out.append(_p("• " + _text(note), styles, "small"))
    return out


def _broker_lookback_flowables(lookback, styles, *, compact=False, review=None, sources=None):
    if not isinstance(lookback, dict):
        return []
    pairs = lookback.get("verification_pairs") or []
    consensus = lookback.get("consensus_estimates") or []
    risks = lookback.get("shared_risk_factors") or []
    scope_audit = lookback.get("scope_audit") or {}
    if not (pairs or consensus or risks or scope_audit):
        return []
    out = []
    if lookback.get("headline"):
        out.append(_note(lookback["headline"], styles))
    if not compact and (scope_audit or pairs):
        from .buy_side_brief import _broker

        aliases = _source_aliases_map(sources)
        period_rows = list((review or {}).get("period_metrics") or [])
        broker_page = {"blocks": []}
        _broker(broker_page, lookback, period_rows, aliases)
        # Keep issuer scope screening summary and post-Q3 implied Q4 threshold table;
        # the full side-by-side comparison table renders immediately below without duplication.
        keep_blocks = []
        for block in broker_page["blocks"]:
            if block.get("kind") == "h" and block.get("text") == "个股研报原文与验证进度":
                break
            keep_blocks.append(block)
        if keep_blocks:
            out.extend(_render_buy_side_blocks(keep_blocks, styles))
    dims = lookback.get("dimension_summaries") or []
    if dims:
        dim_rows = [
            [
                _text(d.get("dimension_label")),
                _text(d.get("overall_status_label")),
                str(d.get("total_claims", 0)),
                _text(d.get("summary")),
            ]
            for d in dims
        ]
        out.append(_p("分维度兑现概览", styles, "h2"))
        out.append(_table(["研究维度", "综合判定", "条数", "摘要"], dim_rows, [.17, .16, .09, .58], styles, style="small", padding=4))
    if pairs:
        limit = 6 if compact else 24
        notes = visible_research_notes(lookback, min(len(pairs), limit))
        if notes:
            out.append(_p("AI 研究判断与待核问题", styles, "h2"))
            out.extend(_p(note, styles) for note in notes)
        out.append(_p("当时研报原话 vs 后来公开披露验证", styles, "h2"))
        pair_rows = []
        for index, pair in enumerate(pairs[:limit], 1):
            claim = pair.get("left_claim") or {}
            rd = pair.get("right_disclosure") or {}
            left_lines = [
                f"[E{index}] {_text(claim.get('institution'))} · {_text(claim.get('published_at')) or '日期未明'}",
                f"{_text(pair.get('dimension_label'))} · 目标期：{_text(claim.get('target_period')) or '待明确'} · {_text(claim.get('metric'))}",
                _text(claim.get("statement")),
            ]
            quote = _text(claim.get("quote_text"))
            if pair.get("quote_reference"):
                left_lines.append("原文同 " + _text(pair["quote_reference"]))
            elif quote and quote != _text(claim.get("statement")):
                left_lines.append("原话：" + quote[:180])
            if claim.get("evidence_label"):
                left_lines.append("出处：" + _text(claim.get("evidence_label")))
            right_lines = [f"判定：{_text(pair.get('status_label'))}"]
            if rd:
                pub = f"（披露日 {_text(rd.get('published_at'))}）" if rd.get("published_at") else ""
                right_lines.append(f"实际披露：{_text(rd.get('period'))}{pub}")
                if rd.get("actual_summary"):
                    right_lines.append(_text(rd.get("actual_summary")))
                ev_labels = " · ".join(_text(v) for v in (rd.get("evidence_labels") or []) if _text(v))
                if ev_labels:
                    right_lines.append("证据：" + ev_labels)
            else:
                right_lines.append("本项暂无可比的后续披露")
            if pair.get("verdict_detail"):
                right_lines.append(_text(pair.get("verdict_detail")))
            if pair.get("needs_revision") and pair.get("revision_reason"):
                right_lines.append("需修正提示：" + _text(pair.get("revision_reason")))
            pair_rows.append(["\n".join(filter(None, left_lines)), "\n".join(filter(None, right_lines))])
        out.append(_table(["当时研报原话（左）", "后来公开披露验证（右）"], pair_rows, [.48, .52], styles, style="small", padding=5))
        if len(pairs) > limit:
            out.append(_p(f"另有 {len(pairs) - limit} 条机构判断核验记录保留在完整底稿与 JSON 证据包中。", styles, "tiny"))
    if consensus:
        out.append(_p("多机构一致预期汇总", styles, "h2"))
        c_rows = [
            [
                _text(ce.get("target_period")),
                _text(ce.get("metric")),
                str(ce.get("institution_count", 0)),
                _text(ce.get("summary")),
            ]
            for ce in consensus[: (6 if compact else 20)]
        ]
        out.append(_table(["目标期", "预测指标", "机构数", "一致预期与离散度"], c_rows, [.14, .18, .10, .58], styles, style="small", padding=4))
    alerts = lookback.get("revision_alerts") or []
    if alerts:
        out.append(_p("新披露触发的旧判断修正提示", styles, "h2"))
        for alert in alerts[: (4 if compact else 12)]:
            out.append(_p(f"• {_text(alert.get('institution'))} · {_text(alert.get('metric'))}（{_text(alert.get('target_period'))}）：{_text(alert.get('reason'))}", styles, "small"))
    divergences = lookback.get("peer_divergences") or []
    if divergences:
        out.append(_p("多机构预期分歧（不视作公司实际经营变化）", styles, "h2"))
        for div in divergences[: (4 if compact else 12)]:
            out.append(_p(f"• {_text(div.get('metric'))}（{_text(div.get('target_period'))}）：{_text(div.get('summary'))}", styles, "small"))
    if risks:
        out.append(_p("机构提示的核心风险清单", styles, "h2"))
        for risk in risks[: (6 if compact else 15)]:
            out.append(_p("• " + _text(risk), styles, "small"))
    return out


def _safe_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        num = float(value)
        return num if num == num and abs(num) < 1e15 else None
    except (TypeError, ValueError):
        return None


def _valuation_history_chart_drawing(valuation: dict) -> Drawing | None:
    """Render a crisp vector 2-year valuation history curve with P25-P75 band and filing markers."""
    series = valuation.get("history_series") or []
    stats = valuation.get("multiple_stats") or []
    if not isinstance(series, list) or len(series) < 2:
        return None

    # Choose the richest valuation multiple metric (prefer pe_ttm -> pb -> ps_ttm -> close_price)
    stat_by_metric = {s.get("metric"): s for s in stats if isinstance(s, dict) and s.get("metric")}
    chosen_metric = None
    chosen_label = "未复权收盘价（元）"
    chosen_unit = "元"
    for metric_key, fallback_label, unit in (
        ("pe_ttm", "PE (TTM)", "x"),
        ("pb", "PB (MRQ)", "x"),
        ("ps_ttm", "PS (TTM)", "x"),
        ("close_price", "未复权收盘价（元）", "元"),
    ):
        pts_test = [
            (str(p.get("trade_date") or ""), _safe_float(p.get(metric_key)))
            for p in series
            if isinstance(p, dict)
        ]
        valid_test = [(d, v) for d, v in pts_test if d and v is not None]
        if len(valid_test) >= 3:
            chosen_metric = metric_key
            chosen_label = _text((stat_by_metric.get(metric_key) or {}).get("metric_label")) or fallback_label
            chosen_unit = unit
            valid_pts = valid_test
            break
    if chosen_metric is None:
        return None

    # Downsample gracefully if extremely dense (> 260 points) while keeping endpoints & marker dates
    markers = [m for m in (valuation.get("filing_markers") or []) if isinstance(m, dict) and m.get("matched_trade_date")]
    marker_dates = {str(m["matched_trade_date"]): _text(m.get("label")) for m in markers}
    if len(valid_pts) > 240:
        step = max(1, len(valid_pts) // 200)
        sampled = [
            pt for idx, pt in enumerate(valid_pts)
            if idx == 0 or idx == len(valid_pts) - 1 or idx % step == 0 or pt[0] in marker_dates
        ]
        valid_pts = sampled

    font_reg, font_bold = _font_names()
    width = float(_WIDTH)
    height = 178.0
    left, right, bottom, top = 40.0, 14.0, 28.0, 26.0
    plot_w = width - left - right
    plot_h = height - bottom - top

    vals = [v for _, v in valid_pts]
    y_min, y_max = min(vals), max(vals)
    span = y_max - y_min
    if span <= 1e-6:
        span = max(abs(y_max) * 0.2, 1.0)
    y_lo = y_min - span * 0.12
    y_hi = y_max + span * 0.14
    if y_min >= 0 and y_lo < 0:
        y_lo = 0.0

    def _x(idx: int) -> float:
        if len(valid_pts) <= 1:
            return left
        return left + plot_w * (idx / (len(valid_pts) - 1))

    def _y(val: float) -> float:
        return bottom + plot_h * ((val - y_lo) / max(1e-9, y_hi - y_lo))

    drawing = Drawing(width, height)
    # Soft card background + plot frame
    drawing.add(Rect(0, 0, width, height, fillColor=colors.HexColor("#FAFBFD"), strokeColor=_LINE, strokeWidth=0.6, rx=4, ry=4))
    drawing.add(Rect(left, bottom, plot_w, plot_h, fillColor=colors.white, strokeColor=_LINE, strokeWidth=0.5))

    # P25 - P75 shaded band + median line if available
    stat = stat_by_metric.get(chosen_metric) or {}
    p25 = _safe_float(stat.get("p25"))
    p75 = _safe_float(stat.get("p75"))
    median_val = _safe_float(stat.get("median"))
    if p25 is not None and p75 is not None and p75 > p25:
        y_p25 = max(bottom, min(bottom + plot_h, _y(p25)))
        y_p75 = max(bottom, min(bottom + plot_h, _y(p75)))
        if y_p75 > y_p25:
            drawing.add(
                Rect(
                    left,
                    y_p25,
                    plot_w,
                    y_p75 - y_p25,
                    fillColor=colors.HexColor("#E6F4F3"),
                    strokeColor=None,
                    strokeWidth=0,
                )
            )
    if median_val is not None and y_lo <= median_val <= y_hi:
        ym = _y(median_val)
        drawing.add(Line(left, ym, left + plot_w, ym, strokeColor=_GRAY, strokeWidth=0.7, strokeDashArray=[3, 2]))

    # Horizontal Y grid + ticks (4 levels)
    for step_i in range(4):
        frac = step_i / 3.0
        yv = y_lo + (y_hi - y_lo) * frac
        yp = bottom + plot_h * frac
        if step_i > 0:
            drawing.add(Line(left, yp, left + plot_w, yp, strokeColor=colors.HexColor("#EDF2F7"), strokeWidth=0.45))
        lbl = f"{yv:.1f}{chosen_unit}" if chosen_unit == "x" else f"{yv:.1f}"
        drawing.add(String(left - 4, yp - 2.5, lbl, fontName=font_reg, fontSize=6.8, fillColor=_GRAY, textAnchor="end"))

    # Filing disclosure vertical dashed markers (staggered & right-edge clamped so labels never collide)
    date_to_idx = {d: i for i, (d, _) in enumerate(valid_pts)}
    last_label_x = -999.0
    stagger_row = 0
    for m_date, m_label in sorted(marker_dates.items()):
        idx = date_to_idx.get(m_date)
        if idx is None:
            for i, (d, _) in enumerate(valid_pts):
                if d >= m_date:
                    idx = i
                    break
        if idx is None:
            continue
        xm = _x(idx)
        drawing.add(Line(xm, bottom, xm, bottom + plot_h, strokeColor=colors.HexColor("#D97706"), strokeWidth=0.7, strokeDashArray=[2.5, 2.5]))
        short_lbl = m_label.replace("披露", "")[:7]
        if xm - last_label_x < 46:
            stagger_row = 1 - stagger_row
        else:
            stagger_row = 0
        y_lbl = bottom + plot_h - 8.5 - stagger_row * 9.0
        if xm > left + plot_w - 42:
            drawing.add(String(xm - 2.0, y_lbl, short_lbl, fontName=font_reg, fontSize=5.8, fillColor=_AMBER, textAnchor="end"))
        else:
            drawing.add(String(xm + 2.0, y_lbl, short_lbl, fontName=font_reg, fontSize=5.8, fillColor=_AMBER))
        last_label_x = xm

    # Main valuation curve polyline
    poly_coords: list[float] = []
    for i, (_, v) in enumerate(valid_pts):
        poly_coords.extend([_x(i), _y(v)])
    drawing.add(PolyLine(poly_coords, strokeColor=_TEAL, strokeWidth=1.55))

    # X-axis dates (start, 1/3, 2/3, end)
    x_indices = sorted({0, len(valid_pts) // 3, (2 * len(valid_pts)) // 3, len(valid_pts) - 1})
    for idx in x_indices:
        anchor = "start" if idx == 0 else ("end" if idx == len(valid_pts) - 1 else "middle")
        drawing.add(
            String(
                _x(idx),
                bottom - 11,
                valid_pts[idx][0],
                fontName=font_reg,
                fontSize=6.8,
                fillColor=_GRAY,
                textAnchor=anchor,
            )
        )

    # Header title + compact legend
    latest_v = valid_pts[-1][1]
    title_str = f"{chosen_label} 历史曲线（样本末值 {latest_v:.2f}{chosen_unit}"
    if median_val is not None:
        title_str += f" · 中位数 {median_val:.2f}{chosen_unit}"
    title_str += "）"
    drawing.add(String(left, height - 15, title_str, fontName=font_bold, fontSize=8.0, fillColor=_NAVY))
    legend_right = left + plot_w
    drawing.add(
        String(
            legend_right,
            height - 15,
            "浅绿带=P25–P75  虚线=财报披露日",
            fontName=font_reg,
            fontSize=6.6,
            fillColor=_GRAY,
            textAnchor="end",
        )
    )
    return drawing


def _return_decomp_bar_drawing(decomp: dict) -> Drawing | None:
    """Render a compact horizontal bar chart decomposing total market-cap change into earnings vs multiple."""
    mc = _safe_float(decomp.get("market_cap_change_pct"))
    fn = _safe_float(decomp.get("fundamental_change_pct"))
    ml = _safe_float(decomp.get("multiple_change_pct"))
    if mc is None or fn is None or ml is None:
        return None
    font_reg, font_bold = _font_names()
    width = float(_WIDTH)
    height = 84.0
    drawing = Drawing(width, height)
    drawing.add(Rect(0, 0, width, height, fillColor=colors.HexColor("#FAFBFD"), strokeColor=_LINE, strokeWidth=0.6, rx=4, ry=4))
    drawing.add(String(12, height - 14, "区间总市值变动拆解（%）", fontName=font_bold, fontSize=7.8, fillColor=_NAVY))

    items = [
        ("总市值变动", mc, _NAVY),
        (f"{_text(decomp.get('fundamental_label')) or '盈利'}贡献", fn, _TEAL),
        (f"{_text(decomp.get('metric_label')) or '估值'}倍数贡献", ml, _AMBER),
    ]
    max_abs = max(max(abs(v) for _, v, _ in items), 10.0)
    bar_left = 108.0
    bar_right = width - 58.0
    zero_x = bar_left + (bar_right - bar_left) * 0.35 if any(v < 0 for _, v, _ in items) else bar_left
    pos_span = bar_right - zero_x
    neg_span = max(20.0, zero_x - bar_left)

    drawing.add(Line(zero_x, 12, zero_x, height - 22, strokeColor=_GRAY, strokeWidth=0.6))
    for idx, (label, val, col) in enumerate(items):
        y_row = height - 34 - idx * 19
        drawing.add(String(12, y_row + 2, label[:12], fontName=font_reg, fontSize=7.2, fillColor=_NAVY))
        if val >= 0:
            bw = (val / max_abs) * pos_span
            drawing.add(Rect(zero_x, y_row, max(1.5, bw), 10.5, fillColor=col, strokeColor=None, strokeWidth=0))
            drawing.add(String(zero_x + max(1.5, bw) + 4, y_row + 2, f"+{val:.1f}%", fontName=font_bold, fontSize=7.0, fillColor=col))
        else:
            bw = (abs(val) / max_abs) * neg_span
            drawing.add(Rect(zero_x - max(1.5, bw), y_row, max(1.5, bw), 10.5, fillColor=col, strokeColor=None, strokeWidth=0))
            drawing.add(String(zero_x + 4, y_row + 2, f"{val:.1f}%", fontName=font_bold, fontSize=7.0, fillColor=col))
    return drawing


def _executive_synthesis_flowables(model: dict, styles) -> list:
    """Render a unified Deep Research executive summary box combining operational, broker, and valuation conclusions."""
    two_year = model.get("two_year_financial_review")
    lookback = model.get("broker_thesis_lookback")
    valuation = model.get("valuation_context")
    pillars: list[tuple[str, str]] = []
    if isinstance(two_year, dict) and two_year.get("headline"):
        how = (two_year.get("how_it_makes_money") or {}).get("summary") or ""
        text = _text(two_year["headline"])
        if how and how not in text:
            text += f"\n盈利主线：{_text(how)}"
        pillars.append(("经营与财务主线", text))
    if isinstance(valuation, dict) and (valuation.get("headline") or valuation.get("peer_comparison")):
        v_parts = []
        if valuation.get("headline"):
            v_parts.append(_text(valuation["headline"]))
        peer_sum = (valuation.get("peer_comparison") or {}).get("summary")
        if peer_sum and _text(peer_sum) not in " ".join(v_parts):
            v_parts.append("同行溢折价归因：" + _text(peer_sum))
        if v_parts:
            pillars.append(("估值水位与同行对标", "\n".join(v_parts)))
    if isinstance(lookback, dict) and lookback.get("headline"):
        pillars.append(("机构观点验证与分歧", _text(lookback["headline"])))
    ir_ind = model.get("industry_ir_insights")
    if isinstance(ir_ind, dict) and ir_ind.get("headline"):
        pillars.append(("行业景气与调研增量", _text(ir_ind["headline"])))
    if not pillars:
        return []
    out = [_p("深度研究总研判 · 执行摘要", styles, "h2")]
    out.append(
        _table(
            ["研究维度", "核心结论提要"],
            [[label, body] for label, body in pillars],
            [.22, .78],
            styles,
            style="small",
            padding=5,
        )
    )
    out.append(Spacer(1, 3 * mm))
    return out


def _valuation_context_flowables(valuation, styles, *, compact=False, review=None):
    if not isinstance(valuation, dict):
        return []
    latest_snap = valuation.get("latest_snapshot")
    stats = valuation.get("multiple_stats") or []
    decomp = valuation.get("return_decomposition")
    peer_comp = valuation.get("peer_comparison")
    if not (latest_snap or stats or decomp or peer_comp):
        return []
    out = []
    if valuation.get("headline"):
        out.append(_note(valuation["headline"], styles))
    win = " 至 ".join(filter(None, (_text(valuation.get("window_start")), _text(valuation.get("window_end")))))
    if win:
        out.append(_p(f"历史估值区间：{win}  |  时点合规：仅使用各交易日已公开财报，无未来信息", styles, "small"))
    if not compact and isinstance(latest_snap, dict) and latest_snap:
        from .buy_side_brief import _valuation

        # Strip fields rendered below by the full report's richer tables/charts to avoid duplication.
        val_core = dict(valuation)
        val_core["multiple_stats"] = []
        val_core["peer_comparison"] = None
        val_page = {"blocks": []}
        _valuation(val_page, val_core, list((review or {}).get("period_metrics") or []))
        out.extend(_render_buy_side_blocks(val_page["blocks"], styles))
    chart_drawing = _valuation_history_chart_drawing(valuation)
    if chart_drawing is not None:
        out.extend([Spacer(1, 2 * mm), chart_drawing, Spacer(1, 3 * mm)])
    if stats:
        out.append(_p("样本期估值倍数与分位分布", styles, "h2"))
        s_rows = [
            [
                _text(s.get("metric_label")),
                f"{_text(s.get('latest'))}x" if s.get("latest") is not None else "-",
                f"{_text(s.get('p25'))}x / {_text(s.get('median'))}x / {_text(s.get('p75'))}x",
                f"{_text(s.get('min_val'))}x–{_text(s.get('max_val'))}x",
                (f"{_text(s.get('current_percentile'))}% · " if s.get("current_percentile") is not None else "") + _text(s.get("band_label")),
            ]
            for s in stats
        ]
        out.append(_table(
            ["估值倍数", "当前值", "P25 / 中位数 / P75", "区间极值", "样本分位"],
            s_rows, [.16, .12, .26, .20, .26], styles, style="small", padding=4,
        ))
    if isinstance(decomp, dict) and decomp.get("summary"):
        out.append(_p("盈利变化与估值倍数变化拆解", styles, "h2"))
        out.append(_p(decomp["summary"], styles, "small"))
        bar_drawing = _return_decomp_bar_drawing(decomp)
        if bar_drawing is not None:
            out.extend([Spacer(1, 1.5 * mm), bar_drawing, Spacer(1, 2 * mm)])
        out.append(_table(
            ["拆解区间", "总市值变动", f"{_text(decomp.get('fundamental_label'))}变动", f"{_text(decomp.get('metric_label'))}倍数变动", "交叉项"],
            [[
                f"{_text(decomp.get('start_date'))}→{_text(decomp.get('end_date'))}",
                f"{_text(decomp.get('market_cap_change_pct'))}%",
                f"{_text(decomp.get('fundamental_change_pct'))}%",
                f"{_text(decomp.get('multiple_change_pct'))}%",
                f"{_text(decomp.get('interaction_pct'))}%",
            ]],
            [.26, .18, .20, .20, .16], styles, style="small", padding=4,
        ))
    if isinstance(peer_comp, dict) and peer_comp.get("peers"):
        out.append(_p("可比同行估值对标与溢折价归因", styles, "h2"))
        if peer_comp.get("summary"):
            out.append(_p(peer_comp["summary"], styles, "small"))
        target = peer_comp.get("target") or {}
        p_rows = []
        for idx, item in enumerate([target, *(peer_comp.get("peers") or [])]):
            name = ("★ " + _text(item.get("company"))) if idx == 0 else _text(item.get("company"))
            p_rows.append([
                name,
                f"{_text(item.get('pe_ttm'))}x" if item.get("pe_ttm") is not None else "-",
                f"{_text(item.get('pb'))}x" if item.get("pb") is not None else "-",
                f"{_text(item.get('revenue_growth_pct'))}%" if item.get("revenue_growth_pct") is not None else "-",
                f"{_text(item.get('roe_pct'))}%" if item.get("roe_pct") is not None else "-",
                f"{_text(item.get('gross_margin_pct'))}%" if item.get("gross_margin_pct") is not None else "-",
            ])
        p_rows.append([
            "同行中位数",
            f"{_text(peer_comp.get('peer_median_pe_ttm'))}x" if peer_comp.get("peer_median_pe_ttm") is not None else "-",
            f"{_text(peer_comp.get('peer_median_pb'))}x" if peer_comp.get("peer_median_pb") is not None else "-",
            f"{_text(peer_comp.get('peer_median_revenue_growth_pct'))}%" if peer_comp.get("peer_median_revenue_growth_pct") is not None else "-",
            f"{_text(peer_comp.get('peer_median_roe_pct'))}%" if peer_comp.get("peer_median_roe_pct") is not None else "-",
            f"{_text(peer_comp.get('peer_median_gross_margin_pct'))}%" if peer_comp.get("peer_median_gross_margin_pct") is not None else "-",
        ])
        out.append(_table(
            ["公司", "PE(TTM)", "PB", "营收增速", "ROE", "毛利率"],
            p_rows, [.26, .14, .12, .16, .16, .16], styles, style="small", padding=4,
        ))
        for factor in (peer_comp.get("attribution_factors") or [])[: (3 if compact else 8)]:
            out.append(_p("• " + _text(factor), styles, "small"))
    scenarios = valuation.get("scenario_cases") or []
    if scenarios:
        out.append(_p("情景假设与估值敏感性参考（不替代经营事实复盘）", styles, "h2"))
        sc_rows = [
            [
                _text(sc.get("label")),
                f"{_text(sc.get('earnings_growth_pct'))}%",
                f"{_text(sc.get('target_pe'))}x",
                _text(sc.get("implied_price")) if sc.get("implied_price") is not None else "-",
                f"{_text(sc.get('upside_downside_pct'))}%" if sc.get("upside_downside_pct") is not None else "-",
                _text(sc.get("assumption_note")),
            ]
            for sc in scenarios
        ]
        out.append(_table(
            ["情景", "盈利变动", "目标PE", "隐含股价", "隐含空间", "假设说明"],
            sc_rows, [.17, .11, .10, .11, .11, .40], styles, style="small", padding=4,
        ))
    if not compact:
        for mat_key in ("pe_sensitivity", "dcf_sensitivity"):
            mat = valuation.get(mat_key)
            if not isinstance(mat, dict) or not mat.get("values"):
                continue
            out.append(_p(f"{_text(mat.get('title'))}（单位：{_text(mat.get('value_unit'))}）", styles, "h2"))
            cols = list(mat.get("col_labels") or [])
            headers = [_text(mat.get("row_axis_label")), *cols]
            rows = []
            for r_idx, r_lbl in enumerate(mat.get("row_labels") or []):
                vals = mat["values"][r_idx]
                ups = (mat.get("upside_pct") or [])[r_idx] if r_idx < len(mat.get("upside_pct") or []) else []
                row_cells = [_text(r_lbl)]
                for c_idx, val in enumerate(vals):
                    up = ups[c_idx] if c_idx < len(ups) else None
                    if val is None:
                        row_cells.append("不适用")
                    elif up is not None:
                        row_cells.append(f"{val}\n({up}%)")
                    else:
                        row_cells.append(str(val))
                rows.append(row_cells)
            widths = [.20, *([.80 / max(1, len(cols))] * len(cols))]
            out.append(_table(headers, rows, widths, styles, style="tiny", padding=3.5))
            if mat.get("base_note"):
                out.append(_p(_text(mat["base_note"]), styles, "tiny"))
    return out


def _industry_ir_flowables(insights, styles):
    """Render Chapter 4: Official IR Q&A highlights & strictly isolated industry price/supply-demand trends."""
    if not isinstance(insights, dict):
        return []
    qas = insights.get("ir_qa_highlights") or []
    trends = insights.get("industry_trends") or []
    if not (qas or trends):
        return []
    out = []
    if insights.get("headline"):
        out.append(_note(insights["headline"], styles))
    if qas:
        out.append(_p("官方机构调研管理层核心问答（巨潮资讯原文提炼）", styles, "h2"))
        qa_rows = [
            [
                f"{_text(item.get('topic'))}\n{_text(item.get('published_at'))}".strip(),
                f"问：{_text(item.get('question'))}\n答：{_text(item.get('management_answer'))}",
                _text(item.get("source_label")) or "巨潮机构调研记录",
            ]
            for item in qas[:10]
        ]
        out.append(_table(["主题与日期", "核心问答要点（管理层披露）", "原文出处"], qa_rows, [.17, .63, .20], styles, style="small", padding=4))
    if trends:
        out.append(_p("所属行业景气、价格与供需趋势（已严格隔离跨公司个股预测）", styles, "h2"))
        ind_rows = [
            [
                _text(item.get("topic")),
                _text(item.get("trend_summary")),
                _text(item.get("company_implication")) or "行业景气背景，需结合公司财报核验",
                _text(item.get("source_label")) or "行业研报",
            ]
            for item in trends[:8]
        ]
        out.append(_table(["景气维度", "行业价格与供需动态", "对本公司潜在影响", "来源"], ind_rows, [.14, .37, .31, .18], styles, style="small", padding=4))
    limits = insights.get("limitations") or []
    if limits:
        out.append(_p("口径说明：" + " ".join(_text(x) for x in limits[:2]), styles, "tiny"))
    return out


def _tracking_and_risks_flowables(model, styles):
    """Render Chapter 5: Earnings preview, catalyst calendar, next-quarter tracking checklist & risks."""
    two_year = model.get("two_year_financial_review") or {}
    valuation = model.get("valuation_context") or {}
    lookback = model.get("broker_thesis_lookback") or {}
    insights = model.get("industry_ir_insights") or {}
    skills_exec = model.get("financial_skills_execution") or {}

    out = []
    preview = skills_exec.get("earnings_preview") if isinstance(skills_exec, dict) else None
    if isinstance(preview, dict) and preview.get("baseline_hurdle"):
        out.append(_p(f"下一季度业绩前瞻框架 · {_text(preview.get('next_period'))}（earnings-preview）", styles, "h2"))
        ep_rows = [["盈利守住门槛", _text(preview.get("baseline_hurdle"))]]
        if preview.get("broker_implied_hurdle"):
            ep_rows.append(["卖方隐含门槛", _text(preview.get("broker_implied_hurdle"))])
        if preview.get("bull_triggers"):
            ep_rows.append(["超预期触发条件", "；".join(_text(x) for x in preview["bull_triggers"])])
        if preview.get("bear_triggers"):
            ep_rows.append(["低于预期风险点", "；".join(_text(x) for x in preview["bear_triggers"])])
        if preview.get("focus_metrics"):
            ep_rows.append(["下季必盯财务科目", " / ".join(_text(x) for x in preview["focus_metrics"])])
        out.append(_table(["前瞻维度", "核心研判与验证标准"], ep_rows, [.22, .78], styles, style="small", padding=4))

    catalysts = (skills_exec.get("catalyst_calendar") or []) if isinstance(skills_exec, dict) else []
    if catalysts:
        out.append(_p("未来 1-2 季核心催化事件日历（catalyst-calendar）", styles, "h2"))
        cat_rows = [
            [
                _text(c.get("time_window")),
                _text(c.get("event_title")),
                _text(c.get("impact_direction")),
                _text(c.get("verification_basis")),
            ]
            for c in catalysts[:8]
        ]
        out.append(_table(["时间窗口", "催化事件", "潜在影响与验证要点", "依据出处"], cat_rows, [.17, .24, .37, .22], styles, style="small", padding=4))

    track_items: list[str] = []
    seen_t: set[str] = set()
    for item in [
        *(insights.get("key_tracking_items") or []),
        *(two_year.get("uncertainties") or []),
    ]:
        txt = _text(item)
        if txt and txt not in seen_t and "回退" not in txt:
            seen_t.add(txt)
            track_items.append(txt)
    if track_items:
        out.append(_p("下一季度必查验证指标与跟踪清单", styles, "h2"))
        out.append(_table(
            ["序号", "核心跟踪与验证事项"],
            [[f"{i:02d}", txt] for i, txt in enumerate(track_items[:10], 1)],
            [.10, .90],
            styles,
            style="small",
            padding=4,
        ))

    risk_rows: list[list[str]] = []
    seen_r: set[str] = set()
    for rf in (lookback.get("shared_risk_factors") or []):
        txt = _text(rf.get("factor") if isinstance(rf, dict) else rf)
        if txt and txt not in seen_r:
            seen_r.add(txt)
            risk_rows.append(["机构共识风险", txt])
    for lim in (valuation.get("limitations") or []):
        txt = _text(lim)
        if txt and txt not in seen_r:
            seen_r.add(txt)
            risk_rows.append(["估值口径与边界", txt])
    for lim in (insights.get("limitations") or []):
        txt = _text(lim)
        if txt and txt not in seen_r:
            seen_r.add(txt)
            risk_rows.append(["行业与调研边界", txt])
    if risk_rows:
        out.append(_p("关键风险提示与研究口径边界", styles, "h2"))
        out.append(_table(["类别", "具体说明"], risk_rows[:12], [.22, .78], styles, style="small", padding=4))
    return out


def _research_report_story(model, styles):
    """High-density buy-side deep research PDF (12-25 pages) with full TOC, Ch1-Ch5 & compact source appendix (no 470-note dump)."""
    story = []

    def section(title, key, intro="", *, new_page=True):
        if new_page:
            story.append(PageBreak())
        else:
            story.append(Spacer(1, 4 * mm))
        heading = _p(title, styles, "h1" if new_page else "h2")
        heading.section_key = key
        story.append(heading)
        if intro:
            story.append(_p(intro, styles, "small"))

    def subheading(title):
        story.append(_p(title, styles, "h2"))

    # --- Cover ---
    story.extend([Spacer(1, 7 * mm), _p("DEEP CHECK · 深度研究报告", styles, "small"), Spacer(1, 3 * mm)])
    heading = _p(model.get("company") or "投研分析", styles, "cover")
    heading.section_key = "report-summary"
    story.extend([heading, _p((model.get("title") or "深度研究报告") + " · 买方高密度深度研究报告", styles, "subtitle")])
    meta_bits = []
    for line in model.get("metadata", []):
        txt = _text(line)
        if "历史截止日" in txt or "任务创建时间" in txt:
            meta_bits.append(re.sub(r"分析任务：[^·]+·\s*", "", txt))
    if meta_bits:
        story.append(_p("  |  ".join(meta_bits), styles, "small"))
    story.append(Spacer(1, 4 * mm))
    exec_synth = _executive_synthesis_flowables(model, styles)
    story.extend(exec_synth)
    if model.get("materials"):
        story.extend(_materials(model["materials"], styles))

    # --- TOC / Navigation ---
    section("阅读导航与分析口径", "report-navigation")
    toc = TableOfContents()
    toc.levelStyles = [styles["toc"]]
    story.extend([toc, Spacer(1, 7 * mm)])
    subheading("本次分析")
    for line in model.get("metadata", []):
        txt = _text(line)
        if re.match(r"^(?:目标公司|状态|结论分类)\s*[:：]", txt):
            continue
        if txt.startswith("本报告呈现选定资料的分析结论"):
            continue
        story.append(_p(line, styles, "small"))
    subheading("如何阅读")
    story.append(_p(
        "本报告为高密度买方深度研究版，聚焦经营与财务复盘、两年历史估值与同行对标、个股机构观点验证、行业景气与管理层调研问答，以及下季业绩前瞻与催化日历；"
        "全部 400+ 项机械附注与长原文底稿已剥离至工作台「全量审计底稿版」，不干扰主报告阅读。",
        styles,
        "small",
    ))
    story.extend(_skills_ledger_flowables(model.get("financial_skills_execution"), styles))

    # --- Chapters 1-5 ---
    chapter_no = 0
    two_year = model.get("two_year_financial_review")
    if isinstance(two_year, dict) and two_year.get("headline"):
        chapter_no += 1
        section(
            f"第 {chapter_no} 章  两年经营复盘（财务与主营深度复盘）",
            "report-two-year-review",
            "严格区分披露事实、管理层解释与 AI 推论三层证据，涵盖单季差分、毛利变动分解、三表联动勾稽、现金覆盖及分业务毛利贡献。",
        )
        story.extend(_two_year_review_flowables(
            two_year, styles, compact=False, sources=model.get("sources"),
            skills_exec=model.get("financial_skills_execution"),
        ))

    valuation = model.get("valuation_context")
    if isinstance(valuation, dict) and (
        valuation.get("latest_snapshot")
        or valuation.get("multiple_stats")
        or valuation.get("return_decomposition")
        or valuation.get("peer_comparison")
    ):
        chapter_no += 1
        section(
            f"第 {chapter_no} 章  两年历史估值拆解、同行对标与压力测试",
            "report-valuation-context",
            "历史点位严格绑定交易日当日已公开财报（零未来信息），涵盖滚动 TTM 估值、Q4 退出窗口压力测试、历史曲线与 5 家同行溢折价归因。",
        )
        story.extend(_valuation_context_flowables(valuation, styles, compact=False, review=two_year))

    lookback = model.get("broker_thesis_lookback")
    if isinstance(lookback, dict) and (
        lookback.get("scope_audit")
        or lookback.get("verification_pairs")
        or lookback.get("consensus_estimates")
        or lookback.get("shared_risk_factors")
    ):
        chapter_no += 1
        section(
            f"第 {chapter_no} 章  多机构观点追踪与后续公开披露验证",
            "report-broker-lookback",
            "严格遵守发行人范围核查与时点合规（披露日 > 研报日），补充隐含 Q4 业绩门槛测算与左右对照核验。",
        )
        story.extend(_broker_lookback_flowables(lookback, styles, compact=False, review=two_year, sources=model.get("sources")))

    insights = model.get("industry_ir_insights")
    if isinstance(insights, dict) and (insights.get("ir_qa_highlights") or insights.get("industry_trends")):
        chapter_no += 1
        section(
            f"第 {chapter_no} 章  行业景气趋势与管理层调研核心问答",
            "report-industry-ir",
            "提炼官方巨潮机构调研纪要中的管理层一线表态，以及所属行业研报的价格与供需趋势（严格隔离其他上市公司盈利预测）。",
        )
        story.extend(_industry_ir_flowables(insights, styles))

    track_risk_flowables = _tracking_and_risks_flowables(model, styles)
    if track_risk_flowables:
        chapter_no += 1
        section(
            f"第 {chapter_no} 章  核心逻辑、关键风险与下季跟踪清单",
            "report-tracking-risks",
            "集中列出下一份定期报告必查的核心验证变量、机构共识风险与数据口径边界。",
        )
        story.extend(track_risk_flowables)

    # --- Compact Appendix: Source Catalogue ---
    sources = model.get("sources") or []
    section(
        "附录  本次引用原件目录",
        "report-sources",
        "以下为本次深度研究引用的全部官方财报、个股研报、机构调研纪要与行业参考资料；全量附注与长原文可在工作台切换「全量审计底稿版」导出。",
    )
    if sources:
        src_rows = [
            [
                _text(s.get("ref")),
                _text(s.get("title")) or "未标注标题",
                _text(s.get("institution")) or "—",
                _text(s.get("published_at"))[:10] or "—",
            ]
            for s in sources
        ]
        story.append(_table(["编号", "原件标题", "发布机构", "公开日期"], src_rows, [.10, .48, .26, .16], styles, style="small", padding=4))
    else:
        story.append(_p("本记录未登记完整来源目录。", styles, "small"))

    story.extend([
        Spacer(1, 5 * mm),
        _p(
            "任务：" + _text(model.get("run_id"))
            + "  |  结果版本：" + _text(model.get("version"))
            + "  |  模板：" + _text(model.get("template_version"))
            + "  |  模式：买方高密度深度研究版",
            styles,
            "tiny",
        ),
    ])
    return story


def _build_story(model, styles):
    if model.get("report_profile") == "research":
        return _research_report_story(model, styles)
    if model.get("report_profile") == "deep":
        return _deep_research_story(model, styles)
    if model.get("reading_brief"):
        return _reading_story(model, styles)
    story = []
    rows_all = [row for section in model.get("sections", []) for row in section.get("rows", [])]
    rows_all.extend(model.get("topics", []))

    def section(title, key, intro="", *, new_page=True, reserve=None):
        if new_page:
            story.append(CondPageBreak(reserve) if reserve is not None else PageBreak())
        else:
            story.append(Spacer(1, 4 * mm))
        heading = _p(title, styles, "h1" if new_page else "h2")
        heading.section_key = key
        story.append(heading)
        if intro:
            story.append(_p(intro, styles, "small"))

    def subheading(title, *, table_follows=False):
        if table_follows:
            story.append(CondPageBreak(29 * mm))
        story.append(_p(title, styles, "h2"))
        if table_follows:
            # Stop keepWithNext at a negligible spacer instead of attaching an
            # entire multi-page table to its heading and losing current space.
            story.append(Spacer(1, .1))

    story.extend([Spacer(1, 7 * mm), _p("DEEP CHECK · 深度研究报告", styles, "small"), Spacer(1, 3 * mm)])
    heading = _p(model.get("company") or "投研分析", styles, "cover")
    heading.section_key = "report-summary"
    story.extend([heading, _p((model.get("title") or "深度研究报告") + " · 完整深度研究报告", styles, "subtitle")])
    if model.get("subtitle"):
        story.append(_p(model["subtitle"], styles, "body"))
    story.append(_p("任务状态：" + _text(model.get("status_label") or "未记录"), styles, "small"))
    if model.get("partial"):
        story.append(_note("本次为阶段结果。已完成结论与未完成范围同时保留，请结合附录中的缺口和失败说明阅读。",
                           styles, amber=True))
    story.append(Spacer(1, 4 * mm))
    exec_synth = _executive_synthesis_flowables(model, styles)
    story.extend(exec_synth)
    if model.get("materials"):
        story.extend(_materials(model["materials"], styles))
    if model.get("counts"):
        story.extend(_metrics(model["counts"], styles))
        story.append(_p("分类条目可能描述同一变化；不同期间、财务事实与研报预测修订应分别阅读。数量不代表独立投资机会。",
                        styles, "small"))
    summary = model.get("summary") or []
    if summary or not exec_synth:
        subheading("研究摘要")
        if summary:
            for index, item in enumerate(summary, 1):
                title = _text(item.get("title")) or "摘要结论"
                reference = _text(item.get("ref"))
                heading_text = f"{index:02d}  {title}" + (f"  [{reference}]" if reference else "")
                if model.get("materials") and item.get("category"):
                    heading_text += "  |  " + _text(item["category"])
                story.append(_p(heading_text, styles, "h2"))
                if not model.get("materials") and item.get("category"):
                    story.append(_p(item["category"], styles, "small"))
                story.append(_p(item.get("text") or "本记录未登记摘要正文。", styles))
        else:
            story.append(_p("当前记录尚无可展示的结论摘要；已保留资料范围、任务状态和现有证据。", styles))

    section("阅读导航与分析口径", "report-navigation")
    toc = TableOfContents()
    toc.levelStyles = [styles["toc"]]
    story.extend([toc, Spacer(1, 7 * mm)])
    subheading("本次分析")
    for line in model.get("metadata", []):
        text = _text(line)
        if re.match(r"^(?:目标公司|状态|结论分类)\s*[:：]", text):
            continue
        if text.startswith("本报告呈现选定资料的分析结论"):
            continue
        story.append(_p(line, styles, "small"))
    subheading("如何阅读")
    story.append(_p("正文按原记录分类呈现，证据使用短编号，完整位置及适用范围集中于附录。来源为表格、Word或文本时，沿用工作表、单元格、段落或行号定位；PDF页码以物理页为准。", styles, "small"))
    story.append(_p("计划、拟议、区间与预测的限定词保留。历史数据核对成立、研报表述变化和未来判断获支持是不同层次，须结合每项的期间与证据范围阅读。", styles, "small"))

    chapter_no = 0
    two_year = model.get("two_year_financial_review")
    if isinstance(two_year, dict) and two_year.get("headline"):
        chapter_no += 1
        section(f"第 {chapter_no} 章  两年经营复盘（财务与主营深度复盘）", "report-two-year-review",
                "严格区分披露事实、管理层解释与 AI 推论三层证据，补充单季差分、毛利分解、三表联动勾稽、现金覆盖及分业务毛利贡献，每条结论附对应财报页码与表位。",
                new_page=True)
        story.extend(_two_year_review_flowables(
            two_year, styles, compact=False, sources=model.get("sources"),
            skills_exec=model.get("financial_skills_execution"),
        ))

    valuation = model.get("valuation_context")
    if isinstance(valuation, dict) and (
        valuation.get("latest_snapshot")
        or valuation.get("multiple_stats")
        or valuation.get("return_decomposition")
        or valuation.get("peer_comparison")
    ):
        chapter_no += 1
        section(f"第 {chapter_no} 章  两年历史估值拆解与同行对标（含情景敏感性）", "report-valuation-context",
                "任一历史估值点均严格绑定交易日当日已公开财报，不引入未来信息；包含滚动 TTM 口径核对、Q4 退出窗口压力测试、同行溢折价归因与情景敏感性矩阵。",
                new_page=True)
        story.extend(_valuation_context_flowables(valuation, styles, compact=False, review=two_year))

    lookback = model.get("broker_thesis_lookback")
    if isinstance(lookback, dict) and (
        lookback.get("scope_audit")
        or lookback.get("verification_pairs")
        or lookback.get("consensus_estimates")
        or lookback.get("shared_risk_factors")
    ):
        chapter_no += 1
        section(f"第 {chapter_no} 章  多机构观点追踪与后续公开披露验证", "report-broker-lookback",
                "严格遵守发行人范围核查与时点合规（披露日 > 研报日），补充隐含 Q4 业绩门槛测算，左右对照当时研报原话与后续公开披露验证。",
                new_page=True)
        story.extend(_broker_lookback_flowables(lookback, styles, compact=False, review=two_year, sources=model.get("sources")))

    insights = model.get("industry_ir_insights")
    if isinstance(insights, dict) and (insights.get("ir_qa_highlights") or insights.get("industry_trends")):
        chapter_no += 1
        section(f"第 {chapter_no} 章  行业景气趋势与管理层调研核心问答", "report-industry-ir",
                "提炼官方机构调研纪要中的管理层一线表态，以及所属行业研报的价格与供需趋势（已隔离跨公司个股预测）。",
                new_page=True)
        story.extend(_industry_ir_flowables(insights, styles))

    editorial = model.get("editorial") or {}
    groups = list(editorial.get("research_groups") or [])
    if editorial.get("financial_meaning"):
        groups.append({"title": "财务关系与经营含义", "items": editorial["financial_meaning"]})
    questions = editorial.get("questions") or []
    if groups or questions:
        section("综合认识与复核重点" if groups else "优先复核事项", "report-editorial",
                new_page=bool(groups), reserve=70 * mm if groups else None)
        for group in groups:
            subheading(group.get("title") or "分析含义")
            for item in (group.get("items") or [])[:4]:
                story.append(_p(item.get("title") or "分析结论", styles, "h2"))
                story.append(_p(item.get("text") or "", styles))
                if item.get("scope"):
                    story.append(_p(item["scope"], styles, "small"))
                for variable in item.get("follow_up") or []:
                    story.append(_p("后续验证：" + _text(variable), styles, "small"))
                for explanation in item.get("unverified_explanations") or []:
                    story.append(_p("可能原因（待验证）：" + _text(explanation), styles, "small"))
            remaining = len(group.get("items") or []) - 4
            if remaining > 0:
                story.append(_p(f"同类其余 {remaining} 条结论见后续分类结果。", styles, "small"))
        if questions:
            if groups:
                subheading("优先复核事项")
            story.append(_p("纯资料缺口合并列示。含金额、期间或明确变化的待核判断仍逐条保留。", styles, "small"))
            for question in questions[:6]:
                story.append(_p(_text(question.get("title")) + "：" + _text(question.get("text")), styles, "small"))
            if len(questions) > 6:
                story.append(_p(f"另有 {len(questions)-6} 类资料缺口，完整范围见附录和完整附录版。", styles, "small"))

    last_category = None
    for index, data in enumerate(model.get("sections", []), 1):
        title = _text(data.get("title")) or "分析结论"
        rows = reading_result_rows(model, data.get("rows") or [])
        if not rows and model.get("include_full_excerpts") is False and editorial:
            continue
        categories = {_text(row.get("category")) for row in rows}
        category = next(iter(categories)) if len(categories) == 1 else None
        section(f"{index:02d}  {title} · {len(rows)}项", f"report-section-{index}", data.get("intro", ""),
                new_page=not category or category != last_category,
                reserve=70 * mm if index > 1 else None)
        last_category = category
        if rows:
            story.append(_row_table(rows, styles, title))
        else:
            story.append(_p("本分类本次没有登记结论。", styles, "small"))

    topics = reading_result_rows(model, model.get("topics") or [])
    if topics:
        section(model.get("topics_title") or "重要主题与限定词", "report-topics",
                "本清单与分类结果可能重叠，单独展示覆盖情况，不与分类数量相加。")
        story.append(_row_table(topics, styles))

    charts = model.get("charts") or {}
    section("图表核验覆盖", "report-charts",
            "已读图、局部原格支撑、最新端点支撑与全图核验分别表述。未登记的指标显示未记录。")
    metrics = _chart_metrics(charts.get("summary") or {})
    if metrics:
        story.extend(_metrics(metrics, styles))
    if charts.get("scope_note"):
        story.extend([Spacer(1, 3 * mm), _note(charts["scope_note"], styles, amber=True)])
    chart_rows = charts.get("rows") or []
    if chart_rows:
        # Keep every supplied field. Long/numerous columns become vertical cards.
        keys = list(dict.fromkeys(key for row in chart_rows for key in row))
        if "图表" in keys and "最新端点支撑" in keys:
            chart_values = []
            status_keys = ("已读取", "局部原格支撑", "最新端点支撑", "已读图点", "全图准确认证")
            reserved = {"图表", "最新期间", "未覆盖范围", "证据定位", *status_keys}
            for row in chart_rows:
                title = _text(row.get("图表"))
                if row.get("最新期间"):
                    title += "\n最新期间：" + _text(row["最新期间"])
                support = "\n".join(f"{key}：{_text(row[key])}" for key in status_keys if key in row)
                remaining = _text(row.get("未覆盖范围"))
                extras = "\n".join(f"{key}：{_text(value)}" for key, value in row.items() if key not in reserved)
                if extras:
                    remaining += ("\n" if remaining else "") + extras
                chart_values.append([title, support, remaining, row.get("证据定位", "未登记")])
            story.append(_table(["图表与期间", "核验层次", "未覆盖范围", "证据位置"], chart_values,
                                [.23, .24, .33, .20], styles, style="small", padding=5))
        elif len(keys) <= 6:
            weights = [2.3 if any(word in _text(key) for word in ("标题", "图表", "说明", "位置")) else 1 for key in keys]
            total = sum(weights)
            story.append(_table(keys, [[row.get(key, "") for key in keys] for row in chart_rows],
                                [weight / total for weight in weights], styles, style="small"))
        else:
            for index, row in enumerate(chart_rows, 1):
                subheading(f"图表记录 {index:02d}")
                story.append(_table(["字段", "登记内容"], list(row.items()), [.23, .77], styles, style="small"))
    else:
        story.append(_p("本记录没有可展示的图表核验明细；未将无记录解释为零差异或全部通过。", styles, "small"))

    section("附录 A  原件目录与未完成事项", "report-sources",
            "原件、来源登记及识别缺口按本次存档呈现；上传或下载成功不代表全文已准确识别。")
    if not model.get("sources"):
        story.append(_p("本记录未登记完整来源目录。", styles, "small"))
    for source in model.get("sources", []):
        subheading(_text(source.get("ref")) + "  " + (_text(source.get("title")) or "未标注标题"))
        meta = "  |  ".join(label + "：" + _text(source.get(key)) for key, label in (
            ("company", "公司"), ("institution", "发布机构"), ("published_at", "登记发布日期")) if _text(source.get(key)))
        if meta:
            story.append(_p(meta, styles, "small"))
        for key, label in (("format", "原件格式"), ("date_note", "日期依据"), ("acquired_at", "获取时间"),
                           ("source_url", "原网址"), ("gaps", "识别缺口")):
            if source.get(key):
                story.append(_p(label + "：" + _text(source[key]), styles, "tiny" if key != "gaps" else "small"))
        if source.get("sha256") or source.get("aliases"):
            story.append(_p("原件文件指纹及内部存档标识保留在完整证据包中。", styles, "tiny"))
    notices = list(dict.fromkeys(_text(value) for value in model.get("notices", []) if _text(value)))
    if notices:
        subheading("未完成事项与范围说明")
        for value in notices:
            story.append(_p("• " + value, styles, "small"))

    section("附录 B  证据索引与适用范围", "report-evidence",
            "所有证据编号、原生位置及结论关系集中列示。未登记证据的条目不补写位置。")
    evidence = model.get("evidence") or []
    if evidence:
        story.append(_table(["证据号", "来源、位置与原格"],
                            [[item.get("ref", ""), item.get("text", "")] for item in evidence],
                            [.13, .87], styles, style="small", padding=4))
    else:
        story.append(_p("本记录未登记独立证据索引。", styles, "small"))
    linked = [row for row in rows_all if row.get("ref") and row.get("evidence_refs")]
    if linked:
        subheading("结论与证据对照", table_follows=True)
        story.append(_table(["结论号", "完整证据号"],
                            [[row["ref"], "、".join(_text(ref) for ref in row["evidence_refs"])] for row in linked],
                            [.13, .87], styles, style="small", padding=4))
    scopes = list(model.get("scopes") or [])
    # Defensive completeness: scopes provided on rows must survive even when a
    # legacy model did not build the separate deduplicated scope index.
    seen = {(_text(ref), _text(item.get("text"))) for item in scopes for ref in item.get("refs", [])}
    for row in rows_all:
        scope = _text(row.get("scope"))
        identity = (_text(row.get("ref")), scope)
        if scope and identity not in seen:
            scopes.append({"refs": [row.get("ref", "")], "text": scope})
            seen.add(identity)
    if scopes:
        subheading("适用范围、公式与缺口", table_follows=True)
        story.append(_table(["结论号", "原记录的范围说明"],
                            [["、".join(_text(ref) for ref in item.get("refs", [])), item.get("text", "")]
                             for item in scopes], [.24, .76], styles, style="small", padding=4))
    excerpts = model.get("excerpts") or []
    if excerpts:
        include_full = model.get("include_full_excerpts") is not False
        section("附录 C  长原文与完整节选", "report-excerpts",
                ("正文引用的长原文在此完整保留。相同节选仅列一份，并保留其关联结论编号；分页不删减限定词、金额和期间。"
                 if include_full else "阅读版收起长原文；可在工作台选择完整附录版，或下载JSON/原件核查。以下保留全部节选编号、关联结论和原文字符数。"))
        if include_full:
            for item in excerpts:
                subheading(_text(item.get("ref")) or "原文节选")
                if item.get("refs"):
                    story.append(_p("关联结论：" + "、".join(_text(ref) for ref in item["refs"]), styles, "tiny"))
                # Full-width paragraphs split naturally over multiple pages.
                story.append(_p(item.get("text", ""), styles, "small"))
        else:
            story.append(_table(["节选号", "关联结论", "原文字符数"],
                                [[item.get("ref", ""), "、".join(_text(ref) for ref in item.get("refs", [])),
                                  len(str(item.get("text") or ""))] for item in excerpts],
                                [.13, .70, .17], styles, style="small", padding=4))
    story.extend([Spacer(1, 4 * mm), _p("任务：" + _text(model.get("run_id")) + "\n结果版本："
        + _text(model.get("version")) + "\n报告模板：" + _text(model.get("template_version")), styles, "tiny")])
    return story


def _reading_story(model, styles):
    """A decision brief, without reproducing the complete working-paper index."""
    from .reading_brief import reading_metrics

    brief = model["reading_brief"]
    story = [Spacer(1, 4 * mm), _p("研究阅读版", styles, "small"),
             _p(model.get("company") or "投研分析", styles, "cover"),
             _p(model.get("title") or "分析结果报告", styles, "subtitle"),
             _p("任务状态：" + _text(model.get("status_label")) + "  |  结果版本：" + _text(model.get("version")), styles, "small")]
    for line in model.get("metadata", []):
        if "历史截止日" in line or "任务创建时间" in line:
            # Keep dates, not the long internal task identifier, in the cover.
            story.append(_p(re.sub(r"分析任务：[^·]+·\s*", "", _text(line)), styles, "small"))
    if model.get("materials"):
        story.extend(_materials(model["materials"], styles))
    counts = brief.get("counts") or {}
    story.extend(_metrics(reading_metrics(brief), styles))
    story.append(_p(brief["scope"], styles, "small"))
    story.append(_p(counts.get("scope") or "核实范围和未来判断分别阅读。", styles, "small"))
    two_year = model.get("two_year_financial_review")
    if isinstance(two_year, dict) and two_year.get("headline"):
        story.extend([CondPageBreak(55 * mm), _p("这家公司两年里发生了什么变化（两年经营复盘）", styles, "h1")])
        story.extend(_two_year_review_flowables(two_year, styles, compact=True))
    valuation = model.get("valuation_context")
    if isinstance(valuation, dict) and (
        valuation.get("multiple_stats")
        or valuation.get("return_decomposition")
        or valuation.get("peer_comparison")
    ):
        story.extend([CondPageBreak(55 * mm), _p("两年历史估值拆解与同行对标", styles, "h1")])
        story.extend(_valuation_context_flowables(valuation, styles, compact=True))
    lookback = model.get("broker_thesis_lookback")
    if isinstance(lookback, dict) and (
        lookback.get("verification_pairs")
        or lookback.get("consensus_estimates")
        or lookback.get("shared_risk_factors")
    ):
        story.extend([CondPageBreak(55 * mm), _p("机构当时怎么判断，后来哪部分得到验证", styles, "h1")])
        story.extend(_broker_lookback_flowables(lookback, styles, compact=True))
    story.append(_p("核心结论", styles, "h1"))
    findings = brief.get("findings") or []
    if not findings:
        story.append(_p("尚无可选列的实质结论，请先处理下列资料缺口。", styles))
    for index, item in enumerate(findings, 1):
        card = [_p(f"{index:02d}  {item['title']}  [{item['ref']}]", styles, "h2"),
                _p(item["bucket"] + "  |  " + item["category"] + "  |  " + item["period"], styles, "tiny"),
                _p(item["text"], styles)]
        if item.get("scope"):
            card.append(_p("适用范围：" + item["scope"], styles, "small"))
        locations = item.get("locators") or []
        if locations:
            shown = list(dict.fromkeys(locations))[:3]
            card.append(_p("来源：" + "；".join(shown) + (f"；其余 {len(locations)-3} 处见完整附录版。" if len(locations) > 3 else ""), styles, "tiny"))
        else:
            card.append(_p("本项未形成完整原文定位。", styles, "tiny"))
        story.append(KeepTogether(card))
    disclosures = brief.get("financial_disclosures") or {}
    if disclosures.get("items"):
        story.extend([CondPageBreak(55 * mm), _p("经营解释与股东回报（原文披露）", styles, "h1"),
                      _p(disclosures["scope"], styles, "small")])
        for item in disclosures["items"]:
            card = [_p(item["title"] + "  |  " + item["period"], styles, "h2"),
                    _p(item["category"], styles, "tiny"), _p(item["text"], styles)]
            if item.get("locators"):
                card.append(_p("来源：" + "；".join(item["locators"][:3]), styles, "tiny"))
            story.append(KeepTogether(card))
        if disclosures.get("omitted"):
            story.append(_p(f"另有 {disclosures['omitted']} 条相关原文陈述保留在完整附录中。", styles, "small"))
    story.append(CondPageBreak(65 * mm))
    story.append(_p("重要分歧与必要缺口", styles, "h1"))
    for item in brief.get("risks") or []:
        story.append(_p(item["title"] + "：" + item["text"], styles, "small"))
    if not brief.get("risks"):
        story.append(_p("本结果未登记额外缺口；不据此证明研究已覆盖所有风险。", styles, "small"))
    story.append(_p("图表核验覆盖", styles, "h2"))
    for text in brief.get("coverage") or []:
        story.append(_p(text, styles, "small"))
    closing = [_p("资料来源与完整底稿", styles, "h1")]
    for source in brief.get("sources") or []:
        closing.append(_p(" · ".join(filter(None, (_text(source.get("ref")), _text(source.get("title")),
                                                  _text(source.get("institution")), _text(source.get("published_at"))))), styles, "small"))
        if source.get("source_url"):
            closing.append(_p("来源：" + _text(source["source_url"]), styles, "tiny"))
    finish = [_note("完整底稿入口：在工作台“结果与复核”选择“完整附录版”，可下载完整PDF、Word或HTML；Excel、CSV保留全部结论行，JSON保留原始数据、证据指纹和历史记录。本阅读版没有把收起的附注线索视为已核实事实。", styles),
        _p("历史对照 " + _text(counts.get("historical", 0)) + " 项；同事实重复记录 " + _text(counts.get("duplicate_corroborations", 0))
                    + " 项；可能判断／待核 " + _text(counts.get("unresolved", 0)) + " 项。", styles, "small"),
        _p("任务：" + _text(model.get("run_id")) + "  |  模板：" + _text(model.get("template_version")), styles, "tiny")]
    # A short source catalogue and its reading instructions form one unit.
    # Larger catalogues can still split naturally, with the closing note whole.
    story.extend([KeepTogether(closing + finish)] if len(brief.get("sources") or []) <= 8
                 else [*closing, KeepTogether(finish)])
    return story


def _deep_research_story(model, styles):
    from .buy_side_layout import render_story
    return render_story(model, styles)


def render_pdf(model) -> bytes:
    """Render a complete presentation model, retaining full evidence and scopes.

    The render lock also protects ReportLab's shared font registry/subset state
    when several users request a report at the same time.
    """
    with _RENDER_LOCK:
        styles = _styles()
        stream = io.BytesIO()
        document = _Report(stream, model, styles)
        document.multiBuild(_build_story(model, styles))
        return stream.getvalue()
