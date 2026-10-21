"""Bounded reading edition; the complete report and evidence stay untouched.

Select complete saved analytical statements, not clipped pseudo quotations.
Every selection, omission count and important failure is disclosed.  This
module never fetches evidence, changes a result category, or writes history.
"""
from __future__ import annotations

import re
from collections import Counter, OrderedDict

from .result_editorial import institution_comparison_priority, natural_text, select_disclosure_highlights

_IMPORTANT = re.compile(r"分红|回购|评级|估值|目标价|扣非|非经常|盈利质量|持续经营|违约|诉讼|担保|减值|受限|冲突|分歧")
_MATERIAL = re.compile(r"失败|超时|中断|未完成|不足|未取得|尚未|缺少|缺失|无法|未能|不能|待核|未核|未覆盖|不利|错|扫描|无缓存")
_BUCKET_LABELS = {"current_actual": "当期实际事实", "current_forecast": "研报预测修订",
                  "derived": "派生财务关系", "current_judgment": "观点与综合判断",
                  "historical": "历史对照", "unresolved": "可能判断／待核",
                  "reconciliation": "会计勾稽对照", "legacy_observation": "历史记录列示观察",
                  "reported_disclosure": "研报原文披露"}
_FINANCIAL_ANGLES = ("最新单季盈利与现金流的同比对照", "扣非利润与归母利润", "现金变动的经营、投资与筹资来源", "产品业务毛利", "应收账款与合同资产", "信用减值损益", "毛利率的同期间", "最新单季环比",
                     "利润的经营现金支持", "流动性与资产构成", "收入与利润的联动")


def reading_metrics(brief):
    """Use legacy saved states instead of empty modern classification totals."""
    if brief.get("status_overview"):
        return brief["status_overview"]
    if brief.get("research_overview"):
        return brief["research_overview"]
    counts = brief.get("counts") or {}
    if brief.get("mode") == "financial":
        return [{"label": label, "count": counts.get(key, 0)} for key, label in (
            ("core_total", "独立当期核心发现"), ("current_actual", "当期实际事实"),
            ("derived", "派生关系另列"), ("historical", "历史对照另列"))]
    return [{"label": label, "count": counts.get(key, 0)} for key, label in (
        ("core_total", "独立当期核心发现"), ("current_actual", "当期实际事实"),
        ("current_forecast", "研报预测修订"), ("derived", "派生关系另列"))]


def _whole_lines(text, *, budget=300):
    """Choose complete explanatory lines, never shorten a quoted sentence."""
    values = list(dict.fromkeys(line.strip() for line in natural_text(text).splitlines() if line.strip()))
    selected, total = [], 0
    for line in values:
        if not selected or total + len(line) <= budget:
            selected.append(line)
            total += len(line)
    return "\n".join(selected)


def _reading_scope(text):
    # The brief states these common mechanical-proof boundaries once.  Keep
    # company-specific attribution, denominator and risk limits with the card.
    generic = ("已核验原格的列示金额与同口径计算", "原件绑定的跨期列示比较", "同一披露同一行的对应年度金额",
               "未调整经营范围、会计估计及重述影响；仅对照来源列示金额")
    lines = [line for line in natural_text(text).splitlines()
             if line.strip() and not line.startswith("公式：") and not any(line.startswith(value) for value in generic)]
    return _whole_lines("\n".join(lines), budget=260)


def _locators(model, refs):
    index = {item["ref"]: item.get("text", "") for item in model.get("evidence", [])}
    values = []
    for ref in refs:
        text = index.get(ref, "")
        # An evidence-index line may include a full original quotation or a
        # source cell.  The reading copy needs the actual native location;
        # its unmodified text stays under the same E-number in the full copy.
        source = re.match(r"S\d+", text)
        locations = re.findall(r"第 \d+ 页（PDF物理页）|工作表 [^·\n]+|单元格 [^·\n]+|Word (?:段落|表格) [^·\n]+|文本第 [^·\n]+ 行", text)
        if source and locations:
            location = source[0] + " · " + " · ".join(dict.fromkeys(locations))
        elif len(text) <= 190:
            location = text
        else:
            location = (source[0] + " · " if source else "") + "完整原文定位见完整附录版 " + ref
        if location and location not in values:
            values.append(location)
    # Short renderers show only the first few locators. Represent each bound
    # original before adding more pages from the same source; retain every
    # locator and leave single-source evidence in its existing order.
    first, remainder, seen = [], [], set()
    for location in values:
        source = re.match(r"S\d+\b", location)
        if source and source[0] not in seen:
            seen.add(source[0])
            first.append(location)
        else:
            remainder.append(location)
    return first + remainder if len(seen) > 1 else values


