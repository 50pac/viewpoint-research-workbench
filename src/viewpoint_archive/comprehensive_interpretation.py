"""Bounded decisions joining report claims, financial facts and broker dissent.

No voting, automatic causal attribution, forecast certification or investment
recommendation. Each report is evaluated using its own information cutoff.
"""
from __future__ import annotations

import hashlib
import json
import re
from calendar import monthrange
from collections import defaultdict
from datetime import date
from pathlib import Path

from .domain import Document, VerifiedQuote, text_digest, verify_quote
from .fact_registry import _period

METHOD_SOURCES = (
    {"title": "CFA Institute：尽职调查与合理依据", "url": "https://www.cfainstitute.org/standards/professionals/code-ethics-standards/standards-of-practice-v-a"},
    {"title": "CFA Institute：区分事实、意见及分析限制", "url": "https://www.cfainstitute.org/standards/professionals/code-ethics-standards/standards-of-practice-v-b"},
    {"title": "CFA Institute：财务分析技巧", "url": "https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/financial-analysis-techniques"},
)
_METRICS = {"revenue": "营业收入", "营收": "营业收入", "营业收入": "营业收入",
    "total_revenue": "营业总收入", "营业总收入": "营业总收入",
    "parent_profit": "归母净利润", "归母利润": "归母净利润", "归母净利润": "归母净利润",
    "consolidated_net_profit": "合并净利润", "净利润": "合并净利润", "合并净利润": "合并净利润",
    "gross_margin": "毛利率", "毛利率": "毛利率", "parent_net_margin": "归母净利率",
    "consolidated_net_margin": "合并净利率", "合并净利率": "合并净利率", "归母净利率": "归母净利率",
    "operating_cash_flow": "经营现金流", "经营活动产生的现金流量净额": "经营现金流",
    "经营性现金流量净额": "经营现金流", "经营现金流": "经营现金流"}
_VARIABLES = (
    (("收入",), ["目标期间分业务收入及销量、售价的实际披露", "合并范围与汇率换算对收入的影响说明"]),
    (("毛利", "利润率", "净利率"), ["同期间毛利率、销售费用率、管理费用率与研发费用率", "税率、非经常损益及产品结构的量化影响"]),
    (("利润", "每股收益", "EPS"), ["目标期间归母与扣非归母利润", "收入、毛利、费用、税率及股本变化对利润的量化影响"]),
    (("现金", "应收", "存货", "应付"), ["同期间经营现金流及营运资金变动明细", "应收账龄、存货减值、受限资金及债务到期披露"]),
    (("分红", "股息"), ["正式分红方案、基数与股东大会通过情况", "实际实施金额与到账日期"]),
    (("回购",), ["回购金额区间、价格上限与资金来源", "已回购金额、股份数量及实施进度公告"]),
    (("目标价", "评级", "估值", "市盈率"), ["机构原文评价期限、评级定义与盈利假设", "原报告使用的业务假设与其后实际经营披露"]),
)
_FUTURE_KINDS = {"forecast", "rating", "risk", "business_judgment", "reported_plan"}


def rules_digest():
    directory = Path(__file__).parent
    digest = hashlib.sha256()
    for name in ("comprehensive_interpretation.py", "financial_dimensions.py", "financial_dimensions_words.py",
                 "_financial_context.py", "_financial_values.py", "_financial_periods.py",
                 "_research_financial.py", "fact_registry.py", "research_source_identity.py", "domain.py"):
        digest.update(name.encode())
        digest.update((directory / name).read_bytes())
    return digest.hexdigest()


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except (TypeError, ValueError):
        return None


def _plain(value):
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


def _metric(value):
    text = str(value or "").strip()
    return _METRICS.get(text, text)


def _target_period(value):
    text = str(value or "").strip()
    return _period(text) or text


def _period_text(value):
    text = str(value or "")
    match = re.fullmatch(r"(20\d{2})(FY|9M|H[12]|Q[1-4])", text)
    names = {"FY": "全年", "9M": "前三季度", "H1": "上半年", "H2": "下半年",
             "Q1": "第一季度", "Q2": "第二季度", "Q3": "第三季度", "Q4": "第四季度"}
    return match[1] + "年" + names[match[2]] if match else text


