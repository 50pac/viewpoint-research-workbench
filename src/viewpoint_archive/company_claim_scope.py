"""Issuer checks for untrusted broker quotations and report titles."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from typing import Literal

Scope = Literal["target", "other", "uncertain"]
MISSING_CONTEXT = "缺少目标公司原文或个股报告标题"

_SECTOR = re.compile(
    r"行业(?:研报|研究|专题|报告|深度|跟踪|点评|策略|周|月|日|季|年|动态|观察|展望|简报|快报|分析|复盘)"
    r"|周报|日报|月报|晨会|早报|晚报|策略报告|板块跟踪|产业链跟踪|重点公司汇总|个股汇总|组合推荐"
)
_MARKET = re.compile(
    r"油价|硫磺|(?:能源|石化|石油)央企|行业(?:整体|盈利|供需|利润|景气|开工|需求|库存|有望)"
    r"|(?:板块|大宗商品)(?:盈利|估值|景气|价格)"
)
_COMPANY_LINK = re.compile(
    r"公司(?:的|将|有望|受益|预计|业务|营业|产品|项目|收入|营收|盈利|净利|归母|销量|毛利|利润|成本|业绩|产能|订单|现金流)"
)
# A named issuer leading a clause has priority over the company assigned
# by the search query. Mask the target before searching for peer issuers.
_PEER = re.compile(
    r"(?:^|[。；;，,:【]|预计|看好|关注|推荐|认为|其中)"
    r"[\u4e00-\u9fffA-Za-z]{2,9}(?:化学|股份|集团|科技|控股|新材|能源|锂业|药业|电气|银行|汽车|有限公司)"
    r"(?=$|[、:】(，,。]|20\d\d|和|与|将|的|或|于|预计|有望|维持|上调|下调|实现|收入|营收|盈利|业绩|归母|净利|产能|项目|改造|装置|扩产|投产|销量|深度|点评|首次)"
)
_TICKER = re.compile(r"(?:\(|股票代码:?|证券代码:?|代码:)([036489]\d{5})(?:\.(?:SZ|SH|BJ))?(?:\)|(?!\d))", re.I)
_MULTI_YEAR = re.compile(r"20\d\d(?:年)?[-—–~至/、](?:20)?\d\d|20\d\dE?.{0,14}20\d\dE?")
_FORECAST = re.compile(r"归母|利润|盈利预测|每股收益|EPS|营收|营业收入", re.I)
_LIST_ONLY = re.compile(r"推荐组合|建议关注|重点关注|受益标的|相关标的|建议配置|关注名单")


def compact_quote(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or "")))


def classify_claim_scope(
    company: str,
    stock_code: str,
    *,
    title: str = "",
    quote_text: str = "",
    subject: str = "",
    cover_text: str = "",
    aliases: Sequence[str] = (),
) -> tuple[Scope, str]:
    """Return the issuer attribution and its reason. Ignore generated paraphrases."""
    names = {re.sub(r"(?:股份有限公司|有限责任公司|有限公司)$", "", compact_quote(n))
             for n in (company, *aliases)}
    names = {n for n in names if len(n) >= 2 and n not in {"目标公司", "公司", "公司整体", "公司未统一"}}
    code = re.search(r"(?<!\d)\d{6}(?!\d)", str(stock_code or ""))
    ticker = code.group() if code else ""
    name_parts = [re.escape(n) for n in sorted(names, key=len, reverse=True)]
    if ticker:
        name_parts.append(rf"(?<![\d.]){ticker}(?!\d)")
    if not name_parts:
        return "uncertain", MISSING_CONTEXT
    target = re.compile("|".join(name_parts), re.I)
    heading = compact_quote(title)
    cover = compact_quote(cover_text[:250])
    text = compact_quote(quote_text)
    subj = compact_quote(subject)
    industry = bool(_SECTOR.search(heading) or _SECTOR.search(cover[:100]))
    explicit = target.search(text)
    other_code = ticker and any(t != ticker for t in _TICKER.findall(text))
    other_subject = _PEER.search(target.sub("#", subj))
    other_issuer = _PEER.search(target.sub("#", text))
    if other_subject or other_code or other_issuer:
        if explicit and not other_subject:
            return "uncertain", "同一引文涉及多个主体，需拆分核实"
        return "other", "引文或指标主体指向其他公司"
    if explicit:
        if _LIST_ONLY.search(text) and not re.search(r"营收|盈利|利润|订单|产能|销量|毛利|现金流|投产|业绩", text):
            return "uncertain", "标的名单不能替代公司判断"
        if re.search(r"[、与及]$", text[:explicit.start()]) or text[explicit.end():].startswith("、"):
            return "uncertain", "并列主体的指标归属待核"
        return "target", "原文明确提及目标公司或证券代码"
    if _MARKET.search(text) and not _COMPANY_LINK.search(text):
        return "other", "行业或商品判断未说明对公司的影响"
    if industry:
        return "uncertain", "行业研报原文未指明目标公司"
    if ticker and any(t != ticker for t in _TICKER.findall(heading)):
        return "other", "研报标题的证券代码与目标不符"
    if _PEER.search(target.sub("#", heading)):
        return "other", "研报标题指向其他公司"
    if target.search(heading) or target.search(cover[:120]):
        return "target", "个股报告标题或封面明确指向目标公司"
    if _MULTI_YEAR.search(text) and _FORECAST.search(text):
        return "uncertain", "跨年度预测缺少可核实的公司归属"
    return "uncertain", MISSING_CONTEXT
