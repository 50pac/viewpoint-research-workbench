"""Typesetting only. Values, captions and exclusions come from buy_side_brief."""
from __future__ import annotations

import html

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import CondPageBreak, PageBreak, Paragraph, Spacer, TableStyle


def _valuation_enrichment_flowables(valuation: dict, styles) -> list:
    """Append historical multiple percentiles, return decomposition bar chart, peer comparison & AI attribution, and scenarios."""
    from reportlab.lib.units import mm

    from .report_pdf_template import _note, _p, _return_decomp_bar_drawing, _table, _text

    if not isinstance(valuation, dict):
        return []
    out: list = []
    stats = valuation.get("multiple_stats") or []
    decomp = valuation.get("return_decomposition")
    peer_comp = valuation.get("peer_comparison")
    scenarios = valuation.get("scenario_cases") or []

    if valuation.get("headline") and (stats or peer_comp or decomp):
        out.extend([Spacer(1, 2 * mm), _note(valuation["headline"], styles)])
    if stats:
        out.append(_p("两年样本期估值倍数与分位分布", styles, "h2"))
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
        for factor in (peer_comp.get("attribution_factors") or [])[:6]:
            out.append(_p("• " + _text(factor), styles, "small"))
    if scenarios:
        out.append(_p("情景假设与估值敏感性参考", styles, "h2"))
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
    return out


def _operating_enrichment_flowables(review: dict, styles) -> list:
    """Append multi-period disclosed facts and AI inferences to the operating analysis section."""
    from .report_pdf_template import _p, _table, _text

    if not isinstance(review, dict):
        return []
    out: list = []
    for heading, field in (
        ("多期财报披露事实汇总", "disclosed_facts"),
        ("经营趋势与 AI 推论（与披露事实严格分层）", "ai_inferences"),
    ):
        items = review.get(field) or []
        if not items:
            continue
        out.append(_p(heading, styles, "h2"))
        rows = [
            [
                _text(item.get("topic")) or heading,
                _text(item.get("statement")),
                " · ".join(_text(v) for v in (item.get("evidence_labels") or []) if _text(v)) or "见原件索引",
            ]
            for item in items[:8]
        ]
        out.append(_table(["主题", "要点", "证据出处"], rows, [.20, .58, .22], styles, style="small", padding=4))
    return out


def _broker_enrichment_flowables(lookback: dict, review: dict, valuation: dict, styles) -> list:
    """Append consensus estimates and consolidated key risk & boundary summary."""
    from .report_pdf_template import _p, _table, _text

    out: list = []
    if isinstance(lookback, dict):
        consensus = lookback.get("consensus_estimates") or []
        if consensus:
            out.append(_p("机构一致预期与分歧汇总", styles, "h2"))
            c_rows = [
                [
                    _text(c.get("target_period")),
                    _text(c.get("metric")),
                    str(c.get("institution_count", "")),
                    _text(c.get("summary")),
                ]
                for c in consensus[:8]
            ]
            out.append(_table(["目标期", "指标", "机构数", "一致预期与区间"], c_rows, [.14, .18, .12, .56], styles, style="small", padding=4))

    risk_rows: list[list[str]] = []
    seen: set[str] = set()
    if isinstance(lookback, dict):
        for rf in lookback.get("shared_risk_factors") or []:
            txt = _text(rf.get("factor") if isinstance(rf, dict) else rf)
            if txt and txt not in seen:
                seen.add(txt)
                risk_rows.append(["机构共识风险", txt])
    if isinstance(valuation, dict):
        for u in valuation.get("limitations") or []:
            txt = _text(u)
            if txt and txt not in seen:
                seen.add(txt)
                risk_rows.append(["估值口径与边界", txt])
    if risk_rows:
        out.append(_p("关键风险与研究口径边界", styles, "h2"))
        out.append(_table(["类别", "核心说明"], risk_rows[:8], [.22, .78], styles, style="small", padding=4))
    return out


