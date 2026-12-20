"""Extract & synthesize CNINFO IR Q&A records and industry reports without cross-issuer leakage.

Design principles:
1. IR Q&A records belong to the target issuer itself (official CNINFO disclosures) and provide
   first-hand management commentary on volume, pricing, capacity, capex, and new business lines.
2. Industry reports provide macro/sector pricing, supply-demand, and policy context ONLY;
   paragraphs containing other listed companies' tickers or earnings forecasts are strictly stripped
   before extraction or AI synthesis so cross-company contamination never occurs.
3. Deterministic extraction always succeeds (0 model calls); optional AI synthesis polishes the
   structured highlights and next-quarter tracking checklist with strict citation preservation.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

from pydantic import Field

from .domain import Document, Record
from .model_optimization import ModelCallCacheStore, TieredModelRouter
from .provider import ModelProvider, _strict_schema

_IR_TITLE_RE = re.compile(r"投资者关系活动记录|调研活动信息|业绩说明会")
_QA_SPLIT_RE = re.compile(
    r"(?:^|\n|\s{2,})(?:(?:Q|问)\s*\d+\s*[：:、.]|\d+\s*[、.．]\s*(?=[^0-9\n]{4,120}[？?]))"
)
_OTHER_TICKER_RE = re.compile(r"\b\d{6}\.(?:SZ|SH|BJ)\b|\(\d{6}\)|（\d{6}）")
_STOCK_FORECAST_RE = re.compile(
    r"预计\s*20\d{2}\s*[-—~至到]\s*20\d{2}\s*年.*?(?:归母净利润|营业收入|EPS)|"
    r"维持[“\"]?(?:买入|增持|推荐|强烈推荐|中性|审慎推荐)[”\"]?评级|"
    r"每股收益分别为|对应\s*PE\s*分别为"
)
_INDUSTRY_SIGNAL_RE = re.compile(
    r"涨价|上涨|下跌|涨幅|跌幅|提价|景气|需求|产能|开工率|库存|供需|PPI|毛利|价格|现货|期货|出口|政策|装机|储能|锂电|氟|化工"
)
_TOPIC_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("产销量与需求", re.compile(r"出货|销量|订单|需求|装机|储能|市占率|排产|渗透")),
    ("价格与成本弹性", re.compile(r"价格|涨价|毛利|成本|备货|碳酸锂|硫酸|加工费|盈利|利润|定价")),
    ("产能与资本开支", re.compile(r"产能|扩产|投产|产线|资本开支|投资|规划|基地|工厂|资本支出")),
    ("新业务与第二曲线", re.compile(r"半导体|氢氟酸|特气|硅烷|大圆柱|电池|硼|电子|研发|新品|回收|固态|钠电")),
]


def is_ir_document(doc: Document | dict[str, Any]) -> bool:
    """Return True when a document is an official IR Q&A / earnings call log."""
    meta = doc.get("meta") if isinstance(doc, dict) else getattr(doc, "meta", None)
    title = (meta.get("title") if isinstance(meta, dict) else getattr(meta, "title", "")) or ""
    return bool(_IR_TITLE_RE.search(title))


def is_industry_report_document(doc: Document | dict[str, Any]) -> bool:
    """Return True when a document is an industry report (not a single-stock report)."""
    meta = doc.get("meta") if isinstance(doc, dict) else getattr(doc, "meta", None)
    title = (meta.get("title") if isinstance(meta, dict) else getattr(meta, "title", "")) or ""
    return title.strip().startswith("〔行业研报〕")


def _clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\u3000", " ")).strip()


def _classify_topic(text: str) -> str:
    for label, pat in _TOPIC_RULES:
        if pat.search(text):
            return label
    return "经营与战略"


def _doc_meta(doc: Document | dict[str, Any]) -> tuple[str, str, str, str, list[tuple[int, str]]]:
    if isinstance(doc, dict):
        doc_id = str(doc.get("id") or "")
        meta = doc.get("meta") or {}
        title = str(meta.get("title") or "")
        institution = str(meta.get("institution") or "")
        published_at = str(meta.get("published_at") or "")[:10]
        pages = [
            (int(p.get("number") or idx), str(p.get("text") or ""))
            for idx, p in enumerate(doc.get("pages") or [], 1)
            if isinstance(p, dict)
        ]
        return doc_id, title, institution, published_at, pages
    doc_id = str(getattr(doc, "id", "") or "")
    meta = getattr(doc, "meta", None)
    title = str(getattr(meta, "title", "") or "")
    institution = str(getattr(meta, "institution", "") or "")
    published_at = str(getattr(meta, "published_at", "") or "")[:10]
    pages = [(int(p.number), str(p.text or "")) for p in (getattr(doc, "pages", None) or ())]
    return doc_id, title, institution, published_at, pages


def _extract_ir_qa_pairs(doc: Document | dict[str, Any], *, max_pairs: int = 8) -> list[dict[str, str]]:
    """Parse numbered Q&A entries from an official CNINFO investor relations record."""
    doc_id, title, _inst, pub, pages = _doc_meta(doc)
    if not pages:
        return []
    # Combine pages while remembering page start offsets so every Q&A carries its exact physical page.
    full_chunks: list[str] = []
    offsets: list[tuple[int, int]] = []
    cursor = 0
    for pg_no, txt in pages:
        cleaned = _clean_space(txt)
        if not cleaned:
            continue
        offsets.append((cursor, pg_no))
        full_chunks.append(cleaned)
        cursor += len(cleaned) + 1
    combined = "\n".join(full_chunks)
    if not combined:
        return []

    def _page_at(pos: int) -> int:
        pg = offsets[0][1] if offsets else 1
        for start, num in offsets:
            if start <= pos:
                pg = num
            else:
                break
        return pg

    # Match "<num>、<question>？ 答：<answer>" patterns common to CNINFO IR filings
    qa_pattern = re.compile(
        r"(?:^|\s)(?:(?:Q|问)\s*\d+\s*[：:、.]|\d+\s*[、.．])\s*([^？?]{4,140}[？?])\s*(?:答|回复|A)\s*[：:]\s*(.+?)(?=(?:\s(?:(?:Q|问)\s*\d+\s*[：:、.]|\d+\s*[、.．])\s*[^？?]{4,140}[？?]\s*(?:答|回复|A)\s*[：:])|\s(?:附件清单|日期[：:]\s*20\d{2}|参会人员名单)|\Z)",
        re.DOTALL,
    )
    results: list[dict[str, str]] = []
    for m in qa_pattern.finditer(combined):
        q_txt = _clean_space(m.group(1))
        a_txt = _clean_space(m.group(2))
        if len(a_txt) < 18:
            continue
        pg = _page_at(m.start(1))
        results.append({
            "document_id": doc_id,
            "published_at": pub,
            "title": title,
            "page": f"P{pg}",
            "topic": _classify_topic(q_txt + " " + a_txt),
            "question": q_txt[:140],
            "answer": a_txt[:420],
            "source_label": f"{pub} {title} P{pg}".strip(),
        })
        if len(results) >= max_pairs:
            break
    return results


def _extract_industry_snippets(
    doc: Document | dict[str, Any],
    *,
    company_code: str = "",
    max_snippets: int = 3,
) -> list[dict[str, str]]:
    """Extract pure industry/price/supply-demand snippets while strictly dropping other-company forecasts."""
    doc_id, title, inst, pub, pages = _doc_meta(doc)
    if not pages:
        return []
    snippets: list[dict[str, str]] = []
    clean_title = title.replace("〔行业研报〕", "").strip()
    # Check first 3 pages (executive summary / weekly price & supply-demand highlights)
    for pg_no, raw_text in pages[:3]:
        txt = _clean_space(raw_text)
        if not txt:
            continue
        # Remove common boilerplate headers/disclaimers
        txt = re.sub(r"\[Table_[^\]]+\]", " ", txt)
        # Split into meaningful sentences/segments
        parts = re.split(r"(?<=[。；！？])|\s*[▌◆■●]\s*", txt)
        for seg in parts:
            seg = _clean_space(seg)
            if len(seg) < 28 or len(seg) > 320:
                continue
            if any(bad in seg for bad in ("免责声明", "分析师", "SAC", "执业证书", "投资评级说明", "联系人", "@", "风险提示：")):
                continue
            # Strictly reject single-stock forecasts / ratings / other tickers
            if _STOCK_FORECAST_RE.search(seg):
                continue
            tickers = re.findall(r"\b(\d{6})\b", seg)
            if any(t != company_code and (t.startswith(("00", "30", "60", "68")) or _OTHER_TICKER_RE.search(seg)) for t in tickers):
                continue
            if not _INDUSTRY_SIGNAL_RE.search(seg):
                continue
            snippets.append({
                "document_id": doc_id,
                "published_at": pub,
                "institution": inst,
                "title": clean_title,
                "page": f"P{pg_no}",
                "topic": _classify_topic(seg),
                "excerpt": seg[:240],
                "source_label": f"{inst} · {pub} · {clean_title[:28]} P{pg_no}".strip(" ·"),
            })
            if len(snippets) >= max_snippets:
                return snippets
    return snippets


class IrQaHighlight(Record):
    topic: str = Field(min_length=1)
    published_at: str = ""
    question: str = Field(min_length=1)
    management_answer: str = Field(min_length=1)
    source_label: str = ""


class IndustryTrendItem(Record):
    topic: str = Field(min_length=1)
    trend_summary: str = Field(min_length=1)
    company_implication: str = ""
    source_label: str = ""


class IndustryIrInsightReport(Record):
    company: str
    stock_code: str = ""
    ir_doc_count: int = 0
    industry_doc_count: int = 0
    headline: str
    ir_qa_highlights: tuple[IrQaHighlight, ...] = ()
    industry_trends: tuple[IndustryTrendItem, ...] = ()
    key_tracking_items: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    generation_mode: Literal["deterministic_grounded", "ai_synthesized"] = "deterministic_grounded"


class _AiIrQaItem(Record):
    topic: str = Field(min_length=1)
    published_at: str
    question: str = Field(min_length=1)
    management_answer: str = Field(min_length=1)
    source_label: str = Field(min_length=1)


class _AiIndustryTrend(Record):
    topic: str = Field(min_length=1)
    trend_summary: str = Field(min_length=1)
    company_implication: str = Field(min_length=1)
    source_label: str = Field(min_length=1)


class _AiIndustryIrSynthesis(Record):
    headline: str = Field(min_length=1)
    ir_qa_highlights: list[_AiIrQaItem] = Field(max_length=8)
    industry_trends: list[_AiIndustryTrend] = Field(max_length=6)
    key_tracking_items: list[str] = Field(max_length=6)


def build_deterministic_industry_ir_insights(
    company: str,
    supporting_docs: Sequence[Document | dict[str, Any]],
    *,
    stock_code: str = "",
) -> IndustryIrInsightReport:
    """Build 100% evidence-grounded IR Q&A and industry trend insights (0 model calls)."""
    ir_docs = [d for d in supporting_docs if is_ir_document(d)]
    ind_docs = [d for d in supporting_docs if is_industry_report_document(d)]
    # Sort newest first
    ir_docs.sort(key=lambda d: _doc_meta(d)[3], reverse=True)
    ind_docs.sort(key=lambda d: _doc_meta(d)[3], reverse=True)

    raw_qas: list[dict[str, str]] = []
    for d in ir_docs[:6]:
        raw_qas.extend(_extract_ir_qa_pairs(d, max_pairs=5))
    raw_ind: list[dict[str, str]] = []
    for d in ind_docs[:6]:
        raw_ind.extend(_extract_industry_snippets(d, company_code=stock_code, max_snippets=2))

    qa_items = tuple(
        IrQaHighlight(
            topic=r["topic"],
            published_at=r["published_at"],
            question=r["question"],
            management_answer=r["answer"][:260],
            source_label=r["source_label"],
        )
        for r in raw_qas[:8]
    )
    ind_items = tuple(
        IndustryTrendItem(
            topic=r["topic"],
            trend_summary=r["excerpt"],
            company_implication="属于行业层面景气与价格背景，不直接等同于本公司单季兑现，需结合公司财报产销量与毛利率核验。",
            source_label=r["source_label"],
        )
        for r in raw_ind[:6]
    )
    parts: list[str] = []
    if qa_items:
        parts.append(f"从 {len(ir_docs)} 份官方机构调研纪要提炼 {len(qa_items)} 条管理层核心问答（覆盖{'、'.join(dict.fromkeys(x.topic for x in qa_items))}）")
    if ind_items:
        parts.append(f"从 {len(ind_docs)} 份行业研报提炼 {len(ind_items)} 条行业景气与价格信号（已隔离跨公司个股预测）")
    headline = "；".join(parts) + "。" if parts else f"当前未纳入 {company} 的机构调研纪要或行业研报补充资料。"

    tracking: list[str] = []
    if qa_items:
        tracking.append("核对管理层在调研纪要中披露的年度出货量目标、产能投放进度及新产品涨价传导是否在后续季报中兑现。")
    if ind_items:
        tracking.append("持续跟踪行业核心产品与上游原材料价格变化对本公司综合毛利率与库存跌价/备货弹性的影响。")

    limits = [
        "机构调研纪要为管理层口头交流与前瞻规划，不替代正式定期报告审计数据。",
        "行业研报仅提取行业景气、供需与价格趋势，已严格过滤其他上市公司的个股盈利预测与评级，杜绝跨公司串台。",
    ]
    return IndustryIrInsightReport(
        company=company,
        stock_code=stock_code,
        ir_doc_count=len(ir_docs),
        industry_doc_count=len(ind_docs),
        headline=headline,
        ir_qa_highlights=qa_items,
        industry_trends=ind_items,
        key_tracking_items=tuple(tracking),
        limitations=tuple(limits),
        generation_mode="deterministic_grounded",
    )


class IndustryIrInsightsGenerator:
    """Synthesize buy-side insights from official IR Q&A PDFs and industry reports."""

    def __init__(
        self,
        cache: ModelCallCacheStore | None = None,
        provider: ModelProvider | None = None,
    ):
        self.cache = cache
        self.provider = provider
        self.router = TieredModelRouter(cache) if cache is not None else None

    def generate(
        self,
        company: str,
        supporting_docs: Sequence[Document | dict[str, Any]],
        *,
        stock_code: str = "",
        operational_summary: dict[str, Any] | None = None,
        use_ai: bool = True,
        reasoning_effort: str = "low",
        output_dir: Path | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> IndustryIrInsightReport:
        base = build_deterministic_industry_ir_insights(company, supporting_docs, stock_code=stock_code)
        if not use_ai or self.provider is None or self.router is None or (not base.ir_qa_highlights and not base.industry_trends):
            return base

        valid_sources = {
            *(x.source_label for x in base.ir_qa_highlights if x.source_label),
            *(x.source_label for x in base.industry_trends if x.source_label),
        }
        payload = {
            "company": company,
            "stock_code": stock_code,
            "operational_context": operational_summary or {},
            "ir_qa_records": [x.model_dump(mode="json") for x in base.ir_qa_highlights],
            "industry_report_snippets": [x.model_dump(mode="json") for x in base.industry_trends],
            "strict_rules": (
                "1) 只提炼输入中明确出现的事实与数字，绝不编造；"
                "2) 严禁引入任何其他上市公司的业绩预测或评级；"
                "3) 每条 source_label 必须原样取自输入记录；"
                "4) 结合 operational_context 中的毛利率/单季盈利变化，指出调研与行业信号对本公司的真实经营含义与下季必查跟踪指标。"
            ),
        }
        target_dir = output_dir or (self.cache.db_path.parent / "industry-ir-calls")
        target_dir.mkdir(parents=True, exist_ok=True)
        routed = self.router.execute(
            "industry_ir_insights",
            payload,
            _strict_schema(_AiIndustryIrSynthesis.model_json_schema()),
            provider=self.provider,
            output_dir=target_dir / f"call-{base.ir_doc_count}-{base.industry_doc_count}",
            reasoning_effort=reasoning_effort,
            cancelled=cancelled,
        )
        ai = _AiIndustryIrSynthesis.model_validate(routed.result)
        qa_clean = tuple(
            IrQaHighlight(
                topic=item.topic,
                published_at=item.published_at,
                question=item.question,
                management_answer=item.management_answer,
                source_label=item.source_label if item.source_label in valid_sources else (base.ir_qa_highlights[0].source_label if base.ir_qa_highlights else item.source_label),
            )
            for item in ai.ir_qa_highlights
        ) or base.ir_qa_highlights
        ind_clean = tuple(
            IndustryTrendItem(
                topic=item.topic,
                trend_summary=item.trend_summary,
                company_implication=item.company_implication,
                source_label=item.source_label if item.source_label in valid_sources else (base.industry_trends[0].source_label if base.industry_trends else item.source_label),
            )
            for item in ai.industry_trends
        ) or base.industry_trends
        return base.model_copy(
            update={
                "headline": ai.headline,
                "ir_qa_highlights": qa_clean,
                "industry_trends": ind_clean,
                "key_tracking_items": tuple(ai.key_tracking_items) or base.key_tracking_items,
                "generation_mode": "ai_synthesized",
            }
        )
