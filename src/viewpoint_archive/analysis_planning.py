"""Bounded model inputs, conservative fallback alignment and explicit per-item outcomes."""
from __future__ import annotations

import re
from collections import defaultdict

from pydantic import Field

from viewpoint_archive.domain import ChangeProposal, ClaimKey, Record
from viewpoint_archive.pairing import claim_pair_key
from viewpoint_archive.research_review import gap_for

MODEL_LIMITS = {"narrative": 8, "financial": 4, "outlook": 3, "risks": 3}


class SelectedPoint(Record):
    source_id: str
    claim: ClaimKey
    statement: str = Field(max_length=55)
    rationale: str = Field(default="", max_length=160)


class SelectedExtraction(Record):
    narrative: list[SelectedPoint] = Field(max_length=8)
    financial: list[SelectedPoint] = Field(max_length=4)
    outlook: list[SelectedPoint] = Field(max_length=3)
    risks: list[SelectedPoint] = Field(max_length=3)


def source_candidates(pages):
    candidates = []
    for page in pages:
        # Every proposed quotation is an unchanged contiguous slice; long table text
        # uses overlapping windows so a boundary is not interpreted as missing data.
        # Split at an excluded header/footer instead of joining text across it:
        # every retained candidate remains an unchanged contiguous source slice.
        for block in _content_blocks(page["text"]):
            for sentence in re.split(r"(?<=[。！？；])", block):
                for start in range(0, len(sentence), 400):
                    left, end = start, min(len(sentence), start + 480)
                    while left > 0 and left < len(sentence) and re.match(r"[\d,.，−－+%-]", sentence[left]) and re.match(r"[\d,.，−－+%-]", sentence[left-1]):
                        left -= 1
                    while end < len(sentence) and re.match(r"[\d,.，−－+%-]", sentence[end]) and re.match(r"[\d,.，−－+%-]", sentence[end-1]):
                        end += 1
                    unit = re.match(r"(?:亿元|百万元|万元|人民币|元|百分点|％|%)", sentence[end:])
                    if unit:
                        end += unit.end()
                    text = sentence[left:end].strip()
                    if text:
                        candidates.append({"id": f"s{len(candidates) + 1}", "page": page["page"], "text": text})
                    if end >= len(sentence):
                        break
    return candidates


def _content_blocks(text):
    noise = re.compile(r"^\s*(?:证券分析师[：:\s]|分析师(?:姓名|执业|声明|承诺)|电子邮箱|联系电话|免责声明|请务必阅读.*(?:声明|免责))")
    economic = re.compile(r"收入|营收|利润|分红|回购|目标价|现金流|毛利|净利|费用|增长|下降|风险|维持|买入|增持")
    start = 0
    for line in re.finditer(r"[^\n]*(?:\n|$)", text):
        if not line[0]:
            continue
        footer = bool(noise.search(line[0])) or (bool(re.search(r"S\d{10,}|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|执业资格|执业证书", line[0])) and not economic.search(line[0]))
        if footer:
            if text[start:line.start()].strip():
                yield text[start:line.start()]
            start = line.end()
    if text[start:].strip():
        yield text[start:]


def _source_statement(text, raw_metric):
    pieces = [part.strip() for part in re.split(r"(?<=[。；;！？])", text) if part.strip()]
    selected = next((part for part in pieces if raw_metric and raw_metric in part), pieces[0] if pieces else text)
    # A complete sentence wins over an arbitrary 55-character leading header.
    return selected