def _period_end(value):
    match = re.fullmatch(r"(20\d{2})(FY|9M|H[12]|Q[1-4])", str(value))
    if match:
        year = int(match[1])
        month = {"FY": 12, "9M": 9, "H1": 6, "H2": 12, "Q1": 3, "Q2": 6, "Q3": 9, "Q4": 12}[match[2]]
        return date(year, month, monthrange(year, month)[1])
    return _date(value)


def _citation_period_compatible(evidence, period):
    """Reject explicit year/quarter mismatches; never invent a missing period."""
    text = evidence.get("quote", {}).get("text", "")
    target = re.match(r"20\d{2}", str(period))
    years = set(re.findall(r"20\d{2}", text))
    if target and years and target[0] not in years:
        return False
    named = {"前三季度": "9M", "年度": "FY", "全年": "FY", "上半年": "H1", "半年度": "H1",
             "下半年": "H2", "第一季度": "Q1", "一季度": "Q1", "第二季度": "Q2", "二季度": "Q2",
             "第三季度": "Q3", "三季度": "Q3", "第四季度": "Q4", "四季度": "Q4"}
    explicit = {year + named[name] for year, name in re.findall(
        r"(20\d{2})\s*年?\s*(前三季度|半年度|年度|全年|上半年|下半年|第?[一二三四]季度)", text)}
    explicit.update(re.findall(r"20\d{2}(?:FY|9M|H[12]|Q[1-4])", text, re.I))
    explicit = {p.upper() for p in explicit}
    return not (target and explicit and str(period) not in explicit and any(p.startswith(target[0]) for p in explicit))


def _variables(topic):
    for tokens, variables in _VARIABLES:
        if any(token in topic for token in tokens):
            return variables
    return ["目标期间对应经营指标的实际披露", "原文所列假设、业务范围和原因说明的量化依据"]


def _sources(snapshot, docs):
    result, originals = {}, {}
    for identifier, value in (docs or {}).items():
        document = value if isinstance(value, Document) else Document.model_validate(value)
        originals[identifier] = document
        result[identifier] = {**document.meta.model_dump(mode="json"), "document_id": identifier,
                              "sha256": document.sha256}
    sources = snapshot.get("sources") or []
    if isinstance(sources, dict):
        sources = [{"document_id": identifier, **value} for identifier, value in sources.items() if isinstance(value, dict)]
    for value in [*sources, *(snapshot.get("research_synthesis") or {}).get("reports", [])]:
        if not isinstance(value, dict):
            continue
        identifier = value.get("document_id") or value.get("id")
        if identifier and identifier not in result:
            result[identifier] = {**(value.get("meta") or {}), **value}
    return result, originals


def _quotation(quote, sources, originals, *, before=None, company=None):
    quote = _plain(quote) or {}
    if not isinstance(quote, dict) or not quote.get("text") or not quote.get("document_id"):
        return None
    identifier = quote["document_id"]
    source = sources.get(identifier, {})
    published = _date(source.get("published_at"))
    if source.get("date_conflict") or before and (not published or published >= before):
        return None
    if company and source.get("company") and source["company"] != company:
        return None
    document = originals.get(identifier)
    proof_fields = set(VerifiedQuote.model_fields)
    if set(quote) - proof_fields - {"location"}:
        return None
    if document is not None:
        try:
            if document.text_sha256 != text_digest(document.pages):
                return None
            page = next((page for page in document.pages if page.number == quote.get("page")), None)
            if page is None or "location" in quote and quote["location"] != page.location:
                return None
            # Synthesis adds a native display locator. Validate it separately,
            # then replay every proof field without weakening offsets/hashes.
            verified = VerifiedQuote.model_validate({key: value for key, value in quote.items() if key in proof_fields})
            verify_quote(verified, originals)
        except (TypeError, ValueError):
            return None
    elif (not isinstance(quote.get("page"), int) or quote["page"] < 1
          or not quote.get("source_sha256") or not quote.get("text_sha256")
          or not isinstance(quote.get("start"), int) or not isinstance(quote.get("end"), int)
          or quote["end"] - quote["start"] != len(quote["text"])
          or source.get("sha256") and source["sha256"] != quote["source_sha256"]):
        return None
    elif "location" in quote:
        locations = source.get("locations")
        expected = locations.get(str(quote["page"]), {}) if isinstance(locations, dict) else (
            {} if source.get("format", "pdf") == "pdf" else None)
        if expected is None or quote["location"] != expected:
            return None
    return {"document_id": identifier, "physical_page": quote.get("page"), "quote": quote,
        "source_url": source.get("source_url") or "", "published_at": str(published or ""),
        "description": f"《{source.get('title') or '来源材料'}》物理第{quote.get('page')}页：{quote['text']}",
        "verification": "original_replayed" if document else "archived_verified_quote"}


