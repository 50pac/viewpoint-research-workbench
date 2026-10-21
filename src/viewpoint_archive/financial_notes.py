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
    ("shareholder_return", "股东回报与分红回购进展", r"分\s*红|现金\s*红利|利润\s*分配(?:预案|方案|政策)|派息|股份\s*回购|股票\s*回购|回购\s*(?:公司)?\s*股份|回购的股份|回购并注销|拟回购金额|已回购数量|注销[^。；;]{0,15}(?:股|手续)|股东回报", "分别核对方案、审议、实际派发或回购及注销阶段，保留每股/每十股、含税和总额口径，不把拟实施视为已完成。", "若分红或回购实际执行，可能影响可用现金与股本；预案及公司披露不等于支付、成交或注销已经独立核实。"),
    ("operating_explanation", "主营经营变化及费用成因", r"主营业务|营业收入|营业成本|销量|销售价格|售价|主要产品|销售费用|管理费用|财务费用|研发费用|生产成本|单位成本|装置[^。；;]{0,25}改造|毛利(?:增加|减少|下降|增长)|汇兑(?:收益|损失)|成本分析其他情况说明", "将公司披露的量价、业务结构、成本及费用解释与相应期间主表和分部资料核对，原因归属与数值变化分别验证。", "若公司解释与同期间财务和经营证据一致，可继续量化其贡献；原句不能独立证实因果、持续性或未来盈利。"),
)
_ABSENCE = re.compile(r"(?:未发生|未出现|不存在|不涉及|无|未发现|未计提|未实施|未出具|未发表|无需计提)(?:任何|重大|重要|新的|相关|对应|上述|该等|此类|本期|本年|的|\s)*$")
_ABSENCE_ANSWER = re.compile(r"^\s*(?:情况|事项)?\s*[：:]?\s*(?:无|否|未发生|不适用|不存在)\s*[。；;]?\s*$")
_CHECKED_ABSENCE = re.compile(r"^\s*[：:]?\s*(?:[□☐]\s*适用\s*)?[√✓☑]\s*不适用\s*(?:[□☐]\s*适用\s*)?[。；;]?\s*$")
_RISK = re.compile(r"(?:存在|出现|发生|导致|形成|涉及|面临|出具|发表|被出具|已发生)[^。；;]{0,45}(?:重大不确定性|非无保留意见|(?<!无)保留意见|否定意见|无法表示意见|债务逾期|违约|重大缺陷|重大损失)|(?:重大不确定性|债务逾期|违约)[^。；;]{0,20}(?:存在|发生|增加|上升)")
_ACTION = re.compile(r"(?:本期|本年|本公司|公司|报告期|期末|集团|审计师|会计师)[^。；;]{0,80}(?:发生|计提|转回|变更|采用|追溯|确认|出具|发表|受限|披露|为|金额|余额|共计|合计)|(?:审计意见类型|审计意见)[：:]|标准无保留意见")
_AMOUNT = re.compile(r"(?P<value>[-−－]?\d[\d,，]*(?:\.\d+)?)\s*(?P<unit>亿元|百万元|万元|千元|亿股|万股|元|股|%|％)")
_IMPORTANT_TOPICS = {"shareholder_return", "operating_explanation"}
_NARRATIVE_START = re.compile(r"报告期内|本报告期|(?:本公司|公司)(?=实施了|已|累计|拟|主要|部分|本期)|根据董事会的提议|以实施权益分派|以公司(?:现有|总股本)|(?:营业收入|营业成本|销售费用|管理费用|财务费用|研发费用)变动原因说明|成本分析其他情况说明|(?:半年度拟定的)?利润分配(?:或|及)?(?:资本公积金转增)?(?:股本)?(?:预案|方案)(?:的相关情况说明)?")
_REPORT_HEADER = re.compile(r"^[^。；;]{0,100}?(?:半年度报告|年度报告|第一季度报告|第三季度报告)(?:\s+|$)")
_HYPOTHETICAL = re.compile(r"如果|假如|倘若|假设|一旦|应当|(?:^|[，,])若")
_RETURN_POLICY = re.compile(r"公司章程|分红政策|利润分配政策|股东回报规划|回购规则|一般规定|原则上|应当")
_PROPOSAL = re.compile(r"拟|预案|议案|提议|提案|尚需[^。；;]{0,15}审议|待[^。；;]{0,15}批准|计划(?:派发|回购|注销|现金分红)")
_RETURN_EXECUTION = re.compile(r"(?:已|已经)(?:累计|实际)?(?:完成|实施)?(?:本次|本期|本年度)?(?:现金分红|派发|派息|股份回购|股票回购|回购|注销)|已办理完毕注销|(?:回购|分红|派发|注销)(?:工作|事项|方案|股份|手续)?(?:已完成|已实施完成|实施完毕|实施完成|已办理完毕)|实施了(?:现金分红|利润分配|回购股份)(?:方案)?|累计(?:已)?(?:回购|现金分红|派发)|实际(?:回购|派发|支付)|共计回购")
_RETURN_COMPLETED = re.compile(r"已办理完毕注销手续|(?:已|已经)完成(?:本次|本期)?(?:股份回购|股票回购|回购|现金分红|注销)|(?:回购|分红|派发|注销)(?:方案|工作|事项|股份|手续)?(?:已(?:实施)?完成|实施完毕|实施完成)|(?:回购股份|现金红利|分红|注销)[^。；;]{0,12}(?:全部完成|全部实施完毕)")
_CONCRETE_RETURN = re.compile(r"每\d+(?:\.\d+)?股[^。；;]{0,35}\d+(?:\.\d+)?元|(?:派发|分红|派息|回购|注销|红利)[^。；;]{0,40}\d[\d,.，]*(?:亿元|万元|元|万股|亿股|股)")
_BUSINESS_CHANGE = re.compile(r"主要(?:系|是|原因)|原因(?:为|是|说明)|由于|因为|导致|所致|受[^。；;]{0,55}影响|同比[^。；;]{0,25}(?:增加|增长|下降|减少)|(?:销量|销售价格|售价)[^。；;]{0,35}(?:增加|增长|下降|减少)|(?:成本|盈利能力|毛利)[^。；;]{0,20}(?:降低|改善|提升|增加|减少|下降|增长)|未发生重大变动")
_BUSINESS_POLICY = re.compile(r"会计政策|会计处理|按照[^。；;]{0,25}准则|确认条件|计量方法|应计入|予以[^。；;]{0,15}确认")
_GENERIC_ACCOUNTING_POLICY = re.compile(r"重要(?:的)?会计政策(?:及|和|与)会计估计提示|本(?:集团|公司)(?:根据|按照|结合)[^。；;]{0,70}(?:确定|制定)[^。；;]{0,35}(?:会计政策|会计估计)|(?:会计处理|计量方法|确认条件|确定依据)[^。；;]{0,50}(?:如下|包括|是指|按照|根据|采用|确定)|(?:减值准备|存货跌价|信用减值)[^。；;]{0,30}(?:计提方法|确定依据)|(?:本公司|本集团)[^。；;]{0,45}(?:按照|根据)[^。；;]{0,40}(?:确认收入|计量损失准备|计提减值准备|确认和计量)")
_ACTUAL_ACCOUNTING_EVENT = re.compile(r"(?:本期|本年|报告期内|本年度)[^。；;]{0,45}(?:计提|转回|确认了|发生了|实际发生|变更|追溯|重述)[^。；;]{0,45}\d|(?:本期|本年|报告期内|本年度)[^。；;]{0,30}(?:会计政策|会计估计)(?:变更|调整)|(?:会计政策|会计估计)(?:变更|调整)[^。；;]{0,35}(?:本期|本年|报告期)|变动原因说明|(?:自|从)20\d{2}年[^。；;]{0,15}起[^。；;]{0,45}(?:变更|首次执行|开始执行|采用新)")