def fact_statement_scope_gaps(point):
    """A claim-level assessment cannot certify a restored compound statement."""
    if (point.get("claim") or {}).get("kind") != "fact":
        return []
    statement = point.get("statement") or ""
    # Expectation comparisons describe an actual result; they are not forecasts.
    cleaned = re.sub(r"不及预期|低于预期|高于预期|超预期|符合预期", "", statement)
    gaps = []
    if re.search(r"预计|预期|有望|可能|拟|假设|如果|若(?!干)", cleaned):
        gaps.append("本条完整原文另含预测、条件或未实现事项，单一事实核查未证明这些表述。")
    metrics = re.findall(r"扣非归母净利润|归母净利润|归母利润|营业总收入|营业收入|营收|收入|毛利率|净利率|经营(?:活动)?现金流(?:量净额)?|研发费用|销售费用|管理费用|财务费用|净利润|利润|目标价|目前股价|总市值", statement)
    groups = {"收入" if m in {"营业总收入", "营业收入", "营收", "收入"} else
              "归母净利润" if m in {"归母净利润", "归母利润"} else m for m in metrics}
    if len(groups) > 1:
        gaps.append("本条完整原文包含多个财务指标，当前单一指标的核查未覆盖其余指标。")
    return gaps


def report_period_context(pages):
    contexts = []
    for page in pages:
        if page["page"] != 1:
            continue
        for match in re.finditer(r"(20\d{2})\s*(?:年\s*)?(?:三季报|一季报|半年报|中报|年报|年度报告|半年度报告|季度报告)",
                                 page["text"][:500]):
            contexts.append({"page": page["page"], "year": match[1], "exact_text": match[0]})
    return contexts


def _period_supported(period, text, kind, contexts):
    year = re.search(r"20\d{2}", period)
    if year is None:
        return False
    direct = year[0] in text
    ranged = any(int(a) <= int(year[0]) <= int(b) and 0 <= int(b) - int(a) <= 10
                 for a, b in re.findall(r"(20\d{2})\s*[-—–至到]\s*(20\d{2})", text))
    context = kind == "fact" and {c["year"] for c in contexts} == {year[0]}
    compact = "".join(text.split()).upper()
    normalized = period.upper()
    qualifiers = {"Q1": ("Q1", "一季度", "第一季度"), "Q2": ("Q2", "二季度", "第二季度"),
        "Q3": ("Q3", "三季度", "第三季度"), "Q4": ("Q4", "四季度", "第四季度"),
        "H1": ("H1", "上半年", "1-6月"), "H2": ("H2", "下半年", "7-12月"),
        "9M": ("前三季度", "Q1-Q3", "1-9月", "9M")}
    token = "9M" if "Q1-Q3" in normalized or "前三季度" in normalized else next(
        (t for t in qualifiers if t in normalized), None)
    # Brokers also print 26Q2 / 2Q26 / 1H26. These are explicit fiscal
    # markers, not a licence to infer a year from a standalone Q2 or date.
    fiscal = set()
    for match in re.finditer(r"(?<![\dA-Z])(?:(20\d{2}|\d{2})(Q[1-4]|H[12])|"
                             r"([1-4]Q|[12]H)(20\d{2}|\d{2}))(?![\dA-Z])", compact):
        raw_year = match[1] or match[4]
        part = match[2] or match[3][::-1]
        fiscal.add((raw_year if len(raw_year) == 4 else "20" + raw_year, part))
    explicit_fiscal = token is not None and (year[0], token) in fiscal
    if not (direct or ranged or context or explicit_fiscal):
        return False
    if token is None and any(value == year[0] for value, _part in fiscal):
        annual = re.search(re.escape(year[0]) + r"(?:年)?(?:全年|年度|FY)|FY(?:" +
                           re.escape(year[0]) + "|" + re.escape(year[0][-2:]) + r")(?!\d)", compact)
        if not annual:
            return False  # A visible quarter/half-year is not an annual base.
    return token is None or explicit_fiscal or any(t in compact for t in qualifiers[token])


