"""Strict same-page current-report context for an omitted non-interest period.

The claim's period never supplies a year. Source ticker, a current report title,
and its disclosure event must agree before a sentence saying ``报告期`` can
inherit that period. Historical/forecast prose and a different body section do
not inherit it. Every anchor keeps its complete immutable source quotation.
"""
from __future__ import annotations

import re
from datetime import date

from .domain import VerifiedQuote, verify_quote

POLICY = "same-page-current-report-period-v1"
MAX_CONTEXT_CHARACTERS = 1600
_TAGS = {"半年度报告": "H1", "中期报告": "H1", "半年度": "H1", "半年报": "H1", "中报": "H1",
         "年度报告": "FY", "年报": "FY", "第一季度报告": "Q1", "一季报": "Q1",
         "第三季度报告": "9M", "三季报": "9M"}
_TITLE_TAGS = "|".join(map(re.escape, sorted(_TAGS, key=len, reverse=True)))
_END = re.compile(r"[。！？!?]")
_FORECAST = re.compile(r"预计|预测|预估|预期|估计|有望|未来|假设|情景|拟|目标|不低于|不超过|将实现|将达到")
_HISTORICAL = re.compile(r"去年|上年|往年|此前|历史|前期|上期|回顾|当时|上一报告期|同期曾")
_PEER = re.compile(r"同业|同行|可比公司|行业平均|银行业|其他银行|另一公司|对标")


def _compact(text):
    return re.sub(r"\s+", "", text)


def _quote(document, page, start, end):
    return verify_quote(VerifiedQuote(document_id=document.id, page=page.number,
        text=page.text[start:end], start=start, end=end, source_sha256=document.sha256,
        text_sha256=document.text_sha256), {document.id: document}).model_dump(mode="json")


def _compact_quote(document, page, match, positions):
    return _quote(document, page, positions[match.start()], positions[match.end() - 1] + 1)


def _issuer_witnesses(document):
    """Names need original identity text; aliases need an explicit definition."""
    name = _compact(document.meta.company)
    names, code_quotes, issuer_quote = {name}, {}, None
    alias_quotes = {}
    for page in document.pages[:5]:
        if page.status != "text":
            continue
        positions = [i for i, char in enumerate(page.text) if not char.isspace()]
        compact = "".join(page.text[i] for i in positions)
        found = re.search(re.escape(name), compact)
        if found and issuer_quote is None:
            issuer_quote = _compact_quote(document, page, found, positions)
        for match in re.finditer(r"(?:法定中文名称|公司中文名称|中文全称)[：:]?([^（(]{2,60})"
            r"[（(](?:简称|中文简称)[：:]?([^）)]{2,30})[）)]", compact):
            if name in {match[1], match[2]}:
                names.update((match[1], match[2]))
                alias = _compact_quote(document, page, match, positions)
                alias_quotes[match[1]] = alias
                alias_quotes[match[2]] = alias
        for match in re.finditer(r"(?:证券|股票)\s*代码\s*[：:]?\s*(\d{6})(?!\d)", page.text):
            code_quotes.setdefault(match[1], _quote(document, page, match.start(), match.end()))
    if issuer_quote is None or len(code_quotes) != 1:
        return None
    code, code_quote = next(iter(code_quotes.items()))
    return names, code, issuer_quote, code_quote, alias_quotes


