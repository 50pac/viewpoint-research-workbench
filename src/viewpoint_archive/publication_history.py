"""Offline, source-bound historical search over frozen financial filings."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from viewpoint_archive import corpus
from viewpoint_archive._official_history import (
    EvidenceRef,
    OfficialAudit,
    OfficialRecord,
    audit_links,
    audit_official,
)
from viewpoint_archive.domain import Document, EvidenceHit, Record, VerifiedQuote, verify_quote
from viewpoint_archive.financial_facts import Source, _collection, _read_object, _source

_HASH = r"[0-9a-f]{64}"


def _encoded(record: Record) -> bytes:
    return (json.dumps(record.model_dump(mode="json"), ensure_ascii=False,
                       sort_keys=True, indent=2) + "\n").encode("utf-8")


def _digest(record: Record) -> str:
    return hashlib.sha256(_encoded(record)).hexdigest()


class CollectionPin(Record):
    snapshot_object: str = Field(pattern=r"^snapshots/[A-Za-z0-9-]+\.json$")
    snapshot_sha256: str = Field(pattern=f"^{_HASH}$")


class MaterialPin(Record):
    source: Source
    symbol: str = Field(pattern=r"^\d{6}$")
    company: str = Field(min_length=1)
    period: str = Field(pattern=r"^20\d{2}(?:Q1|Q3|H1|FY)$")
    original_url: str
    document_id: str = Field(min_length=1)
    document_object_sha256: str = Field(pattern=f"^{_HASH}$")
    document_digest: str = Field(pattern=f"^{_HASH}$")

    @model_validator(mode="after")
    def source_hashes(self) -> MaterialPin:
        if (not re.fullmatch(_HASH, self.source.pdf_sha256)
                or self.source.pdf_object != f"objects/{self.source.pdf_sha256}.pdf"
                or self.source.text_object != f"objects/{self.document_object_sha256}.json"
                or any(not re.fullmatch(rf"objects/{_HASH}\.json", reference)
                       for reference in (self.source.manifest_object, self.source.receipt_object))):
            raise ValueError("原材料对象路径与摘要不一致")
        return self


class ByteLink(Record):
    filing_id: str
    event_id: str
    method: Literal["original_url_receipt", "equal_pdf_bytes"]
    attachment: EvidenceRef | None = None


def _event_id(record: OfficialRecord) -> str:
    return f"{record.code}:{record.announcement_id}"


class LedgerBundle(Record):
    schema_version: Literal["publication-history-v1"] = "publication-history-v1"
    collection_pin: CollectionPin
    official: OfficialAudit
    links_ref: EvidenceRef | None = None
    materials: tuple[MaterialPin, ...]
    byte_links: tuple[ByteLink, ...]

    @model_validator(mode="after")
    def identities(self) -> LedgerBundle:
        material_ids = [m.source.filing_id for m in self.materials]
        if not material_ids or len(set(material_ids)) != len(material_ids):
            raise ValueError("财报材料编号为空或重复")
        events = {_event_id(e): e for e in self.official.records}
        if len(events) != len(self.official.records):
            raise ValueError("官方公告身份重复")
        pairs = [(link.filing_id, link.event_id) for link in self.byte_links]
        if len(set(pairs)) != len(pairs):
            raise ValueError("字节连接重复")
        materials = {m.source.filing_id: m for m in self.materials}
        for material in self.materials:
            if (material.source.filing_id != f"{material.symbol}-{material.period}"
                    or material.source.company_from_catalog != material.company
                    or material.source.snapshot_object != self.collection_pin.snapshot_object
                    or material.source.snapshot_sha256 != self.collection_pin.snapshot_sha256):
                raise ValueError("原材料身份与集合不一致")
        for link in self.byte_links:
            material = materials.get(link.filing_id)
            event = events.get(link.event_id)
            if (material is None or event is None or event.code != material.symbol
                    or event.periods != (material.period,)
                    or event.role not in {"full", "revised_full"}):
                raise ValueError("字节连接与报告族不一致")
            if ((link.method == "equal_pdf_bytes") != (link.attachment is not None)
                    or (link.attachment is not None
                        and link.attachment.sha256 != material.source.pdf_sha256)):
                raise ValueError("字节连接缺少相同原件摘要")
        return self


DecisionCode = Literal[
    "selected", "company_mismatch", "byte_link_unproven", "unknown_publication_day",
    "not_yet_published", "same_day_order_unknown", "coverage_unproven",
    "version_day_unknown", "version_relation_unproven",
]


class Decision(Record):
    filing_id: str
    code: DecisionCode
    day: date | None = None
    event_ids: tuple[str, ...] = ()
    detail: str
    human_confirmation: Literal["pending"] = "pending"


class Binding(Record):
    view_document_id: str
    original_document_id: str
    filing_id: str
    pdf_sha256: str = Field(pattern=f"^{_HASH}$")
    event_id: str


class QualifiedMaterials(Record):
    ledger_sha256: str = Field(pattern=f"^{_HASH}$")
    company: str
    cutoff: date
    materials: tuple[MaterialPin, ...]
    decisions: tuple[Decision, ...]


class SearchResult(Record):
    schema_version: Literal["publication-search-v1"] = "publication-search-v1"
    receipt_sha256: str = Field(pattern=f"^{_HASH}$")
    ledger_sha256: str = Field(pattern=f"^{_HASH}$")
    query: str = Field(min_length=1, max_length=2000)
    company: str = Field(min_length=1, max_length=100)
    cutoff: date
    limit: int = Field(ge=1, le=100, strict=True)
    hits: tuple[EvidenceHit, ...]
    quotes: tuple[VerifiedQuote, ...]
    bindings: tuple[Binding, ...]
    decisions: tuple[Decision, ...]


class ReplayResult(Record):
    ledger_sha256: str
    status: Literal["matches", "mismatch", "unavailable"]
    detail: str


def _search_digest(result: SearchResult) -> str:
    payload = result.model_dump(mode="json", exclude={"receipt_sha256"})
    encoded = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _publish(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != content:
                raise ValueError("同名不可变文件内容不同，不覆盖")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path


def save_search_result(result: SearchResult, path: Path) -> Path:
    checked = SearchResult.model_validate(result.model_dump())
    if checked.receipt_sha256 != _search_digest(checked):
        raise ValueError("查询收据的参数及结果摘要不符")
    return _publish(Path(path), (checked.model_dump_json(indent=2) + "\n").encode("utf-8"))


def _originals(root: Path, collection_pin: CollectionPin) -> tuple[tuple[MaterialPin, ...], dict[str, Document]]:
    collection = _collection(root, snapshot_object=collection_pin.snapshot_object,
                             expected_sha256=collection_pin.snapshot_sha256)
    materials, documents = [], {}
    for item in collection[0]["materials"]:
        source, document = _source(root, item, collection)
        material = MaterialPin(
            source=source, symbol=item["symbol"], company=item["company"], period=item["period"],
            original_url=item["url"], document_id=document.id,
            document_object_sha256=hashlib.sha256(_read_object(root, source.text_object)).hexdigest(),
            document_digest=_digest(document),
        )
        materials.append(material)
        documents[source.filing_id] = document
    return tuple(materials), documents


def _derive(financial_root: Path, evidence_root: Path, collection_pin: CollectionPin,
            capture_ref: EvidenceRef, links_ref: EvidenceRef | None) -> tuple[LedgerBundle, dict[str, Document]]:
    materials, documents = _originals(financial_root, collection_pin)
    official = audit_official(evidence_root, capture_ref)
    attachments = audit_links(evidence_root, links_ref) if links_ref is not None else ()
    links = []
    for material in materials:
        for event in official.records:
            if (event.code != material.symbol or event.periods != (material.period,)
                    or event.role not in {"full", "revised_full"}):
                continue
            if event.attachment_url and event.attachment_url == material.original_url:
                links.append(ByteLink(filing_id=material.source.filing_id, event_id=_event_id(event),
                                      method="original_url_receipt"))
                continue
            matching = [a for a in attachments if a.announcement_id == event.announcement_id
                        and a.url == event.attachment_url and a.final_url == event.attachment_url
                        and a.status == 200 and a.body is not None
                        and a.body.sha256 == material.source.pdf_sha256]
            if matching:
                attachment = sorted(matching, key=lambda a: a.body.path)[0]
                links.append(ByteLink(filing_id=material.source.filing_id, event_id=_event_id(event),
                                      method="equal_pdf_bytes", attachment=attachment.body))
    bundle = LedgerBundle(collection_pin=collection_pin, official=official, links_ref=links_ref,
                          materials=materials, byte_links=tuple(links))
    return bundle, documents


def _applicable(event: OfficialRecord, material: MaterialPin) -> bool:
    return (event.code == material.symbol and event.role != "other"
            and (material.period in event.periods
                 or (not event.periods and event.role in {"notice", "ambiguous_notice"})))


def _decide(bundle: LedgerBundle, material: MaterialPin, company: str, cutoff: date) -> Decision:
    def decision(code: DecisionCode, detail: str, *, day: date | None = None,
                 events: tuple[str, ...] = ()) -> Decision:
        return Decision(filing_id=material.source.filing_id, code=code, day=day,
                        event_ids=events, detail=detail)

    if material.company != company:
        return decision("company_mismatch", "不属于本次查询公司")
    links = [link for link in bundle.byte_links if link.filing_id == material.source.filing_id]
    if not links:
        return decision("byte_link_unproven", "未证明该原件与官方全文附件是同一文件")
    events = {_event_id(event): event for event in bundle.official.records}
    linked = [events[link.event_id] for link in links]
    event_ids = tuple(_event_id(event) for event in linked)
    if any(event.day is None for event in linked):
        return decision("unknown_publication_day", "原件对应公告的登记披露日未知", events=event_ids)
    # Only an already published event can be the origin at this cutoff. Unknown
    # dates and same-day events remain explicit refusals rather than guessed order.
    prior = [event for event in linked if event.day < cutoff]
    if not prior:
        if any(event.day == cutoff for event in linked):
            return decision("same_day_order_unknown", "只有日精度，同日先后顺序未知",
                            day=cutoff, events=event_ids)
        return decision("not_yet_published", "对应公告晚于查询截止日",
                        day=min(event.day for event in linked), events=event_ids)
    origin = min(prior, key=lambda event: (event.day, _event_id(event)))
    day = origin.day
    coverage = [c for c in bundle.official.coverage if c.code == material.symbol
                and c.org_id == origin.org_id and c.kind == "all"]
    if (len(coverage) != 1 or coverage[0].state != "closed_bounded"
            or not coverage[0].start <= day <= cutoff <= coverage[0].end
            or coverage[0].observed_day is None or not cutoff < coverage[0].observed_day):
        return decision("coverage_unproven", "没有覆盖披露日至完整截止日的闭合全公告目录",
                        day=day, events=event_ids)
    relevant = [event for event in bundle.official.records if _applicable(event, material)]
    unknown = [event for event in relevant if event.day is None]
    if unknown:
        return decision("version_day_unknown", "可能影响该报告族的事件日期未知", day=day,
                        events=tuple(_event_id(event) for event in unknown))
    same_day = [event for event in relevant if event.day == cutoff]
    if same_day:
        return decision("same_day_order_unknown", "截止日有可能影响该报告族的事件，日内顺序未知",
                        day=day, events=tuple(_event_id(event) for event in same_day))
    conflicts = [event for event in relevant if event.day < cutoff
                 and (_event_id(event) != _event_id(origin) or event.role != "full")]
    if conflicts:
        return decision("version_relation_unproven", "已有另一全文或相关变更，替换及适用关系待核",
                        day=day, events=tuple(_event_id(event) for event in conflicts))
    return decision("selected", "在本次闭合目录范围内，原件与登记日连接可回放；人工确认仍待完成",
                    day=day, events=(_event_id(origin),))


class PublicationLedger:
    """A saved ledger is a claim; each search rederives it from original evidence."""

    def __init__(self, bundle: LedgerBundle, *, financial_root: Path, evidence_root: Path):
        self.bundle = bundle
        self.financial_root = Path(financial_root)
        self.evidence_root = Path(evidence_root)

    @property
    def sha256(self) -> str:
        return _digest(self.bundle)

    @classmethod
    def build(cls, financial_root: Path, evidence_root: Path, collection_pin: CollectionPin,
              capture_ref: EvidenceRef, links_ref: EvidenceRef | None = None) -> PublicationLedger:
        bundle, _ = _derive(Path(financial_root), Path(evidence_root), collection_pin, capture_ref, links_ref)
        return cls(bundle, financial_root=financial_root, evidence_root=evidence_root)

    def save(self, output_root: Path) -> Path:
        data = _encoded(LedgerBundle.model_validate(self.bundle.model_dump()))
        path = Path(output_root) / f"publication-{hashlib.sha256(data).hexdigest()}.json"
        return _publish(path, data)

    @classmethod
    def load(cls, path: Path, *, financial_root: Path, evidence_root: Path) -> PublicationLedger:
        path = Path(path)
        content = path.read_bytes()
        if not re.fullmatch(rf"publication-{_HASH}\.json", path.name):
            raise ValueError("历史台账文件名缺少内容摘要")
        if path.stem != f"publication-{hashlib.sha256(content).hexdigest()}":
            raise ValueError("历史台账内容摘要不符")
        bundle = LedgerBundle.model_validate_json(content)
        if _encoded(bundle) != content:
            raise ValueError("历史台账不是规范化保存内容")
        return cls(bundle, financial_root=financial_root, evidence_root=evidence_root)

    def _rebuild(self) -> tuple[LedgerBundle, dict[str, Document]]:
        rebuilt, documents = _derive(self.financial_root, self.evidence_root, self.bundle.collection_pin,
                                     self.bundle.official.capture_ref, self.bundle.links_ref)
        if rebuilt != self.bundle:
            raise ValueError("历史台账与原始证据重新推导结果不同")
        return rebuilt, documents

    def _qualified(self, company: str, cutoff: date) -> tuple[QualifiedMaterials, dict[str, Document]]:
        if (not isinstance(company, str) or not company.strip() or len(company) > 100
                or type(cutoff) is not date):
            raise ValueError("公司或历史截止日无效")
        bundle, originals = self._rebuild()
        return QualifiedMaterials(ledger_sha256=self.sha256, company=company, cutoff=cutoff,
                                  materials=bundle.materials,
                                  decisions=tuple(_decide(bundle, m, company, cutoff)
                                                  for m in bundle.materials)), originals

    def qualify(self, *, company: str, cutoff: date) -> QualifiedMaterials:
        """Recheck all source bytes and return every material decision, independent of ranking."""
        return self._qualified(company, cutoff)[0]

    def search(self, query: str, *, company: str, cutoff: date, limit: int = 6) -> SearchResult:
        if (not isinstance(query, str) or not query.strip() or len(query) > 2000
                or not isinstance(company, str) or not company.strip() or len(company) > 100
                or type(cutoff) is not date or type(limit) is not int or not 1 <= limit <= 100):
            raise ValueError("查询文本、公司、截止日或条数无效")
        qualified, originals = self._qualified(company, cutoff)
        decisions = qualified.decisions
        events = {_event_id(event): event for event in self.bundle.official.records}
        views, bindings = [], []
        for material, decision in zip(qualified.materials, decisions):
            if decision.code != "selected":
                continue
            original = originals[material.source.filing_id]
            event = events[decision.event_ids[0]]
            key = f"{self.sha256}:{material.document_digest}:{decision.event_ids[0]}"
            view_id = f"history-{hashlib.sha256(key.encode()).hexdigest()}"
            metadata = original.meta.model_copy(update={
                "published_at": decision.day, "source_url": event.attachment_url,
                "date_conflict": False,
                "date_note": "官方登记披露日；仅日精度；受本次目录范围和版本拒绝规则限制",
            })
            views.append(original.model_copy(update={"id": view_id, "meta": metadata}))
            bindings.append(Binding(view_document_id=view_id, original_document_id=original.id,
                                    filing_id=material.source.filing_id,
                                    pdf_sha256=material.source.pdf_sha256, event_id=_event_id(event)))
        hits = tuple(corpus.search(views, query, company, cutoff, limit))
        quotes = tuple(verify_quote(hit.quote, {doc.id: doc for doc in views}) for hit in hits)
        hit_ids = {hit.quote.document_id for hit in hits}
        result = SearchResult(receipt_sha256="0" * 64, ledger_sha256=self.sha256,
                              query=query, company=company, cutoff=cutoff,
                              limit=limit, hits=hits, quotes=quotes,
                              bindings=tuple(binding for binding in bindings
                                             if binding.view_document_id in hit_ids), decisions=decisions)
        return result.model_copy(update={"receipt_sha256": _search_digest(result)})

    def replay(self, result: SearchResult | None = None) -> ReplayResult:
        try:
            self._rebuild()
            if result is not None:
                checked = SearchResult.model_validate(result.model_dump())
                if checked.receipt_sha256 != _search_digest(checked):
                    raise ValueError("查询收据的参数及结果摘要不符")
                if checked.ledger_sha256 != self.sha256:
                    raise ValueError("查询收据属于另一历史台账")
                actual = self.search(checked.query, company=checked.company,
                                     cutoff=checked.cutoff, limit=checked.limit)
                if actual != checked:
                    raise ValueError("原参数重跑的命中、引文、来源绑定或完整决定不符")
        except OSError as exc:
            return ReplayResult(ledger_sha256=self.sha256, status="unavailable", detail=str(exc))
        except (ValueError, KeyError, TypeError) as exc:
            return ReplayResult(ledger_sha256=self.sha256, status="mismatch", detail=str(exc))
        return ReplayResult(ledger_sha256=self.sha256, status="matches",
                            detail="本地原始证据与台账一致；" +
                            ("原查询精确回放一致" if result is not None else "未执行查询回放"))
