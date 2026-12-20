"""Typesetting only. Values, captions and exclusions come from buy_side_brief."""
from __future__ import annotations

import html

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import CondPageBreak, PageBreak, Paragraph, Spacer, TableStyle


def render_story(model, styles):
    from .report_pdf_template import _font_names, _PageTable, _WIDTH, _p, _valuation_history_chart_drawing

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
    for i, page in enumerate(model["buy_side_brief"]):
        if i:
            out.append(PageBreak() if page["start"] else CondPageBreak(175))
        out.append(_p(f'DEEP CHECK    /    {i+1:02d}     {page["section"]}', fonts, "section"))
        title = _p(page["title"], fonts, "title")
        title.section_key = "brief-" + str(i)
        out.append(title)
        for b in page["blocks"]:
            k = b["kind"]
            if k == "chart":
                chart = _valuation_history_chart_drawing(model.get("valuation_context") or {})
                if chart:
                    out.append(chart)
            elif k == "table":
                out.extend([grid(b), Spacer(1, 5)])
            else:
                if k == "h":
                    out.append(CondPageBreak(92))
                out.append(_p(b["text"], fonts, k))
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
