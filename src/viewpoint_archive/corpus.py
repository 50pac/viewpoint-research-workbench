"""Read immutable PDF pages and retrieve historically eligible disclosures."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal

import pdfplumber
from rank_bm25 import BM25Plus

from viewpoint_archive._pdf_reading import READING_VERSION, read_page
from viewpoint_archive.domain import (
    Document,
    DocumentMeta,
    EvidenceHit,
    Page,
    Quote,
    text_digest,
    verify_quote,
)
from viewpoint_archive.limits import MAX_FILE_BYTES, MAX_PDF_PAGES, hash_file

MAX_PDF_BYTES = MAX_FILE_BYTES
MAX_TEXT_CHARACTERS = 20_000_000
PASSAGE_LENGTH = 650
PASSAGE_OVERLAP = 140
MAX_PASSAGE_LENGTH = 1600
MAX_HITS_PER_PAGE = 2
MAX_RETRIEVED_CHARACTERS = 6000
_WORDS = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+|[a-z0-9]+(?:[._-][a-z0-9]+)*")
_CHINESE = re.compile(r"^[\u3400-\u4dbf\u4e00-\u9fff]+$")
_SENTENCE_END = re.compile(r'[。！？!?](?:[”’"』」）)]*)|(?<!\d)\.(?=\s|$)|\n+')


class ParsingStopped(RuntimeError):
    """A deadline or cancellation interrupted parsing without a complete document."""

    def __init__(self, status: Literal["timeout", "cancelled"], message: str):
        super().__init__(message)
        self.status = status


def _parsing_checkpoint(deadline: float | None, cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise ParsingStopped("cancelled", "已取消 PDF 解析")
    if deadline is not None and time.monotonic() >= deadline:
        raise ParsingStopped("timeout", "PDF 解析超过截止时间")


def parse_pdf(
    path: Path, metadata: DocumentMeta, *, deadline: float | None = None,
    cancelled: Callable[[], bool] | None = None,
    reading_sink: Callable[[dict], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> Document:
    """Freeze every physical page, checking cancellation before and after extraction."""
    from viewpoint_archive.pdf_reading import recipe_identity

    recipe = recipe_identity()
    _parsing_checkpoint(deadline, cancelled)
    size = Path(path).stat().st_size
    with Path(path).open("rb") as source:
        header = source.read(5)
    _parsing_checkpoint(deadline, cancelled)
    if size > MAX_PDF_BYTES:
        raise ValueError(f"PDF 超过 {MAX_PDF_BYTES // 1024 // 1024} MB 上限")
    if header != b"%PDF-":
        raise ValueError("文件不是 PDF，缺少 PDF 文件头")

    pages: list[Page] = []
    gaps: list[str] = []
    warning_labels = {"image_region_needs_review": "图片区域尚未进行 OCR 或完整图像内容识别",
                      "needs_ocr": "没有可提取文字，本次未进行 OCR",
                      "table_detection_failed": "表格结构检测失败",
                      "table_cells_unread": "存在未读出的表格单元格",
                      "numeric_token_boundary_changed": "数字边界需对照原格复核",
                      "unmapped_characters": "存在无法准确映射的字符"}
    try:
        with pdfplumber.open(path) as pdf:
            _parsing_checkpoint(deadline, cancelled)
            if not 1 <= len(pdf.pages) <= MAX_PDF_PAGES:
                raise ValueError(f"PDF 页数须在 1 至 {MAX_PDF_PAGES} 之间")
            if progress is not None:
                progress(0, len(pdf.pages))
            character_count = 0
            for number, source_page in enumerate(pdf.pages, start=1):
                _parsing_checkpoint(deadline, cancelled)
                raw_text = source_page.extract_text() or ""
                _parsing_checkpoint(deadline, cancelled)
                reading = read_page(source_page, raw_text=raw_text)
                _parsing_checkpoint(deadline, cancelled)
                text = reading["text"]
                for code in sorted({warning["code"] for warning in reading["warnings"]}):
                    gaps.append(f"物理页 {number}：{warning_labels.get(code, code)}。")
                character_count += len(text)
                if character_count > MAX_TEXT_CHARACTERS:
                    raise ValueError("PDF 抽取文字超过上限")
                pages.append(Page(number=number, text=text, status="text" if text else "needs_ocr"))
                if reading_sink is not None:
                    reading_sink(reading)
                if progress is not None:
                    progress(number, len(pdf.pages))
                source_page.close()
    except (ParsingStopped, ValueError):
        raise
    except Exception as exc:
        raise ValueError(f"无法解析 PDF: {type(exc).__name__}: {exc}") from exc

    _parsing_checkpoint(deadline, cancelled)
    digest = hash_file(path, cancelled=cancelled)
    return Document(
        id=digest[:24],
        sha256=digest,
        text_sha256=text_digest(pages),
        meta=metadata,
        pages=pages,
        acquired_at=datetime.now(timezone.utc).isoformat(),
        parser=f"pdfplumber/{pdfplumber.__version__};{READING_VERSION};recipe/{recipe};canonical_text/v1",
        gaps=gaps,
    )


def _tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for word in _WORDS.findall(text.casefold()):
        if _CHINESE.fullmatch(word):
            tokens.extend(word)
            tokens.extend(word[i:i + 2] for i in range(len(word) - 1))
        else:
            tokens.append(word)
    return tokens


def _compact(text: str) -> str:
    return "".join(text.split()).casefold()


def _passage_spans(text: str) -> list[tuple[int, int]]:
    """Pack complete sentences/physical table rows, retaining their exact source offsets.

    The target length is soft: one complete sentence may exceed 650 characters. Only
    a unit beyond the hard cap uses overlapping bounded windows. Numeric table blocks
    keep a larger contiguous context so column labels/units and rows travel together.
    """
    numeric_table = (len(re.findall(r"\d+(?:[.,]\d+)*", text)) >= 12
                     and sum(c.isdigit() for c in text) / max(1, len(text)) >= 0.12
                     and len(re.findall(r"[。！？!?]", text)) < 3)
    target = MAX_PASSAGE_LENGTH if numeric_table else PASSAGE_LENGTH
    boundaries = [0, *(m.end() for m in _SENTENCE_END.finditer(text)), len(text)]
    units = [(a, b) for a, b in zip(boundaries, boundaries[1:]) if b > a]
    spans: list[tuple[int, int]] = []
    index = 0
    while index < len(units):
        start, end = units[index]
        if (end - start > MAX_PASSAGE_LENGTH or
                (end - start > target and not _SENTENCE_END.search(text[start:end]))):
            # Unstructured OCR/flattened table text has no reliable sentence/row edge.
            # Never invent a boundary or join non-contiguous source strings.
            for offset in range(start, end, target - PASSAGE_OVERLAP):
                spans.append((offset, min(end, offset + target)))
                if offset + target >= end:
                    break
            index += 1
            continue
        following = index + 1
        while following < len(units) and units[following][1] - start <= target:
            end = units[following][1]
            following += 1
        spans.append((start, end))
        # A short preceding sentence/row provides context without forcing a second
        # copy of a long paragraph into the candidate set.
        if (following < len(units) and following > index + 1
                and units[following - 1][1] - units[following - 1][0] <= PASSAGE_OVERLAP):
            index = following - 1
        else:
            index = following
    return spans


def _claim_terms(claim: dict) -> tuple[list[str], list[str]]:
    metric = _compact(str(claim.get("raw_metric") or claim.get("metric") or ""))
    metrics = {
        "收入": ("收入", "营业收入", "营收", "销售收入"),
        "营收": ("收入", "营业收入", "营收"),
        "归母利润": ("归母利润", "归母净利润", "归属于上市公司股东的净利润", "归属于母公司股东的净利润"),
        "归母净利润": ("归母净利润", "归母利润", "归属于上市公司股东的净利润", "归属于母公司股东的净利润"),
        "经营性现金流量净额": ("经营性现金流量净额", "经营活动产生的现金流量净额"),
        "高增": ("高增", "高速增长", "快速增长", "增长"),
        "较快增长": ("较快增长", "快速增长", "增长"),
    }
    subject = _compact(str(claim.get("subject") or ""))
    if any(term in subject for term in ("中国区", "中国市场", "国内", "内销")):
        subjects = ["中国区", "中国市场", "国内市场", "国内", "内销", "中国大陆地区", "境内"]
    elif "新兴" in subject:
        subjects = [subject, "新兴市场", "新兴区域", "新兴地区"]
    elif subject in {"海外", "境外", "国外", "外销", "海外市场"}:
        subjects = ["海外", "海外市场", "境外", "国外", "外销", "其他国家/地区"]
    else:
        subjects = [] if subject in {"", "公司", "公司整体", "整体", "海尔智家"} else [subject]
    return list(metrics.get(metric, (metric,))) if metric else [], subjects


def _period_fit(period: str, title: str, text: str) -> int:
    """Rank period compatibility; this is retrieval guidance, never a fact verdict."""
    period, title, text = _compact(period), _compact(title), _compact(text)
    match = re.search(r"20\d{2}", period)
    if not match:
        return 0
    year = match[0]
    title_year = re.search(r"20\d{2}", title)
    if title_year and title_year[0] != year:
        return -4
    year_score = int(year in text or bool(title_year))
    if re.fullmatch(r"20\d{2}", period):
        if any(term in title for term in ("半年度", "中期", "季度", "季报")):
            return -2
        return year_score + (3 if "年度报告" in title or "年报" in title else 0)
    if re.search(r"9m|q1.?q3|前三季度", period):
        return year_score + (3 if any(x in text for x in ("前三季度", "1-9月", "1—9月")) else 0)
    quarter = re.search(r"q([1-4])", period)
    if quarter:
        number = int(quarter[1])
        names = (f"第{number}季度", f"{number}季度", f"第{'一二三四'[number - 1]}季度",
                 f"{'一二三四'[number - 1]}季度", f"q{number}")
        if any(name in text or name in title for name in names):
            return year_score + 3
        return year_score - (2 if "半年度" in title else 0)
    half = re.search(r"h([12])", period)
    if half:
        markers = ("上半年", "半年度") if half[1] == "1" else ("下半年",)
        return year_score + (3 if any(x in text or x in title for x in markers) else -1)
    return year_score


def search_for_claim(
    documents, point, company, cutoff, limit=3, *,
    max_per_page=MAX_HITS_PER_PAGE, max_characters=MAX_RETRIEVED_CHARACTERS,
):
    """Retrieve eligible source context by metric, subject and observation period.

    Retrieval scores only select exact excerpts. A number match is neither a ranking
    requirement nor a semantic supports/conflicts decision.
    """
    claim = point["claim"]
    metrics, subjects = _claim_terms(claim)
    period = str(claim.get("period") or "")
    period_query = re.sub(r"(20\d{2})9M", r"\1 前三季度", period, flags=re.I)
    period_query = re.sub(r"(20\d{2})Q([1-4])", r"\1 第\2季度", period_query, flags=re.I)
    precise = " ".join([*metrics, *subjects, period_query])
    # Narrative words expand recall; claimed amounts and percentages do not select
    # sources merely because the same digits occur in an unrelated table.
    narrative = " ".join(t for t in _tokens(point.get("quote", {}).get("text", ""))
                         if len(t) > 1 and not any(c.isdigit() for c in t))

    def rank(document, excerpt, score):
        compact = _compact(excerpt)
        metric_match = int(any(term in compact for term in metrics)) if metrics else 1
        subject_match = int(any(term in compact for term in subjects)) if subjects else 1
        local = 0
        measure_context = 0
        for sentence in _SENTENCE_END.split(excerpt):
            sentence = _compact(sentence)
            if (any(term in sentence for term in metrics) and
                    (not subjects or any(term in sentence for term in subjects))):
                local = max(local, 1)
                if subjects and any(re.search(re.escape(s) + r".{0,24}" + re.escape(m), sentence)
                                    for s in subjects for m in metrics):
                    local = 2
                if claim.get("measure") == "growth_rate" and subjects:
                    # Prefer a directly stated subject/metric growth rate. These
                    # are source-side numbers, never the claimed value as a key.
                    if any(re.search(re.escape(s) + r".{0,12}" + re.escape(m)
                                     + r".{0,24}(?:增长|增幅|同比|下降|下滑).{0,12}\d+(?:\.\d+)?[%％]",
                                     sentence) for s in subjects for m in metrics):
                        measure_context = 3
        table_context = int(metric_match and subject_match and any(
            term in compact for term in ("对外交易收入", "主营业务分地区", "分地区营业收入", "分部信息"))) * 2
        return (metric_match + subject_match, _period_fit(period, document.meta.title, excerpt),
                max(measure_context, table_context), local, metric_match, score)

    return _retrieve(documents, precise + " " + narrative, company, cutoff, limit,
                     max_per_page=max_per_page, max_characters=max_characters, rank=rank)


def search(
    documents: list[Document], query: str, company: str, cutoff: date, limit: int = 6,
    *, max_per_page: int = MAX_HITS_PER_PAGE,
    max_characters: int = MAX_RETRIEVED_CHARACTERS,
) -> list[EvidenceHit]:
    """Return exact page excerpts from dated, conflict-free prior disclosures."""
    return _retrieve(documents, query, company, cutoff, limit,
                     max_per_page=max_per_page, max_characters=max_characters)


def _retrieve(documents, query, company, cutoff, limit, *, max_per_page, max_characters, rank=None):
    if limit < 0:
        raise ValueError("检索条数不能为负数")
    if not 1 <= max_per_page <= 6:
        raise ValueError("同页片段上限须在 1 至 6 之间")
    if not 1 <= max_characters <= 100_000:
        raise ValueError("检索字符预算须在 1 至 100000 之间")
    if limit == 0:
        return []
    query_tokens = list(dict.fromkeys(_tokens(query)))
    if not query_tokens:
        return []
    # Require a word/bigram match when available, rather than a lone common Han character.
    informative_tokens = {token for token in query_tokens if len(token) > 1}
    required_tokens = informative_tokens or set(query_tokens)
    documents_by_id: dict[str, Document] = {}
    passages: list[tuple[Document, int, int, str]] = []
    passage_tokens: list[list[str]] = []

    for document in documents:
        meta = document.meta
        if (
            meta.kind != "disclosure"
            or meta.company != company
            or meta.published_at is None
            or meta.published_at >= cutoff
            or meta.date_conflict
        ):
            continue
        if document.id in documents_by_id:
            if documents_by_id[document.id] != document:
                raise ValueError("相同文档 ID 指向不同的冻结内容或元数据")
            continue
        if text_digest(document.pages) != document.text_sha256:
            raise ValueError("冻结文本校验失败")
        documents_by_id[document.id] = document
        for page in document.pages:
            if page.status != "text" or not page.text:
                continue
            for start, end in _passage_spans(page.text):
                excerpt = page.text[start:end]
                tokens = _tokens(excerpt)
                if tokens:
                    passages.append((document, page.number, start, excerpt))
                    passage_tokens.append(tokens)
    if not passages:
        return []

    # Positive IDF also works for one short disclosure, unlike Okapi's negative-IDF corner case.
    scores = BM25Plus(passage_tokens, delta=0).get_scores(query_tokens)
    ranked = sorted(
        (
            (float(score), document, page, start, excerpt)
            for score, (document, page, start, excerpt), tokens in zip(scores, passages, passage_tokens)
            if score > 0 and required_tokens.intersection(tokens)
        ),
        key=lambda item: (tuple(-v for v in rank(item[1], item[4], item[0])) if rank else (-item[0],),
                          item[1].id, item[2], item[3]),
    )
    hits: list[EvidenceHit] = []
    selected: dict[tuple[str, int], list[tuple[int, int]]] = {}
    used_characters = 0
    for score, document, page, start, excerpt in ranked:
        page_key = (document.id, page)
        previous = selected.get(page_key, [])
        if len(previous) >= max_per_page or used_characters + len(excerpt) > max_characters:
            continue
        end = start + len(excerpt)
        if any(max(0, min(end, b) - max(start, a)) / min(end - start, b - a) > 0.55
               for a, b in previous):
            continue
        # Adjacent windows can match only the same word at their overlap. That is
        # one source clue, whereas new occurrences elsewhere on the page are useful.
        anchors = [start + m.start() for token in required_tokens
                   for m in re.finditer(re.escape(token), excerpt.casefold())]
        if previous and anchors and all(any(a <= offset < b for a, b in previous) for offset in anchors):
            continue
        quote = Quote(document_id=document.id, page=page, text=excerpt)
        verify_quote(quote, documents_by_id)
        hits.append(EvidenceHit(
            quote=quote, title=document.meta.title,
            published_at=document.meta.published_at, score=score,
        ))
        selected.setdefault(page_key, []).append((start, end))
        used_characters += len(excerpt)
        if len(hits) == limit:
            break
    return hits