def _fact_evidence(fact, row, sources, report_date, report_id):
    source = sources.get(fact.get("document_id"), {})
    key = fact.get("key") or {}
    published = _date(source.get("published_at"))
    if (not report_date or not published or published >= report_date or source.get("date_conflict")
            or report_id not in fact.get("available_before", [])
            or key.get("nature") != "actual" or _metric(key.get("metric")) != row["topic"]
            or _target_period(key.get("period")) != row["period"]
            or key.get("scope") not in {"consolidated", "issuer_reported_quarterly", "consolidated_derived_listed", "consolidated_listed_ratio"}
            or fact.get("proof_kind") not in {"native_bound_value", "source_bound_word_value", "derived_listed_arithmetic"}
            or source.get("sha256") and key.get("pdf_sha256") != source["sha256"]):
        return None
    if row.get("company") and key.get("company") != row["company"]:
        return None
    if source.get("company") and source["company"] != key.get("company"):
        return None
    pieces = [p for p in fact.get("source_pieces", []) if p.get("role") == "value"]
    if not pieces:
        return None
    locations = sorted({p.get("physical_page") for p in pieces if isinstance(p.get("physical_page"), int)})
    if not locations:
        return None
    return {"document_id": fact["document_id"], "source_sha256": key.get("pdf_sha256"),
        "fact_id": fact.get("id"), "source_url": source.get("source_url") or "", "physical_pages": locations,
        "description": f"《{source.get('title') or '财报原件'}》物理第{'、'.join(map(str, locations))}页，"
                       f"{_period_text(row['period'])}{row['topic']}已绑定原格；数值{fact.get('value')}"
                       f"{'元' if key.get('unit') == 'CNY' else key.get('unit', '')}。"}


def _rows(snapshot, sources):
    findings = {f.get("id"): f for f in snapshot.get("findings", [])}
    for raw in (snapshot.get("cross_validation") or {}).get("rows", []):
        finding = findings.get(raw.get("finding_id"), {})
        point = finding.get(raw.get("side")) or {}
        claim = point.get("claim") or {}
        quote = raw.get("report_quote") or point.get("verified_quote") or point.get("quote") or {}
        report_id = raw.get("report_document_id") or quote.get("document_id")
        source = sources.get(report_id, {})
        assessments = [a for a in finding.get("evidence", []) if a.get("side") == raw.get("side")]
        kind = raw.get("claim_kind") or claim.get("kind") or "unknown"
        period = raw.get("claim_period") or claim.get("period") or ""
        normalized = _target_period(period)
        report_date = _date(source.get("published_at") or raw.get("report_cutoff"))
        target_end = _period_end(normalized)
        future = (kind in _FUTURE_KINDS or bool(re.search(r"预测|预计|20\d{2}\s*(?:FY|Q[1-4])?[EF]\b", str(period), re.I))
                  or bool(report_date and target_end and target_end > report_date))
        yield {**raw, "report_document_id": report_id, "institution": raw.get("institution") or source.get("institution") or "机构未注明",
            "title": raw.get("report_title") or source.get("title") or "所选研报", "report_quote": quote,
            "company": source.get("company") or "", "report_cutoff": source.get("published_at") or raw.get("report_cutoff"),
            "date_conflict": source.get("date_conflict", False), "claim_kind": kind,
            "topic": _metric(raw.get("claim_metric") or claim.get("metric") or point.get("topic")),
            "period": normalized, "future": future,
            "detail_conflict": any(a.get("conflict_scope") == "supporting_detail" for a in assessments),
            "statement": raw.get("statement") or point.get("statement") or quote.get("text") or ""}