def selected_extraction(result, candidates, document_id, *, period_context=(), company=None):
    sources = {c["id"]: c for c in candidates}
    output = {g: [] for g in MODEL_LIMITS}
    notes = []
    seen = set()
    for group in MODEL_LIMITS:
        for selection in getattr(result, group):
            source = sources.get(selection.source_id)
            if source is None:
                notes.append("模型选择了不存在的原文片段，已拒绝该项。")
                continue
            key = (selection.source_id, selection.claim.model_dump_json())
            if key in seen:
                notes.append("同组重复选择已拒绝。")
                continue
            seen.add(key)
            claim = selection.claim.model_dump(mode="json")
            if claim["raw_metric"] and claim["raw_metric"] not in source["text"]:
                claim["raw_metric"] = None
                notes.append("指标原词无法定位，已撤下该口径。")
            if (claim["kind"] in {"fact", "forecast"} and claim["period"]
                    and not _period_supported(claim["period"], source["text"], claim["kind"], period_context)):
                claim["period"] = None
                notes.append("本片段、明确年份区间或原件首页标题未证明对应期间，已保留待核。")
            if company and claim["subject"] in {company, company + "股份有限公司", "公司", "集团", "集团整体"}:
                claim["subject"] = "公司整体"
            aliases = {"归母利润": "归母净利润", "归属于上市公司股东的净利润": "归母净利润",
                       "归属于母公司股东的净利润": "归母净利润"}
            if claim["kind"] in {"fact", "forecast"} and claim["raw_metric"] in aliases:
                claim["metric"] = aliases[claim["raw_metric"]]
            elif claim["kind"] == "risk" and claim["raw_metric"]:
                claim["metric"] = claim["raw_metric"]
            statement = selection.statement
            constraints = re.findall(r"不低于|不少于|不超过|不高于|不大于|至少|至多|约为|大约|左右|如果|若|假设|预计|预期|有望|可能|拟|尚未|未能|不代表", source["text"])
            if not statement or statement not in source["text"] or any(word not in statement for word in constraints):
                statement = _source_statement(source["text"], claim["raw_metric"])
                notes.append("模型概括未完整保留连续原文或条件、预测限定，展示已改为完整原文语句。")
            rationale = selection.rationale.strip()
            if rationale and rationale not in source["text"]:
                notes.append("模型给出的经营理由不能定位到本条引文，未采用该理由。")
                rationale = ""
            output[group].append({"id": f"v{sum(map(len, output.values())) + 1}",
                "topic": claim["metric"] or "原文待核", "statement": statement,
                "stance": "未单独判断", "rationale": rationale or "本项未单独摘录可定位的经营理由；请结合完整引文。",
                "quote": {"document_id": document_id, "page": source["page"], "text": source["text"]},
                "quantity": None, "claim": claim})
    output["coverage"] = [{"category": group, "state": "omitted_budget" if len(output[group]) >= limit else "uncertain",
        "clue": "由片段选择生成核心原子，未证明穷尽；未选择不等于未披露。"} for group, limit in MODEL_LIMITS.items()]
    output["limitations"] = ["片段选择模式不让模型重新抄写引文或金额；完整数值比较使用已绑定原格的财报分析。", *notes]
    return output


def extraction_pages(document):
    readable = [p for p in document.pages if p.status == "text"]
    keywords = ("营业", "归母", "利润", "盈利", "评级", "风险", "现金流", "国内", "海外")
    # Keep the opening context, then rank pages by financial/reason/risk clues.
    opening = {p.number for p in readable[:2]}
    ranked = sorted(readable, key=lambda p: (p.number not in opening,
        -sum(min(p.text.count(k), 5) for k in keywords), p.number))
    budget, sent, truncated = 20000, [], []
    for page in ranked[:8]:
        if budget <= 0:
            break
        text = page.text[:min(8000, budget)]
        sent.append({"page": page.number, "text": text})
        budget -= len(text)
        if len(text) < len(page.text):
            truncated.append(page.number)
    sent.sort(key=lambda p: p["page"])
    return sent, truncated