def _card(item, row_by_ref, model):
    row = row_by_ref.get(item.get("ref"), {})
    related = item.get("related_refs") or [item.get("ref", "")]
    refs = list(dict.fromkeys(ref for identifier in related for ref in (row_by_ref.get(identifier) or {}).get("evidence_refs") or []))
    return {"ref": item.get("ref", ""), "title": natural_text(item.get("title") or row.get("topic") or "分析结论"),
            "text": item.get("text") or natural_text(row.get("display_conclusion") or row.get("conclusion")),
            "category": item.get("category") or row.get("category") or "待核",
            "period": natural_text(item.get("period") or row.get("period") or "期间未记录"),
            "bucket": ("机构观点原文对照" if item.get("module") == "机构观点综合"
                       else _BUCKET_LABELS.get(item.get("target_scope"), "研究结论")),
            "scope": _reading_scope(item.get("scope") or row.get("scope") or ""),
            "related_refs": related,
            "evidence_refs": list(refs), "locators": _locators(model, refs)}


def build_reading_brief(model):
    editorial = model.get("editorial") or {}
    all_rows = [row for section in model.get("sections", []) for row in section.get("rows", [])] + list(model.get("topics") or [])
    row_by_ref = {row["ref"]: row for row in all_rows}
    core = editorial.get("core_findings") or editorial.get("conclusions") or []
    rank = {"current_actual": 0, "current_forecast": 1, "reported_disclosure": 1, "derived": 2,
            "current_judgment": 3, "legacy_observation": 3, "historical": 4, "reconciliation": 4, "unresolved": 5}
    ordered = sorted(enumerate(core), key=lambda value: (
        rank.get(value[1].get("target_scope"), 3),
        -bool(_IMPORTANT.search(value[1].get("title", "") + value[1].get("text", ""))), value[0]))
    selected = []
    selected_refs = set()
    # A dozen full conclusions is enough for a normal decision brief.  Actual
    # conflicts and adverse disclosures are retained separately without a cap.
    eligible = [item for _, item in ordered if item.get("module") not in {"附注分析", "重要主题原文"}
                and (item.get("target_scope") != "unresolved" or not item.get("is_historical")
                     and (item.get("module") == "机构观点综合" or _IMPORTANT.search(item.get("title", ""))))]
    financial_mode = model.get("mode") == "financial"
    research_overview = editorial.get("research_overview") or []
    if research_overview:
        comparisons = sorted((item for item in eligible if item.get("module") == "机构观点综合" and item.get("evidence")),
                             key=institution_comparison_priority)
        for item in comparisons[:6]:
            selected.append(_card(item, row_by_ref, model))
            selected_refs.add(item.get("ref"))
    # Preserve the analysis chain in a combined brief: a dense collection of
    # balance-sheet amounts must not crowd out profitability quality, a broker
    # disagreement, or the boundary of the comprehensive judgment.
    for bucket, limit in (("current_actual", 4), ("current_forecast", 2), ("reported_disclosure", 2), ("derived", 6 if financial_mode else 2),
                          ("current_judgment", 1), ("legacy_observation", 4), ("unresolved", 0 if financial_mode else 1)):
        bucket_items = [item for item in eligible if item.get("target_scope") == bucket]
        if financial_mode and bucket == "derived":
            # Prefer distinct operating relationships over another projection
            # of the same cumulative income/cash-flow change already selected.
            bucket_items.sort(key=lambda item: next((index for index, angle in enumerate(_FINANCIAL_ANGLES)
                if angle in item.get("title", "")), len(_FINANCIAL_ANGLES)))
        if bucket == "reported_disclosure":
            bucket_items = select_disclosure_highlights(bucket_items, limit=limit)
        for item in [item for item in bucket_items if item.get("ref") not in selected_refs][:limit]:
            if len(selected) >= 10:
                break
            selected.append(_card(item, row_by_ref, model))
            selected_refs.add(item.get("ref"))
    for item in eligible:
        if len(selected) >= 10:
            break
        if item.get("target_scope") == "reported_disclosure":
            continue  # The theme quota above also applies to the fill pass.
        if item.get("ref") not in selected_refs:
            selected.append(_card(item, row_by_ref, model))
            selected_refs.add(item.get("ref"))

    risks = OrderedDict()

    def risk(title, text, refs=(), *, verbatim=False):
        text = natural_text(text, source_quote=verbatim)
        if text:
            key = (natural_text(title), text)
            if key not in risks:
                risks[key] = {"title": key[0], "text": text, "refs": list(refs)}
            else:
                risks[key]["refs"] = list(dict.fromkeys([*risks[key]["refs"], *refs]))

    for row in all_rows:
        if row.get("category") in {"有冲突", "机构分歧", "原文披露不利事项"}:
            if row.get("category") == "机构分歧" and row.get("ref") in selected_refs:
                risk("已列示的机构分歧", "这些机构分歧已在上方核心结论逐项列明；本节保留关联索引，完整金额、原文与证据可随条复核。",
                     [row["ref"]])
                continue
            # Select the complete analytical conclusion.  A source paragraph is
            # not rewritten into a shorter apparently verbatim quotation.
            note = row.get("module") == "附注分析"
            risk(row.get("topic") or "重要分歧", row.get("conclusion") if note else row.get("display_conclusion") or row.get("conclusion"),
                 [row.get("ref")], verbatim=note)
        elif row.get("module") == "附注分析" and row.get("category") == "原文事项陈述":
            text = row.get("conclusion") or ""
            # A policy defining when impairment is recognised is not an
            # adverse event. Retain every original in the full appendix.
            event = re.search(r"(?:本期|本年|报告期内|期末|截至)[^。；;]{0,100}(?:计提|受限|受限制|未决诉讼|债务逾期|违约|重大不确定性)|(?:信用减值损失|资产减值损失)变动原因说明", text)
            policy = re.search(r"具体会计政策和会计估计提示|会计处理方法|减值测试方法|可变现净值的确定依据", text)
            if event and not policy:
                risk("附注原文事项（尚非独立核实）", text, [row.get("ref")], verbatim=True)
        elif str(row.get("conclusion") or "").startswith(("来源版本差异待核。", "图表仍有具体未核范围。")):
            risk(row.get("topic") or "图表未核范围", row.get("display_conclusion") or row.get("conclusion"), [row.get("ref")])
        elif row.get("module") == "历史财务分析" and row.get("category") != "原记录列示观察":
            risk(row.get("topic") or "历史分析依据待补", row.get("display_conclusion") or row.get("conclusion"), [row.get("ref")])
    for notice in model.get("notices") or []:
        if notice.startswith(("资料范围与自动对照：", "年报（按报告期", "季度及中期财报（按报告期",
                              "期间经营分析口径：", "按已选日期范围组织财报分析：")):
            continue  # Already represented by source selection and reading scope.
        risk("本次分析边界", notice)
    for question in editorial.get("questions") or []:
        # All gap TYPES survive; repeated note hits are a count, not 246 nearly
        # identical paragraphs in a report sent to a reader.
        text = question.get("text") or ""
        risk(question.get("title") or "待补资料", text, question.get("refs") or [])
    # Collapse dimension gaps sharing the same missing inputs and period.
    dimension_gaps = Counter()
    grouped_dimension_texts = set()
    for row in all_rows:
        if row.get("module") == "财务维度" and _MATERIAL.search(row.get("conclusion") or ""):
            text = natural_text(row.get("display_conclusion") or row.get("conclusion"))
            missing = re.split(r"暂不能计算[：:]", text, maxsplit=1)
            if len(missing) == 2:
                grouped_dimension_texts.add(text)
                reason = "；".join(sorted(set(part.strip("。； ") for part in missing[1].split("；") if part.strip("。； "))))
                dimension_gaps[reason] += 1
    for reason, count in dimension_gaps.items():
        risk("财务维度缺口", f"{count} 项指标尚不能计算，缺少：{reason}。")
    # Questions may repeat the exact gap as a title-specific row.  Keep the
    # single input-scope explanation and an explicit total below instead.
    compact_risks = []
    seen_text = set()
    image_gaps = OrderedDict()
    for item in risks.values():
        if item["text"] in grouped_dimension_texts:
            continue
        text = re.sub(r"^财报分析：", "", item["text"])
        image = re.fullmatch(r"(S\d+) 原件解析缺口：物理页 (\d+)：(.*)", text)
        if image:
            group = image_gaps.setdefault((image[1], image[3]), {"pages": [], "refs": []})
            group["pages"].append(image[2])
            group["refs"].extend(item.get("refs") or [])
            continue
        if text not in seen_text:
            seen_text.add(text)
            compact_risks.append({**item, "text": text})
    for (source, reason), group in image_gaps.items():
        compact_risks.append({"title": "原件识别范围", "text": source + " 物理页 "
            + "、".join(dict.fromkeys(group["pages"])) + "：" + reason,
            "refs": list(dict.fromkeys(group["refs"]))})

    charts = model.get("charts") or {}
    summary = charts.get("summary") or {}
    coverage = []
    if summary:
        total = summary.get("catalogued_charts", summary.get("charts_observed", "未记录"))
        coverage.append(f"图表目录 {total} 幅；已读取 {summary.get('charts_read', '未记录')} 幅；最新端点获支撑 {summary.get('charts_latest_endpoint_supported', '未记录')} 幅。")
        coverage.append(f"已读数值点 {summary.get('unique_read_points', '未记录')} 个；已核读点 {summary.get('certified_read_points', '未记录')} 个；冲突点 {summary.get('conflicting_points', '未记录')} 个。")
        if not summary.get("charts_read") and not summary.get("unique_read_points"):
            coverage.append("本次没有完成图表读数核验；上述零值不代表原文没有图表，也不代表图表全部通过。")
        for key, label in (("omitted_charts", "尚未读取的图表"), ("unresolved_inventory_pages", "目录识别仍未完成的页面")):
            if summary.get(key):
                value = summary[key]
                coverage.append(f"{label}：{len(value) if isinstance(value, list) else value}；该范围尚不能宣称覆盖完整。")
        coverage.append("局部近似支撑、精确原格核实与全图认证是不同层次；零冲突只表示已对照范围未发现冲突。")
    else:
        coverage.append("本次没有登记图表核验结果，不能解释为图表全部通过。")
    evidence = OrderedDict()
    for card in selected:
        for location in card["locators"]:
            evidence.setdefault(location, []).append(card["ref"])
    counts = editorial.get("finding_counts") or {}
    if research_overview:
        counts = {**counts, "scope": editorial["research_scope"]}
    selected_refs = {ref for card in selected for ref in card["related_refs"] if ref}
    scope = (f"阅读版选列 {len(selected)} 项研究结论（关联 {len(selected_refs)} 条底稿），本次完整底稿共 {editorial.get('original_count', len(all_rows))} 条；"
             f"另保留 {len(compact_risks)} 类重要分歧或缺口、图表覆盖与来源。选择顺序为当期事实、预测修订、派生关系和其他判断；不是完整结论清单。"
             "工作台的完整附录版保留全部分类、附注线索、精确引文和证据索引；CSV／Excel保留全部结论行，JSON保留完整原始结果。")
    if research_overview:
        scope = scope.replace("选择顺序为当期事实、预测修订、派生关系和其他判断",
                              "优先选列有原文支持的机构分歧、共识与独家关注，再列其他判断")
    records = editorial.get("record_counts") or {}
    if records:
        scope += (f"其中附注线索 {records.get('note_rows', 0)} 条、财务原格取证缺口 {records.get('evidence_gaps', 0)} 条，"
                  "均不计作独立核心发现；同文重复不等于独立印证。")
    scope += "原格算术一致不等于经济口径、原因及未来可持续性均获证明。"
    disclosures = editorial.get("financial_disclosures") or {}
    disclosure_cards = []
    for item in disclosures.get("items") or []:
        refs = [str(index) for index in range(len(item.get("evidence") or []))]
        locations = _locators({"evidence": [{"ref": ref, "text": text} for ref, text in
            zip(refs, item.get("evidence") or [], strict=True)]}, refs)
        disclosure_cards.append({**item, "locators": locations})
    return {"findings": selected, "risks": compact_risks, "coverage": coverage,
            "financial_disclosures": {**disclosures, "items": disclosure_cards},
            "counts": counts, "mode": model.get("mode"), "status_overview": editorial.get("status_overview") or [],
            "research_overview": research_overview,
            "scope": scope, "sources": model.get("sources") or [],
            "evidence": [{"text": text, "refs": list(dict.fromkeys(refs))} for text, refs in evidence.items()],
            "selected_count": len(selected), "total_count": editorial.get("original_count", len(all_rows)),
            "omitted_count": max(0, len(all_rows) - len(selected_refs)),
            "source_count": len(model.get("sources") or []), "long_excerpt_count": len(model.get("excerpts") or [])}
