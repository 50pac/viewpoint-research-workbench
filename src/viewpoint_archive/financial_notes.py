"""Source-bound note statements, separated from conditional financial implications.

A keyword locates a topic. Only an explicit complete statement creates a reported
fact, adverse disclosure or absence statement; none certifies independent truth.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .domain import VerifiedQuote, verify_quote

METHOD_SOURCES = (
    {"title": "SEC · How to Read a 10-K", "url": "https://www.sec.gov/answers/reada10k.htm"},
    {"title": "CFA Institute · Financial Analysis Techniques", "url": "https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/financial-analysis-techniques"},
)
TOPICS = (
    ("audit", "审计意见与持续经营", r"审计意见|无保留意见|保留意见|否定意见|无法表示意见|持续经营重大不确定性|持续经营(?!净利润|净损益|损益|收益|利润)", "核对完整审计意见、强调事项及持续经营相关披露，区分标准意见与附加事项。", "若存在非标准意见或持续经营重大不确定性，应重新评估财务信息可信度和融资假设。"),
    ("accounting", "会计政策与重述", r"会计政策变更|会计估计变更|前期差错|追溯调整|重述", "核对变更原因、适用年度、追溯范围与量化影响，判断前后数据是否需要重列。", "政策、估计或重述的影响须从经营变化中分开，避免把口径变化解释为业务增长。"),
    ("impairment", "减值与资产质量", r"信用减值|资产减值|存货跌价|商誉减值|减值准备", "核对计提或转回金额、期初期末余额、账龄和回收假设，结合资产规模比较。", "若减值增长且回收假设恶化，可能影响利润质量与净资产价值；金额与原因需分别核实。"),
    ("liquidity", "受限资金与债务到期", r"受限资金|使用受限|受限制|到期期限|流动性风险|债务逾期", "核对受限原因、可用现金、债务到期结构与融资承诺，避免将全部货币资金视为可用。", "若可用现金不足以覆盖近期到期债务，需调整净债务、流动性与折现风险假设。"),
    ("related", "关联交易与或有事项", r"关联交易|关联方交易|或有事项|对外担保|未决诉讼", "核对交易对象、定价、公允性、担保余额、追索权及预计负债确认条件。", "关联或或有事项可能改变现金流、优先索偿及估值桥，不能仅凭标题判为实际损失。"),
    ("nonrecurring", "非经常损益明细", r"非经常性损益|政府补助|处置收益", "核对税后归母口径、扣非调节表和现金收取情况，区分持续利润与一次性项目。", "若一次性收益占比较高，应单独建立可持续利润假设，不能直接外推总利润。"),
)
_ABSENCE = re.compile(r"(?:未发生|未出现|不存在|不涉及|无|未发现|未计提|未实施|未出具|未发表|无需计提)(?:任何|重大|重要|新的|相关|对应|上述|该等|此类|本期|本年|的|\s)*$")
_ABSENCE_ANSWER = re.compile(r"^\s*(?:情况|事项)?\s*[：:]?\s*(?:无|否|未发生|不适用|不存在)\s*[。；;]?\s*$")
_CHECKED_ABSENCE = re.compile(r"^\s*[：:]?\s*(?:[□☐]\s*适用\s*)?[√✓☑]\s*不适用\s*(?:[□☐]\s*适用\s*)?[。；;]?\s*$")
_RISK = re.compile(r"(?:存在|出现|发生|导致|形成|涉及|面临|出具|发表|被出具|已发生)[^。；;]{0,45}(?:重大不确定性|非无保留意见|(?<!无)保留意见|否定意见|无法表示意见|债务逾期|违约|重大缺陷|重大损失)|(?:重大不确定性|债务逾期|违约)[^。；;]{0,20}(?:存在|发生|增加|上升)")
_ACTION = re.compile(r"(?:本期|本年|本公司|公司|报告期|期末|集团|审计师|会计师)[^。；;]{0,80}(?:发生|计提|转回|变更|采用|追溯|确认|出具|发表|受限|披露|为|金额|余额|共计|合计)|(?:审计意见类型|审计意见)[：:]|标准无保留意见")
_AMOUNT = re.compile(r"(?P<value>[-−－]?\d[\d,，]*(?:\.\d+)?)\s*(?P<unit>亿元|百万元|万元|千元|元|%|％)")


def rules_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _topic_segments(text, topic):
    for segment in re.finditer(r"[^。；;！？!?]+[。；;！？!?]?", text):
        raw = segment.group()
        if not topic.search(raw):
            continue
        if len(raw.strip()) <= 1200:
            value = raw.strip()
            yield value, segment.start() + len(raw) - len(raw.lstrip()), False
            continue
        # Punctuation-free table pages may exceed the quote boundary. Retain
        # every hit's local context rather than always clipping the page head.
        # Such windows remain leads, never certified complete statements.
        covered = -1
        for hit in topic.finditer(raw):
            if hit.start() < covered:
                continue
            start = max(0, hit.start() - 350)
            end = min(len(raw), start + 1200)
            value = raw[start:end]
            offset = segment.start() + start + len(value) - len(value.lstrip())
            yield value.strip(), offset, True
            covered = end - 100


def _table_fragment(text):
    numbers = list(re.finditer(r"[-−－]?\d[\d,，]*(?:\.\d+)?", text))
    headings = set(re.findall(r"期初余额|期末余额|账面余额|计提比例|本期变动金额|本期发生额|上期发生额|本期增加|本期减少", text))
    return len(numbers) >= 6 and (len(headings) >= 2 or
        len(numbers) >= 20 and sum(len(match.group()) for match in numbers) > len(text) / 3)


def analyze_notes(document, *, max_findings=300):
    """Inspect all text pages; any bound is disclosed instead of implying coverage."""
    findings, counts = [], {}
    omitted = 0
    for key, label, pattern, question, implication in TOPICS:
        topic = re.compile(pattern)
        observed = substantive = 0
        for page in document.pages:
            if page.status != "text":
                continue
            # Keep line breaks inside a sentence for table fragments; only complete
            # punctuation-delimited statements can receive substantive status.
            for text, offset, truncated in _topic_segments(page.text, topic):
                observed += 1
                match = topic.search(text)
                if match is None:
                    omitted += 1
                    continue
                compact = re.sub(r"\s+", "", text)
                # Absence must apply to the local topic clause. A preceding
                # unrelated “无” cannot negate the next adverse disclosure.
                clauses = re.split(r"[，,\n]", text)
                local = next((c for c in clauses if topic.search(c)), text)
                local_match = topic.search(local)
                before = local[:local_match.start()] if local_match else ""
                after = local[local_match.end():] if local_match else ""
                # Require a denial directly attached to this topic, or a complete
                # answer to it. "无形资产", an unchecked "□不适用", and a table's
                # inapplicable growth rate are not assertions of topic absence.
                checked_absence = bool(_CHECKED_ABSENCE.fullmatch(after))
                absent = bool(_ABSENCE.search(before) or _ABSENCE_ANSWER.fullmatch(after) or checked_absence)
                is_question = "是否" in local
                complete = checked_absence or bool(re.search(r"[。；;！？!?]$", text)) or bool(re.search(r"审计意见(?:类型)?[：:]|[：:](?:是|否|不适用)[。；;]?$", compact))
                local_compact = re.sub(r"\s+", "", local)
                adverse_opinion = bool(re.search(r"审计意见(?:类型)?[：:](?:保留意见|否定意见|无法表示意见)", local_compact))
                risk_match = _RISK.search(local_compact)
                conditional = re.search(r"如果|假如|倘若|假设|应当|可能|拟|(?<!已)将|若", compact)
                hypothetical_risk = bool(risk_match and conditional)
                absence_in_condition = absent and bool(re.match(r"\s*的", after) or re.search(
                    r"如果|假如|倘若|(?:^|[，,；;])(?:假设|若)|可能|拟|(?<!已)将|应当", compact))
                scoped_ambiguity = bool(re.search(r"并非|并不是|不是不|不等于|不意味着|不表示|不认为|不认定|不能认定|尚不能|否认", local_compact))
                # An ambiguous negative fragment is not evidence of absence;
                # when several clauses mention the topic it still requires
                # scope review instead of promoting the whole passage to fact.
                denial_hint = bool(re.search(r"(?:未|无|不适用)[^。；;\n]{0,30}$", before))
                mixed = (absent or denial_hint) and len([c for c in clauses if topic.search(c)]) > 1
                amounts = [{"raw": m.group(), "value": m["value"], "unit": m["unit"], "scope": "仅原句列示，未绑定币种、主体、税前税后或会计期间"} for m in _AMOUNT.finditer(text)]
                if truncated:
                    status, conclusion = "needs_context", "句段超过处理边界，保留原文线索；不能确认附注实质。"
                elif scoped_ambiguity:
                    status, conclusion = "needs_context", "原文含否定观点、双重否定或逻辑范围限定，须结合完整上下文，不自动判断发生或未发生。"
                elif hypothetical_risk or absence_in_condition or conditional and not absent:
                    status, conclusion = "needs_context", "原文为条件、未来可能性或会计政策程序描述，不能据此确认该事项已经发生。"
                elif mixed or (is_question and not absent):
                    status, conclusion = "needs_context", "同句含多个事项或问句缺明确回答，须分别核对适用范围。"
                elif absent and complete:
                    status, conclusion = "reported_absence", "原文明确披露该句所指事项未发生或不适用；该结论不扩展至其他事项。"
                elif (risk_match or adverse_opinion) and complete:
                    status, conclusion = "reported_adverse", "原文含明确不利事项披露；严重程度及估值影响仍需完整附注和量化依据。"
                elif _table_fragment(text):
                    status, conclusion = "needs_context", "附注包含多列金额与表头，保留原表线索及定位；尚未绑定各列含义，不能当作完整事项结论。"
                elif complete and (_ACTION.search(compact) or amounts):
                    status, conclusion = "reported_fact", "原文已形成可引用的事项陈述；列示事实与其经济影响分别判断。"
                else:
                    status, conclusion = "needs_context", "仅取得标题、片段或主题线索，尚不能判定实际发生事项或风险。"
                if status != "needs_context":
                    substantive += 1
                if len(findings) >= max_findings:
                    omitted += 1
                    continue
                quote = VerifiedQuote(document_id=document.id, page=page.number, text=text, start=offset, end=offset+len(text), source_sha256=document.sha256, text_sha256=document.text_sha256)
                verify_quote(quote, {document.id: document})
                findings.append({"id": "note-"+hashlib.sha256(f"{key}:{document.id}:{page.number}:{offset}".encode()).hexdigest()[:20],
                    "topic": key, "topic_label": label, "status": status, "conclusion": conclusion,
                    "reported_statement": text, "quote": quote.model_dump(mode="json"),
                    "reported_amounts": amounts, "conditional_impact": implication,
                    "verification_conditions": [question, "对照完整附注及相关主表；仅凭关键词或单句不确认原因、损失或投资判断。"],
                    "truncated": truncated})
        counts[key] = {"label": label, "observed_segments": observed, "substantive_statements": substantive,
            "status": "reported_statements" if substantive else "clues_only" if observed else "not_located"}
    return {"schema_version": "financial-notes-v1", "rules_sha256": rules_digest(), "source_sha256": document.sha256,
        "findings": findings, "topics": counts, "omitted_segments": omitted,
        "checked_pages": [p.number for p in document.pages if p.status == "text"],
        "unread_pages": [p.number for p in document.pages if p.status != "text"],
        "method_sources": list(METHOD_SOURCES),
        "scope": "确认的是原文如何披露，不是独立审计结论；金额未自动进入计算事实。风险含义以条件表述，未定位不等于没有风险。"}