def render_story(model, styles):
    from .report_pdf_template import (
        _WIDTH,
        _executive_synthesis_flowables,
        _font_names,
        _p,
        _PageTable,
        _valuation_history_chart_drawing,
    )

    normal, bold = _font_names()
    ink, green, gray = (colors.HexColor(c) for c in ("#1D2420", "#086655", "#55625E"))
    def style(key, size, leading, font, color, before=0, after=0, keep=False, align=0):
        return ParagraphStyle("brief-" + key, fontSize=size, leading=leading,
                              fontName=font, wordWrap="CJK", textColor=color, spaceBefore=before,
                              spaceAfter=after, keepWithNext=keep, alignment=align,
                              allowWidows=0, allowOrphans=0)

    fonts = {
        "section": style("section", 9, 14, bold, green, 0, 7, True),
        "title": style("title", 21, 30, bold, ink, 0, 6, True),
        "meta": style("meta", 9, 15, normal, gray, 0, 10),
        "lead": style("lead", 14, 23, bold, green, 4, 6, True),
        "h": style("h", 11.7, 18, bold, ink, 13, 6, True),
        "body": style("body", 10, 17.5, normal, ink, 3, 6),
        "note": style("note", 8.4, 14, normal, gray, 3, 4),
        "warn": style("warn", 9, 15, normal, colors.HexColor("#895410"), 3, 6),
        "cell": style("cell", 8.7, 13.5, normal, ink),
        "num": style("num", 8.7, 13.5, normal, ink, align=TA_RIGHT),
        "head": style("head", 8.3, 13, bold, green),
        "nhead": style("nhead", 8.3, 13, bold, green, align=TA_RIGHT),
    }

    def grid(block):
        right = block["numeric"]
        cells = [[_p(x, fonts, "nhead" if i in right else "head") for i, x in enumerate(block["headers"])]]
        for rid, row in enumerate(block["rows"]):
            line = [_p(x, fonts, "num" if i in right else "cell") for i, x in enumerate(row)]
            if rid < len(block["links"]) and block["links"][rid]:
                url = html.escape(block["links"][rid], quote=True)
                ref = html.escape(str(row[0]))
                line[0] = Paragraph(f'<link href="{url}" color="#086655"><u>{ref}</u></link>', fonts["cell"])
            cells.append(line)
        tab = _PageTable(cells, colWidths=[_WIDTH * n / 100 for n in block["widths"]],
                         repeatRows=1, splitByRow=1, splitInRow=1, hAlign="LEFT")
        tab.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LINEABOVE", (0, 0), (-1, 0), .8, green),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EFF5F1")),
            ("LINEBELOW", (0, 0), (-1, -1), .35, colors.HexColor("#CCD7D1")),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        return tab

    out = []
    two_year = model.get("two_year_financial_review") or {}
    valuation = model.get("valuation_context") or {}
    lookback = model.get("broker_thesis_lookback") or {}
    has_rich_val = bool(
        isinstance(valuation, dict)
        and (valuation.get("multiple_stats") or valuation.get("return_decomposition") or valuation.get("peer_comparison"))
    )

    for i, page in enumerate(model["buy_side_brief"]):
        if i:
            out.append(PageBreak() if page["start"] else CondPageBreak(175))
        out.append(_p(f'DEEP CHECK    /    {i+1:02d}     {page["section"]}', fonts, "section"))
        title = _p(page["title"], fonts, "title")
        title.section_key = "brief-" + str(i)
        out.append(title)
        chart_rendered = False
        for b in page["blocks"]:
            k = b["kind"]
            if k == "chart":
                chart = _valuation_history_chart_drawing(valuation)
                if chart:
                    out.append(chart)
                    chart_rendered = True
            elif k == "table":
                out.extend([grid(b), Spacer(1, 5)])
            else:
                if k == "h":
                    out.append(CondPageBreak(92))
                out.append(_p(b["text"], fonts, k))

        # Seamlessly weave rich deep-research sections (executive synthesis, multi-period facts/AI,
        # 2Y valuation charts/decomp/peers/AI attribution, consensus & risks) when data is present.
        if i == 0 and has_rich_val:
            exec_synth = _executive_synthesis_flowables(model, styles)
            if exec_synth:
                out.extend([Spacer(1, 6), *exec_synth])
        elif i == 1:
            op_extra = _operating_enrichment_flowables(two_year, styles)
            if op_extra:
                out.extend([Spacer(1, 4), *op_extra])
        elif i == 2 and has_rich_val:
            if not chart_rendered:
                chart = _valuation_history_chart_drawing(valuation)
                if chart:
                    out.extend([Spacer(1, 4), chart])
            val_extra = _valuation_enrichment_flowables(valuation, styles)
            if val_extra:
                out.extend([Spacer(1, 4), *val_extra])
        elif i == 3:
            broker_extra = _broker_enrichment_flowables(lookback, two_year, valuation, styles)
            if broker_extra:
                out.extend([Spacer(1, 4), *broker_extra])
    return out


