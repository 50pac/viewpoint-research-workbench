"""Durable original-first intake and native source locations for five formats.

Office files are read as ZIP/XML data. Formula code, macros and external links are
never executed. Internal block numbers are not claimed to be printed page numbers.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import posixpath
import re
import tempfile
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

from .corpus import MAX_TEXT_CHARACTERS, _parsing_checkpoint
from .domain import Document, DocumentMeta, Page, text_digest
from .limits import (
    CHUNK_BYTES,
    MAX_BATCH_BYTES,
    MAX_FILES,
    file_extension,
    hash_file,
    validate_file_size,
)

NATIVE_RECIPE = "native-locations/v1"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _now():
    return datetime.now(timezone.utc).isoformat()


def source_location_label(document: Document | dict, page: Page | dict | int) -> str:
    """Render a real native locator instead of labelling an Office block a PDF page."""
    pages = document.pages if isinstance(document, Document) else document.get("pages", [])
    if isinstance(page, int):
        page = next((p for p in pages if (p.number if isinstance(p, Page) else p["number"]) == page), None)
    if page is None:
        return "定位缺失"
    location = page.location if isinstance(page, Page) else page.get("location", {})
    number = page.number if isinstance(page, Page) else page["number"]
    if location.get("label"):
        from .evidence_display import natural_location_label
        return natural_location_label(location["label"])
    return f"物理页 {number}"


def source_path(archive, document: Document) -> Path:
    extension = document.format or "pdf"
    return archive.root / "sources" / f"{document.sha256}.{extension}"


def _input_size(item: dict) -> int:
    if item.get("path") is not None:
        return Path(item["path"]).stat().st_size
    stream = item["stream"]
    position = stream.tell()
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(position)
    return size


def validate_batch(items: list[dict]) -> None:
    if not 1 <= len(items) <= MAX_FILES:
        raise ValueError("每批请选择 1 至 20 个文件")
    total = 0
    for item in items:
        file_extension(item["name"])
        size = _input_size(item)
        validate_file_size(size)
        total += size
    if total > MAX_BATCH_BYTES:
        raise ValueError("单批文件合计超过 1 GB 上限")


def save_original(directory: Path, name: str, *, stream=None, path=None, cancelled=None,
                  progress=None, adopt_managed=False) -> tuple[Path, str, int]:
    """Publish one immutable original with a streamed hash, using no full bytes copy."""
    extension = file_extension(name)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    owned = path is not None
    source = Path(path).open("rb") if owned else stream
    if source is None:
        raise ValueError("缺少上传内容")
    temporary = None
    digest = hashlib.sha256()
    size = 0
    try:
        source.seek(0, os.SEEK_END)
        expected_size = source.tell()
        validate_file_size(expected_size)
        if (owned and Path(path).resolve().parent == directory.resolve()
                and re.fullmatch(r"[0-9a-f]{64}", Path(path).stem)):
            existing_digest = hash_file(path, cancelled=cancelled)
            if existing_digest != Path(path).stem:
                raise ValueError("原件缓存校验失败，未重新编号导入")
            return Path(path), existing_digest, expected_size
        if owned and adopt_managed:
            # Download cache and the content-addressed library share one physical file.
            # Arbitrary user files are always copied so later external edits cannot alter it.
            if not Path(path).resolve().is_relative_to(directory.parent.resolve()):
                raise ValueError("仅可复用资料库内部的托管下载原件")
            existing_digest = hash_file(path, cancelled=cancelled)
            destination = directory / f"{existing_digest}.{extension}"
            try:
                os.link(path, destination)
            except FileExistsError:
                if hash_file(destination, cancelled=cancelled) != existing_digest:
                    raise ValueError("原件缓存校验失败，未覆盖")
                # Existing objects already have a single canonical copy; the cached
                # download can reference that same file after hash verification.
                if not os.path.samefile(path, destination):
                    replacement = directory / f"{uuid.uuid4().hex}.part"
                    try:
                        source.close()
                        os.link(destination, replacement)
                        os.replace(replacement, path)
                    finally:
                        replacement.unlink(missing_ok=True)
            return destination, existing_digest, expected_size
        source.seek(0)
        with tempfile.NamedTemporaryFile(dir=directory, suffix=".part", delete=False) as target:
            temporary = Path(target.name)
            while block := source.read(CHUNK_BYTES):
                _parsing_checkpoint(None, cancelled)
                size += len(block)
                validate_file_size(size)
                target.write(block)
                digest.update(block)
                if progress:
                    progress(size)
            validate_file_size(size)
            target.flush()
            os.fsync(target.fileno())
        sha = digest.hexdigest()
        destination = directory / f"{sha}.{extension}"
        try:
            os.link(temporary, destination)
        except FileExistsError:
            if hash_file(destination, cancelled=cancelled) != sha:
                raise ValueError("原件缓存校验失败，未覆盖")
        return destination, sha, size
    finally:
        if owned:
            source.close()
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _safe_package(path: Path):
    package = zipfile.ZipFile(path)
    total = sum(member.file_size for member in package.infolist())
    if total > MAX_BATCH_BYTES:
        package.close()
        raise ValueError("Office 解压内容超过 1 GB 安全上限，未截断处理")
    if any(m.flag_bits & 1 for m in package.infolist()):
        package.close()
        raise ValueError("加密 Office 文件无法读取，请上传未加密副本")
    return package


def _read_xml(package, name):
    content = package.read(name)
    if b"<!DOCTYPE" in content or b"<!ENTITY" in content:
        raise ValueError("不支持带外部实体的 Office XML")
    return ET.fromstring(content)


def _cell_column(number):
    text = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        text = chr(65 + remainder) + text
    return text


def parse_native(path: Path, metadata: DocumentMeta, *, deadline=None, cancelled=None) -> Document:
    extension = file_extension(Path(path).name)
    if extension == "pdf":
        raise ValueError("PDF 请使用物理页解析器")
    validate_file_size(Path(path).stat().st_size)
    pages = []
    gaps = []
    characters = 0

    def add(text, location):
        nonlocal characters
        _parsing_checkpoint(deadline, cancelled)
        characters += len(text)
        if characters > MAX_TEXT_CHARACTERS:
            raise ValueError("抽取文字超过 2000 万字符安全上限，未保留截断结果")
        if text:
            pages.append(Page(number=len(pages) + 1, text=text, status="text", location=location))

    if extension == "docx":
        with _safe_package(path) as package:
            body = _read_xml(package, "word/document.xml").find(_W + "body")
            if body is None:
                raise ValueError("Word 缺少文档正文")
            paragraph = table_number = 0
            for block_number, child in enumerate(body, 1):
                if child.tag == _W + "p":
                    paragraph += 1
                    text = "".join(node.text or "" for node in child.iter(_W + "t"))
                    add(text, {"kind": "paragraph", "paragraph": paragraph, "label": f"Word 正文段落 {paragraph}"})
                elif child.tag == _W + "tbl":
                    table_number += 1
                    for row_number, row in enumerate(child.findall(_W + "tr"), 1):
                        before = row.find(_W + "trPr/" + _W + "gridBefore")
                        column = int(before.attrib.get(_W + "val", 0)) + 1 if before is not None else 1
                        cells = []
                        for cell in row.findall(_W + "tc"):
                            span_node = cell.find(_W + "tcPr/" + _W + "gridSpan")
                            span = int(span_node.attrib.get(_W + "val", 1)) if span_node is not None else 1
                            if span < 1:
                                raise ValueError("Word 表格合并列标识无效")
                            entry = {"column": column, "text": "".join(t.text or "" for t in cell.iter(_W + "t"))}
                            if span > 1:
                                entry["column_end"] = column + span - 1
                            merge = cell.find(_W + "tcPr/" + _W + "vMerge")
                            if merge is not None:
                                entry["vertical_merge"] = merge.attrib.get(_W + "val", "continue")
                            cells.append(entry)
                            column += span
                        add(" | ".join(f"第{cell['column']}列: {cell['text']}" for cell in cells),
                            {"kind": "table", "table": table_number, "row": row_number, "cells": cells,
                             "label": f"Word 表 {table_number}，第 {row_number} 行"})
                elif child.tag != _W + "sectPr":
                    text = "".join(node.text or "" for node in child.iter(_W + "t"))
                    add(text, {"kind": "word_object", "block": block_number,
                               "label": f"Word 嵌套内容块 {block_number}"})
                    gaps.append(f"Word 正文第 {block_number} 内容块为嵌套对象；保留可读文字，内部布局须查看原件。")
            pictures = [name for name in package.namelist() if name.startswith("word/media/")]
            if pictures:
                gaps.append(f"Word 含 {len(pictures)} 个图片对象，未进行 OCR 或图片内容识别。")
            extras = [n for n in package.namelist() if n.startswith(("word/header", "word/footer")) or n in {"word/footnotes.xml", "word/endnotes.xml", "word/comments.xml"}]
            for name in extras:
                if not name.endswith(".xml"):
                    continue
                for index, paragraph in enumerate(_read_xml(package, name).iter(_W + "p"), 1):
                    text = "".join(t.text or "" for t in paragraph.iter(_W + "t"))
                    add(text, {"kind": "paragraph", "part": name, "paragraph": index,
                               "label": f"Word {name} 段落 {index}"})
            if body.findall(".//" + _W + "altChunk"):
                gaps.append("Word 含嵌入文档内容，未解析 altChunk；请另行上传其原件。")
            if body.findall(".//" + _W + "del") or body.findall(".//" + _W + "ins"):
                gaps.append("Word 含修订痕迹；保留插入后的可读正文，删除内容与修订人信息请查看原件。")
    elif extension == "xlsx":
        with _safe_package(path) as package:
            names = set(package.namelist())
            strings = []
            if "xl/sharedStrings.xml" in names:
                with package.open("xl/sharedStrings.xml") as source:
                    for _, element in ET.iterparse(source, events=("end",)):
                        if element.tag == _S + "si":
                            strings.append("".join(node.text or "" for node in element.iter(_S + "t")))
                            element.clear()
            rels = {node.attrib["Id"]: node.attrib["Target"]
                    for node in _read_xml(package, "xl/_rels/workbook.xml.rels")
                    if node.attrib.get("TargetMode") != "External"}
            workbook = _read_xml(package, "xl/workbook.xml")
            for sheet in workbook.findall(_S + "sheets/" + _S + "sheet"):
                name = sheet.attrib.get("name", "未命名工作表")
                target = rels.get(sheet.attrib.get(_R + "id"))
                if not target:
                    gaps.append(f"工作表 {name} 缺少可读内容关联。")
                    continue
                member = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
                if not member.startswith("xl/") or member not in names:
                    raise ValueError("工作表内容路径无效")
                missing = 0
                with package.open(member) as source:
                    for _, row in ET.iterparse(source, events=("end",)):
                        if row.tag != _S + "row":
                            continue
                        cells = []
                        for cell in row.findall(_S + "c"):
                            address = cell.attrib.get("r", "")
                            raw = cell.findtext(_S + "v")
                            formula_node = cell.find(_S + "f")
                            formula = formula_node.text or "" if formula_node is not None else None
                            kind = cell.attrib.get("t", "n")
                            value = raw
                            if kind == "s" and raw is not None:
                                value = strings[int(raw)]
                            elif kind == "inlineStr":
                                value = "".join(n.text or "" for n in cell.iter(_S + "t"))
                            if formula is not None and (raw is None or raw == ""):
                                missing += 1
                            cells.append({"address": address, "value": value, "raw_value": raw,
                                          "type": kind, "style": cell.attrib.get("s"), "formula": formula,
                                          "formula_attributes": formula_node.attrib if formula_node is not None else {},
                                          "cached": formula is None or raw not in (None, "")})
                        label = f"Excel {name}!{cells[0]['address']}:{cells[-1]['address']}" if cells else f"Excel {name} 行 {row.attrib.get('r', '?')}"
                        text = " | ".join(f"{c['address']}: {c['value'] if c['value'] is not None else '[无缓存值]'}"
                                          + (f" [公式 ={c['formula']}]" if c["formula"] is not None else "") for c in cells)
                        add(text, {"kind": "worksheet", "sheet": name, "row": row.attrib.get("r"),
                                   "cells": cells, "label": label})
                        row.clear()
                if missing:
                    gaps.append(f"工作表 {name} 有 {missing} 个公式单元格缺少已有缓存值；保留公式，未计算。")
            if any("externalLink" in n for n in names):
                gaps.append("工作簿含外部链接；仅保留已有值，不访问外部链接。")
            if any(n.startswith(("xl/media/", "xl/charts/")) for n in names):
                gaps.append("工作簿含图片或图表对象；已读取工作表单元格，未识别图片内容或图表显示关系。")
            gaps.append("Excel 保留单元格原值、样式编号与公式；日期序列和显示格式须结合原表复核。")
    else:
        encoding = None
        for candidate in ("utf-8-sig", "gb18030", "utf-16"):
            try:
                with Path(path).open(encoding=candidate) as source:
                    while source.read(CHUNK_BYTES):
                        _parsing_checkpoint(deadline, cancelled)
                encoding = candidate
                break
            except UnicodeError:
                continue
        if encoding is None:
            raise ValueError("文本编码无法可靠识别，请转换为 UTF-8")
        with Path(path).open(encoding=encoding, newline="") as source:
            if extension == "csv":
                csv.field_size_limit(MAX_TEXT_CHARACTERS)
                reader = csv.reader(source)
                last_line = 0
                for row_number, row in enumerate(reader, 1):
                    start_line = last_line + 1
                    last_line = reader.line_num
                    cells = [{"address": f"{_cell_column(i)}{row_number}", "text": value} for i, value in enumerate(row, 1)]
                    add(" | ".join(f"{c['address']}: {c['text']}" for c in cells),
                        {"kind": "csv", "row": row_number, "line_start": start_line, "line_end": last_line,
                         "cells": cells, "label": f"CSV 第 {row_number} 行（原文行 {start_line}—{last_line}）"})
            else:
                for number, line in enumerate(source, 1):
                    if "\x00" in line:
                        raise ValueError("文本包含无法识别的二进制内容，请转换为 UTF-8")
                    add(line.rstrip("\r\n"), {"kind": "line", "line": number, "label": f"文本第 {number} 行"})
    if not pages:
        gaps.append("未提取到可分析文字；空白、扫描图片或不支持对象需要补充可读原件。")
    _parsing_checkpoint(deadline, cancelled)
    digest = hash_file(path, cancelled=cancelled)
    return Document(id=digest[:24], sha256=digest, text_sha256=text_digest(pages), meta=metadata,
                    pages=pages, acquired_at=_now(), parser=f"{NATIVE_RECIPE};{extension}", format=extension, gaps=gaps)


class MaterialLibrary:
    """One durable sequential parsing queue per RunArchive; cancellation never deletes originals."""
    def __init__(self, archive):
        self.archive = archive
        self._guard = threading.RLock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="material-parser")
        self._futures = []
        self._closed = False
        with archive._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS material_jobs (id TEXT PRIMARY KEY, status TEXT NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0, value TEXT NOT NULL)")
            rows = db.execute("SELECT id,value FROM material_jobs WHERE status IN ('saving','queued','parsing')").fetchall()
            for identifier, value in rows:
                job = json.loads(value)
                job.update(status="interrupted", error="上次服务中断；已保存原件可重试。", updated_at=_now())
                db.execute("UPDATE material_jobs SET status=?,value=? WHERE id=?", (job["status"], json.dumps(job, ensure_ascii=False), identifier))

    def _save(self, job):
        job["updated_at"] = _now()
        with self.archive._db() as db:
            db.execute("INSERT INTO material_jobs(id,status,value) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,value=excluded.value",
                       (job["id"], job["status"], json.dumps(job, ensure_ascii=False)))

    def _cancelled(self, identifier):
        with self.archive._db() as db:
            row = db.execute("SELECT cancelled FROM material_jobs WHERE id=?", (identifier,)).fetchone()
        return self._closed or row is None or bool(row[0])

    def jobs(self, company=None):
        with self.archive._db() as db:
            rows = db.execute("SELECT value FROM material_jobs ORDER BY rowid DESC").fetchall()
        return [job for (value,) in rows if (job := json.loads(value)) and (not company or job["metadata"]["company"] == company)]

    def get(self, identifier):
        return next((job for job in self.jobs() if job["id"] == identifier), None)

    def enqueue_batch(self, items):
        items = list(items)
        validate_batch(items)
        result = []
        with self._guard:
            if self._closed:
                raise RuntimeError("资料队列已关闭")
            for item in items:
                metadata = DocumentMeta.model_validate(item["metadata"])
                job = {"id": uuid.uuid4().hex, "name": Path(item["name"]).name,
                       "metadata": metadata.model_dump(mode="json"), "status": "saving", "created_at": _now(),
                       "filing_id": item.get("filing_id"), "document_id": "", "error": "", "attempt": 1,
                       "provenance": item.get("provenance", {})}
                self._save(job)
                try:
                    original, digest, size = save_original(self.archive.root / "sources", item["name"],
                        stream=item.get("stream"), path=item.get("path"), cancelled=lambda: self._cancelled(job["id"]),
                        adopt_managed=bool(item.get("path") and item.get("provenance")
                                           and Path(item["path"]).resolve().is_relative_to(self.archive.root)))
                    job.update(path=str(original), sha256=digest, bytes=size, status="queued")
                except Exception as error:
                    job.update(status="cancelled" if self._cancelled(job["id"]) else "failed", error=str(error))
                self._save(job)
                result.append(dict(job))
                if job["status"] == "queued":
                    self._futures.append(self._pool.submit(self._parse, job["id"]))
        return result

    def _parse(self, identifier):
        job = self.get(identifier)
        if self._cancelled(identifier):
            job.update(status="cancelled")
            self._save(job)
            return
        job.update(status="parsing", error="")
        self._save(job)
        last_progress = 0.0

        def parsing_progress(done, total):
            nonlocal last_progress
            now = time.monotonic()
            # A physical-page receipt is observable work, not a claim that its
            # financial facts have already been understood or verified.
            if done not in (0, total) and now - last_progress < 1:
                return
            job["parsing_progress"] = {"completed_pages": done, "total_pages": total,
                                       "scope": "physical_pages_read"}
            self._save(job)
            last_progress = now

        try:
            document = self.archive.ingest(Path(job["path"]), DocumentMeta.model_validate(job["metadata"]),
                                           cancelled=lambda: self._cancelled(identifier), progress=parsing_progress)
            job.update(document_id=document.id, gaps=document.gaps)
            if document.meta.kind == "disclosure" and document.format == "pdf" and self.archive.financial_config:
                from .filing_intake import register_filing
                try:
                    intake = register_filing(self.archive.financial_config, Path(job["path"]), document.meta,
                                             filing_id=job.get("filing_id"), document_id=document.id)
                    job["intake_id"] = intake.id
                except Exception as error:
                    job["gaps"] = [*job["gaps"], f"正文解析已保存；财务台账登记未完成：{error}"]
                    job["registration_error"] = str(error)
            job["status"] = "cancelled" if self._cancelled(identifier) else "completed"
        except Exception as error:
            job.update(status="cancelled" if self._cancelled(identifier) else "failed", error=str(error))
        self._save(job)

    def cancel(self, identifier):
        with self.archive._db() as db:
            db.execute("UPDATE material_jobs SET cancelled=1 WHERE id=?", (identifier,))
        job = self.get(identifier)
        if job and job["status"] in {"queued", "interrupted"}:
            job.update(status="cancelled", error="用户取消，原件继续保留。")
            self._save(job)

    def retry(self, identifier):
        with self._guard:
            job = self.get(identifier)
            if not job or job["status"] not in {"failed", "cancelled", "interrupted"}:
                raise ValueError("仅失败、取消或中断的解析可重试")
            if not job.get("path") or not Path(job["path"]).is_file():
                raise ValueError("原件尚未保存，请重新上传")
            with self.archive._db() as db:
                db.execute("UPDATE material_jobs SET cancelled=0 WHERE id=?", (identifier,))
            job.update(status="queued", error="", attempt=job.get("attempt", 1) + 1)
            self._save(job)
            self._futures.append(self._pool.submit(self._parse, identifier))
            return job

    def wait_idle(self, timeout=60):
        end = time.monotonic() + timeout
        for future in list(self._futures):
            future.result(timeout=max(0.01, end - time.monotonic()))

    def close(self):
        self._closed = True
        self._pool.shutdown(wait=True, cancel_futures=True)
