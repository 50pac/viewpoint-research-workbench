"""Presentation-only HTML and Word templates for immutable analysis reports.

The input is the presentation model, not a live analysis snapshot.  Nothing in
this module reclassifies, summarizes or truncates source facts.
"""
from __future__ import annotations

import hashlib
import html
import io
import json
import re
import zipfile
from collections.abc import Mapping
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from .research_notes import visible_research_notes
from .result_editorial import reading_result_rows

NAVY = "152B45"
TEAL = "087F79"
GRAY = "536578"
LIGHT = "F3F6F9"
LINE = "D9D9D9"


def _text(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "；".join(_text(item) for item in value)
    if isinstance(value, Mapping):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def _items(value):
    return value if isinstance(value, (list, tuple)) else []


def _map(value):
    return value if isinstance(value, Mapping) else {}


def _anchor(kind, value):
    """Stable ASCII bookmark IDs; hostile content never becomes an attribute."""
    return kind + "_" + hashlib.sha256(_text(value).encode("utf-8")).hexdigest()[:20]


def _safe_url(value):
    value = _text(value).strip()
    if not value or any(ord(char) < 32 for char in value):
        return ""
    try:
        parts = urlsplit(value)
        return value if parts.scheme.lower() in {"http", "https"} and parts.netloc else ""
    except ValueError:
        return ""


def _h(value):
    return html.escape(_text(value), quote=True).replace("\n", "<br>")


def _title(model):
    return _text(model.get("title")) or "投研工作台分析报告"


def _sections(model):
    sections = []
    for section in _items(model.get("sections")):
        section = _map(section)
        rows = reading_result_rows(model, _items(section.get("rows")))
        if not rows and model.get("include_full_excerpts") is False and model.get("editorial"):
            continue
        sections.append({**section, "rows": rows})
    return sections


def _row_details(row):
    return " · ".join(_text(row.get(key)) for key in ("module", "category", "period") if row.get(key))


def _chart_rows(model):
    return [_map(row) for row in _items(_map(model.get("charts")).get("rows"))]


def _chart_summary(model):
    summary = _map(_map(model.get("charts")).get("summary"))
    labels = {
        "catalogued_charts": "目录图表", "charts_observed": "观察图表", "charts_read": "已读取",
        "charts_partially_supported": "局部原格支撑", "charts_latest_endpoint_supported": "最新端点支撑",
        "unique_read_points": "已读数值点", "certified_read_points": "已核读点",
        "source_compared_points": "有效源值对照点", "approximate_consistent_points": "近似一致图点",
        "exact_label_matched_points": "精确标签匹配图点", "conflicting_points": "冲突图点",
        "unchecked_points": "未核图点", "definition_unproved_points": "定义未明图点",
        "unreadable_point_slots": "无法读取图点", "unreviewed_charts": "尚未复核图表",
        "charts_all_read_points_supported": "已读图点全部获得支撑的图表",
        "uncompared_points": "未形成有效对照点", "raw_uncompared_points": "无原始源值对照点",
        "numeric_source_compared_points": "原始数值对照点", "unresolved_read_points": "未核准已读点",
        "omitted_charts": "遗漏图表",
        "unresolved_inventory_pages": "目录识别未决页面",
    }
    return [(labels.get(str(key), str(key)), _text(value)) for key, value in summary.items()
            if not isinstance(value, (Mapping, list, tuple))]


_DEPTH_LABELS = {
    "full_three_layers": "披露事实＋管理层解释＋AI推论",
    "facts_and_management": "披露事实＋管理层解释",
    "facts_and_inference": "披露事实＋财务联动推论（缺管理层原句）",
    "facts_only": "仅披露事实",
}


def _has_two_year_review(model):
    review = _map(model.get("two_year_financial_review"))
    return bool(review.get("headline"))


def _has_broker_lookback(model):
    lookback = _map(model.get("broker_thesis_lookback"))
    return bool(
        _items(lookback.get("verification_pairs"))
        or _items(lookback.get("consensus_estimates"))
        or _items(lookback.get("shared_risk_factors"))
    )


def _has_valuation_context(model):
    val = _map(model.get("valuation_context"))
    return bool(
        _items(val.get("multiple_stats"))
        or _map(val.get("return_decomposition"))
        or _map(val.get("peer_comparison"))
    )


def _html_two_year_review(review, *, compact=False):
    review = _map(review)
    if not review.get("headline"):
        return ""
    periods = " / ".join(_text(p) for p in _items(review.get("periods_covered")) if _text(p)) or "待补充"
    depth = _DEPTH_LABELS.get(review.get("evidence_depth_reached"), _text(review.get("evidence_depth_reached")))
    out = [
        '<section id="two-year-review"><div class="section-number">两年经营复盘</div>',
        '<h2>这家公司两年里发生了什么变化</h2>',
        '<p class="scope">' + _h(review.get("headline")) + '</p>',
        '<p class="meta">覆盖期间：' + _h(periods) + ' · 证据支撑层级：' + _h(depth) + '</p>',
    ]
    how = _map(review.get("how_it_makes_money"))
    if how.get("summary"):
        out.append('<p><strong>靠什么赚钱：</strong>' + _h(how["summary"]) + '</p>')
    limit = 4 if compact else 20
    for heading, field in (
        ("披露事实", "disclosed_facts"),
        ("管理层解释", "management_explanations"),
        ("AI 推论", "ai_inferences"),
    ):
        items = [_map(x) for x in _items(review.get(field))]
        if not items:
            continue
        out.append('<h3>' + _h(heading) + '</h3><table><thead><tr><th style="width:18%">主题</th><th style="width:60%">' + _h(heading) + '要点</th><th style="width:22%">原文证据</th></tr></thead><tbody>')
        for item in items[:limit]:
            labels = " · ".join(_text(v) for v in _items(item.get("evidence_labels")) if _text(v)) or "见完整证据索引"
            out.append('<tr><td><strong>' + _h(item.get("topic") or heading) + '</strong></td><td>' + _h(item.get("statement")) + '</td><td>' + _h(labels) + '</td></tr>')
        out.append('</tbody></table>')
    uncertainties = _items(review.get("uncertainties"))
    if uncertainties:
        out.append('<h3>还有什么不确定</h3>')
        for note in uncertainties[: (4 if compact else 12)]:
            out.append('<p class="small">• ' + _h(note) + '</p>')
    out.append('</section>')
    return "".join(out)


def _html_broker_lookback(lookback, *, compact=False):
    lookback = _map(lookback)
    pairs = [_map(x) for x in _items(lookback.get("verification_pairs"))]
    consensus = [_map(x) for x in _items(lookback.get("consensus_estimates"))]
    risks = _items(lookback.get("shared_risk_factors"))
    if not (pairs or consensus or risks):
        return ""
    out = [
        '<section id="broker-lookback"><div class="section-number">机构判断回看</div>',
        '<h2>机构当时怎么判断，后来哪部分得到验证</h2>',
    ]
    if lookback.get("headline"):
        out.append('<p class="scope">' + _h(lookback.get("headline")) + '</p>')
    dims = [_map(d) for d in _items(lookback.get("dimension_summaries"))]
    if dims:
        out.append('<h3>分维度兑现概览</h3><table><thead><tr><th style="width:18%">研究维度</th><th style="width:16%">综合判定</th><th style="width:10%">条数</th><th style="width:56%">摘要</th></tr></thead><tbody>')
        for d in dims:
            out.append('<tr><td><strong>' + _h(d.get("dimension_label")) + '</strong></td><td>' + _h(d.get("overall_status_label")) + '</td><td>' + _h(d.get("total_claims", 0)) + '</td><td>' + _h(d.get("summary")) + '</td></tr>')
        out.append('</tbody></table>')
    if pairs:
        limit = 6 if compact else 24
        notes = visible_research_notes(lookback, min(len(pairs), limit))
        if notes:
            out.append('<h3>AI 研究判断与待核问题</h3>')
            out.extend('<p>' + _h(note) + '</p>' for note in notes)
        out.append('<h3>当时研报原话 vs 后来公开披露验证</h3><table><thead><tr><th style="width:48%">当时研报原话（左）</th><th style="width:52%">后来公开披露验证（右）</th></tr></thead><tbody>')
        for index, pair in enumerate(pairs[:limit], 1):
            claim = _map(pair.get("left_claim"))
            rd = _map(pair.get("right_disclosure"))
            left_parts = [
                f'<strong>[E{index}] ' + _h(claim.get("institution")) + ' · ' + _h(claim.get("published_at") or "日期未明") + '</strong>',
                '<div class="meta">' + _h(pair.get("dimension_label")) + ' · 目标期：' + _h(claim.get("target_period") or "待明确") + ' · ' + _h(claim.get("metric")) + '</div>',
                '<div>' + _h(claim.get("statement")) + '</div>',
            ]
            quote = _text(claim.get("quote_text"))
            if quote and quote != _text(claim.get("statement")):
                left_parts.append('<div class="meta">原话：' + _h(quote[:180]) + '</div>')
            if claim.get("evidence_label"):
                left_parts.append('<div class="meta">出处：' + _h(claim.get("evidence_label")) + '</div>')
            right_parts = ['<strong>判定：' + _h(pair.get("status_label")) + '</strong>']
            if rd:
                pub = f"（披露日 {_text(rd.get('published_at'))}）" if rd.get("published_at") else ""
                right_parts.append('<div class="meta">实际披露：' + _h(rd.get("period")) + _h(pub) + '</div>')
                if rd.get("actual_summary"):
                    right_parts.append('<div>' + _h(rd.get("actual_summary")) + '</div>')
                ev_labels = " · ".join(_text(v) for v in _items(rd.get("evidence_labels")) if _text(v))
                if ev_labels:
                    right_parts.append('<div class="meta">证据：' + _h(ev_labels) + '</div>')
            else:
                right_parts.append('<div class="meta">本项暂无可比的后续披露</div>')
            if pair.get("verdict_detail"):
                right_parts.append('<div>' + _h(pair.get("verdict_detail")) + '</div>')
            if pair.get("needs_revision") and pair.get("revision_reason"):
                right_parts.append('<div class="meta"><strong>需修正提示：</strong>' + _h(pair.get("revision_reason")) + '</div>')
            out.append('<tr><td>' + "".join(left_parts) + '</td><td>' + "".join(right_parts) + '</td></tr>')
        out.append('</tbody></table>')
    if consensus:
        out.append('<h3>多机构一致预期汇总</h3><table><thead><tr><th style="width:14%">目标期</th><th style="width:18%">预测指标</th><th style="width:10%">机构数</th><th style="width:58%">一致预期与离散度</th></tr></thead><tbody>')
        for ce in consensus[: (6 if compact else 20)]:
            out.append('<tr><td>' + _h(ce.get("target_period")) + '</td><td>' + _h(ce.get("metric")) + '</td><td>' + _h(ce.get("institution_count", 0)) + '</td><td>' + _h(ce.get("summary")) + '</td></tr>')
        out.append('</tbody></table>')
    alerts = [_map(a) for a in _items(lookback.get("revision_alerts"))]
    if alerts:
        out.append('<h3>新披露触发的旧判断修正提示</h3>')
        for alert in alerts[: (4 if compact else 12)]:
            out.append('<p class="small">• <strong>' + _h(alert.get("institution")) + ' · ' + _h(alert.get("metric")) + '（' + _h(alert.get("target_period")) + '）</strong>：' + _h(alert.get("reason")) + '</p>')
    divergences = [_map(d) for d in _items(lookback.get("peer_divergences"))]
    if divergences:
        out.append('<h3>多机构预期分歧（不视作公司实际经营变化）</h3>')
        for div in divergences[: (4 if compact else 12)]:
            out.append('<p class="small">• <strong>' + _h(div.get("metric")) + '（' + _h(div.get("target_period")) + '）</strong>：' + _h(div.get("summary")) + '</p>')
    if risks:
        out.append('<h3>机构提示的核心风险清单</h3>')
        for risk in risks[: (6 if compact else 15)]:
            out.append('<p class="small">• ' + _h(risk) + '</p>')
    out.append('</section>')
    return "".join(out)


def _html_valuation_context(valuation, *, compact=False):
    val = _map(valuation)
    stats = [_map(s) for s in _items(val.get("multiple_stats"))]
    decomp = _map(val.get("return_decomposition"))
    peer_comp = _map(val.get("peer_comparison"))
    if not (stats or decomp or peer_comp):
        return ""
    out = [
        '<section id="valuation-context"><div class="section-number">历史估值与同行对标</div>',
        '<h2>两年历史估值拆解与同行对标</h2>',
    ]
    if val.get("headline"):
        out.append('<p class="scope">' + _h(val["headline"]) + '</p>')
    win = " 至 ".join(filter(None, (_text(val.get("window_start")), _text(val.get("window_end")))))
    if win:
        out.append('<p class="meta">历史估值区间：' + _h(win) + ' · 严格遵守时点合规（仅使用交易日当日已公开财报，无未来信息）</p>')
    if stats:
        out.append('<h3>两年历史估值倍数与分位分布</h3><table><thead><tr><th>估值倍数</th><th>当前值</th><th>P25 / 中位数 / P75</th><th>区间极值</th><th>两年分位</th></tr></thead><tbody>')
        for s in stats:
            out.append(
                '<tr><td><strong>' + _h(s.get("metric_label")) + '</strong></td>'
                '<td>' + (_h(s.get("latest")) + 'x' if s.get("latest") is not None else '-') + '</td>'
                '<td>' + _h(s.get("p25")) + 'x / ' + _h(s.get("median")) + 'x / ' + _h(s.get("p75")) + 'x</td>'
                '<td>' + _h(s.get("min_val")) + 'x–' + _h(s.get("max_val")) + 'x</td>'
                '<td>' + ((_h(s.get("current_percentile")) + '% · ') if s.get("current_percentile") is not None else '') + _h(s.get("band_label")) + '</td></tr>'
            )
        out.append('</tbody></table>')
    if decomp.get("summary"):
        out.append('<h3>盈利变化与估值倍数变化拆解</h3><p>' + _h(decomp["summary"]) + '</p>')
        out.append(
            '<table><thead><tr><th>拆解区间</th><th>总市值变动</th><th>'
            + _h(decomp.get("fundamental_label")) + '变动</th><th>'
            + _h(decomp.get("metric_label")) + '倍数变动</th><th>交叉项</th></tr></thead><tbody><tr>'
            '<td>' + _h(decomp.get("start_date")) + '→' + _h(decomp.get("end_date")) + '</td>'
            '<td>' + _h(decomp.get("market_cap_change_pct")) + '%</td>'
            '<td>' + _h(decomp.get("fundamental_change_pct")) + '%</td>'
            '<td>' + _h(decomp.get("multiple_change_pct")) + '%</td>'
            '<td>' + _h(decomp.get("interaction_pct")) + '%</td></tr></tbody></table>'
        )
    if peer_comp.get("peers"):
        out.append('<h3>可比同行估值对标与溢折价归因</h3>')
        if peer_comp.get("summary"):
            out.append('<p>' + _h(peer_comp["summary"]) + '</p>')
        out.append('<table><thead><tr><th>公司</th><th>PE(TTM)</th><th>PB</th><th>营收增速</th><th>ROE</th><th>毛利率</th></tr></thead><tbody>')
        target = _map(peer_comp.get("target"))
        for idx, item in enumerate([target, *(_map(p) for p in _items(peer_comp.get("peers")))]):
            name = ("★ " + _text(item.get("company"))) if idx == 0 else _text(item.get("company"))
            out.append(
                '<tr><td><strong>' + _h(name) + '</strong></td>'
                '<td>' + (_h(item.get("pe_ttm")) + 'x' if item.get("pe_ttm") is not None else '-') + '</td>'
                '<td>' + (_h(item.get("pb")) + 'x' if item.get("pb") is not None else '-') + '</td>'
                '<td>' + (_h(item.get("revenue_growth_pct")) + '%' if item.get("revenue_growth_pct") is not None else '-') + '</td>'
                '<td>' + (_h(item.get("roe_pct")) + '%' if item.get("roe_pct") is not None else '-') + '</td>'
                '<td>' + (_h(item.get("gross_margin_pct")) + '%' if item.get("gross_margin_pct") is not None else '-') + '</td></tr>'
            )
        out.append(
            '<tr><td><strong>同行中位数</strong></td>'
            '<td>' + (_h(peer_comp.get("peer_median_pe_ttm")) + 'x' if peer_comp.get("peer_median_pe_ttm") is not None else '-') + '</td>'
            '<td>' + (_h(peer_comp.get("peer_median_pb")) + 'x' if peer_comp.get("peer_median_pb") is not None else '-') + '</td>'
            '<td>' + (_h(peer_comp.get("peer_median_revenue_growth_pct")) + '%' if peer_comp.get("peer_median_revenue_growth_pct") is not None else '-') + '</td>'
            '<td>' + (_h(peer_comp.get("peer_median_roe_pct")) + '%' if peer_comp.get("peer_median_roe_pct") is not None else '-') + '</td>'
            '<td>' + (_h(peer_comp.get("peer_median_gross_margin_pct")) + '%' if peer_comp.get("peer_median_gross_margin_pct") is not None else '-') + '</td></tr></tbody></table>'
        )
        for factor in _items(peer_comp.get("attribution_factors"))[: (3 if compact else 8)]:
            out.append('<p class="small">• ' + _h(factor) + '</p>')
    scenarios = [_map(s) for s in _items(val.get("scenario_cases"))]
    pe_mat = _map(val.get("pe_sensitivity"))
    dcf_mat = _map(val.get("dcf_sensitivity"))
    if scenarios or pe_mat.get("values") or dcf_mat.get("values"):
        out.append('<details><summary><strong>展开情景假设与敏感性矩阵（按需参考，不替代经营事实复盘）</strong></summary>')
        if scenarios:
            out.append('<table><thead><tr><th>情景</th><th>盈利变动</th><th>目标PE</th><th>隐含股价</th><th>隐含空间</th><th>假设依据</th></tr></thead><tbody>')
            for sc in scenarios:
                out.append(
                    '<tr><td><strong>' + _h(sc.get("label")) + '</strong></td>'
                    '<td>' + _h(sc.get("earnings_growth_pct")) + '%</td>'
                    '<td>' + _h(sc.get("target_pe")) + 'x</td>'
                    '<td>' + (_h(sc.get("implied_price")) if sc.get("implied_price") is not None else '-') + '</td>'
                    '<td>' + (_h(sc.get("upside_downside_pct")) + '%' if sc.get("upside_downside_pct") is not None else '-') + '</td>'
                    '<td>' + _h(sc.get("assumption_note")) + '</td></tr>'
                )
            out.append('</tbody></table>')
        for mat in (pe_mat, dcf_mat):
            if not mat.get("values"):
                continue
            out.append('<h3>' + _h(mat.get("title")) + '（单位：' + _h(mat.get("value_unit")) + '）</h3><table><thead><tr><th>' + _h(mat.get("row_axis_label")) + '</th>')
            for c_lbl in _items(mat.get("col_labels")):
                out.append('<th>' + _h(c_lbl) + '</th>')
            out.append('</tr></thead><tbody>')
            ups_rows = _items(mat.get("upside_pct"))
            for r_idx, r_lbl in enumerate(_items(mat.get("row_labels"))):
                out.append('<tr><td><strong>' + _h(r_lbl) + '</strong></td>')
                vals = mat["values"][r_idx]
                ups = ups_rows[r_idx] if r_idx < len(ups_rows) else []
                for c_idx, v in enumerate(vals):
                    u = ups[c_idx] if c_idx < len(ups) else None
                    cell = "不适用" if v is None else (f"{v} ({u}%)" if u is not None else str(v))
                    out.append('<td>' + _h(cell) + '</td>')
                out.append('</tr>')
            out.append('</tbody></table>')
            if mat.get("base_note"):
                out.append('<p class="meta">' + _h(mat["base_note"]) + '</p>')
        out.append('</details>')
    out.append('</section>')
    return "".join(out)


def _docx_two_year_review(review, *, compact=False):
    review = _map(review)
    if not review.get("headline"):
        return []
    periods = " / ".join(_text(p) for p in _items(review.get("periods_covered")) if _text(p)) or "待补充"
    depth = _DEPTH_LABELS.get(review.get("evidence_depth_reached"), _text(review.get("evidence_depth_reached")))
    out = [
        _paragraph(review.get("headline", "")),
        _paragraph(f"覆盖期间：{periods}  |  证据支撑层级：{depth}", style="Small"),
    ]
    how = _map(review.get("how_it_makes_money"))
    if how.get("summary"):
        out.append(_paragraph("靠什么赚钱：" + _text(how["summary"])))
    limit = 4 if compact else 20
    for heading, field in (
        ("披露事实", "disclosed_facts"),
        ("管理层解释", "management_explanations"),
        ("AI 推论", "ai_inferences"),
    ):
        items = [_map(x) for x in _items(review.get(field))]
        if not items:
            continue
        out.append(_paragraph(heading, style="Heading2"))
        rows = [
            [
                _text(item.get("topic") or heading),
                _text(item.get("statement")),
                " · ".join(_text(v) for v in _items(item.get("evidence_labels")) if _text(v)) or "见完整证据索引",
            ]
            for item in items[:limit]
        ]
        out.append(_table(["主题", f"{heading}要点", "原文证据"], rows, [1780, 5900, 2180]))
    uncertainties = _items(review.get("uncertainties"))
    if uncertainties:
        out.append(_paragraph("还有什么不确定", style="Heading2"))
        for note in uncertainties[: (4 if compact else 12)]:
            out.append(_paragraph("• " + _text(note), style="Small"))
    return out


def _docx_broker_lookback(lookback, *, compact=False):
    lookback = _map(lookback)
    pairs = [_map(x) for x in _items(lookback.get("verification_pairs"))]
    consensus = [_map(x) for x in _items(lookback.get("consensus_estimates"))]
    risks = _items(lookback.get("shared_risk_factors"))
    if not (pairs or consensus or risks):
        return []
    out = []
    if lookback.get("headline"):
        out.append(_paragraph(lookback["headline"]))
    dims = [_map(d) for d in _items(lookback.get("dimension_summaries"))]
    if dims:
        out.append(_paragraph("分维度兑现概览", style="Heading2"))
        out.append(
            _table(
                ["研究维度", "综合判定", "条数", "摘要"],
                [[_text(d.get("dimension_label")), _text(d.get("overall_status_label")), _text(d.get("total_claims", 0)), _text(d.get("summary"))] for d in dims],
                [1700, 1560, 880, 5720],
            )
        )
    if pairs:
        limit = 6 if compact else 24
        notes = visible_research_notes(lookback, min(len(pairs), limit))
        if notes:
            out.append(_paragraph("AI 研究判断与待核问题", style="Heading2"))
            out.extend(_paragraph(note) for note in notes)
        out.append(_paragraph("当时研报原话 vs 后来公开披露验证", style="Heading2"))
        pair_rows = []
        for index, pair in enumerate(pairs[:limit], 1):
            claim = _map(pair.get("left_claim"))
            rd = _map(pair.get("right_disclosure"))
            quote = _text(claim.get("quote_text"))
            left_text = "\n".join(filter(None, (
                f"[E{index}] {_text(claim.get('institution'))} · {_text(claim.get('published_at')) or '日期未明'}",
                f"{_text(pair.get('dimension_label'))} · 目标期：{_text(claim.get('target_period')) or '待明确'} · {_text(claim.get('metric'))}",
                _text(claim.get("statement")),
                ("原话：" + quote[:180]) if quote and quote != _text(claim.get("statement")) else "",
                ("出处：" + _text(claim.get("evidence_label"))) if claim.get("evidence_label") else "",
            )))
            right_parts = [f"判定：{_text(pair.get('status_label'))}"]
            if rd:
                pub = f"（披露日 {_text(rd.get('published_at'))}）" if rd.get("published_at") else ""
                right_parts.append(f"实际披露：{_text(rd.get('period'))}{pub}")
                if rd.get("actual_summary"):
                    right_parts.append(_text(rd.get("actual_summary")))
                ev_labels = " · ".join(_text(v) for v in _items(rd.get("evidence_labels")) if _text(v))
                if ev_labels:
                    right_parts.append("证据：" + ev_labels)
            else:
                right_parts.append("本项暂无可比的后续披露")
            if pair.get("verdict_detail"):
                right_parts.append(_text(pair.get("verdict_detail")))
            if pair.get("needs_revision") and pair.get("revision_reason"):
                right_parts.append("需修正提示：" + _text(pair.get("revision_reason")))
            pair_rows.append([left_text, "\n".join(filter(None, right_parts))])
        out.append(_table(["当时研报原话（左）", "后来公开披露验证（右）"], pair_rows, [4730, 5130]))
    if consensus:
        out.append(_paragraph("多机构一致预期汇总", style="Heading2"))
        out.append(
            _table(
                ["目标期", "预测指标", "机构数", "一致预期与离散度"],
                [[_text(ce.get("target_period")), _text(ce.get("metric")), _text(ce.get("institution_count", 0)), _text(ce.get("summary"))] for ce in consensus[: (6 if compact else 20)]],
                [1380, 1780, 980, 5720],
            )
        )
    alerts = [_map(a) for a in _items(lookback.get("revision_alerts"))]
    if alerts:
        out.append(_paragraph("新披露触发的旧判断修正提示", style="Heading2"))
        for alert in alerts[: (4 if compact else 12)]:
            out.append(_paragraph(f"• {_text(alert.get('institution'))} · {_text(alert.get('metric'))}（{_text(alert.get('target_period'))}）：{_text(alert.get('reason'))}", style="Small"))
    divergences = [_map(d) for d in _items(lookback.get("peer_divergences"))]
    if divergences:
        out.append(_paragraph("多机构预期分歧（不视作公司实际经营变化）", style="Heading2"))
        for div in divergences[: (4 if compact else 12)]:
            out.append(_paragraph(f"• {_text(div.get('metric'))}（{_text(div.get('target_period'))}）：{_text(div.get('summary'))}", style="Small"))
    if risks:
        out.append(_paragraph("机构提示的核心风险清单", style="Heading2"))
        for risk in risks[: (6 if compact else 15)]:
            out.append(_paragraph("• " + _text(risk), style="Small"))
    return out


def _docx_valuation_context(valuation, *, compact=False):
    val = _map(valuation)
    stats = [_map(s) for s in _items(val.get("multiple_stats"))]
    decomp = _map(val.get("return_decomposition"))
    peer_comp = _map(val.get("peer_comparison"))
    if not (stats or decomp or peer_comp):
        return []
    out = []
    if val.get("headline"):
        out.append(_paragraph(val["headline"]))
    win = " 至 ".join(filter(None, (_text(val.get("window_start")), _text(val.get("window_end")))))
    if win:
        out.append(_paragraph(f"历史估值区间：{win}  |  时点合规：仅使用交易日当日已公开财报，无未来信息", style="Small"))
    if stats:
        out.append(_paragraph("两年历史估值倍数与分位分布", style="Heading2"))
        out.append(_table(
            ["估值倍数", "当前值", "P25 / 中位数 / P75", "区间极值", "两年分位"],
            [[
                _text(s.get("metric_label")),
                f"{_text(s.get('latest'))}x" if s.get("latest") is not None else "-",
                f"{_text(s.get('p25'))}x / {_text(s.get('median'))}x / {_text(s.get('p75'))}x",
                f"{_text(s.get('min_val'))}x–{_text(s.get('max_val'))}x",
                (f"{_text(s.get('current_percentile'))}% · " if s.get("current_percentile") is not None else "") + _text(s.get("band_label")),
            ] for s in stats],
            [1600, 1200, 2560, 1950, 2550],
        ))
    if decomp.get("summary"):
        out.append(_paragraph("盈利变化与估值倍数变化拆解", style="Heading2"))
        out.append(_paragraph(decomp["summary"], style="Small"))
        out.append(_table(
            ["拆解区间", "总市值变动", f"{_text(decomp.get('fundamental_label'))}变动", f"{_text(decomp.get('metric_label'))}倍数变动", "交叉项"],
            [[
                f"{_text(decomp.get('start_date'))}→{_text(decomp.get('end_date'))}",
                f"{_text(decomp.get('market_cap_change_pct'))}%",
                f"{_text(decomp.get('fundamental_change_pct'))}%",
                f"{_text(decomp.get('multiple_change_pct'))}%",
                f"{_text(decomp.get('interaction_pct'))}%",
            ]],
            [2500, 1800, 2000, 2000, 1560],
        ))
    if peer_comp.get("peers"):
        out.append(_paragraph("可比同行估值对标与溢折价归因", style="Heading2"))
        if peer_comp.get("summary"):
            out.append(_paragraph(peer_comp["summary"], style="Small"))
        target = _map(peer_comp.get("target"))
        p_rows = []
        for idx, item in enumerate([target, *(_map(p) for p in _items(peer_comp.get("peers")))]):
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
        out.append(_table(["公司", "PE(TTM)", "PB", "营收增速", "ROE", "毛利率"], p_rows, [2560, 1400, 1200, 1600, 1550, 1550]))
        for factor in _items(peer_comp.get("attribution_factors"))[: (3 if compact else 8)]:
            out.append(_paragraph("• " + _text(factor), style="Small"))
    scenarios = [_map(s) for s in _items(val.get("scenario_cases"))]
    if scenarios:
        out.append(_paragraph("情景假设与估值敏感性参考（不替代经营事实复盘）", style="Heading2"))
        out.append(_table(
            ["情景", "盈利变动", "目标PE", "隐含股价", "隐含空间", "假设说明"],
            [[
                _text(sc.get("label")),
                f"{_text(sc.get('earnings_growth_pct'))}%",
                f"{_text(sc.get('target_pe'))}x",
                _text(sc.get("implied_price")) if sc.get("implied_price") is not None else "-",
                f"{_text(sc.get('upside_downside_pct'))}%" if sc.get("upside_downside_pct") is not None else "-",
                _text(sc.get("assumption_note")),
            ] for sc in scenarios],
            [1700, 1080, 980, 1080, 1080, 3940],
        ))
    return out


def render_html(model, *, print_button=True) -> bytes:
    """Return a self-contained, safely escaped report with print styling."""
    model = _map(model)
    if model.get("reading_brief"):
        return _render_reading_html(model, print_button=print_button)
    sources = [_map(item) for item in _items(model.get("sources"))]
    evidence = [_map(item) for item in _items(model.get("evidence"))]
    evidence_ids = {_text(item.get("ref")) for item in evidence if item.get("ref")}
    sections = _sections(model)
    topics = [_map(item) for item in reading_result_rows(model, _items(model.get("topics")))]
    excerpts = [_map(item) for item in _items(model.get("excerpts"))]
    topics_title = model.get("topics_title") or "重要主题与限定词"
    charts = _chart_rows(model)
    nav = [("summary", "研究摘要")]
    if _has_two_year_review(model):
        nav.append(("two-year-review", "两年经营复盘"))
    if _has_valuation_context(model):
        nav.append(("valuation-context", "历史估值与同行对标"))
    if _has_broker_lookback(model):
        nav.append(("broker-lookback", "机构判断回看"))
    nav += [(_anchor("section", item.get("key") or index), item.get("title") or "分析结论")
            for index, item in enumerate(sections)]
    if topics:
        nav.append(("topics", topics_title))
    if charts or _map(model.get("charts")).get("scope_note"):
        nav.append(("charts", "图表覆盖"))
    nav += [("sources", "资料来源"), ("evidence", "证据附录"), ("scope", "适用范围与缺口")]
    if excerpts:
        nav.append(("excerpts", "长原文与完整节选"))

    def refs(values):
        result = []
        for ref in _items(values):
            ref = _text(ref)
            result.append('<a class="ref" href="#' + _anchor("evidence", ref) + '">' + _h(ref) + "</a>"
                          if ref in evidence_ids else '<span class="ref">' + _h(ref) + "</span>")
        return " ".join(result) or '<span class="muted">未形成完整证据定位</span>'

    def result_table(rows):
        result = ['<div class="table-wrap"><table class="results"><colgroup><col class="ref-col"><col class="topic-col"><col class="body-col"><col class="evidence-col"></colgroup>',
                  '<thead><tr><th>编号</th><th>主题与口径</th><th>结论与原文</th><th>证据定位</th></tr></thead><tbody>']
        for row in rows:
            row = _map(row)
            result += ['<tr id="' + _anchor("result", row.get("ref")) + '"><td class="record-ref">' + _h(row.get("ref")) + '</td>',
                       '<td><strong>' + _h(row.get("topic") or "分析项") + '</strong><div class="meta">' + _h(_row_details(row)) + '</div></td>',
                       '<td class="conclusion">' + _h(row.get("display_conclusion") or row.get("conclusion")) +
                       ('<div class="row-scope"><strong>适用范围：</strong>' + _h(row["scope"]) + '</div>' if row.get("scope") else "") + '</td>',
                       '<td>' + refs(row.get("evidence_refs")) + '</td></tr>']
        result.append('</tbody></table></div>')
        return "".join(result)

    css = """
:root{color-scheme:light;--navy:#152B45;--teal:#087F79;--gray:#536578;--light:#F3F6F9;--line:#DCE4EB}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:#E9EFF4;color:var(--navy);font:14px/1.75 "Microsoft YaHei","Noto Sans CJK SC",Arial,sans-serif;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.report{max-width:1120px;margin:32px auto;background:#fff;padding:48px 52px;box-shadow:0 12px 46px #152b4512}.eyebrow{font-size:11px;letter-spacing:2px;color:var(--teal);font-weight:700;text-transform:uppercase}.cover{padding-bottom:27px;border-bottom:2px solid var(--teal)}h1{font-size:32px;line-height:1.4;letter-spacing:.3px;margin:12px 0;color:var(--navy);overflow-wrap:anywhere}.subtitle{font-size:18px;line-height:1.65;color:var(--teal);margin:7px 0 16px}.metadata{color:var(--gray);font-size:12px}.status{display:inline-block;padding:3px 11px;margin:9px 0 0;border:1px solid #c9dfdc;border-radius:14px;color:var(--teal);font-size:12px;font-weight:700}.partial{color:#93631C;border-color:#e0cda8;background:#fcf8ef}.toolbar{position:sticky;top:0;z-index:2;display:flex;gap:12px;align-items:center;justify-content:space-between;background:#fff;padding:12px 0;border-bottom:1px solid var(--line)}button{cursor:pointer;border:0;border-radius:6px;background:var(--teal);color:#fff;padding:10px 20px;font:inherit;font-weight:700}.toolbar-note{font-size:12px;color:var(--gray)}nav{display:flex;flex-wrap:wrap;gap:8px 18px;padding:18px 0;color:var(--gray);border-bottom:1px solid var(--line)}a{color:var(--teal);text-decoration:none}a:hover{text-decoration:underline}h2{font-size:23px;line-height:1.45;margin:0 0 14px;color:var(--navy)}h3{font-size:15px;margin:18px 0 8px;color:var(--teal)}section{padding-top:34px;scroll-margin-top:70px}.section-number{font-size:11px;color:var(--teal);font-weight:700;letter-spacing:1px;margin-bottom:6px}.intro{color:var(--gray);margin:0 0 17px}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:13px;margin:18px 0 23px}.metric{background:var(--light);border-top:3px solid var(--teal);padding:15px;text-align:center}.metric-value{font-size:29px;line-height:1.4;color:var(--teal);font-weight:700}.metric-label{font-size:12px;color:var(--navy)}.summary-item{padding:12px 0;border-bottom:1px solid var(--line)}.summary-title{font-weight:700;margin-bottom:5px}.badge{display:inline-block;font-size:10px;background:#edf6f4;color:var(--teal);border-radius:3px;padding:1px 6px;margin-right:7px}.summary-item p{margin:5px 0}.muted,.meta{color:var(--gray);font-size:11px}.meta{margin-top:6px}.table-wrap{width:100%;overflow-x:auto}table{border-collapse:collapse;width:100%;margin:12px 0 18px;table-layout:fixed;font-size:12px;line-height:1.7}thead{display:table-header-group}th{background:var(--navy);color:#fff;text-align:left;font-weight:700}td,th{border:1px solid var(--line);padding:10px 11px;vertical-align:top;overflow-wrap:anywhere;word-break:normal}tbody tr:nth-child(even){background:var(--light)}tr{break-inside:avoid}.ref-col{width:8%}.topic-col{width:23%}.body-col{width:53%}.evidence-col{width:16%}.record-ref{font-weight:700;color:var(--teal)}.ref{display:inline-block;white-space:nowrap;font-size:10px;margin:0 5px 3px 0}.row-scope{font-size:10.5px;margin-top:8px;color:var(--gray)}.chart-table{font-size:10.5px}.chart-name{width:27%}.chart-status{width:25%}.chart-gap{width:48%}.source{padding:14px 0;border-bottom:1px solid var(--line)}.source-title{font-weight:700}.source p{margin:5px 0;font-size:12px}.hash{font-family:Consolas,monospace;font-size:10px;overflow-wrap:anywhere;color:var(--gray)}.evidence-item,.scope-item{display:flex;gap:14px;padding:10px 0;border-bottom:1px solid var(--line);font-size:12px}.evidence-item .record-ref{min-width:45px}.evidence-text{overflow-wrap:anywhere}.notice{font-size:12px;color:var(--gray);margin:10px 0}.report-footer{margin-top:36px;border-top:2px solid var(--teal);padding-top:13px;font-size:10px;color:var(--gray);overflow-wrap:anywhere}
@media(max-width:720px){.report{margin:0;padding:28px 18px;box-shadow:none}h1{font-size:26px}table{min-width:620px}.toolbar-note{display:none}}
@page{size:A4;margin:17mm 16mm 18mm} @media print{body{background:#fff;font-size:10pt}.report{margin:0;max-width:none;padding:0;box-shadow:none}.toolbar,nav{display:none}.cover{padding-bottom:18px}h1{font-size:25pt}.subtitle{font-size:13pt}h2{font-size:17pt;break-after:avoid}h3{break-after:avoid}section{padding-top:21px}.metrics{grid-template-columns:repeat(3,1fr);gap:9px}.metric{padding:11px}.metric-value{font-size:23pt}.summary-item{break-inside:avoid}.table-wrap{overflow:visible}table{font-size:8.2pt;min-width:0!important}td,th{padding:7px 7px}tr{break-inside:auto}.ref{font-size:7pt}.meta,.row-scope{font-size:7.5pt}.source,.evidence-item,.scope-item{break-inside:avoid}.chart-table{font-size:7.6pt}a{color:var(--teal);text-decoration:none}.report-footer{font-size:7pt}}
"""
    out = ['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
           '<title>' + _h(_title(model)) + '</title><style>' + css + '</style></head><body><main class="report">']
    if print_button:
        out.append('<div class="toolbar"><button type="button" onclick="window.print()">打印或另存为 PDF</button><span class="toolbar-note">打印时自动隐藏操作栏，保留完整结论与证据附录</span></div>')
    out += ['<header class="cover"><div class="eyebrow">研究结果报告</div><h1>' + _h(_title(model)) + '</h1>',
            '<p class="subtitle">' + _h(model.get("subtitle") or model.get("company")) + '</p>',
            '<div class="metadata">' + '<br>'.join(_h(item) for item in _items(model.get("metadata"))) + '</div>']
    if model.get("status_label"):
        out.append('<span class="status' + (' partial' if model.get("partial") else '') + '">' + _h(model["status_label"]) + '</span>')
    materials = [_map(item) for item in _items(model.get("materials"))]
    if materials:
        out.append('<table aria-label="本次分析材料"><colgroup><col style="width:18%"><col style="width:56%"><col style="width:26%"></colgroup><thead><tr><th>分析角色</th><th>所选资料</th><th>发布信息</th></tr></thead><tbody>')
        for item in materials[:4]:
            out.append('<tr><td>' + _h(item.get('label') or item.get('ref')) + '</td><td>' + _h(item.get('title')) + ('<div class="meta">' + _h(item['ref']) + '</div>' if item.get('ref') else '') + '</td><td>' + _h(' · '.join(_text(item.get(key)) for key in ('published_at', 'institution') if item.get(key))) + '</td></tr>')
        out.append('</tbody></table>')
        if len(materials) > 4:
            out.append('<p class="meta">其余 ' + str(len(materials) - 4) + ' 份材料见完整资料来源附录。</p>')
    out.append('</header><nav aria-label="报告目录">' + ''.join('<a href="#' + anchor + '">' + _h(label) + '</a>' for anchor, label in nav) + '</nav>')
    out.append('<section id="summary"><div class="section-number">研究总览</div><h2>研究摘要</h2>')
    counts = _items(model.get("counts"))
    if counts:
        out.append('<div class="metrics">' + ''.join('<div class="metric"><div class="metric-value">' + _h(_map(item).get("count")) + '</div><div class="metric-label">' + _h(_map(item).get("label")) + '</div></div>' for item in counts) + '</div>')
    summary = _items(model.get("summary"))
    for item in summary:
        item = _map(item)
        ref = _text(item.get("ref"))
        title = '<a href="#' + _anchor("result", ref) + '">' + _h(ref) + '</a> ' if ref else ''
        out.append('<article class="summary-item"><div class="summary-title"><span class="badge">' + _h(item.get("category")) + '</span>' + title + _h(item.get("title")) + '</div><p>' + _h(item.get("text")) + '</p></article>')
    if not summary:
        out.append('<p class="muted">本次未记录可展示的摘要条目，详细结果及未完成范围见下文。</p>')
    out.append('</section>')
    if _has_two_year_review(model):
        out.append(_html_two_year_review(model.get("two_year_financial_review"), compact=False))
    if _has_valuation_context(model):
        out.append(_html_valuation_context(model.get("valuation_context"), compact=False))
    if _has_broker_lookback(model):
        out.append(_html_broker_lookback(model.get("broker_thesis_lookback"), compact=False))
    editorial = _map(model.get("editorial"))
    if editorial and (editorial.get("research_groups") or editorial.get("financial_meaning") or editorial.get("questions")):
        out.append('<section id="research-meaning"><h2>认识与分歧</h2>')
        groups = [_map(group) for group in _items(editorial.get("research_groups"))]
        if _items(editorial.get("financial_meaning")):
            groups.append({"title": "财务关系与经营含义", "items": editorial["financial_meaning"]})
        for group in groups:
            out.append('<h3>' + _h(group.get("title")) + '</h3>')
            for item in _items(group.get("items"))[:4]:
                item = _map(item)
                out.append('<article class="summary-item"><div class="summary-title">' + _h(item.get("title")) + '</div><p>' + _h(item.get("text")) + '</p>')
                if item.get("scope"):
                    out.append('<p class="meta">' + _h(item["scope"]) + '</p>')
                for variable in _items(item.get("follow_up")):
                    out.append('<p class="meta">后续验证：' + _h(variable) + '</p>')
                for explanation in _items(item.get("unverified_explanations")):
                    out.append('<p class="meta">可能原因（待验证）：' + _h(explanation) + '</p>')
                out.append('</article>')
            if len(_items(group.get("items"))) > 4:
                out.append('<p class="meta">同类其余 ' + str(len(group["items"]) - 4) + ' 条结论见后续分类结果。</p>')
        questions = [_map(value) for value in _items(editorial.get("questions"))]
        if questions:
            out.append('<h3>优先复核事项</h3><p class="intro">纯资料缺口合并列示；含金额、期间或明确变化的待核判断仍逐条保留。</p>')
            for question in questions[:6]:
                out.append('<p><strong>' + _h(question.get("title")) + '</strong>：' + _h(question.get("text")) + ('<span class="meta">（' + _h(question.get("count")) + ' 项底稿）</span>' if question.get("count", 0) > 1 else '') + '</p>')
            if len(questions) > 6:
                out.append('<p class="meta">另有 ' + str(len(questions) - 6) + ' 类资料缺口，完整范围见附录和完整附录版。</p>')
        out.append('</section>')
    for index, section in enumerate(sections):
        out.append('<section id="' + _anchor("section", section.get("key") or index) + '"><div class="section-number">分类结论 ' + str(index + 1).zfill(2) + '</div><h2>' + _h(section.get("title") or "分析结论") + '</h2>')
        if section.get("intro"):
            out.append('<p class="intro">' + _h(section["intro"]) + '</p>')
        rows = _items(section.get("rows"))
        out.append(result_table(rows) if rows else '<p class="muted">本类暂无已记录结论。</p>')
        out.append('</section>')
    if topics:
        out.append('<section id="topics"><div class="section-number">关键事项</div><h2>' + _h(topics_title) + '</h2>' + result_table(topics) + '</section>')
    if charts or _map(model.get("charts")).get("scope_note"):
        out.append('<section id="charts"><div class="section-number">覆盖与边界</div><h2>图表核验覆盖</h2>')
        if _map(model.get("charts")).get("scope_note"):
            out.append('<p class="intro">' + _h(_map(model.get("charts"))["scope_note"]) + '</p>')
        stats = _chart_summary(model)
        if stats:
            out.append('<p class="notice">' + _h('；'.join(key + '：' + value for key, value in stats)) + '</p>')
        if charts:
            out.append('<table class="chart-table"><colgroup><col class="chart-name"><col class="chart-status"><col class="chart-gap"></colgroup><thead><tr><th>图表及期间</th><th>读取与支撑</th><th>证据与未覆盖范围</th></tr></thead><tbody>')
            for row in charts:
                first = '\n'.join(filter(None, (_text(row.get("图表")), _text(row.get("最新期间")))))
                second = '\n'.join(key + '：' + _text(row[key]) for key in ("已读取", "局部原格支撑", "最新端点支撑", "已读图点", "全图准确认证") if key in row)
                third = '\n'.join(key + '：' + _text(row[key]) for key in ("证据定位", "未覆盖范围") if row.get(key))
                extra = '\n'.join(str(key) + '：' + _text(value) for key, value in row.items() if key not in {"图表", "最新期间", "已读取", "局部原格支撑", "最新端点支撑", "已读图点", "全图准确认证", "证据定位", "未覆盖范围"})
                out.append('<tr><td>' + _h(first) + '</td><td>' + _h(second) + '</td><td>' + _h('\n'.join(filter(None, (third, extra)))) + '</td></tr>')
            out.append('</tbody></table>')
        out.append('</section>')
    out.append('<section id="sources"><div class="section-number">附录 A</div><h2>资料来源</h2>')
    for source in sources:
        ref = _text(source.get("ref"))
        out.append('<article class="source" id="' + _anchor("source", ref) + '"><div class="source-title">' + _h(ref) + ' ' + _h(source.get("title")) + '</div>')
        out.append('<p>' + _h(' · '.join(_text(source.get(key)) for key in ("company", "institution", "published_at") if source.get(key))) + '</p>')
        if source.get("source_url"):
            url = _safe_url(source["source_url"])
            out.append('<p>来源：' + ('<a href="' + _h(url) + '" rel="noreferrer">' + _h(source["source_url"]) + '</a>' if url else _h(source["source_url"])) + '</p>')
        if source.get("sha256") or source.get("aliases"):
            out.append('<p class="meta">原件文件指纹及内部存档标识保留在完整证据包中。</p>')
        if source.get("gaps"):
            out.append('<p>识别缺口：' + _h(source["gaps"]) + '</p>')
        out.append('</article>')
    if not sources:
        out.append('<p class="muted">本次结果未记录资料来源清单。</p>')
    out.append('</section><section id="evidence"><div class="section-number">附录 B</div><h2>证据索引</h2>')
    for item in evidence:
        out.append('<div class="evidence-item" id="' + _anchor("evidence", item.get("ref")) + '"><span class="record-ref">' + _h(item.get("ref")) + '</span><div class="evidence-text">' + _h(item.get("text")) + '</div></div>')
    if not evidence:
        out.append('<p class="muted">本次结果未记录独立的证据索引。</p>')
    out.append('</section><section id="scope"><div class="section-number">附录 C</div><h2>适用范围与缺口</h2>')
    for item in _items(model.get("scopes")):
        item = _map(item)
        out.append('<div class="scope-item"><span class="record-ref">' + _h(item.get("refs")) + '</span><div class="evidence-text">' + _h(item.get("text")) + '</div></div>')
    for notice in _items(model.get("notices")):
        out.append('<p class="notice">' + _h(notice) + '</p>')
    out.append('</section>')
    if excerpts:
        include_full_excerpts = model.get('include_full_excerpts', True)
        introduction = ('较长的原文集中保留于此，正文通过节选号关联。以下节选保留完整内容及其限定语。'
                        if include_full_excerpts else '阅读版收起长原文；可在工作台选择完整附录版，或下载JSON/原件核查。')
        out.append('<section id="excerpts"><div class="section-number">附录 D</div><h2>长原文与完整节选</h2><p class="intro">' + introduction + '</p>')
        for item in excerpts:
            out.append('<article id="' + _anchor('excerpt', item.get('ref')) + '"><h3>' + _h(item.get('ref')) + '</h3><p class="meta">关联结论：' + _h(item.get('refs')) + ' · 原文字符数：' + str(len(_text(item.get('text')))) + '</p>')
            if include_full_excerpts:
                out.append('<div class="evidence-text">' + _h(item.get('text')) + '</div>')
            out.append('</article>')
        out.append('</section>')
    out.append('<footer class="report-footer">任务 ' + _h(model.get("run_id")) + ' · 结果版本 ' + _h(model.get("version")) + ' · 报告版式 ' + _h(model.get("template_version")) + '</footer></main></body></html>')
    return ''.join(out).encode('utf-8')


# OOXML helpers use only the standard library so report downloads work in the
# deployed environment even if an Office package has not been installed.
def _render_reading_html(model, *, print_button=True):
    from .reading_brief import reading_metrics

    brief = model["reading_brief"]
    counts = brief.get("counts") or {}
    css = '''body{margin:0;background:#e9eff4;color:#152b45;font:14px/1.8 "Microsoft YaHei",sans-serif}main{max-width:920px;margin:32px auto;padding:44px 52px;background:#fff;box-shadow:0 12px 46px #152b4512}h1{font-size:30px;margin:10px 0}h2{font-size:21px;border-bottom:2px solid #087f79;padding-bottom:6px;margin-top:28px}h3{font-size:15px;color:#087f79;margin:16px 0 5px}p{margin:7px 0}.small{font-size:12px;color:#536578}.meta{font-size:11px;color:#536578}.metrics{display:flex;gap:10px;margin:20px 0}.metric{flex:1;background:#f3f6f9;padding:12px;text-align:center;border-top:3px solid #087f79}.metric b{display:block;font-size:26px;color:#087f79}article{padding:5px 0 12px;border-bottom:1px solid #dce4eb}.scope{background:#f3f6f9;padding:12px 15px;font-size:12px}.source{padding:8px 0;border-bottom:1px solid #dce4eb;font-size:12px;overflow-wrap:anywhere}button{background:#087f79;color:white;border:0;border-radius:5px;padding:10px 18px;cursor:pointer}a{color:#087f79}.footer{margin-top:26px;border-top:2px solid #087f79;padding-top:10px;font-size:10px;color:#536578}@page{size:A4;margin:17mm 16mm}@media print{body{background:white;font-size:10pt}main{margin:0;padding:0;box-shadow:none}button{display:none}h1{font-size:23pt}h2{font-size:16pt;break-after:avoid}h3{break-after:avoid}article{break-inside:avoid}.small,.scope,.source{font-size:8.5pt}.meta{font-size:8pt}.metric b{font-size:21pt}}'''
    out = ['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>' + _h(_title(model)) + '</title><style>' + css + '</style></head><body><main>']
    if print_button:
        out.append('<button onclick="window.print()">打印或另存为 PDF</button>')
    out += ['<div class="small">研究阅读版</div><h1>' + _h(model.get('company')) + '</h1><p>' + _h(_title(model)) + '</p>',
            '<p class="small">任务状态：' + _h(model.get('status_label')) + ' · 结果版本：' + _h(model.get('version')) + '</p>']
    for line in _items(model.get('metadata')):
        if '历史截止日' in _text(line) or '任务创建时间' in _text(line):
            out.append('<p class="meta">' + _h(re.sub(r'分析任务：[^·]+·\s*', '', _text(line))) + '</p>')
    out.append('<div class="metrics">' + ''.join('<div class="metric"><b>' + _h(item['count']) + '</b>' + _h(item['label']) + '</div>'
        for item in reading_metrics(brief)) + '</div>')
    out.append('<p class="scope">' + _h(brief['scope']) + '</p><p class="small">' + _h(counts.get('scope')) + '</p>')
    if _has_two_year_review(model):
        out.append(_html_two_year_review(model.get("two_year_financial_review"), compact=True))
    if _has_valuation_context(model):
        out.append(_html_valuation_context(model.get("valuation_context"), compact=True))
    if _has_broker_lookback(model):
        out.append(_html_broker_lookback(model.get("broker_thesis_lookback"), compact=True))
    out.append('<h2>核心结论</h2>')
    for index, item in enumerate(brief.get('findings') or [], 1):
        out.append('<article><h3>' + _h(f"{index:02d}  {item['title']}  [{item['ref']}]") + '</h3><div class="meta">' + _h(' · '.join(item[key] for key in ('bucket', 'category', 'period'))) + '</div><p>' + _h(item['text']) + '</p>')
        if item.get('scope'):
            out.append('<p class="small">适用范围：' + _h(item['scope']) + '</p>')
        locations = item.get('locators') or []
        out.append('<p class="meta">来源：' + _h('；'.join(locations[:3]) or '本项未形成完整原文定位。') + (f'；其余 {len(locations)-3} 处见完整附录版。' if len(locations) > 3 else '') + '</p></article>')
    disclosures = brief.get('financial_disclosures') or {}
    if disclosures.get('items'):
        out.append('<h2>经营解释与股东回报（原文披露）</h2><p class="small">' + _h(disclosures['scope']) + '</p>')
        for item in disclosures['items']:
            out.append('<article><h3>' + _h(item['title'] + ' · ' + item['period']) + '</h3><div class="meta">'
                + _h(item['category']) + '</div><p>' + _h(item['text']) + '</p><p class="meta">来源：'
                + _h('；'.join(item.get('locators') or [])) + '</p></article>')
        if disclosures.get('omitted'):
            out.append('<p class="small">另有 ' + _h(disclosures['omitted']) + ' 条相关原文陈述保留在完整附录中。</p>')
    out.append('<h2>重要分歧与必要缺口</h2>')
    for item in brief.get('risks') or []:
        out.append('<p class="small"><strong>' + _h(item['title']) + '</strong>：' + _h(item['text']) + '</p>')
    out.append('<h3>图表核验覆盖</h3>')
    out.extend('<p class="small">' + _h(value) + '</p>' for value in brief.get('coverage') or [])
    out.append('<h2>资料来源与完整底稿</h2>')
    for item in brief.get('sources') or []:
        url = _safe_url(item.get('source_url'))
        link = '<a href="' + html.escape(url, quote=True) + '">' + _h(url) + '</a>' if url else _h(item.get('source_url'))
        out.append('<div class="source">' + _h(' · '.join(_text(item.get(key)) for key in ('ref', 'title', 'institution', 'published_at') if item.get(key))) + '<br>' + link + '</div>')
    out.append('<p class="scope">完整底稿入口：在工作台“结果与复核”选择“完整附录版”，下载全部分类、附注线索、精确引文和证据索引。Excel、CSV保留全部结论行，JSON保留原始数据和证据指纹。</p>')
    out.append('<p class="small">历史对照 ' + _h(counts.get('historical', 0)) + ' 项；同事实重复记录 ' + _h(counts.get('duplicate_corroborations', 0)) + ' 项；可能判断／待核 ' + _h(counts.get('unresolved', 0)) + ' 项。</p>')
    out.append('<div class="footer">任务：' + _h(model.get('run_id')) + ' · 模板：' + _h(model.get('template_version')) + '</div></main></body></html>')
    return ''.join(out).encode('utf-8')


def _reading_docx_body(model):
    from .reading_brief import reading_metrics

    brief = model['reading_brief']
    counts = brief.get('counts') or {}
    body = [_paragraph('研究阅读版', style='Small'), _paragraph(model.get('company') or _title(model), style='Title'),
            _paragraph(_title(model), style='Subtitle'),
            _paragraph('任务状态：' + _text(model.get('status_label')) + ' · 结果版本：' + _text(model.get('version')), style='Small')]
    for line in _items(model.get('metadata')):
        if '历史截止日' in _text(line) or '任务创建时间' in _text(line):
            body.append(_paragraph(re.sub(r'分析任务：[^·]+·\s*', '', _text(line)), style='Small'))
    metrics = reading_metrics(brief)
    body.append(_table([item['label'] for item in metrics], [[item['count'] for item in metrics]],
                       [9860 // len(metrics)] * len(metrics)))
    body += [_paragraph(brief['scope'], style='Small'), _paragraph(counts.get('scope') or '', style='Small')]
    if _has_two_year_review(model):
        body.append(_paragraph('这家公司两年里发生了什么变化（两年经营复盘）', style='Heading1'))
        body.extend(_docx_two_year_review(model.get('two_year_financial_review'), compact=True))
    if _has_valuation_context(model):
        body.append(_paragraph('两年历史估值拆解与同行对标', style='Heading1'))
        body.extend(_docx_valuation_context(model.get('valuation_context'), compact=True))
    if _has_broker_lookback(model):
        body.append(_paragraph('机构当时怎么判断，后来哪部分得到验证', style='Heading1'))
        body.extend(_docx_broker_lookback(model.get('broker_thesis_lookback'), compact=True))
    body.append(_paragraph('核心结论', style='Heading1'))
    for index, item in enumerate(brief.get('findings') or [], 1):
        body += [_paragraph(f"{index:02d}  {item['title']}  [{item['ref']}]", style='Heading2'),
                 _paragraph(' · '.join(item[key] for key in ('bucket', 'category', 'period')), style='Small'), _paragraph(item['text'])]
        if item.get('scope'):
            body.append(_paragraph('适用范围：' + item['scope'], style='Small'))
        locations = item.get('locators') or []
        body.append(_paragraph('来源：' + ('；'.join(locations[:3]) or '本项未形成完整原文定位。')
            + (f'；其余 {len(locations)-3} 处见完整附录版。' if len(locations) > 3 else ''), style='Small'))
    disclosures = brief.get('financial_disclosures') or {}
    if disclosures.get('items'):
        body += [_paragraph('经营解释与股东回报（原文披露）', style='Heading1'),
                 _paragraph(disclosures['scope'], style='Small')]
        for item in disclosures['items']:
            body += [_paragraph(item['title'] + ' · ' + item['period'], style='Heading2'),
                     _paragraph(item['category'], style='Small'), _paragraph(item['text']),
                     _paragraph('来源：' + '；'.join(item.get('locators') or []), style='Small')]
        if disclosures.get('omitted'):
            body.append(_paragraph('另有 ' + _text(disclosures['omitted']) + ' 条相关原文陈述保留在完整附录中。', style='Small'))
    body.append(_paragraph('重要分歧与必要缺口', style='Heading1'))
    for item in brief.get('risks') or []:
        body.append(_paragraph(item['title'] + '：' + item['text'], style='Small'))
    body.append(_paragraph('图表核验覆盖', style='Heading2'))
    body += [_paragraph(value, style='Small') for value in brief.get('coverage') or []]
    body.append(_paragraph('资料来源与完整底稿', style='Heading1'))
    for source in brief.get('sources') or []:
        body.append(_paragraph(' · '.join(_text(source.get(key)) for key in ('ref', 'title', 'institution', 'published_at') if source.get(key)), style='Heading2'))
        if source.get('source_url'):
            body.append(_paragraph('来源：' + _text(source['source_url']), style='Small'))
    body += [_paragraph('完整底稿入口：在工作台“结果与复核”选择“完整附录版”，下载全部分类、附注线索、精确引文和证据索引。Excel、CSV保留全部结论行，JSON保留原始数据和证据指纹。', style='Small'),
             _paragraph('历史对照 ' + _text(counts.get('historical', 0)) + ' 项；同事实重复记录 ' + _text(counts.get('duplicate_corroborations', 0)) + ' 项；可能判断／待核 ' + _text(counts.get('unresolved', 0)) + ' 项。', style='Small'),
             _paragraph('任务：' + _text(model.get('run_id')) + ' · 模板：' + _text(model.get('template_version')), style='Small')]
    return body


def _x(value):
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", _text(value)))


def _run(value, *, bold=False, color=None, size=None):
    props = ('<w:b/>' if bold else '') + ('<w:color w:val="' + color + '"/>' if color else '')
    props += '<w:sz w:val="' + str(size) + '"/>' if size else ''
    text = _x(value).split('\n')
    content = '<w:br/>'.join('<w:t xml:space="preserve">' + part + '</w:t>' for part in text)
    return '<w:r>' + ('<w:rPr>' + props + '</w:rPr>' if props else '') + content + '</w:r>'


def _paragraph(value='', *, style=None, keep=False, align=None, page_break=False, markup=False, bookmark=None, bid=1):
    props = '<w:pStyle w:val="' + style + '"/>' if style else ''
    props += '<w:keepNext/>' if keep else ''
    props += '<w:jc w:val="' + align + '"/>' if align else ''
    props += '<w:pageBreakBefore/>' if page_break else ''
    before = '<w:bookmarkStart w:id="' + str(bid) + '" w:name="' + bookmark + '"/>' if bookmark else ''
    after = '<w:bookmarkEnd w:id="' + str(bid) + '"/>' if bookmark else ''
    return '<w:p>' + ('<w:pPr>' + props + '</w:pPr>' if props else '') + before + (value if markup else _run(value)) + after + '</w:p>'


def _table(headers, rows, widths):
    borders = ''.join('<w:' + edge + ' w:val="single" w:sz="4" w:color="' + LINE + '"/>' for edge in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'))
    result = ['<w:tbl><w:tblPr><w:tblW w:w="' + str(sum(widths)) + '" w:type="dxa"/><w:tblLayout w:type="fixed"/><w:tblBorders>' + borders + '</w:tblBorders><w:tblCellMar><w:top w:w="95" w:type="dxa"/><w:left w:w="110" w:type="dxa"/><w:bottom w:w="95" w:type="dxa"/><w:right w:w="110" w:type="dxa"/></w:tblCellMar></w:tblPr><w:tblGrid>' + ''.join('<w:gridCol w:w="' + str(width) + '"/>' for width in widths) + '</w:tblGrid>']
    for index, row in enumerate([headers, *rows]):
        result.append('<w:tr>' + ('<w:trPr><w:tblHeader/></w:trPr>' if index == 0 else ''))
        for column, value in enumerate(row):
            fill = NAVY if index == 0 else (LIGHT if index % 2 == 0 else 'FFFFFF')
            result.append('<w:tc><w:tcPr><w:tcW w:w="' + str(widths[column]) + '" w:type="dxa"/><w:shd w:val="clear" w:fill="' + fill + '"/><w:vAlign w:val="center"/></w:tcPr>')
            result.append(_paragraph(_run(value, bold=index == 0, color='FFFFFF' if index == 0 else NAVY), style='TableText', markup=True))
            result.append('</w:tc>')
        result.append('</w:tr>')
    result.append('</w:tbl>' + _paragraph('', style='TableAfter'))
    return ''.join(result)


def render_docx(model) -> bytes:
    """Return an editable Word report preserving every presentation-model row."""
    model = _map(model)
    body = []
    bookmark_id = 0

    def heading(value, anchor=None, *, new_page=False):
        nonlocal bookmark_id
        bookmark_id += 1
        body.append(_paragraph(value, style='Heading1', page_break=new_page, bookmark=anchor, bid=bookmark_id))

    def result_table(rows):
        records = []
        for row in rows:
            row = _map(row)
            topic = '\n'.join(filter(None, (_text(row.get('topic')), _row_details(row))))
            text = _text(row.get('display_conclusion') or row.get('conclusion'))
            if row.get('scope'):
                text += '\n适用范围：' + _text(row['scope'])
            records.append([row.get('ref', ''), topic, text, '、'.join(_text(ref) for ref in _items(row.get('evidence_refs'))) or '未形成完整证据定位'])
        return _table(['编号', '主题与口径', '结论与原文', '证据'], records, [660, 1920, 5480, 1800])

    body.append(_paragraph(_title(model), style='Title'))
    if model.get('subtitle') or model.get('company'):
        body.append(_paragraph(model.get('subtitle') or model.get('company'), style='Subtitle'))
    for value in _items(model.get('metadata')):
        body.append(_paragraph(value, style='Small'))
    if model.get('status_label'):
        body.append(_paragraph(_run('任务状态  ' + _text(model['status_label']), bold=True), markup=True))
    materials = [_map(item) for item in _items(model.get('materials'))]
    if materials:
        material_rows = [[item.get('label') or item.get('ref', ''),
                          '\n'.join(filter(None, (_text(item.get('title')), _text(item.get('ref'))))),
                          '\n'.join(_text(item.get(key)) for key in ('published_at', 'institution') if item.get(key))]
                         for item in materials[:4]]
        body.append(_table(['分析角色', '所选资料', '发布信息'], material_rows, [1760, 5540, 2560]))
        if len(materials) > 4:
            body.append(_paragraph('其余 ' + str(len(materials) - 4) + ' 份材料见完整资料来源附录。', style='Small'))
    body.append(_paragraph('本报告集中展示本次分析结论、重要主题及其证据。结论的适用范围、图表覆盖与未完成事项随结果保留，原文定位详见证据索引。'))
    heading('研究摘要', 'summary')
    counts = [_map(item) for item in _items(model.get('counts'))]
    if counts:
        body.append(_table(['结论分类', '条数'], [[item.get('label', ''), item.get('count', '')] for item in counts], [7860, 2000]))
    for item in _items(model.get('summary')):
        item = _map(item)
        lead = ' '.join(_text(item.get(key)) for key in ('ref', 'title', 'category') if item.get(key))
        body.append(_paragraph(lead, style='Heading2'))
        body.append(_paragraph(item.get('text', '')))
    if not _items(model.get('summary')):
        body.append(_paragraph('本次未记录可展示的摘要条目，详细结果及未完成范围见下文。', style='Small'))
    if _has_two_year_review(model):
        heading('两年经营复盘 · 这家公司两年里发生了什么变化', 'two_year_review')
        body.extend(_docx_two_year_review(model.get('two_year_financial_review'), compact=False))
    if _has_valuation_context(model):
        heading('两年历史估值拆解与同行对标', 'valuation_context')
        body.extend(_docx_valuation_context(model.get('valuation_context'), compact=False))
    if _has_broker_lookback(model):
        heading('机构判断回看 · 当时怎么判断，后来哪部分得到验证', 'broker_lookback')
        body.extend(_docx_broker_lookback(model.get('broker_thesis_lookback'), compact=False))
    editorial = _map(model.get('editorial'))
    groups = [_map(group) for group in _items(editorial.get('research_groups'))]
    if _items(editorial.get('financial_meaning')):
        groups.append({'title': '财务关系与经营含义', 'items': editorial['financial_meaning']})
    for index, group in enumerate(groups):
        heading(group.get('title') or '分析含义', 'meaning_' + str(index))
        for item in _items(group.get('items'))[:4]:
            item = _map(item)
            body.append(_paragraph(item.get('title', ''), style='Heading2'))
            body.append(_paragraph(item.get('text', '')))
            if item.get('scope'):
                body.append(_paragraph(item['scope'], style='Small'))
            for variable in _items(item.get('follow_up')):
                body.append(_paragraph('后续验证：' + _text(variable), style='Small'))
            for explanation in _items(item.get('unverified_explanations')):
                body.append(_paragraph('可能原因（待验证）：' + _text(explanation), style='Small'))
        if len(_items(group.get('items'))) > 4:
            body.append(_paragraph('同类其余 ' + str(len(group['items']) - 4) + ' 条结论见后续分类结果。', style='Small'))
    questions = [_map(value) for value in _items(editorial.get('questions'))]
    if questions:
        heading('优先复核事项', 'review_questions')
        body.append(_paragraph('纯资料缺口合并列示。含金额、期间或明确变化的待核判断仍逐条保留。', style='Small'))
        for question in questions[:6]:
            body.append(_paragraph(_run(question.get('title', '') + '：', bold=True) + _run(question.get('text', '')), markup=True))
        if len(questions) > 6:
            body.append(_paragraph('另有 ' + str(len(questions) - 6) + ' 类资料缺口，完整范围见附录和完整附录版。', style='Small'))
    heading('报告目录', 'contents')
    sections = _sections(model)
    toc = [('summary', '研究摘要')]
    if _has_two_year_review(model):
        toc.append(('two_year_review', '两年经营复盘'))
    if _has_valuation_context(model):
        toc.append(('valuation_context', '历史估值与同行对标'))
    if _has_broker_lookback(model):
        toc.append(('broker_lookback', '机构判断回看'))
    toc += [(_anchor('section', section.get('key') or index), section.get('title') or '分析结论') for index, section in enumerate(sections)]
    if reading_result_rows(model, _items(model.get('topics'))):
        toc.append(('topics', model.get('topics_title') or '重要主题与限定词'))
    if _chart_rows(model) or _map(model.get('charts')).get('scope_note'):
        toc.append(('charts', '图表分析覆盖'))
    toc += [('sources', '资料来源'), ('evidence', '证据索引'), ('scope', '适用范围与缺口')]
    if _items(model.get('excerpts')):
        toc.append(('excerpts', '长原文与完整节选'))
    for anchor, label in toc:
        body.append(_paragraph('<w:hyperlink w:anchor="' + anchor + '">' + _run(label, color=TEAL) + '</w:hyperlink>', markup=True))
    for index, section in enumerate(sections):
        heading(section.get('title') or '分析结论', _anchor('section', section.get('key') or index), new_page=index == 0)
        if section.get('intro'):
            body.append(_paragraph(section['intro'], style='Small'))
        rows = _items(section.get('rows'))
        body.append(result_table(rows) if rows else _paragraph('本类暂无已记录结论。', style='Small'))
    topics = reading_result_rows(model, _items(model.get('topics')))
    if topics:
        heading(model.get('topics_title') or '重要主题与限定词', 'topics')
        body.append(result_table(topics))
    charts = _chart_rows(model)
    if charts or _map(model.get('charts')).get('scope_note'):
        heading('图表核验覆盖', 'charts')
        if _map(model.get('charts')).get('scope_note'):
            body.append(_paragraph(_map(model['charts'])['scope_note'], style='Small'))
        summary = _chart_summary(model)
        if summary:
            body.append(_paragraph('；'.join(key + '：' + value for key, value in summary), style='Small'))
        chart_records = []
        for row in charts:
            first = '\n'.join(filter(None, (_text(row.get('图表')), _text(row.get('最新期间')))))
            second = '\n'.join(key + '：' + _text(row[key]) for key in ('已读取', '局部原格支撑', '最新端点支撑', '已读图点', '全图准确认证') if key in row)
            third = '\n'.join(str(key) + '：' + _text(value) for key, value in row.items() if key not in {'图表', '最新期间', '已读取', '局部原格支撑', '最新端点支撑', '已读图点', '全图准确认证'})
            chart_records.append([first, second, third])
        if chart_records:
            body.append(_table(['图表及期间', '读取与支撑', '证据与未覆盖范围'], chart_records, [2650, 2450, 4760]))
    heading('资料来源', 'sources')
    sources = [_map(item) for item in _items(model.get('sources'))]
    for source in sources:
        body.append(_paragraph(' '.join(filter(None, (_text(source.get('ref')), _text(source.get('title'))))), style='Heading2'))
        body.append(_paragraph(' · '.join(_text(source.get(key)) for key in ('company', 'institution', 'published_at') if source.get(key)), style='Small'))
        for key, label in (('source_url', '来源'), ('gaps', '识别缺口')):
            if source.get(key):
                body.append(_paragraph(label + '：' + _text(source[key]), style='Small'))
        if source.get('sha256') or source.get('aliases'):
            body.append(_paragraph('原件文件指纹及内部存档标识保留在完整证据包中。', style='Small'))
    if not sources:
        body.append(_paragraph('本次结果未记录资料来源清单。', style='Small'))
    heading('证据索引', 'evidence')
    evidence = [_map(item) for item in _items(model.get('evidence'))]
    if evidence:
        body.append(_table(['编号', '原文位置与证据'], [[item.get('ref', ''), item.get('text', '')] for item in evidence], [760, 9100]))
    else:
        body.append(_paragraph('本次结果未记录独立的证据索引。', style='Small'))
    heading('适用范围与缺口', 'scope')
    for item in _items(model.get('scopes')):
        item = _map(item)
        body.append(_paragraph(_run(_text(item.get('refs')) + '  ', bold=True) + _run(item.get('text', '')), markup=True))
    for notice in _items(model.get('notices')):
        body.append(_paragraph(notice, style='Small'))
    excerpts = [_map(item) for item in _items(model.get('excerpts'))]
    if excerpts:
        include_full_excerpts = model.get('include_full_excerpts', True)
        heading('长原文与完整节选', 'excerpts')
        introduction = ('较长的原文集中保留于此，正文通过节选号关联。以下节选保留完整内容及其限定语。'
                        if include_full_excerpts else '阅读版收起长原文；可在工作台选择完整附录版，或下载JSON/原件核查。')
        body.append(_paragraph(introduction, style='Small'))
        for item in excerpts:
            body.append(_paragraph(item.get('ref', ''), style='Heading2'))
            body.append(_paragraph('关联结论：' + _text(item.get('refs')) + '  原文字符数：' + str(len(_text(item.get('text')))), style='Small'))
            # Full-width paragraphs can break naturally across pages, unlike a
            # giant table cell.  Preserve all text and paragraph boundaries.
            if include_full_excerpts:
                for paragraph in _text(item.get('text')).split('\n'):
                    body.append(_paragraph(paragraph))
    body.append(_paragraph('任务 ' + _text(model.get('run_id')) + '  结果版本 ' + _text(model.get('version')) + '  报告版式 ' + _text(model.get('template_version')), style='Small'))
    if model.get('reading_brief'):
        body = _reading_docx_body(model)
    section_xml = '<w:sectPr><w:headerReference w:type="default" r:id="rHeader"/><w:footerReference w:type="default" r:id="rFooter"/><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1050" w:right="1023" w:bottom="1050" w:left="1023" w:header="450" w:footer="450"/></w:sectPr>'
    document = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>' + ''.join(body) + section_xml + '</w:body></w:document>'
    styles = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Microsoft YaHei" w:hAnsi="Microsoft YaHei" w:eastAsia="微软雅黑"/><w:color w:val="000000"/><w:sz w:val="22"/><w:lang w:val="zh-CN" w:eastAsia="zh-CN"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="110" w:line="330" w:lineRule="auto"/><w:widowControl/></w:pPr></w:pPrDefault></w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style><w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="120" w:after="220"/></w:pPr><w:rPr><w:b/><w:color w:val="000000"/><w:sz w:val="48"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Subtitle"><w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:after="170"/></w:pPr><w:rPr><w:color w:val="000000"/><w:sz w:val="28"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:keepLines/><w:outlineLvl w:val="0"/><w:spacing w:before="300" w:after="160"/></w:pPr><w:rPr><w:b/><w:color w:val="000000"/><w:sz w:val="32"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:keepLines/><w:outlineLvl w:val="1"/><w:spacing w:before="170" w:after="90"/></w:pPr><w:rPr><w:b/><w:color w:val="000000"/><w:sz w:val="24"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Small"><w:name w:val="Small"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="95" w:line="290" w:lineRule="auto"/></w:pPr><w:rPr><w:sz w:val="19"/><w:color w:val="536578"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="TableText"><w:name w:val="Table Text"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="35" w:line="280" w:lineRule="auto"/></w:pPr><w:rPr><w:sz w:val="19"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="TableAfter"><w:name w:val="Table After"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="60" w:line="90" w:lineRule="exact"/></w:pPr><w:rPr><w:sz w:val="4"/></w:rPr></w:style></w:styles>'''
    header = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">' + _paragraph(_run('投研工作台  ' + _title(model), color='000000', size=18), style='Small', markup=True) + '</w:hdr>'
    footer = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">' + _paragraph(_run('第 ', size=18, color=GRAY) + '<w:fldSimple w:instr="PAGE">' + _run('1', size=18, color=GRAY) + '</w:fldSimple>' + _run(' 页', size=18, color=GRAY), align='center', markup=True) + '</w:ftr>'
    rels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/><Relationship Id="rHeader" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/><Relationship Id="rFooter" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/></Relationships>'
    root_rels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rDocument" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>'
    types = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/><Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/><Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/></Types>'
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, value in {'[Content_Types].xml': types, '_rels/.rels': root_rels, 'word/document.xml': document, 'word/styles.xml': styles, 'word/header1.xml': header, 'word/footer1.xml': footer, 'word/_rels/document.xml.rels': rels}.items():
            archive.writestr(name, value.encode('utf-8'))
    return out.getvalue()