def render_preview(model, print_button=True):
    def esc(s):
        return html.escape(str(s), quote=True)
    out = ['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           '<title>' + esc(model["company"]) + ' · 买方深度研究报告</title>',
           """<style>
body{max-width:880px;margin:4vh auto;padding:0 4vw;color:#1d2420;font:16px/1.7 system-ui,sans-serif}
h1{line-height:1.3;margin:.4em 0}h2{font-size:1.1em;margin:1.5em 0 .4em}
small,a,.lead{color:#086655}.lead{font-size:1.25em;font-weight:650}.note,.meta{font-size:.87em;color:#55625e}
.warn{color:#895410}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:.91em}
th{text-align:left;background:#eff5f1;color:#086655;border-top:1px solid}
th,td{border-bottom:1px solid #ccd7d1;padding:.55em .35em}.r{text-align:right;font-variant-numeric:tabular-nums}
section{margin-bottom:2.5em}button{float:right;background:#086655;color:white;border:0;padding:8px 14px}
@media print{.next{break-before:page}button{display:none}tr{break-inside:avoid}h1,h2{break-after:avoid}
body{font-size:10pt;margin:0;padding:0}.scroll{overflow:visible}a{text-decoration:none}}
</style></head><body>"""]
    if print_button:
        out.append('<button onclick="window.print()">打印 / 存为 PDF</button>')
    for i, page in enumerate(model["buy_side_brief"]):
        cls = "next" if i and page["start"] else ""
        out.append(f'<section class="{cls}"><small>DEEP CHECK　/　{i+1:02d}　{esc(page["section"])}</small>')
        out.append('<h1>' + esc(page["title"]) + '</h1>')
        for b in page["blocks"]:
            if b["kind"] == "chart":
                continue  # Distribution and sample dates are in the preceding table.
            if b["kind"] != "table":
                tag = "h2" if b["kind"] == "h" else "p"
                out.append(f'<{tag} class="{b["kind"]}">{esc(b["text"])}</{tag}>')
                continue
            out.append('<div class="scroll"><table><thead>')
            for j, row in enumerate([b["headers"], *b["rows"]]):
                if j == 1:
                    out.append('</thead><tbody>')
                out.append('<tr>')
                tag = "td" if j else "th"
                for k, raw in enumerate(row):
                    text = esc(raw).replace("\n", "<br>")
                    if not k and j and len(b["links"]) >= j and b["links"][j-1]:
                        text = f'<a href="{esc(b["links"][j-1])}" rel="noreferrer">{text}</a>'
                    cls = "r" if k in b["numeric"] else ""
                    out.append(f'<{tag} class="{cls}">{text}</{tag}>')
                out.append('</tr>')
            out.append('</tbody></table></div>')
        out.append('</section>')
    return "".join(out + ["</body></html>"]).encode("utf-8")
