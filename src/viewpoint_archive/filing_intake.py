"""Append-only intake for uploaded disclosures; independent of historical eligibility.

Registration preserves the original file by hash. It never edits the frozen
financial ledger or treats a user-supplied date/period as official history proof.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import pdfplumber
from pydantic import Field

from ._financial_pdf import MAX_PDF_BYTES, MAX_PDF_PAGES
from .domain import DocumentMeta, Record
from .filesystem import native_path
from .limits import CHUNK_BYTES, hash_file


class IntakeRecord(Record):
    schema_version: Literal["filing-intake-v1"] = "filing-intake-v1"
    id: str = Field(pattern=r"^intake-[0-9a-f]{64}$")
    document_id: str = ""
    filing_id: str | None = None
    metadata: DocumentMeta
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    pdf_relative_path: str
    registered_at: str
    pages: int = Field(ge=1, le=MAX_PDF_PAGES)
    state: Literal["registered_needs_preparation", "needs_period_confirmation"]
    historical_eligibility: Literal["not_verified"] = "not_verified"
    scope: str = "用户上传材料；注册不等于财务口径绑定或历史公开日认证。"


class IntakeAnalysis(Record):
    schema_version: Literal["filing-intake-analysis-v1"] = "filing-intake-analysis-v1"
    intake_id: str
    source_sha256: str
    reading_packet_sha256: str
    reading_pages: int
    review_pages: tuple[int, ...]
    state: Literal["source_bound_partial", "needs_period_confirmation", "needs_source_binding"]
    dimension_report: dict | None = None
    note_analysis: dict = Field(default_factory=dict)
    coverage: dict
    limitations: tuple[str, ...] = ("上传元数据和日期为用户输入，不自动取得可靠历史资格。",)
    preparation_request_id: str = Field(default="", exclude_if=lambda value: not value)


def _root(config: Path) -> Path:
    config = native_path(config).resolve()
    if not config.is_file():
        raise ValueError("财务工作区配置不存在")
    return config.parent


def _path(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("新材料注册路径越界")
    return native_path(path)


def _encode(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _publish(path: Path, content: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != content:
                raise ValueError("注册材料同名内容不同，未覆盖")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def register_filing(
    config: Path,
    pdf_path: Path,
    metadata: DocumentMeta,
    *,
    filing_id: str | None = None,
    document_id: str = "",
) -> IntakeRecord:
    """Register a disclosure idempotently; missing period stays explicitly unconfirmed."""
    root = _root(config)
    pdf_path = native_path(pdf_path)
    metadata = DocumentMeta.model_validate(metadata.model_dump())
    if metadata.kind != "disclosure" or not metadata.company.strip():
        raise ValueError("仅注册带公司名称的披露材料")
    if filing_id is not None:
        filing_id = filing_id.strip() or None
    if filing_id is not None and not re.fullmatch(r"\d{6}-20\d{2}(?:FY|H1|Q1|Q3)", filing_id):
        raise ValueError("财报编号应如600690-2025FY；期别不明请留空")
    with Path(pdf_path).open("rb") as stream:
        header = stream.read(5)
    if header != b"%PDF-" or Path(pdf_path).stat().st_size > MAX_PDF_BYTES:
        raise ValueError("财报必须为200MB以内的PDF原件")
    with pdfplumber.open(pdf_path) as pdf:
        pages = len(pdf.pages)
        if not 1 <= pages <= MAX_PDF_PAGES:
            raise ValueError(f"PDF 页数须在 1 至 {MAX_PDF_PAGES} 之间，未截断处理")
    sha = hash_file(pdf_path)
    identity = {
        "sha256": sha,
        "metadata": metadata.model_dump(mode="json"),
        "filing_id": filing_id,
        "document_id": document_id,
        "pages": pages,
    }
    identifier = "intake-" + hashlib.sha256(_encode(identity)).hexdigest()
    record_path = _path(root, f"outputs/filing-intake-v1/records/{identifier}.json")
    if record_path.exists():
        return load_intake(config, identifier)
    relative = f"data/filing-intake-v1/objects/{sha}.pdf"
    destination = _path(root, relative)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if hash_file(destination) != sha:
            raise ValueError("注册原件缓存校验失败")
    elif Path(pdf_path).name == f"{sha}.pdf" and Path(pdf_path).parent.name == "sources":
        # Same-volume managed originals share disk blocks; no second large file copy.
        try:
            os.link(pdf_path, destination)
        except FileExistsError:
            if hash_file(destination) != sha:
                raise ValueError("注册原件缓存校验失败")
    else:
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".part", delete=False) as target:
                temporary = Path(target.name)
                with Path(pdf_path).open("rb") as source:
                    while block := source.read(CHUNK_BYTES):
                        target.write(block)
                target.flush()
                os.fsync(target.fileno())
            if hash_file(temporary) != sha:
                raise ValueError("注册过程中原件变化，未保存")
            try:
                os.link(temporary, destination)
            except FileExistsError:
                if hash_file(destination) != sha:
                    raise ValueError("注册原件缓存校验失败")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    record = IntakeRecord(
        id=identifier,
        document_id=document_id,
        filing_id=filing_id,
        metadata=metadata,
        source_sha256=sha,
        pdf_relative_path=relative,
        pages=pages,
        registered_at=datetime.now(timezone.utc).isoformat(),
        state="registered_needs_preparation" if filing_id else "needs_period_confirmation",
    )
    try:
        _publish(record_path, _encode(record.model_dump(mode="json")))
    except ValueError:
        # Concurrent identical imports can differ only in registration timestamps.
        # Existing identity and original-file verification must still pass.
        return load_intake(config, identifier)
    return record


def load_intake(config: Path, identifier: str) -> IntakeRecord:
    if not re.fullmatch(r"intake-[0-9a-f]{64}", identifier):
        raise ValueError("材料注册编号无效")
    root = _root(config)
    record = IntakeRecord.model_validate_json(
        _path(root, f"outputs/filing-intake-v1/records/{identifier}.json").read_bytes()
    )
    source_digest = hash_file(_path(root, record.pdf_relative_path))
    identity = {
        "sha256": record.source_sha256,
        "metadata": record.metadata.model_dump(mode="json"),
        "filing_id": record.filing_id,
        "document_id": record.document_id,
        "pages": record.pages,
    }
    expected = "intake-" + hashlib.sha256(_encode(identity)).hexdigest()
    if (
        record.id != identifier
        or expected != identifier
        or source_digest != record.source_sha256
        or record.pdf_relative_path != f"data/filing-intake-v1/objects/{record.source_sha256}.pdf"
        or record.state
        != ("registered_needs_preparation" if record.filing_id else "needs_period_confirmation")
    ):
        raise ValueError("注册记录或原PDF散列不一致")
    return record


def list_intakes(config: Path) -> tuple[IntakeRecord, ...]:
    directory = _path(_root(config), "outputs/filing-intake-v1/records")
    return tuple(load_intake(config, p.stem) for p in sorted(directory.glob("intake-*.json")))


def intake_material(config: Path, record: IntakeRecord):
    from .pdf_reading import ReadingMaterial

    verified = load_intake(config, record.id)
    return ReadingMaterial(
        verified.id,
        _path(_root(config), verified.pdf_relative_path),
        verified.source_sha256,
        verified.metadata,
    )


def prepare_intake(config: Path, identifier: str, *, progress=None, request_id="") -> IntakeAnalysis:
    """Read the entire source, then bind supported native statement facts independently."""
    from .financial_dimensions import prepare_dimensions
    from .pdf_reading import prepare_material

    root = _root(config)
    record = load_intake(config, identifier)
    if request_id:
        from .prepared_ledger import PreparationRulesChanged, load_latest_preparation

        try:
            existing = load_latest_preparation(config, identifier, request_id=request_id)
        except PreparationRulesChanged:
            existing = None
        if existing is not None:
            return existing[0]
    reading = _path(root, f"outputs/pdf-reading-v2/{record.id}")
    document, receipt = prepare_material(intake_material(config, record), reading, progress=progress)
    from .financial_notes import analyze_notes
    dimensions = None
    if record.filing_id:
        dimensions = prepare_dimensions(
            _path(root, record.pdf_relative_path),
            reading,
            filing_id=record.filing_id,
            expected_sha256=record.source_sha256,
        )
    calculated = sum(d.status == "calculated" for d in dimensions.dimensions) if dimensions else 0
    result = IntakeAnalysis(
        intake_id=record.id,
        source_sha256=record.source_sha256,
        reading_packet_sha256=receipt.packet_sha256,
        reading_pages=receipt.pages,
        review_pages=receipt.review_pages,
        state="needs_period_confirmation"
        if record.filing_id is None
        else "source_bound_partial"
        if dimensions and dimensions.values
        else "needs_source_binding",
        dimension_report=dimensions.model_dump(mode="json") if dimensions else None,
        note_analysis=analyze_notes(document),
        coverage={
            "bound_values": len(dimensions.values) if dimensions else 0,
            "calculated_dimensions": calculated,
            "dimension_gaps": len(dimensions.dimensions) - calculated if dimensions else 0,
            "ocr_pages": receipt.ocr_pages,
            "candidate_pages_omitted": dimensions.omitted_candidate_pages if dimensions else (),
        },
        preparation_request_id=request_id,
    )
    # Publish a self-contained immutable preparation record; original registration is unchanged.
    content = _encode(result.model_dump(mode="json"))
    digest = hashlib.sha256(content).hexdigest()
    _publish(_path(root, f"outputs/filing-intake-v1/preparations/{record.id}-{digest}.json"), content)
    load_intake(config, identifier)
    return result


def list_prepared_filings(config: Path, *, company=None, cutoff=None):
    """Public source-bound ledger interface; original historical ledger is unchanged."""
    from .prepared_ledger import list_prepared_filings as read
    return read(config, company=company, cutoff=cutoff)


def compare_prepared_filings(config: Path, old_id: str, new_id: str, *, cutoff):
    from .prepared_ledger import compare_prepared_filings as compare
    return compare(config, old_id, new_id, cutoff=cutoff)