def _adjudicate(row, facts, sources, originals, identity_snapshot=None):
    from .research_source_identity import identity_risks
    if identity_risks(identity_snapshot or {}, row.get("report_quote") or {}):
        return None, "该观点所在页出现与封面不一致的公司标题，暂不裁定目标公司的事实或预测支撑。"
    report_date = _date(row.get("report_cutoff"))
    if not row.get("report_document_id") or not report_date or row.get("date_conflict"):
        return None, "研报身份或发表日期缺失／冲突，未建立截至发表时的裁决。"
    report_quote = _quotation(row["report_quote"], sources, originals)
    if report_quote is None:
        return None, "该观点的研报原文定位未通过重验。"
    evidence = []
    for identifier in row.get("fact_ids", []):
        fact = facts.get(identifier)
        if fact and not row["future"]:
            bound = _fact_evidence(fact, row, sources, report_date, row["report_document_id"])
            if bound:
                evidence.append(bound)
    for citation in row.get("citations", []):
        if identity_risks(identity_snapshot or {}, citation):
            continue
        bound = _quotation(citation, sources, originals, before=report_date, company=row.get("company"))
        if bound and (row["future"] or _citation_period_compatible(bound, row["period"])):
            evidence.append(bound)
    if not evidence:
        return None, "尚无发表日前、同公司且可回放的外部证据；未使用后来的材料补证。"
    if row["future"]:
        verdict = "historical_support_only"
        conclusion = "已有材料可支持其引用背景或假设，不能据此证实未来实现、经营原因或投资表现。"
    elif row.get("status") == "conflict":
        verdict = "partial" if row["detail_conflict"] else "conflict"
        conclusion = ("存在支持细节的冲突，尚不能扩展为整项核心观点错误。" if row["detail_conflict"] else
                      "该项表述与其发表日前的已引用证据存在冲突，冲突范围限于本项期间与口径。")
    elif row.get("remaining") or row.get("status") == "insufficient" and row.get("component_status") == "consistent":
        verdict = "partial"
        conclusion = "已核实的是本项数值或引用事实；" + "；".join(row.get("remaining") or ["整体判断及原因尚未证实"])
    elif row.get("status") == "consistent":
        verdict = "supported"
        conclusion = "该项期间与口径的表述获得其发表日前证据支撑，未由此扩大认证经营原因。"
    else:
        return None, "已有来源线索，但当前核验状态不足以形成明确裁决。"
    return {"institution": row["institution"], "document_id": row["report_document_id"],
        "report_title": row["title"], "published_at": str(report_date), "finding_id": row.get("finding_id"),
        "statement": row["statement"], "verdict": verdict, "conclusion": conclusion,
        "assessment_explanation": row.get("conclusion") or "", "remaining": list(row.get("remaining") or []),
        "evidence": [report_quote, *evidence]}, None


def _unique_evidence(rows):
    output, seen = [], set()
    for row in rows:
        for evidence in row.get("evidence", []):
            key = json.dumps(evidence, ensure_ascii=False, sort_keys=True)
            if key not in seen:
                seen.add(key)
                output.append(evidence)
    return output


def _financial_context(snapshot, company, topic, period, assessments, sources):
    keys = {"营业收入": {"profit_relationship"}, "合并净利润": {"profit_relationship", "cash_profit_support"},
            "合并净利率": {"profit_relationship", "dupont_relationship"},
            "经营现金流": {"cash_profit_support", "cash_investment_cover", "trade_working_capital"}}.get(topic, set())
    output = []
    for row in (snapshot.get("financial_interpretation") or {}).get("conclusions", []):
        if row.get("key") not in keys or row.get("status") != "calculated":
            continue
        filing_period = str(row.get("filing_id") or "").split("-")[-1]
        if _target_period(filing_period.replace("Q3", "9M")) != period:
            continue
        source = sources.get(row.get("document_id"), {})
        if not company or source.get("company") != company:
            continue
        published = _date(source.get("published_at"))
        eligible = [a for a in assessments if published and published < _date(a["published_at"])
                    and not source.get("date_conflict")]
        if not eligible or not row.get("inputs"):
            continue
        from .financial_dimensions import DimensionValue
        try:
            values = [DimensionValue.model_validate(v) for v in row["inputs"]]
            if any(v.pdf_sha256 != row.get("pdf_sha256") for v in values):
                continue
            if source.get("sha256") and row.get("pdf_sha256") != source["sha256"]:
                continue
        except (TypeError, ValueError):
            continue
        output.append({"id": row["id"], "title": row["title"], "conclusion": row["conclusion"],
            "business_meaning": row.get("business_meaning", ""), "evidence": row.get("evidence", []),
            "eligible_institutions": list(dict.fromkeys(a["institution"] for a in eligible)),
            "eligible_report_ids": list(dict.fromkeys(a["document_id"] for a in eligible))})
    return output


