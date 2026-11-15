"""Source-bound narrative forecast series and actionable research diagnostics.

These are comparisons of reported forecasts, not proof of accounting comparability.
Ambiguous series are retained as gaps rather than guessed or converted.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from .domain import VerifiedQuote, verify_quote

ANALYSIS_VERSION = "research-9.1"
_SERIES = re.compile(
    r"预计(?:公司)?(?P<start>20\d{2})(?:年)?[-—–至](?P<end>20\d{2})年"
    r"(?P<metric>归母净利润|归母利润)(?:分别为|分别|为)?"
    r"(?P<qualifier>(?:不低于|不少于|不小于|至少|最少|保底|高于|超过|大于|不超过|不高于|不大于|不多于|至多|最多|低于|小于|大约|约为|约|接近|大致)(?:为|达到)?)?"
    r"(?P<values>-?\d+(?:\.\d+)?(?:/-?\d+(?:\.\d+)?){1,5})(?P<unit>亿元|亿|百万元|万元|元)"
    r"(?=[（(，,；;。！？!?）)]|以上|以下|左右|上下|±|起|$)"
)
_SENTENCE_END = re.compile(r"[。！？!?；;]")
_FOLLOWING_QUALIFIER = re.compile(
    r"^(?:以上预测|该组预测|该预测|本预测|此预测|以上|上述|这些|该组|前述|所有|均为|均属|均按)"
)
_CONSTRAINTS = (
    ("lower_bound", "下限", re.compile(r"不低于|不少于|不小于|至少|最少|(?<!不)(?:高于|超过|大于)|下限|保底")),
    ("upper_bound", "上限", re.compile(r"不超过|不高于|不大于|不多于|至多|最多|(?<!不)(?:低于|小于)|上限")),
    ("range", "区间或浮动幅度", re.compile(r"区间|上下浮动|上下波动|±|正负|浮动范围|波动范围|介于")),
    ("approximate", "近似值", re.compile(r"左右|大约|约为|约(?=-?\d)|近似|大致|接近")),
    ("scenario", "情景值", re.compile(r"(?:[^，,。；;（）()]{0,8})(?:情景|场景)(?:下|中)?|悲观|乐观|中性|基准|保守")),
    ("conditional", "条件预测", re.compile(r"如果|假设|假定|若|为前提|条件下")),
)


def _series_context(text, match):
    """Keep the enclosing statement and immediately attached backward references."""
    prior = list(_SENTENCE_END.finditer(text, 0, match.start()))
    start = prior[-1].end() if prior else 0
    ending = _SENTENCE_END.search(text, match.end())
    end = ending.end() if ending else len(text)
    # “以上均为区间下限” often follows a full stop; retain that scope too.
    for _ in range(2):
        if end >= len(text) or not _FOLLOWING_QUALIFIER.match(text[end:]):
            break
        following = _SENTENCE_END.search(text, end)
        next_end = following.end() if following else len(text)
        if not any(pattern.search(text[end:next_end]) for _, _, pattern in _CONSTRAINTS):
            break
        end = next_end
    return start, end


def _forecast_constraint(text, match, start, end):
    context = text[start:end]
    # Clearly labelled previous estimates do not qualify the current sequence.
    context = re.sub(r"[（(]前值(?:为)?[^）)]*[）)]", "", context)
    types, reasons = [], []
    for kind, label, pattern in _CONSTRAINTS:
        if pattern.search(context):
            types.append(kind)
            reasons.append(label)
    suffix = text[match.end():end]
    if suffix.startswith(("以上", "起")) and "lower_bound" not in types:
        types.append("lower_bound")
        reasons.append("下限")
    if suffix.startswith("以下") and "upper_bound" not in types:
        types.append("upper_bound")
        reasons.append("上限")
    return {"constraint_type": (types[0] if len(types) == 1 else "multiple") if types else "exact",
            "constraint_types": types,
            "constraint_reason": "原文含" + "、".join(reasons) + "限定，须保留该约束。" if types else "原文明确列示年度点预测。",
            "comparable_as_point": not types}


def analysis_revision():
    root = Path(__file__).parent
    names = ("archive.py", "analysis_planning.py", "research_review.py", "provider.py",
             "corpus.py", "pairing.py", "source_rules.py", "domain.py", "numeric_language.py",
             "conclusion_groups.py", "chart_analysis.py", "chart_batches.py", "chart_pending_review.py",
             "research_coverage.py", "_research_financial.py",
             "financial_analysis.py", "financial_extended.py", "research_financial_bridge.py",
             "quarterly_facts.py", "chart_grounding.py", "chart_value_inference.py",
             "critical_topics.py", "fact_registry.py", "investment_research.py", "chart_coverage.py",
             "financial_dimensions.py", "financial_dimensions_words.py", "filing_intake.py",
             "analysis_workflow.py", "financial_interpretation.py", "research_synthesis.py",
             "comprehensive_interpretation.py", "research_table_facts.py", "analysis_integrity.py")
    digest = hashlib.sha256()
    for name in names:
        digest.update(name.encode())
        digest.update((root / name).read_bytes())
    for name in ("shared_evidence.py", "investment_inputs.py", "investment_cases.py", "financial_notes.py", "prepared_ledger.py", "historical_quarterly.py",
                 "chart_financial_sources.py", "financial_dimensions_summary.py", "financial_dimensions_quarter.py",
                 "financial_dimensions_halfyear.py", "financial_dimensions_annual.py", "financial_dimensions_annual_summary.py",
                 "financial_proof_codec.py",
                 "financial_operating_trends.py", "material_selection.py", "financial_range_analysis.py",
                 "workflow_compatibility.py", "financial_segment_analysis.py", "financial_dimensions_reconciled_summary.py",
                 "financial_applicability.py", "research_target_prices.py",
                 "research_source_identity.py", "financial_income_components.py", "research_period_context.py",
                 "financial_bank_statements.py", "_financial_context.py", "_financial_values.py",
                 "analysis_deadlines.py"):
        if (root / name).is_file():
            digest.update(name.encode())
            digest.update((root / name).read_bytes())
    return {"version": ANALYSIS_VERSION, "rules_sha256": digest.hexdigest()}


def forecast_observations(document):
    """Retain explicit annual sequences, including constrained or scenario values."""
    groups = defaultdict(list)
    for page in document.pages:
        if page.status != "text":
            continue
        positions = [i for i, char in enumerate(page.text) if not char.isspace()]
        compact = "".join(page.text[i] for i in positions)
        for match in _SERIES.finditer(compact):
            start, end = int(match["start"]), int(match["end"])
            amounts = match["values"].split("/")
            if not 1 <= end - start <= 5 or len(amounts) != end - start + 1:
                continue
            start_at, end_at = _series_context(compact, match)
            source_start, source_end = positions[start_at], positions[end_at - 1] + 1
            quote = verify_quote(VerifiedQuote(document_id=document.id, page=page.number,
                text=page.text[source_start:source_end], start=source_start, end=source_end,
                source_sha256=document.sha256, text_sha256=document.text_sha256),
                {document.id: document}).model_dump(mode="json")
            constraint = _forecast_constraint(compact, match, start_at, end_at)
            for year, amount in zip(range(start, end + 1), amounts, strict=True):
                groups[(str(year), "归母净利润")].append({
                    "year": str(year), "metric": "归母净利润", "raw_metric": match["metric"],
                    "value": amount, "unit": match["unit"], "quote": quote, **constraint,
                    "binding": {"method": "explicit-annual-sequence-v2", "years": [start, end],
                                "amounts": amounts, "index": year - start},
                })
    return groups


def compare_report_forecasts(old, new):
    if (old.meta.company, old.meta.institution, old.meta.kind, new.meta.kind) != (
            new.meta.company, new.meta.institution, "report", "report"):
        raise ValueError("预测正文只比较同公司同机构的两份研报")
    sides = {"old": forecast_observations(old), "new": forecast_observations(new)}
    rows = []
    for year, metric in sorted(sides["old"].keys() | sides["new"].keys()):
        choices = {side: values.get((year, metric), []) for side, values in sides.items()}
        row = {"year": year, "metric": metric, "old": None, "new": None,
               "status": "needs_evidence", "difference": None, "percent": None,
               "basis": "仅比较研报正文列示预测；未核实合并范围与调整口径，不证明预测合理或未来实现。",
               "next_step": "核对预测表、合并范围、调整项目与机构模型假设。",
               "candidates": choices}
        ambiguous = False
        for side, candidates in choices.items():
            unique = {(Decimal(c["value"]), c["unit"], tuple(c["constraint_types"])) for c in candidates}
            if len(unique) > 1:
                ambiguous = True
            elif candidates:
                row[side] = candidates[0]
        a, b = row["old"], row["new"]
        constrained = [c for candidates in choices.values() for c in candidates if not c["comparable_as_point"]]
        if ambiguous:
            row.update(status="ambiguous", conclusion=f"{year}年同侧存在多个预测金额、单位或约束，停止自动选择。")
        elif constrained:
            reason = "；".join(dict.fromkeys(c["constraint_reason"] for c in constrained))
            row.update(status="qualified_forecast", constraint_reason=reason,
                       conclusion=f"{year}年保留带限定或情景的预测候选；{reason}未按普通点预测计算差额或修订率。",
                       next_step="核对原文约束的适用范围、区间边界和情景假设后，再决定可比较的预测口径。")
        elif a is None or b is None:
            row["conclusion"] = (f"{year}年仅新版明确列示该目标年预测，作为预测范围扩展，未计算修订率。"
                if b else f"{year}年仅旧版明确列示该目标年预测，不能据此认定撤回或下调。")
            row["status"] = "one_sided"
        elif a["unit"] != b["unit"]:
            row.update(status="unit_mismatch", conclusion=f"{year}年两侧列示单位不同，未自行换算。")
        else:
            before, after = Decimal(a["value"]), Decimal(b["value"])
            delta = after - before
            percent = delta / before * 100 if before > 0 else None
            direction = "下调" if delta < 0 else "上调" if delta > 0 else "保持不变"
            row.update(status="reported_comparison", difference=str(delta),
                       percent=str(percent) if percent is not None else None,
                       formula="(新版列示预测 - 旧版同目标年列示预测) / 旧版列示预测 × 100")
            rate = (f"，列示修订率{percent:.2f}%" if percent is not None
                    else "；旧值非正，不按普通修订率表示")
            row["conclusion"] = (f"{year}年{metric}正文预测由{a['value']}变为{b['value']}"
                                 f"{a['unit']}，{direction}{rate}。")
        rows.append(row)
    return rows


def evidence_target(point):
    claim = point["claim"]
    kind = claim["kind"]
    if kind == "fact":
        return (f"仅核本条原子：指标{claim.get('raw_metric') or claim.get('metric')}，"
                f"量度{claim.get('measure')}，期间{claim.get('period')}，主体{claim.get('subject')}。"
                "其他量度不属于本项；派生计算须有原格算术依据。")
    if kind == "risk":
        return "核查本条风险机制及触发条件；不把风险提示当作已发生事实。"
    if kind in {"forecast", "rating"}:
        return ("只核引文明确给出的历史经营理由，不核预测是否必然实现或公告是否记载机构评级。"
                "原文未给历史理由时注明缺少依据，不自行补造理由。原文：" + point["quote"]["text"])
    return ("核查本条经营判断的事实及直接理由；局部数字差异与核心判断分别说明。原文："
            + point["quote"]["text"])


def retrieval_point(point):
    """Search historical reasons for forecasts, without changing the accepted claim."""
    if point["claim"]["kind"] not in {"forecast", "rating"}:
        return point
    text = point["quote"]["text"]
    if "原材料" in text and ("上涨" in text or "成本" in text):
        metric = "毛利率"
    elif "内销" in text or "中国区" in text:
        metric = "中国区收入"
    elif "海外" in text:
        metric = "海外收入"
    else:
        return point
    return {**point, "claim": {**point["claim"], "raw_metric": metric, "metric": metric, "period": None}}


def bind_forecast_finding(finding, comparisons):
    """Resolve a forecast atom only using overlapping, source-verified narrative series."""
    if finding.get("review_status") == "pending":
        return
    points = [finding.get(s) for s in ("old", "new")]
    if any(not p for p in points):
        return
    for row in comparisons:
        if row["status"] != "reported_comparison":
            continue
        matches = True
        for side, point in zip(("old", "new"), points, strict=True):
            claim = point["claim"]
            quote = point.get("verified_quote") or {}
            source = row[side]["quote"]
            if not (claim["kind"] == "forecast" and claim.get("measure") == "amount"
                    and claim.get("subject") == "公司整体" and claim.get("metric") == row["metric"]
                    and re.fullmatch(row["year"] + r"(?:年|全年)?", claim.get("period") or "")
                    and quote.get("document_id") == source["document_id"] and quote.get("page") == source["page"]
                    and max(quote.get("start", -1), source["start"]) < min(quote.get("end", -1), source["end"])):
                matches = False
        if matches:
            finding["reported_forecast_comparison"] = row
            finding["kind"] = "maintained" if Decimal(row["difference"]) == 0 else "changed"
            finding["number"] = {"status": "reported_forecast_comparison", "old": row["old"]["value"],
                "new": row["new"]["value"], "unit": row["old"]["unit"], "difference": row["difference"],
                "percent": row["percent"], "reason": row["basis"], "year": row["year"]}
            return


def classify_evidence(data, point):
    """Preserve model opinion and classify explicitly limited conflicts separately."""
    if data["status"] == "conflicts":
        local = data.get("conflict_scope") == "supporting_detail" or re.search(
            r"局部冲突|部分冲突|差异不否定|不否定.{0,12}(增长|判断|观点)|不影响.{0,10}(判断|观点)",
            data.get("explanation", ""))
        if local and point["claim"]["kind"] in {"business_judgment", "forecast", "rating"}:
            data["model_status"] = "conflicts"
            data["status"] = "partial_conflict"
            data["conflict_scope"] = "supporting_detail"
        else:
            data["conflict_scope"] = data.get("conflict_scope", "unclear")
    kind = point["claim"]["kind"]
    data["evaluated_as"] = {"fact": "历史事实", "risk": "风险机制",
        "forecast": "预测的历史依据", "rating": "评级的历史依据"}.get(kind, "经营判断及理由")
    return data


def gap_for(point, evidence):
    claim = point.get("claim") or {}
    metric = claim.get("raw_metric") or claim.get("metric") or "该指标"
    period = claim.get("period") or "对应期间"
    subject = claim.get("subject") or "对应业务范围"
    kind = claim.get("kind")
    if evidence.get("status") in {"conflicts", "partial_conflict"}:
        missing, where = "差异的统计范围、版本日期、精度及是否影响本项核心判断", "研报原句、公告原句及原始统计来源"
    elif kind in {"forecast", "rating"}:
        missing, where = "原文明示的历史经营依据、预测假设及敏感性", "研报预测说明、公司经营讨论及相关附注"
    elif kind == "risk":
        missing, where = "风险触发条件、敞口和缓释措施", "风险章节、采购及经营相关附注"
    elif kind == "fact":
        missing = f"{subject}、{period}、{metric}的同量度直接列示值与单位、调整口径"
        where = "对应期主要会计数据、合并报表及分部附注"
        if "Q4" in str(period).upper() or "四季度" in str(period):
            where += "；单季派生值需同口径全年与前三季度原格及算术证明"
    else:
        missing, where = "该判断的直接经营事实、解释及适用范围", "经营讨论、分部信息及相关附注"
    return {"side": evidence.get("side"), "status": evidence.get("status"), "missing": missing,
            "where": where, "query": f"{subject} {period} {metric}",
            "follow_up": evidence.get("follow_up", []),
            "note": "当前取证或核验未闭合，不代表原件未披露或观点错误。"}


def research_summary(snapshot):
    counts = defaultdict(int)
    gaps = []
    for finding in snapshot.get("findings", []):
        for evidence in finding.get("evidence", []):
            counts[evidence.get("status", "insufficient")] += 1
            if evidence.get("status") != "supports":
                point = finding.get(evidence.get("side"))
                if point:
                    gaps.append({"finding_id": finding["id"], **gap_for(point, evidence)})
    return {"evidence_counts": dict(counts), "gaps": gaps,
            "forecast_comparisons": len(snapshot.get("forecast_comparisons", [])),
            "note": "处理完成表示流程结束；每项证据与比较结论分别列示。"}