def exact_alignment(old, new):
    """Unique known keys only; cross-period actual facts are updates, never revisions."""
    def key(point, cross_period):
        claim = point["claim"]
        kind, subject, metric, period, measure = claim_pair_key(claim, point.get("quantity"))
        raw = claim.get("raw_metric")
        if any(v in (None, "unknown", "") for v in (kind, subject, metric, measure)):
            return None
        if kind in {"fact", "forecast"} and (not period or not raw):
            return None
        if cross_period and kind != "fact":
            return None
        return kind, subject, metric, measure, None if cross_period else period

    proposals, used = [], {"old": set(), "new": set()}
    for cross_period in (False, True):
        groups = {"old": defaultdict(list), "new": defaultdict(list)}
        for side, points in (("old", old), ("new", new)):
            for point in points:
                if point["id"] not in used[side] and (k := key(point, cross_period)) is not None:
                    groups[side][k].append(point)
        for k, before in groups["old"].items():
            after = groups["new"].get(k, [])
            if len(before) == len(after) == 1:
                a, b = before[0], after[0]
                kind = ("fact_update" if cross_period else
                        "maintained" if a["statement"] == b["statement"] else "uncertain")
                proposals.append(ChangeProposal(old_id=a["id"], new_id=b["id"], kind=kind,
                    explanation="按唯一的对象、指标、量度和期间规则保留对应；跨期实际数仅作事实更新，未证明语义变化。",
                    questions=[]))
                used["old"].add(a["id"])
                used["new"].add(b["id"])
    return proposals


def finding_conclusion(finding):
    number = finding.get("number") or {}
    kind = finding.get("kind")
    if finding.get("review_status") == "pending":
        comparison = "本条正在按复核意见重判，尚无更新结论。"
    elif finding.get("reported_forecast_comparison"):
        comparison = finding["reported_forecast_comparison"]["conclusion"]
        comparison += " " + finding["reported_forecast_comparison"]["basis"]
    elif not finding.get("old") or not finding.get("new"):
        comparison = "仅取得一侧的合法观点，无法确认变化、新增或撤回。"
    elif kind == "uncertain":
        comparison = "两侧已有对应原文，变化类型或口径尚未确认。"
    else:
        comparison = {"changed": "原文配对显示观点存在变化，需按两侧引文复核其含义。",
            "maintained": "原文配对显示观点延续，未据此认定其预测或解释已获证实。",
            "fact_update": "这是不同观察期间的事实更新，不能当作同期间数据修订。"}.get(kind, "本条变化类型仍待复核。")
    qualitative = all((finding.get(side) or {}).get("claim", {}).get("measure") == "qualitative"
                      for side in ("old", "new") if finding.get(side))
    if number.get("status") == "needs_source_review":
        comparison += " 数值与期间、原格的绑定待核，未给出修订百分比。"
    elif number.get("status") in {"incomparable", "not_available"} and not qualitative:
        comparison += " 数值比较未成立：" + number.get("reason", "比较依据不足") + "。"
    evidence = finding.get("evidence", [])
    expected = {side for side in ("old", "new") if finding.get(side)}
    supported = {e.get("side") for e in evidence if e.get("status") == "supports" and e.get("citations")}
    conflicts = {e.get("side") for e in evidence if e.get("status") == "conflicts" and e.get("citations")}
    partial = {e.get("side") for e in evidence if e.get("status") == "partial_conflict"}
    reason = ("历史依据存在冲突材料，需逐侧核查。" if conflicts else
              "支撑细节存在局部差异，未据此否定核心判断；需核对统计版本及范围。" if partial else
              "两侧相关历史依据取得支持材料；这不证明因果关系或预测必然实现。"
              if len(expected) == 2 and expected <= supported else
              "相关历史依据尚未核验完整，暂不能确认研报解释成立。")
    gaps = [gap_for(finding[e["side"]], e) for e in evidence if e.get("status") != "supports"
            and finding.get(e.get("side"))]
    next_step = "；".join(dict.fromkeys(g["missing"] + "；查阅" + g["where"] for g in gaps))
    return {"comparison": comparison, "historical_basis": reason,
            "next_step": next_step or "复核两侧引文及适用范围，持续跟踪后续实际经营数据。"}
