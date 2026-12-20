"""Read-only, calculation-first briefing shared by PDF and print preview.

No quotes are treated as numbers. A missing item remains missing even when
the prior period or another issuer happens to have a value for that field.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlsplit

UNIT = Decimal("100000000")
DASH = "—"


def number(value):
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def fmt(n, unit="", digits=2, signed=False):
    n = number(n)
    if n is None:
        return DASH
    n = n.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return ("+" if signed and n > 0 else "") + f"{n:,.{digits}f}" + unit


def money(n, digits=2, signed=False):
    n = number(n)
    return DASH if n is None else fmt(n / UNIT, digits=digits, signed=signed)


def diff(a, b):
    a, b = number(a), number(b)
    return None if a is None or b is None else a - b


def growth(new, old):
    change = diff(new, old)
    return change * 100 / number(old) if change is not None and number(old) > 0 else None


def pct(value, total):
    value, total = number(value), number(total)
    return value * 100 / total if value is not None and total and total > 0 else None


def _short(value, limit=110):
    clean = " ".join(str(value or "").split())
    return clean if len(clean) <= limit else clean[:limit - 1] + "…"


def _label(period):
    return str(period).replace("FY", "全年").replace("H1", "上半年").replace("Q3", "前三季度").replace("Q1", "一季度")


def _text(page, value, kind="body"):
    if value:
        page["blocks"].append({"kind": kind, "text": str(value)})


def _table(page, headers, rows, widths, numeric=(), links=()):
    if rows:
        page["blocks"].append(dict(kind="table", headers=headers, rows=rows, widths=widths,
                                   numeric=list(numeric), links=list(links)))


def _page(pages, title, section, *, start=True):
    page = {"title": title, "section": section, "start": start, "blocks": []}
    pages.append(page)
    return page


def _adjacent(previous, current):
    def index(period):
        match = re.fullmatch(r"(\d{4})Q([1-4])", str(period))
        return int(match[1]) * 4 + int(match[2]) if match else -10
    return index(current) == index(previous) + 1


def _quarter_title(q, review):
    if len(q) >= 2 and _adjacent(q[-2]["period"], q[-1]["period"]):
        new, old = q[-1], q[-2]
        parts = []
        for key, label in (("revenue_cny", "营收"), ("parent_profit_cny", "归母净利润")):
            delta = growth(new.get(key), old.get(key))
            if delta is not None:
                direction = "增长" if delta > 0 else "下降" if delta < 0 else "持平"
                parts.append(f"{label}环比{direction}" + (fmt(abs(delta), "%") if delta else ""))
            elif diff(new.get(key), old.get(key)) is not None:
                parts.append(f"{label}环比变动{money(diff(new[key], old[key]), signed=True)}亿元")
        if parts:
            return f'{new["period"]} ' + "，".join(parts)
    if q and number(q[-1].get("parent_profit_cny")) is not None:
        return f'{q[-1]["period"]} 单季归母净利润 {money(q[-1]["parent_profit_cny"])} 亿元'
    return _short(review.get("headline"), 86)


def _operations(page, q, periods, review):
    if q:
        _text(page, "单季经营表现", "h")
        rows = [[r["period"], money(r.get("revenue_cny")), fmt(r.get("gross_margin_pct"), "%"),
                 money(r.get("parent_profit_cny")), fmt(r.get("parent_margin_pct"), "%"),
                 money(r.get("operating_cash_flow_cny")), money(r.get("capex_cny"))] for r in q[-8:]]
        _table(page, ["季度", "营收", "毛利率", "归母净利", "归母/营收", "经营现金", "购建付现"],
               rows, [14, 13, 14, 14, 15, 15, 15], range(1, 7))
        _text(page, "金额单位为亿元。单季数按同一年度累计值差分，毛利率按当季收入与成本重算。横线表示缺数或不适用。", "note")
    if len(q) >= 2 and _adjacent(q[-2]["period"], q[-1]["period"]):
        old, new = q[-2:]
        rev, prev = number(new.get("revenue_cny")), number(old.get("revenue_cny"))
        gm, prior = number(new.get("gross_margin_pct")), number(old.get("gross_margin_pct"))
        if None not in (rev, prev, gm, prior) and min(rev, prev) > 0:
            scale, margin = (rev - prev) * prior / 100, rev * (gm - prior) / 100
            _text(page, "毛利变动来自哪里", "h")
            _text(page, f'沿用 {old["period"]} 毛利率，收入变化对毛利的影响约为 {money(scale, signed=True)} 亿元。'
                  f'按 {new["period"]} 收入计算，毛利率变动 {fmt(gm - prior, signed=True)} 个百分点，'
                  f'影响约 {money(margin, signed=True)} 亿元。两项合计约 {money(scale + margin, signed=True)} 亿元。')
            _text(page, "以上为收入规模和毛利率的顺序分解，使用披露或重算后的毛利率。产品价格、销量、单位成本各占多少，还要核对分产品数据。", "note")
        cash, spend = number(new.get("operating_cash_flow_cny")), number(new.get("capex_cny"))
        if cash is not None and spend is not None and spend >= 0:
            _text(page, "现金能否覆盖长期资产投入", "h")
            change = diff(cash, old.get("operating_cash_flow_cny"))
            move = f'，环比变动 {money(change, signed=True)} 亿元' if change is not None else ""
            _text(page, f'{new["period"]} 经营活动现金流量净额为 {money(cash)} 亿元{move}。'
                  f'扣除购建长期资产付现 {money(spend)} 亿元后，简化自由现金流为 {money(cash-spend)} 亿元。'
                  + ("关注回款和票据到期的时点，下期核对现金流能否持续覆盖投入。" if cash >= spend
                     else "经营现金流未覆盖当季购建支出，需核对项目付款进度、存量现金和融资安排。"))
    if periods:
        _text(page, "合并报表原数  /  按披露期累计", "h")
        _table(page, ["期间", "营收", "归母净利", "扣非归母", "经营现金", "购建付现", "来源"],
               [[_label(r["period"]), money(r.get("revenue_cny")), money(r.get("parent_profit_cny")),
                 money(r.get("parent_profit_ex_nonrecurring_cny")), money(r.get("operating_cash_flow_cny")),
                 money(r.get("capex_cny")), r.get("_ref") or DASH] for r in periods[-6:]],
               [21, 13, 14, 14, 14, 14, 10], range(1, 6))
        _text(page, "单位为亿元。不同长度的累计期间不能直接比较增速。来源编号对应文末原件。", "note")
    elif not q:
        for fact in (review.get("disclosed_facts") or [])[:4]:
            if fact.get("statement") and fact.get("evidence_labels"):
                _text(page, _short(fact["statement"], 180))
                _text(page, _short("、".join(fact["evidence_labels"])), "note")


def _segments(page, row):
    from .two_year_financial_review import SegmentMetricPoint, _preferred_segments
    items = _preferred_segments([SegmentMetricPoint.model_validate(s) for s in row["segments"]])
    items = sorted(items, key=lambda s: s.revenue_cny or Decimal(0), reverse=True)[:8]
    rev, cost = number(row.get("revenue_cny")), number(row.get("cost_of_sales_cny"))
    total_gp = diff(rev, cost)
    rows, gps = [], []
    for s in items:
        gross = diff(s.revenue_cny, s.cost_cny)
        if gross is not None:
            gps.append((gross, s))
        share = pct(s.revenue_cny, rev) if rev else s.revenue_share_pct
        rows.append([s.segment_name, money(s.revenue_cny), fmt(share, "%"),
                     money(gross), fmt(s.gross_margin_pct if s.gross_margin_pct is not None
                                       else pct(gross, s.revenue_cny), "%"), fmt(pct(gross, total_gp), "%")])
    _text(page, f'{_label(row["period"])}  /  业务结构与毛利贡献   {row.get("_ref","")}', "h")
    _table(page, ["业务", "收入", "收入占比", "毛利", "毛利率", "毛利占比"], rows,
           [26, 14, 15, 14, 15, 16], range(1, 6))
    if gps and total_gp and total_gp > 0:
        gp, lead = max(gps, key=lambda x: x[0])
        if gp > 0 and rev and rev > 0:
            _text(page, f'有收入与成本明细的业务中，{lead.segment_name}毛利最高。'
                  f'该业务贡献合并收入的 {fmt(pct(lead.revenue_cny, rev), "%")}、毛利的 {fmt(pct(gp, total_gp), "%")}。'
                  "如果高毛利业务的收入占比回落，即便总收入增长，合并毛利率也可能下降。")
    _text(page, "金额单位为亿元。毛利按收入减成本计算，分母取同一期间合并报表。仅列一种分类口径，分部披露期以表题为准。", "note")


def _valuation(page, val, periods):
    p = val.get("latest_snapshot") or {}
    pe, cap, profit = map(number, (p.get("pe_ttm"), p.get("market_cap_cny"), p.get("ttm_parent_profit_cny")))
    if not p:
        _text(page, "本次未取得可复核的交易日市值。请补充未复权收盘价与对应股本后重算，暂不列估值倍数。", "warn")
        return
    _text(page, f'{p.get("trade_date") or ""}  /  交易日估值', "h")
    _table(page, ["收盘价（元）", "总市值（亿元）", "滚动归母（亿元）", "市盈率", "市净率", "市销率"],
           [[fmt(p.get("close_price")), money(cap), money(profit, 4), fmt(pe, "倍"),
             fmt(p.get("pb"), "倍"), fmt(p.get("ps_ttm"), "倍")]], [17, 19, 21, 15, 14, 14], range(6))
    _text(page, p.get("ttm_basis"), "note")
    if pe is None or profit is None or profit <= 0:
        _text(page, "归母利润无法构成完整、正值的滚动分母，市盈率与依赖它的情景留空。旧年报利润不得替代最新四季。", "warn")
    elif cap is not None:
        _text(page, f'总市值 {money(cap)} 亿元除以最近四个季度归母净利润 {money(profit, 4)} 亿元，'
              f'得到滚动市盈率 {fmt(pe, " 倍")}。该倍数取决于已实现利润，没有计入机构的未来预测。')
        ytd = next((r for r in periods if r["period"] == p.get("visible_period")), None)
        if ytd and ytd["period"].endswith("Q3") and number(ytd.get("parent_profit_cny")) is not None:
            m9 = number(ytd["parent_profit_cny"])
            target = profit - m9
            _text(page, "下一季要赚多少，才能维持当前盈利水平", "h")
            _text(page, f'年报披露后，上年第四季度将退出滚动窗口。若本年第四季度归母净利润低于 {money(target, 4)} 亿元，'
                  f'全年利润就会低于当前滚动值。前三季度已实现 {money(m9, 4)} 亿元。')
            if m9 > 0 and target > 0:
                thresholds = [(factor, target * factor / 100) for factor in (75, 100, 125)]
                _table(page, ["四季度相对上年同期", "四季度归母", "全年归母", "市值不变时的市盈率"],
                       [[fmt(k - 100, "%", 0, True), money(t, 3), money(t + m9, 3), fmt(cap / (t + m9), " 倍")]
                        for k, t in thresholds], [29, 20, 20, 31], [1, 2, 3])
                _text(page, "以退出窗口的季度为基准，上下浮动 25% 做压力测试。利润单位为亿元。各行仅描述假设，不赋予发生概率。", "note")
    fcf = number(p.get("ttm_fcf_cny"))
    if fcf is not None:
        _text(page, f'同期简化自由现金流为 {money(fcf)} 亿元，取滚动经营现金净额减滚动购建长期资产付现。', "note")
    stats = [s for s in val.get("multiple_stats") or [] if s.get("sample_days")]
    if stats and any(s["sample_days"] >= 3 for s in stats):
        _text(page, "历史样本与分布", "h")
        _table(page, ["指标", "有效区间", "样本数", "中位数", "当前分位"],
               [[s["metric_label"], f'{s.get("sample_start")} 至 {s.get("sample_end")}', str(s["sample_days"]),
                 fmt(s.get("median")), fmt(s.get("current_percentile"), "%")] for s in stats[:5]],
               [21, 36, 12, 15, 16], [2, 3, 4])
        page["blocks"].append({"kind": "chart"})
    peers = (val.get("peer_comparison") or {}).get("peers") or []
    if peers:
        _text(page, "参照公司  /  未作业务可比性调整", "h")
        _table(page, ["公司", "市盈率", "市净率", "毛利率", "收入增速"],
               [[s.get("company", ""), fmt(s.get("pe_ttm")), fmt(s.get("pb")),
                 fmt(s.get("gross_margin_pct"), "%"), fmt(s.get("revenue_growth_pct"), "%")]
                for s in peers[:8]], [28, 17, 17, 18, 20], range(1, 5))
        _text(page, "仅展示样本原数。业务构成、定价周期和杠杆差异会影响倍数，不能从样本中位数直接推出目标价。", "note")
    for note in (val.get("data_sources") or [])[:2]:
        _text(page, _short(note, 160), "note")


def _broker(page, book, periods, aliases):
    a = book.get("scope_audit") or {}
    pairs = book.get("verification_pairs") or []
    if a:
        _text(page, f'核查 {a.get("input_count",0)} 条候选观点，保留 {len(pairs)} 条，'
              f'排除其他主体 {a.get("other_count",0)} 条、指向不明 {a.get("uncertain_count",0)} 条、'
              f'重复 {a.get("duplicate_count",0)} 条。已对照披露 {a.get("assessed_count",0)} 条，'
              f'待观察 {a.get("pending_count",0)} 条。')
    if not pairs:
        _text(page, "暂无能归属到本公司的可核验观点。需补充个股研报的标题、机构、日期以及明确标的的原文页。行业判断单独保留在材料中。", "warn")
        return
    rows, thresholds, seen = [], [], set()
    newest = periods[-1] if periods else {}
    m9 = number(newest.get("parent_profit_cny"))
    quoted = {}
    ordered = sorted(pairs, key=lambda p: p["left_claim"].get("published_at", ""), reverse=True)
    for i, pair in enumerate(ordered, 1):
        c = pair["left_claim"]
        source = aliases.get(c.get("document_id")) or _short(c.get("evidence_label"), 34)
        key = (c["institution"], c.get("document_id"), c.get("published_at"), c.get("quote_text"))
        first = quoted.setdefault(key, i)
        quote = f"原文同 [E{first}]" if first != i else _short(c.get("quote_text"), 92)
        quote = f"[E{i}] " + quote
        if c.get("measure") == "amount_cny" and number(c.get("predicted_value")) is not None:
            quote += "\n" + str(c.get("metric") or "金额") + "预测 " + money(c["predicted_value"]) + " 亿元"
        rows.append([c["institution"] + "\n" + c.get("published_at", ""), c.get("target_period") or DASH,
                     quote, pair.get("status_label") or DASH, source or DASH])
        key = (c["institution"], c.get("target_period"))
        if (m9 is not None and newest.get("period","").endswith("Q3") and key[1] == newest["period"][:4] + "FY"
                and c.get("metric") in {"归母净利润", "归属于母公司股东的净利润", "parent_profit"}
                and c.get("measure") == "amount_cny" and not c.get("date_conflict")
                and not c.get("comparison_blocked") and c.get("nature") == "forecast"
                and number(c.get("predicted_value")) is not None and key not in seen
                and newest.get("published_at") and c.get("published_at","") >= newest["published_at"]):
            seen.add(key)
            target = number(c["predicted_value"])
            thresholds.append([key[0], c["published_at"], money(target), money(m9), money(target - m9, 4)])
    if thresholds:
        _text(page, "三季报后各机构最新预测隐含的第四季度要求", "h")
        _table(page, ["机构", "预测日期", "全年归母", "前三季度", "四季度需实现"], thresholds[:6],
               [22, 20, 17, 17, 24], [2, 3, 4])
        _text(page, "单位为亿元。用全年预测减去前三季度已实现归母净利润。差额是算术门槛，机构未必单独预测过第四季度。", "note")
    _text(page, "个股研报原文与验证进度", "h")
    _table(page, ["机构及日期", "目标期", "原文节选", "状态", "出处"], rows[:8], [19, 13, 38, 16, 14])
    if len(rows) > 8:
        _text(page, "按发布日期列示最近八条，其他原文和核验记录见审计底稿。", "note")
    if len({x["left_claim"]["institution"] for x in pairs}) < 2:
        _text(page, "样本仅覆盖一家机构，可追踪其调整，不能代表跨机构共识。", "note")
    for p in pairs:
        if p.get("right_disclosure") and p.get("verdict_detail"):
            _text(page, _short(p["verdict_detail"], 170))
            break


def _url(value):
    value = str(value or "")
    try:
        u = urlsplit(value)
        if u.scheme == "https" and u.hostname and not u.username and not re.search(r'[\x00-\x20"<>]', value):
            return value
    except ValueError:
        pass
    return ""


def build_buy_side_brief(model, snapshot):
    """Create display blocks only from retained facts and screened judgements."""
    review = model.get("two_year_financial_review") or {}
    q = list(review.get("quarterly_metrics") or [])
    sources = model.get("sources") or []
    aliases = {doc: s["ref"] for s in sources for doc in s.get("aliases", [])}
    periods = [dict(r, _ref=aliases.get(r.get("document_id"), "")) for r in review.get("period_metrics") or []]
    val = model.get("valuation_context") or {}
    book = model.get("broker_thesis_lookback") or {}
    pages = []
    spec = snapshot.get("analysis_spec") or {}
    company = spec.get("company") or snapshot.get("company") or {}
    code = company.get("code") if isinstance(company, dict) else ""
    cutoff = str(spec.get("cutoff") or snapshot.get("cutoff") or "")
    opening = _page(pages, model["company"] or "研究摘要", "买方深度研究报告")
    _text(opening, "   /   ".join(filter(None, [str(code or ""), model.get("title"), "截止 " + cutoff if cutoff else ""])), "meta")
    if model.get("partial") or model.get("status_label") in {"原格取证未完成", "部分财报取证未完成"}:
        _text(opening, "阶段结果 · " + model["status_label"] + "。以下内容限于已保存的可用证据，未绑定项目有待复核。", "warn")
    _text(opening, _quarter_title(q, review), "lead")
    _operations(opening, q, periods, review)
    segment_row = next((r for r in reversed(periods) if r.get("segments")), None)
    explanations = [a for a in review.get("management_explanations", []) if a.get("evidence_labels")]
    interpretations = [a for a in review.get("ai_inferences", []) if a.get("evidence_labels")]
    if segment_row or explanations or interpretations:
        page = _page(pages, "哪项业务在贡献利润", "经营分析", start=bool(q or periods))
        if segment_row:
            _segments(page, segment_row)
        else:
            _text(page, _short((review.get("how_it_makes_money") or {}).get("summary"), 200))
        for title, entries in (("公司解释  /  仅适用于原文期间", explanations), ("研究判断  /  需用后续披露验证", interpretations)):
            if entries:
                _text(page, title, "h")
                for e in entries[:2]:
                    _text(page, _short(e.get("statement"), 230))
                    _text(page, _short("、".join(e["evidence_labels"]), 105), "note")
        gaps = [g for g in review.get("uncertainties") or [] if "回退" not in str(g)]
        if gaps:
            _text(page, "下一次披露要核对的事项", "h")
            for g in gaps[:2]:
                _text(page, _short(g, 140))
    if val:
        _valuation(_page(pages, "当前市值对应多少已实现利润", "估值与压力测试",
                         start=bool(q or periods or len(pages) > 1)), val, periods)
    elif snapshot.get("valuation_context"):
        _text(pages[-1], "原估值缺少新版时点标识，或与本次标的、截止日不符。本次未沿用原倍数，需重新计算。", "warn")
    if book or model.get("mode") in {"research", "comprehensive"}:
        separate = bool(book.get("verification_pairs") and (val or periods or len(pages) > 1))
        page = _page(pages, "哪些预测可以验证", "机构跟踪", start=separate) if separate else pages[-1]
        if not separate:
            _text(page, "机构跟踪", "h")
        _broker(page, book, periods, aliases)
    if not review and not val and not book and model.get("mode") != "research":
        _text(opening, "本次缺少可比的经营与估值记录。可从原件目录核对报告期、补充合并报表后重新分析。", "warn")
    if sources:
        last = pages[-1]
        _text(last, "原件索引  /  带链接的编号可打开来源", "h")
        _table(last, ["编号", "原件标题", "机构", "披露日"],
               [[s["ref"], _short(s.get("title"), 60) or DASH, _short(s.get("institution"), 20) or DASH,
                 str(s.get("published_at") or DASH)[:10]] for s in sources],
               [10, 52, 20, 18], links=[_url(s.get("source_url")) for s in sources])
    else:
        _text(pages[-1], "本次导出未附原件目录。使用前请到工作台核对底稿。", "warn")
    return pages