def rules_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _topic_segments(text, topic, *, important=False):
    for segment in re.finditer(r"[^。；;！？!?]+[。；;！？!?]?", text):
        raw = segment.group()
        base = segment.start()
        if important and (header := _REPORT_HEADER.match(raw)):
            base += header.end()
            raw = raw[header.end():]
        if not topic.search(raw):
            continue
        # A table may precede a complete narrative statement on the same page
        # without sentence punctuation. Extract a whole narrative paragraph,
        # never a numeric row or a clipped topic-centered table window.
        if important and not _HYPOTHETICAL.search(re.sub(r"\s+", "", raw)) and (_table_fragment(raw) or len(raw.strip()) > 1200):
            starts = []
            for match in _NARRATIVE_START.finditer(raw):
                if starts and re.fullmatch(r"(?:报告期内|本报告期|本期)\s*[，,]?\s*", raw[starts[-1]:match.start()]):
                    continue
                starts.append(match.start())
            extracted = []
            for index, start in enumerate(starts):
                end = starts[index + 1] if index + 1 < len(starts) else len(raw)
                # Keep the immediately preceding plan heading with a dividend
                # sentence; omitting it would remove the proposal qualifier.
                if index and raw[start:].startswith(("以实施权益分派", "以公司")):
                    prior = starts[index - 1]
                    if re.search(r"预案|方案", raw[prior:start]):
                        start = prior
                candidate = raw[start:end]
                if (topic.search(candidate) and len(candidate.strip()) <= 1200
                        and not _table_fragment(candidate)
                        and re.search(r"[。；;！？!?]$", candidate.strip())):
                    extracted.append((candidate.strip(), base + start + len(candidate) - len(candidate.lstrip()), False))
            if extracted:
                yield from extracted
                continue
        if len(raw.strip()) <= 1200:
            value = raw.strip()
            yield value, base + len(raw) - len(raw.lstrip()), False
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
            offset = base + start + len(value) - len(value.lstrip())
            yield value.strip(), offset, True
            covered = end - 100


