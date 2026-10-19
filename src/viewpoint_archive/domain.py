"""Frozen source locations and financial comparison rules."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DocumentMeta(Record):
    company: str
    institution: str
    title: str
    kind: Literal["report", "disclosure"]
    published_at: date | None
    source_url: str = ""
    date_conflict: bool = False
    date_note: str = "用户提供日期，尚未独立核实"


class Page(Record):
    number: int = Field(ge=1)
    text: str
    status: Literal["text", "needs_ocr"]
    # PDF: physical page. Other formats: internal block number plus a native locator.
    location: dict = Field(default_factory=dict, exclude_if=lambda value: not value)


class Document(Record):
    id: str
    sha256: str
    text_sha256: str
    meta: DocumentMeta
    pages: list[Page]
    acquired_at: str
    parser: str
    format: Literal["pdf", "docx", "xlsx", "csv", "txt"] = Field(default="pdf", exclude_if=lambda value: value == "pdf")
    gaps: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)


class Quote(Record):
    document_id: str
    page: int = Field(ge=1)
    text: str = Field(min_length=1)


class VerifiedQuote(Quote):
    start: int
    end: int
    source_sha256: str
    text_sha256: str


class Quantity(Record):
    company: str
    metric: str
    period: str
    period_type: str
    scope: str
    basis: str
    nature: Literal["actual", "forecast"]
    unit: str
    value: Decimal = Field(json_schema_extra={"anyOf": [
        {"type": "number"}, {"type": "string", "pattern": r"^-?\d+(\.\d+)?$"}]})


ClaimKind = Literal["forecast", "rating", "business_judgment", "fact", "risk", "unknown"]
ChangeKind = Literal["changed", "maintained", "fact_update", "new", "not_mentioned", "uncertain"]
Measure = Literal["amount", "growth_rate", "ratio", "qualitative", "unknown"]
EXTRACTION_LIMITS = {"narrative": 24, "financial": 8, "outlook": 4, "risks": 4}


class ClaimKey(Record):
    kind: ClaimKind
    subject: str | None
    metric: str | None
    period: str | None
    raw_metric: str | None
    measure: Measure


class Viewpoint(Record):
    id: str
    topic: str
    statement: str
    stance: str
    rationale: str
    quote: Quote
    quantity: Quantity | None
    claim: ClaimKey


class CoverageNote(Record):
    category: Literal["narrative", "financial", "outlook", "risks"]
    state: Literal["retained", "not_seen", "omitted_budget", "uncertain"]
    clue: str


class Extraction(Record):
    narrative: list[Viewpoint] = Field(max_length=EXTRACTION_LIMITS["narrative"])
    financial: list[Viewpoint] = Field(max_length=EXTRACTION_LIMITS["financial"])
    outlook: list[Viewpoint] = Field(max_length=EXTRACTION_LIMITS["outlook"])
    risks: list[Viewpoint] = Field(max_length=EXTRACTION_LIMITS["risks"])
    coverage: list[CoverageNote]
    limitations: list[str]

    @property
    def viewpoints(self) -> list[Viewpoint]:
        return [point for group in EXTRACTION_LIMITS for point in getattr(self, group)]


class ChangeProposal(Record):
    old_id: str | None
    new_id: str | None
    kind: ChangeKind
    explanation: str
    questions: list[str]


class Alignment(Record):
    changes: list[ChangeProposal] = Field(max_length=80)


class Revision(Record):
    old: Viewpoint | None
    new: Viewpoint | None
    kind: ChangeKind
    explanation: str
    questions: list[str]


class EvidenceHit(Record):
    quote: Quote
    title: str
    published_at: date
    score: float


class EvidenceReference(Record):
    evidence_id: str = Field(min_length=1)
    text: str = Field(min_length=1)


class EvidenceAssessment(Record):
    finding_id: str
    side: Literal["old", "new"]
    status: Literal["supports", "conflicts", "insufficient"]
    explanation: str
    citations: list[EvidenceReference]
    follow_up: list[str]
    conflict_scope: Literal["target", "supporting_detail", "unclear"] = "unclear"


class Assessments(Record):
    assessments: list[EvidenceAssessment]


def canonical_text(text: str) -> str:
    return " ".join(text.split())


def text_digest(pages: list[Page]) -> str:
    value = "\n".join(f"{page.number}:{page.status}:{page.text}" for page in pages)
    # Keep legacy PDF digests identical; native coordinates belong to the frozen evidence.
    if any(page.location for page in pages):
        value += "\nlocations:" + json.dumps([page.location for page in pages], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def verify_quote(quote: Quote, documents: dict[str, Document]) -> VerifiedQuote:
    doc = documents.get(quote.document_id)
    if doc is None:
        raise ValueError("引用的文档不存在")
    if text_digest(doc.pages) != doc.text_sha256:
        raise ValueError("冻结文本校验失败")
    page = next((p for p in doc.pages if p.number == quote.page), None)
    if page is None or page.status != "text":
        raise ValueError("引用页不存在或需要 OCR")
    if isinstance(quote, VerifiedQuote):
        if quote.source_sha256 != doc.sha256 or quote.text_sha256 != doc.text_sha256:
            raise ValueError("归档引用与来源摘要不一致")
        if (quote.start < 0 or quote.end <= quote.start or quote.end > len(page.text)
                or page.text[quote.start:quote.end] != quote.text):
            raise ValueError("引用字符位置与冻结原文不一致")
        return quote
    start = page.text.find(quote.text)
    if start < 0:
        raise ValueError("引用不是该页的精确原文")
    return VerifiedQuote(**quote.model_dump(), start=start, end=start + len(quote.text),
                         source_sha256=doc.sha256, text_sha256=doc.text_sha256)


def resolve_evidence(refs: list[EvidenceReference], allowed_ids: set[str], pool: dict,
                     docs: dict[str, Document]) -> list[VerifiedQuote]:
    """Bind model text to an allowed program-owned source location."""
    resolved = []
    for value in refs:
        reference = value if isinstance(value, EvidenceReference) else EvidenceReference.model_validate(value)
        if reference.evidence_id not in allowed_ids or reference.evidence_id not in pool:
            raise ValueError("引用不在本次时点过滤后的检索片段内：片段编号未知或不属于本侧")
        hit = pool[reference.evidence_id]
        source_value = hit.quote if isinstance(hit, EvidenceHit) else hit["quote"]
        if isinstance(source_value, Quote):
            source = source_value
        elif "start" in source_value and "end" in source_value:
            source = VerifiedQuote.model_validate(source_value)
        else:
            source = Quote.model_validate(source_value)
        if reference.text not in source.text:
            raise ValueError("引用不在本次时点过滤后的检索片段内：原文超出片段或被改写")
        checked_source = verify_quote(source, docs)
        start = checked_source.start + source.text.find(reference.text)
        quote = VerifiedQuote(document_id=source.document_id, page=source.page, text=reference.text,
                              start=start, end=start + len(reference.text),
                              source_sha256=checked_source.source_sha256,
                              text_sha256=checked_source.text_sha256)
        resolved.append(verify_quote(quote, docs))
    return resolved


def compare_quantities(old: Quantity | None, new: Quantity | None) -> dict:
    if old is None or new is None:
        return {"status": "not_available", "reason": "没有完整的数值对"}
    keys = ("company", "metric", "period", "period_type", "scope", "basis", "nature", "unit")
    unknown = {"", "unknown", "未知", "未说明", "不详", "n/a"}
    differences = [k for k in keys if getattr(old, k).strip().lower() in unknown
                   or getattr(new, k).strip().lower() in unknown or getattr(old, k) != getattr(new, k)]
    if differences:
        return {"status": "incomparable", "reason": "口径不明或不同", "fields": differences}
    if not old.value.is_finite() or not new.value.is_finite():
        return {"status": "incomparable", "reason": "数值不是有限数"}
    difference = new.value - old.value
    percent = None if old.value == 0 else str(difference / abs(old.value) * 100)
    return {"status": "computed", "old": str(old.value), "new": str(new.value),
            "difference": str(difference), "percent": percent, "unit": old.unit,
            "formula": "(new - old) / abs(old) * 100", "zero_base": old.value == 0}
