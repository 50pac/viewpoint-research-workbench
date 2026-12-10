"""One capacity policy for upload, download, original storage and parsing."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .filesystem import native_path

MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_BATCH_BYTES = 1024 * 1024 * 1024
MAX_FILES = 20
MAX_PDF_PAGES = 1200
CHUNK_BYTES = 1024 * 1024
SUPPORTED_EXTENSIONS = ("pdf", "docx", "xlsx", "csv", "txt")


def validate_file_size(size: int) -> None:
    if size < 1:
        raise ValueError("文件为空")
    if size > MAX_FILE_BYTES:
        raise ValueError("文件超过单文件 200 MB 上限")


def file_extension(name: str) -> str:
    suffix = Path(name).suffix.lower().lstrip(".")
    if suffix in {"doc", "xls"}:
        raise ValueError("旧版 DOC/XLS 请先转换为 DOCX/XLSX 后上传")
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError("仅支持 PDF、DOCX、XLSX、CSV、TXT")
    return suffix


def hash_file(path: Path, *, cancelled=None) -> str:
    digest = hashlib.sha256()
    with native_path(path).open("rb") as source:
        while block := source.read(CHUNK_BYTES):
            if cancelled and cancelled():
                from .corpus import ParsingStopped
                raise ParsingStopped("cancelled", "已取消文件处理")
            digest.update(block)
    return digest.hexdigest()