def _conclusion(topic, period, assessments, contexts):
    verdicts = {a["verdict"] for a in assessments}
    grouped = defaultdict(list)
    for assessment in assessments:
        label = {"supported": "所述事实获发表日前证据支撑", "partial": "仅获部分支撑",
                 "conflict": "存在已定位的证据冲突", "historical_support_only": "仅历史背景或假设获支撑"}[assessment["verdict"]]
        if assessment["institution"] not in grouped[label]:
            grouped[label].append(assessment["institution"])
    text = "；".join("、".join(institutions) + "：" + label for label, institutions in grouped.items()) + "。"
    if "supported" in verdicts and ("partial" in verdicts or "conflict" in verdicts):
        meaning = "同一主题的各项表述证据强度不同，应采用已经核实的事实范围，并将有分歧的判断拆开呈现。"
    elif "conflict" in verdicts:
        meaning = "当前结论需要先修正已定位的期间、口径或引用冲突；不以更多机构重复同一说法抵消冲突。"
    elif verdicts == {"supported"}:
        meaning = "这部分可作为本次研究的事实基础；一致金额仍不能替代对原因和持续性的分析。"
    elif "historical_support_only" in verdicts:
        meaning = "已有事实构成分析起点，未来判断仍须按目标期间的实际经营变量验证。"
    else:
        meaning = "已有明确可采用的事实组成，同时保留尚未闭合的原因、变化幅度或预测范围。"
    if contexts:
        meaning += "财报关系补充：" + "；".join("在" + "、".join(c["eligible_institutions"]) +
            "研报发表时已可取得的财报显示，" + c["conclusion"] for c in contexts)
    return text, meaning


def _group_gaps(gaps):
    grouped = {}
    for gap in gaps:
        key = (gap["title"], gap.get("period"), gap["reason"])
        if key not in grouped:
            grouped[key] = {"title": gap["title"], "period": _period_text(gap.get("period")),
                "reason": gap["reason"], "verification_variables": gap.get("verification_variables", []),
                "affected_findings": []}
        grouped[key]["affected_findings"].append({"document_id": gap.get("document_id"),
                                                "finding_id": gap.get("finding_id")})
    return list(grouped.values())


