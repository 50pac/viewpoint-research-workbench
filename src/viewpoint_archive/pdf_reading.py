"""Immutable, streaming reading packets; raw PDF and old financial proofs stay separate."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pdfplumber

from viewpoint_archive._pdf_reading import READING_VERSION
from viewpoint_archive.domain import Document, DocumentMeta, Record, text_digest
from viewpoint_archive.filesystem import native_path
from viewpoint_archive.limits import hash_file


def _encoded(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def recipe_identity() -> str:
    root = Path(__file__).parent
    source = b"".join((root / name).read_bytes() for name in ("_pdf_reading.py", "corpus.py"))
    return hashlib.sha256(source + pdfplumber.__version__.encode()).hexdigest()


class ReadingReceipt(Record):
    schema_version: str = "pdf-reading-receipt-v2"
    source_sha256: str
    text_sha256: str
    parser: str
    packet: str
    packet_sha256: str
    pages: int
    source_glyphs: int
    visible_glyphs: int
    assigned_glyphs: int
    unassigned_glyphs: int
    duplicate_assignments: int
    numeric_boundary_pages: tuple[int, ...]
    column_pages: tuple[int, ...]
    review_pages: tuple[int, ...]
    ocr_pages: tuple[int, ...]
    warnings: dict[str, int]


class ReadingWriter:
    def __init__(self, directory: Path, *, source_sha256: str):
        self.directory = native_path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.source_sha256 = source_sha256
        self.counts = Counter()
        self.warning_counts = Counter()
        self.column_pages: list[int] = []
        self.numeric_pages: list[int] = []
        self.review_pages: list[int] = []
        self.ocr_pages: list[int] = []
        self.temporary: Path | None = None

    def __enter__(self):
        self.stream = tempfile.NamedTemporaryFile(dir=self.directory, suffix=".part", delete=False)
        self.temporary = Path(self.stream.name)
        self.gz = gzip.GzipFile(filename="", mode="wb", fileobj=self.stream, mtime=0)
        self.gz.write(_encoded({"kind": "header", "schema_version": "pdf-reading-packet-v2",
                                "reading_version": READING_VERSION, "recipe_sha256": recipe_identity(),
                                "source_sha256": self.source_sha256,
                                "parser": f"pdfplumber/{pdfplumber.__version__}"}))
        return self

    def add_page(self, page: dict) -> None:
        number = page["physical_page"]
        if number != self.counts["pages"] + 1:
            raise ValueError("阅读包物理页不连续，拒绝保存")
        quality = page["quality"]
        if (not quality["characters_conserved"] or quality["unassigned_glyphs"]
                or quality["duplicate_assignments"]):
            raise ValueError("阅读页未通过字符完整性检查")
        self.counts["pages"] += 1
        for name in ("source_glyphs", "visible_glyphs", "assigned_glyphs",
                     "unassigned_glyphs", "duplicate_assignments"):
            self.counts[name] += quality[name]
        if page["column_cut"] is not None:
            self.column_pages.append(number)
        if not quality["numeric_tokens_conserved"]:
            self.numeric_pages.append(number)
        if page["warnings"]:
            self.review_pages.append(number)
        for warning in page["warnings"]:
            self.warning_counts[warning["code"]] += 1
            if warning["code"] == "needs_ocr":
                self.ocr_pages.append(number)
        self.gz.write(_encoded({"kind": "page", **page}))

    def finish(self, document: Document) -> ReadingReceipt:
        if document.sha256 != self.source_sha256 or len(document.pages) != self.counts["pages"]:
            raise ValueError("阅读包与原件或完整页数不符")
        summary = {"kind": "summary", "text_sha256": document.text_sha256,
                   "parser": document.parser, "counts": dict(self.counts),
                   "column_pages": self.column_pages, "review_pages": self.review_pages,
                   "numeric_boundary_pages": self.numeric_pages, "ocr_pages": self.ocr_pages,
                   "warnings": dict(self.warning_counts)}
        self.gz.write(_encoded(summary))
        self.gz.close()
        self.stream.flush()
        os.fsync(self.stream.fileno())
        self.stream.close()
        digest = hash_file(self.temporary)
        destination = self.directory / f"reading-{digest}.jsonl.gz"
        try:
            os.link(self.temporary, destination)
        except FileExistsError:
            if hash_file(destination) != digest:
                raise ValueError("阅读包同名内容不同，不覆盖")
        return ReadingReceipt(source_sha256=document.sha256, text_sha256=document.text_sha256,
                              parser=document.parser, packet=destination.name, packet_sha256=digest,
                              pages=self.counts["pages"], source_glyphs=self.counts["source_glyphs"],
                              visible_glyphs=self.counts["visible_glyphs"],
                              assigned_glyphs=self.counts["assigned_glyphs"],
                              unassigned_glyphs=self.counts["unassigned_glyphs"],
                              duplicate_assignments=self.counts["duplicate_assignments"],
                              numeric_boundary_pages=tuple(self.numeric_pages),
                              column_pages=tuple(self.column_pages), review_pages=tuple(self.review_pages),
                              ocr_pages=tuple(self.ocr_pages), warnings=dict(self.warning_counts))

    def __exit__(self, *args):
        try:
            self.gz.close()
        finally:
            self.stream.close()
            if self.temporary is not None:
                self.temporary.unlink(missing_ok=True)


def verify_packet(directory: Path, receipt: ReadingReceipt) -> Path:
    if not re.fullmatch(r"reading-[0-9a-f]{64}\.jsonl\.gz", receipt.packet):
        raise ValueError("阅读包路径无效")
    path = native_path(directory) / receipt.packet
    digest = hash_file(path)
    if digest != receipt.packet_sha256 or path.name != f"reading-{digest}.jsonl.gz":
        raise ValueError("阅读包内容散列不符")
    return path


def packet_page(directory: Path, receipt: ReadingReceipt, physical_page: int) -> dict:
    path = verify_packet(directory, receipt)
    if not 1 <= physical_page <= receipt.pages:
        raise ValueError("阅读页码越界")
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            if record["kind"] == "page" and record["physical_page"] == physical_page:
                return record
    raise ValueError("阅读包中缺少该物理页")


def read_document(path: Path, metadata: DocumentMeta, directory: Path, *, progress=None,
                  expected_sha256: str | None = None, **options
                  ) -> tuple[Document, ReadingReceipt]:
    from viewpoint_archive.corpus import parse_pdf

    digest = hash_file(path)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("当前PDF与来源收据散列不符")
    with ReadingWriter(directory, source_sha256=digest) as writer:
        def capture(page):
            writer.add_page(page)
            if progress is not None:
                progress(page["physical_page"])

        document = parse_pdf(path, metadata, reading_sink=capture, **options)
        return document, writer.finish(document)


@dataclass(frozen=True)
class ReadingMaterial:
    id: str
    path: Path
    sha256: str
    metadata: DocumentMeta


def financial_materials(config: Path) -> tuple[ReadingMaterial, ...]:
    config = Path(config).resolve()
    settings = json.loads(config.read_bytes())
    root = (config.parent / settings["financial_root"]).resolve()
    if not root.is_relative_to(config.parent):
        raise ValueError("财报目录越界")
    manifest = json.loads((root / "manifest.json").read_bytes())
    receipts = json.loads((root / "download-status.json").read_bytes())["items"]
    result = []
    seen = set()
    for item in manifest["items"]:
        identifier = item["id"]
        if not re.fullmatch(r"\d{6}-20\d{2}(?:Q1|Q3|H1|FY)", identifier) or identifier in seen:
            raise ValueError("财报编号重复或无效")
        seen.add(identifier)
        receipt = receipts.get(identifier, {})
        if (receipt.get("status") not in {"downloaded", "cached", "copied_existing"}
                or receipt.get("source_url") != item["url"]
                or not re.fullmatch(r"[0-9a-f]{64}", receipt.get("sha256", ""))):
            raise ValueError(f"财报{identifier}来源收据不完整")
        path = root / "raw" / f"{identifier}.pdf"
        if not path.resolve().is_relative_to(root) or not path.is_file():
            raise ValueError("原财报缺失或路径越界")
        result.append(ReadingMaterial(identifier, path, receipt["sha256"], DocumentMeta(
            company=item["company"], institution=item["institution"], title=item["title"],
            kind="disclosure", published_at=None, source_url=item["url"],
            date_note="全文阅读不代替可靠公开日和历史版本资格核验。")))
    # Uploaded disclosures have an independent registry and remain ineligible for
    # historical comparisons until their publication history is verified.
    from .filing_intake import intake_material, list_intakes
    result.extend(intake_material(config,item) for item in list_intakes(config))
    return tuple(result)


def load_reading_record(directory: Path) -> tuple[Document, ReadingReceipt]:
    directory = native_path(directory)
    pointer = json.loads((directory / "latest.json").read_bytes())
    if not re.fullmatch(r"record-[0-9a-f]{64}\.json", pointer["record"]):
        raise ValueError("阅读记录路径无效")
    data = (directory / pointer["record"]).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if pointer["record"] != f"record-{digest}.json" or pointer["sha256"] != digest:
        raise ValueError("阅读记录散列不符")
    record = json.loads(data)
    document = Document.model_validate(record["document"])
    receipt = ReadingReceipt.model_validate(record["receipt"])
    if (document.sha256 != receipt.source_sha256 or document.text_sha256 != receipt.text_sha256
            or text_digest(document.pages) != receipt.text_sha256 or len(document.pages) != receipt.pages):
        raise ValueError("全文、阅读包与原件标识不一致")
    verify_packet(directory, receipt)
    return document, receipt


def prepare_material(material: ReadingMaterial, directory: Path, *, progress=None, force=False
                     ) -> tuple[Document, ReadingReceipt]:
    directory = native_path(directory)
    if hash_file(material.path) != material.sha256:
        raise ValueError("当前PDF与来源收据散列不符")
    if not force and (directory / "latest.json").exists():
        document, receipt = load_reading_record(directory)
        if (receipt.source_sha256 == material.sha256 and document.meta == material.metadata
                and f"recipe/{recipe_identity()};" in document.parser):
            return document, receipt
    document, receipt = read_document(material.path, material.metadata, directory, progress=progress,
                                     expected_sha256=material.sha256)
    data = _encoded({"document": document.model_dump(mode="json"),
                     "receipt": receipt.model_dump(mode="json")})
    digest = hashlib.sha256(data).hexdigest()
    target = directory / f"record-{digest}.json"
    try:
        with target.open("xb") as stream:
            stream.write(data)
    except FileExistsError:
        if target.read_bytes() != data:
            raise ValueError("阅读记录同名不同内容，不覆盖")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, suffix=".pointer", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(_encoded({"record": target.name, "sha256": digest}))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(directory / "latest.json")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return document, receipt