def _table_fragment(text):
    numbers = list(re.finditer(r"[-−－]?\d[\d,，]*(?:\.\d+)?", text))
    headings = set(re.findall(r"期初余额|期末余额|账面余额|计提比例|本期变动金额|本期发生额|上期发生额|本期增加|本期减少|项目名称|主要原因|变动比例|本期期末数|上年期末数|上期期末|本期金额|上年同期金额|实际担保金额|担保起始日|担保到期日", text))
    explicit_layout = bool(re.search(r"单位[：:]|是否分配或转增|拟回购金额|已回购数量|每\s*10\s*股送红股数", text))
    return (len(numbers) >= 3 and "项目名称" in headings and bool({"主要原因", "变动比例"} & headings)
        or len(numbers) >= 6 and (len(headings) >= 2 or explicit_layout or
            len(numbers) >= 20 and sum(len(match.group()) for match in numbers) > len(text) / 3))


def _important_disclosure(key, text, *, complete, truncated, ambiguous, absent):
    """Classify the issuer's explicit wording, never its independently proven truth."""
    if key not in _IMPORTANT_TOPICS:
        return {}, None
    compact = re.sub(r"\s+", "", text)
    kinds = []
    if key == "shareholder_return":
        if re.search(r"分红|红利|派息|利润分配", compact):
            kinds.append("dividend")
        if "回购" in compact:
            kinds.append("share_repurchase")
        if "注销" in compact:
            kinds.append("share_cancellation")
    else:
        kinds.append("expense_driver" if re.search(r"(?:销售|管理|财务|研发)费用", compact) else "operating_driver")
    metadata = {"disclosure_kind": kinds[0] if kinds else "shareholder_return",
                "disclosure_kinds": kinds, "modality": "unclear", "implementation_status": "not_stated",
                "independently_verified": False}
    if truncated or ambiguous or absent or not complete or _table_fragment(text):
        return metadata, None
    if key == "shareholder_return":
        proposal, executed = bool(_PROPOSAL.search(compact)), bool(_RETURN_EXECUTION.search(compact))
        concrete = bool(_CONCRETE_RETURN.search(compact))
        metadata["approval_disclosed"] = bool(re.search(r"审议通过|决议通过|股东大会通过", compact))
        if _HYPOTHETICAL.search(compact):
            metadata["modality"] = "policy"
            return metadata, ("needs_context", "原文为条件或分配规则，不能当作本期具体分红、回购或注销已经发生。")
        if _RETURN_POLICY.search(compact) and not (concrete and (proposal or executed)):
            metadata["modality"] = "policy"
            return metadata, ("needs_context", "原文为股东回报政策或一般规则，未据此确认本期具体方案或实施结果。")
        if concrete and proposal:
            metadata["modality"] = "proposal"
            return metadata, ("reported_fact", "公司披露了分红、回购或注销的方案或预案；保留“拟”等限定词，尚不能视为已派发、回购或注销。")
        if concrete and executed:
            metadata["modality"] = "implemented"
            metadata["implementation_status"] = "completed" if _RETURN_COMPLETED.search(compact) else "in_progress"
            return metadata, ("reported_fact", "公司披露了已执行的分红、回购或注销进展；仅确认原文如此披露，支付、成交及登记结果尚非独立核实。")
        return metadata, ("needs_context", "原文涉及股东回报，但缺少可区分方案与实施的完整陈述；保留线索，不推断已经完成。")
    if (_HYPOTHETICAL.search(compact) or _BUSINESS_POLICY.search(compact)
            or re.search(r"预计|有望|未来|拟|将(?:于|会|增加|减少|实施|开展|完成)", compact)):
        metadata["modality"] = "policy"
        return metadata, ("needs_context", "原文为政策、假设或未来判断，未据此确认当期经营原因。")
    if (_BUSINESS_CHANGE.search(compact)
            and re.search(r"(?<!上市)公司(?!股东|治理|董事|所属|报告)|本集团|报告期内(?!公司所属行业|公司新增重要非主营业务|公司经营情况的重大变化)|本期(?!公司业务类型)|本年|变动原因说明", compact)
            and not re.search(r"全行业|行业整体|行业实现|全社会|国家统计局|统计数据显示", compact)):
        metadata["modality"] = "management_explanation"
        return metadata, ("reported_fact", "公司披露了主营经营变化或费用变动原因；原因归属于公司解释，尚未独立验证因果及各因素贡献。")
    return metadata, ("needs_context", "仅取得业务或费用主题，缺少当期变化及其解释的完整陈述，不自动生成经营结论。")