def bind_current_report_period(quote, raw_metric, ledger, documents):
    """Return source-derived period proof, or keep the original pending state."""
    if raw_metric not in {"非利息净收入", "非利息净收入总额"}:
        return None
    report = documents.get(quote.get("document_id"))
    if report is None or report.meta.kind != "report":
        return None
    try:
        verify_quote(VerifiedQuote.model_validate(quote), documents)
    except (ValueError, KeyError, TypeError):
        return None
    page = next((page for page in report.pages if page.number == quote["page"]), None)
    if page is None or page.status != "text":
        return None
    occurrences = [match.start() for match in re.finditer(re.escape(raw_metric), quote["text"])]
    if len(occurrences) != 1:
        return None
    metric_start = quote["start"] + occurrences[0]
    before = list(_END.finditer(page.text, 0, metric_start))
    sentence_start = before[-1].end() if before else 0
    ending = _END.search(page.text, metric_start)
    if ending is None:
        return None
    sentence_end = ending.end()
    sentence = page.text[sentence_start:sentence_end]
    antecedent = page.text[sentence_start:metric_start]
    # A semicolon can continue the very same current-period sentence. A full
    # stop, a second reference, or a time/issuer switch cannot supply its year.
    if (len(re.findall(r"报告期(?!末)", antecedent)) != 1 or len(sentence) > 600
            or re.search(r"\n\s*\n|\r\s*\r", sentence)
            or _FORECAST.search(sentence) or _HISTORICAL.search(sentence) or _PEER.search(sentence)
            or re.search(r"20\d{2}|去年|本年|本季|上半年|前三季度|Q[1-4]|H[12]", sentence, re.I)):
        return None
    financial_ids = {fact.get("document_id") for fact in ledger.get("facts", [])
        if fact.get("key", {}).get("metric") == "noninterest_net_income"
        and fact.get("key", {}).get("company") == report.meta.company
        and fact.get("income_component_proof") and report.id in fact.get("available_before", [])}
    if len(financial_ids) != 1:
        return None
    financial = documents.get(next(iter(financial_ids)))
    if financial is None or financial.meta.kind != "disclosure" or financial.meta.company != report.meta.company:
        return None
    issuer = _issuer_witnesses(financial)
    if issuer is None:
        return None
    names, code, financial_issuer_quote, financial_code_quote, aliases = issuer
    reference = re.search(r"报告期(?!末)", antecedent)
    subject = _compact(antecedent[:reference.start()])
    if subject not in {"", "本集团", "公司", "本公司", *names}:
        return None
    if re.search(r"分行|分公司|子公司|附属|联营|合营|合资|理财|保险|证券|基金|香港|境内|境外|分部", sentence):
        return None
    bounded_start = max(0, sentence_start - MAX_CONTEXT_CHARACTERS)
    window = page.text[bounded_start:sentence_start]
    positions = [bounded_start + i for i, char in enumerate(window) if not char.isspace()]
    compact = "".join(page.text[i] for i in positions)
    candidates = []
    for name in sorted(names, key=len, reverse=True):
        # A source name attached to the source security code is mandatory.
        # Neither source metadata nor a model's company field supplies it.
        stock = list(re.finditer(re.escape(name) + r"[（(]" + re.escape(code) + r"[）)]", compact))
        if len(stock) != 1:
            continue
        titles = list(re.finditer(re.escape(name) + r"(20\d{2})年(" + _TITLE_TAGS +
            r")(?:业绩)?(?:点评|解读)[：:]", compact))
        events = list(re.finditer(r"事件[：:]" + re.escape(name) +
            r"(?:于(?:(?P<event_year>20\d{2})年)?(?P<event_month>\d{1,2})月(?P<event_day>\d{1,2})日)?(?:披露|发布|公布)"
            r"(?P<report_year>20\d{2})年(?P<report_tag>" + _TITLE_TAGS + r")[：:]", compact))
        if len(titles) != 1 or len(events) != 1:
            continue
        title, event = titles[0], events[0]
        period = title[1] + _TAGS[title[2]]
        if (period != event["report_year"] + _TAGS[event["report_tag"]] or not stock[0].end() <= title.start() < event.start()
                or _FORECAST.search(title[0]) or _FORECAST.search(event[0])):
            continue
        if event["event_month"]:
            # A date may reject a binding, never supply its reporting period.
            report_year = int(event["report_year"])
            period_end = {"H1": (6, 30), "FY": (12, 31), "Q1": (3, 31), "9M": (9, 30)}[period[4:]]
            earliest = date(report_year, *period_end)
            years = ([int(event["event_year"])] if event["event_year"] else
                     range(report_year, report.meta.published_at.year + 1))
            possible_dates = []
            for year in years:
                try:
                    disclosed_at = date(year, int(event["event_month"]), int(event["event_day"]))
                except ValueError:
                    continue
                if earliest <= disclosed_at <= report.meta.published_at:
                    possible_dates.append(disclosed_at)
            if len(possible_dates) != 1:
                continue
        body = compact[event.end():]
        # A named different bank/company ends issuer inheritance even without
        # a year or a generic word such as "peer". Source-defined aliases only.
        issuer_text = body + _compact(sentence)
        for known_name in sorted(names, key=len, reverse=True):
            issuer_text = issuer_text.replace(known_name, "公司")
        if re.search(r"银行|股份有限公司|集团有限公司", issuer_text):
            continue
        # Do not choose the nearest year from an unrelated section. All named
        # intervals in this bounded body must be the one current event, and
        # research-history/forecast/peer headings end that commentary block.
        if (re.search(r"20\d{2}|相关研究|历史回顾|盈利预测|投资建议|风险提示|同业对比|同行比较|"
                      r"(?:^|[。；])\d+[.、](?:历史|预测|同业)", body)
                or re.search(r"事件[：:]|上期|历史|此前|往年|去年|上一报告期|回顾", body)
                or _FORECAST.search(body) or _PEER.search(body)):
            continue
        # A report cannot inherit a financial year absent from the available
        # same-issuer source row. The claim period is compared by the caller.
        if not any(fact.get("document_id") == financial.id and fact.get("key", {}).get("period") == period
                   for fact in ledger.get("facts", [])):
            continue
        candidates.append({"period": period, "method": "same_page_current_report_event_and_title",
            "policy": POLICY, "quote": _quote(report, page, sentence_start, sentence_end),
            "title_quote": _compact_quote(report, page, title, positions),
            "event_quote": _compact_quote(report, page, event, positions),
            "report_issuer_code_quote": _compact_quote(report, page, stock[0], positions),
            "financial_issuer_quote": financial_issuer_quote, "financial_code_quote": financial_code_quote,
            "legal_alias_quote": aliases.get(name),
            "source_coordinates": {"physical_page": page.number, "start_offset": sentence_start,
                "end_offset": sentence_end, "unit": "character_offsets_in_frozen_page"},
            "forecast_context": False,
            "scope": "仅从同页当前报告主标题、披露事件和同句报告期绑定期间；不认证该句其他指标、预测、经营原因或整篇研报。"})
    return candidates[0] if len(candidates) == 1 else None