def build_comprehensive_interpretation(snapshot, docs=None) -> dict:
    """Create bounded, source-linked decisions without editing the saved inputs."""
    sources, originals = _sources(snapshot, docs)
    from .research_identity_view import validate_task_source_identity_review
    from .research_source_identity import identity_risks
    if originals:
        validate_task_source_identity_review(snapshot, originals)
    facts = {f["id"]: f for f in (snapshot.get("fact_registry") or {}).get("facts", []) if f.get("id")}
    conclusions, gaps, groups = [], [], defaultdict(list)
    for row in _rows(snapshot, sources):
        if not row["topic"] or not row["period"]:
            gaps.append({"title": "观点对齐范围待补", "reason": "缺少明确指标或目标期间，未强行归并。",
                         "document_id": row.get("report_document_id"), "finding_id": row.get("finding_id")})
            continue
        verdict, reason = _adjudicate(row, facts, sources, originals, snapshot)
        key = (row.get("company"), row["topic"], row["period"], row["future"])
        if verdict:
            groups[key].append(verdict)
        else:
            gaps.append({"title": row["topic"], "period": row["period"], "document_id": row.get("report_document_id"),
                         "finding_id": row.get("finding_id"), "reason": reason,
                         "verification_variables": _variables(row["topic"])})
    for (company, topic, period, future), assessments in groups.items():
        contexts = [] if future else _financial_context(snapshot, company, topic, period, assessments, sources)
        text, meaning = _conclusion(topic, period, assessments, contexts)
        identity = json.dumps((company, topic, period, future, [(a["document_id"], a["finding_id"], a["verdict"])
                              for a in assessments]), ensure_ascii=False)
        conclusions.append({"id": "comprehensive-" + hashlib.sha256(identity.encode()).hexdigest()[:20],
            "title": topic + "：综合证据判断", "topic": topic, "period": _period_text(period),
            "comparison_period": period,
            "category": "verified_fact", "status": "bounded_decision", "fact_type": "comprehensive_interpretation",
            "conclusion": text, "business_meaning": meaning, "assessments": assessments,
            "financial_context": contexts, "evidence": _unique_evidence([*assessments, *contexts]),
            "verification_variables": _variables(topic), "institutions": list(dict.fromkeys(a["institution"] for a in assessments)),
            "source_ids": list(dict.fromkeys(a["document_id"] for a in assessments)),
            "scope": "逐篇采用发表日前证据；判断说明本项可采用的范围，不代表整篇研报正确或投资建议。",
            "limitations": ["不按机构票数裁决；不使用后来财报补证；历史实际不能证明未来预测实现。"]})
    synthesis = snapshot.get("research_synthesis") or {}
    for group in [*synthesis.get("consensus", []), *synthesis.get("disagreements", [])]:
        forecast = group.get("nature") == "forecast"
        if len(group.get("institutions", [])) < 2:
            continue
        evidence, eligible = [], []
        for observation in group.get("observations", []):
            if identity_risks(snapshot, observation.get("quote") or {}):
                continue
            source = sources.get(observation.get("document_id"), {})
            quote = _quotation(observation.get("quote"), sources, originals)
            if quote and _date(source.get("published_at")) and not source.get("date_conflict"):
                evidence.append(quote)
                eligible.append(observation)
        if (len(eligible) != len(group.get("observations", []))
                or {o.get("institution") for o in eligible if o.get("institution")} != set(group.get("institutions", []))
                or len(group.get("institutions", [])) < 2):
            continue
        topic, period = str(group.get("topic") or group.get("metric") or "预测"), str(group.get("period") or "目标期间未注明")
        matching = [r for r in conclusions if _metric(r["topic"]) == _metric(topic)
                    and r.get("comparison_period") == _target_period(period)]
        if matching and not forecast:
            for row in matching:
                row["institution_comparison"] = {"conclusion": group.get("conclusion", ""),
                    "classification": group.get("classification"), "source_ids": group.get("source_ids", []),
                    "scope": group.get("scope", "")}
                row["business_meaning"] += "机构原文对照：" + group.get("conclusion", "")
                row["evidence"] = _unique_evidence([row, {"evidence": evidence}])
            continue
        if not forecast and group.get("classification") != "disagreements":
            continue
        statement_scope = ("本项确认的是各家原报告的预测表述，不能裁定哪家会实现。" if forecast else
                           "本项确认各家原文的数值或方向存在差异；当前外部事实依据尚不足以裁定哪一项正确。")
        meaning = ("研究重点是分歧所依赖的经营变量及目标期间的兑现情况；不能用历史实际数或多数意见直接判胜负。"
                   if forecast else "这是一项需要保留的明确机构分歧；先区分各家的事实、期间和解释范围，不用多数意见替代证据。")
        conclusions.append({"id": "comprehensive-reports-" + group.get("id", hashlib.sha256(
                json.dumps(group, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]),
            "title": topic + ("：机构预测的分歧与验证路径" if forecast else "：机构原文分歧的范围"),
            "topic": topic, "period": _period_text(period),
            "comparison_period": period,
            "category": "verified_fact", "status": "reported_difference", "fact_type": "comprehensive_interpretation",
            "conclusion": group.get("conclusion", "") + statement_scope,
            "business_meaning": meaning,
            "evidence": evidence, "assessments": [], "financial_context": [],
            "verification_variables": group.get("verification_variables") or _variables(topic),
            "institutions": list(dict.fromkeys(o["institution"] for o in eligible)),
            "source_ids": list(dict.fromkeys(o["document_id"] for o in eligible)),
            "scope": group.get("scope", "") + "；仅沿用已经对齐的原文预测组，不重新计算不同期间或口径的数值。",
            "limitations": ["未新增独立盈利预测、估值或投资评级；保留各机构原有预测限定条件。"]})
    return {"schema_version": "comprehensive-interpretation-v1", "rules_sha256": rules_digest(),
        "conclusions": conclusions, "gaps": _group_gaps(gaps), "method_sources": list(METHOD_SOURCES),
        "project_model_calls": 0, "scope": "财报独立关系、逐篇证据裁决及机构分歧分别留证；只在期间和信息时点可比时连接。"}