def analyze_notes(document, *, max_findings=300):
    """Inspect all text pages; any bound is disclosed instead of implying coverage."""
    if isinstance(max_findings, bool) or not isinstance(max_findings, int) or max_findings < 0:
        raise ValueError("max_findings must be a nonnegative integer")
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
            for text, offset, truncated in _topic_segments(page.text, topic, important=key in _IMPORTANT_TOPICS):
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
                disclosure, disclosure_result = _important_disclosure(key, text, complete=complete, truncated=truncated,
                    ambiguous=scoped_ambiguity or mixed or is_question and not absent, absent=absent)
                if truncated:
                    status, conclusion = "needs_context", "句段超过处理边界，保留原文线索；不能确认附注实质。"
                elif scoped_ambiguity:
                    status, conclusion = "needs_context", "原文含否定观点、双重否定或逻辑范围限定，须结合完整上下文，不自动判断发生或未发生。"
                elif disclosure_result is not None and not mixed and not (is_question and not absent):
                    status, conclusion = disclosure_result
                elif hypothetical_risk or absence_in_condition or conditional and not absent:
                    status, conclusion = "needs_context", "原文为条件、未来可能性或会计政策程序描述，不能据此确认该事项已经发生。"
                elif mixed or (is_question and not absent):
                    status, conclusion = "needs_context", "同句含多个事项或问句缺明确回答，须分别核对适用范围。"
                elif absent and complete:
                    status, conclusion = "reported_absence", "原文明确披露该句所指事项未发生或不适用；该结论不扩展至其他事项。"
                elif (risk_match or adverse_opinion) and complete:
                    status, conclusion = "reported_adverse", "原文含明确不利事项披露；严重程度及估值影响仍需完整附注和量化依据。"
                elif _GENERIC_ACCOUNTING_POLICY.search(compact) and not _ACTUAL_ACCOUNTING_EVENT.search(compact):
                    status, conclusion = "needs_context", "原文介绍会计政策、定义、确定依据或处理方法；不据此确认本期实际变更、计提或损失已经发生。"
                elif _table_fragment(text):
                    status, conclusion = "needs_context", "附注包含多列金额与表头，保留原表线索及定位；尚未绑定各列含义，不能当作完整事项结论。"
                elif complete and (_ACTION.search(compact) or amounts):
                    status, conclusion = "reported_fact", "原文已形成可引用的事项陈述；列示事实与其经济影响分别判断。"
                else:
                    status, conclusion = "needs_context", "仅取得标题、片段或主题线索，尚不能判定实际发生事项或风险。"
                if status != "needs_context":
                    substantive += 1
                quote = VerifiedQuote(document_id=document.id, page=page.number, text=text, start=offset, end=offset+len(text), source_sha256=document.sha256, text_sha256=document.text_sha256)
                verify_quote(quote, {document.id: document})
                findings.append({"id": "note-"+hashlib.sha256(f"{key}:{document.id}:{page.number}:{offset}".encode()).hexdigest()[:20],
                    "topic": key, "topic_label": label, "status": status, "conclusion": conclusion,
                    "reported_statement": text, "quote": quote.model_dump(mode="json"),
                    "reported_amounts": amounts, "conditional_impact": implication,
                    "verification_conditions": [question, "对照完整附注及相关主表；仅凭关键词或单句不确认原因、损失或投资判断。"],
                    "truncated": truncated, **disclosure})
        counts[key] = {"label": label, "observed_segments": observed, "substantive_statements": substantive,
            "status": "reported_statements" if substantive else "clues_only" if observed else "not_located"}
    # Scan every page/topic before applying the display bound. Adverse matters
    # and explicit shareholder/operating disclosures must not lose their slot to
    # hundreds of earlier accounting-policy keyword hits. Keep source order.
    generated_counts = {key: sum(row["topic"] == key for row in findings) for key in counts}
    if len(findings) > max_findings:
        def priority(item):
            if item[1]["status"] == "reported_adverse":
                return 0, item[0]
            if item[1]["topic"] in _IMPORTANT_TOPICS and item[1]["status"] == "reported_fact":
                return 1, item[0]
            return 2, item[0]
        retained = sorted(sorted(enumerate(findings), key=priority)[:max_findings])
        omitted += len(findings) - len(retained)
        findings = [row for _, row in retained]
    for key, value in counts.items():
        value["retained_findings"] = sum(row["topic"] == key for row in findings)
        value["omitted_findings"] = generated_counts[key] - value["retained_findings"]
    return {"schema_version": "financial-notes-v1", "rules_sha256": rules_digest(), "source_sha256": document.sha256,
        "findings": findings, "topics": counts, "omitted_segments": omitted,
        "checked_pages": [p.number for p in document.pages if p.status == "text"],
        "unread_pages": [p.number for p in document.pages if p.status != "text"],
        "method_sources": list(METHOD_SOURCES),
        "scope": "确认的是原文如何披露，不是独立审计结论；金额未自动进入计算事实。风险含义以条件表述，未定位不等于没有风险。"}
