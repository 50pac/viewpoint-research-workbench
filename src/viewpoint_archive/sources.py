"""Supplement evidence from the verified official catalog, not a web-wide search."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import time
from collections.abc import Callable
from contextlib import nullcontext
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.limits import CHUNK_BYTES, MAX_FILE_BYTES

MAX_PDF_BYTES = MAX_FILE_BYTES
MAX_REDIRECTS = 5
_WORDS = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+|[a-z0-9]+")
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}\Z")


class SourceFetchError(RuntimeError):
    """An explicit failure, with completed files available for partial-result import."""

    def __init__(self, status: str, message: str, *, completed=None, failures=None):
        super().__init__(message)
        self.status = status
        self.completed: list[tuple[Path, DocumentMeta]] = list(completed or [])
        self.failures: list[dict[str, str]] = list(failures or [])


def _checkpoint(deadline: float, cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise SourceFetchError("cancelled", "已取消官网目录补查")
    if time.monotonic() >= deadline:
        raise SourceFetchError("timeout", "官网目录补查超过截止时间")


def _official_url(url: str) -> str:
    if not isinstance(url, str) or any(ord(char) < 32 or char == "\\" for char in url):
        raise ValueError("官网 URL 格式无效")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname != "static.cninfo.com.cn"
            or parsed.port not in (None, 443) or parsed.username is not None or parsed.password is not None):
        raise ValueError("官网目录补查仅允许 HTTPS static.cninfo.com.cn")
    return url


def _terms(text: str) -> set[str]:
    result = set()
    for word in _WORDS.findall(text.casefold()):
        if word.isascii() or len(word) < 2:
            result.add(word)
        else:
            result.update(word[index:index + 2] for index in range(len(word) - 1))
    return result


def _read_json(path: Path) -> dict:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        return content if isinstance(content, dict) else {}
    except (OSError, ValueError):
        return {}


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.",
                                         suffix=".part", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        temporary.replace(path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _verified_cache(
    path: Path, record: dict, url: str, deadline: float, cancelled: Callable[[], bool]
) -> Path | None:
    if (record.get("source_url") != url or not isinstance(record.get("sha256"), str)
            or record.get("status") not in {"downloaded", "cached"}):
        return None
    try:
        _official_url(record.get("final_url", url))
        with path.open("rb") as stream:
            digest = hashlib.sha256()
            size = 0
            magic = b""
            while chunk := stream.read(CHUNK_BYTES):
                _checkpoint(deadline, cancelled)
                size += len(chunk)
                if size > MAX_PDF_BYTES:
                    return None
                magic = (magic + chunk[:5])[:5]
                digest.update(chunk)
    except (OSError, ValueError):
        return None
    if magic != b"%PDF-" or digest.hexdigest() != record["sha256"]:
        return None
    return path


def stream_pdf(
    client: httpx.Client, url: str, path: Path, deadline: float, cancelled: Callable[[], bool],
    *, url_validator: Callable[[str], str] = _official_url, max_bytes: int = MAX_FILE_BYTES,
) -> dict:
    """Download atomically to disk; never hold a full PDF in memory."""
    current = url_validator(url)
    for redirect in range(MAX_REDIRECTS + 1):
        _checkpoint(deadline, cancelled)
        timeout = min(5.0, deadline - time.monotonic())
        if timeout <= 0:
            raise SourceFetchError("timeout", "官网目录补查超过截止时间")
        with client.stream("GET", current, follow_redirects=False, timeout=httpx.Timeout(timeout),
                           headers={"User-Agent": "viewpoint-archive/0.1 (official catalog lookup)"}) as response:
            _checkpoint(deadline, cancelled)
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location or redirect == MAX_REDIRECTS:
                    raise ValueError("官网重定向缺少地址或超过次数上限")
                current = url_validator(urljoin(current, location))
                continue
            response.raise_for_status()
            declared = response.headers.get("content-length")
            if declared is not None and (int(declared) < 0 or int(declared) > max_bytes):
                raise ValueError("官网 PDF 声明大小超过 200 MB 上限")
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".download-", suffix=".part",
                                                 delete=False) as stream:
                    temporary = Path(stream.name)
                    digest, size, magic = hashlib.sha256(), 0, b""
                    for chunk in response.iter_bytes(chunk_size=CHUNK_BYTES):
                        _checkpoint(deadline, cancelled)
                        size += len(chunk)
                        if size > max_bytes:
                            raise ValueError("官网 PDF 实际大小超过 200 MB 上限")
                        magic = (magic + chunk[:5])[:5]
                        if len(magic) == 5 and magic != b"%PDF-":
                            raise ValueError("官网下载内容不是 PDF")
                        digest.update(chunk)
                        stream.write(chunk)
                _checkpoint(deadline, cancelled)
                if magic != b"%PDF-":
                    raise ValueError("官网下载内容为空或不是 PDF")
                temporary.replace(path)
                return {"status": "downloaded", "source_url": url, "final_url": str(response.url),
                        "acquired_at": datetime.now(timezone.utc).isoformat(),
                        "sha256": digest.hexdigest(), "size_bytes": size}
            finally:
                if temporary is not None and temporary.exists():
                    temporary.unlink()
    raise ValueError("官网重定向超过次数上限")


class OfficialCatalog:
    """Fetch up to three prior disclosures from a fixed verified CNInfo catalog.

    An empty result means this catalog contains no eligible unseen source. It says
    nothing about material elsewhere on the web. Inject a client for offline tests.
    The caller owns an injected client; this class never closes it.
    """

    def __init__(self, manifest_path: Path, *, client: httpx.Client | None = None):
        self.manifest_path = Path(manifest_path)
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or not isinstance(manifest.get("items"), list):
            raise ValueError("官网目录须包含 items 列表")
        if any(not isinstance(item, dict) for item in manifest["items"]):
            raise ValueError("官网目录条目须为对象")
        self._items = manifest["items"]
        self._client = client

    def fetch(
        self, query: str, company: str, cutoff: date, exclude_urls: set[str],
        output_dir: Path, deadline: float, cancelled: Callable[[], bool], limit: int = 3,
    ) -> list[tuple[Path, DocumentMeta]]:
        _checkpoint(deadline, cancelled)
        if limit < 0:
            raise ValueError("官网补查条数不能为负数")
        limit = min(limit, 3)
        query_terms = _terms(query)
        candidates = []
        seen_urls: set[str] = set()
        for item in self._items:
            if (item.get("verified") is not True or item.get("kind") != "disclosure"
                    or item.get("company") != company or item.get("date_conflict")):
                continue
            try:
                url = _official_url(item.get("url"))
                published = date.fromisoformat(item.get("published_at"))
            except (ValueError, TypeError):
                continue
            if published >= cutoff or url in exclude_urls or url in seen_urls:
                continue
            title = item.get("title")
            institution = item.get("institution")
            if not isinstance(title, str) or not title.strip() or not isinstance(institution, str):
                raise ValueError("已核验官网条目缺少标题或机构")
            match_count = len(query_terms & _terms(title))
            candidates.append((bool(match_count), published, match_count, url, item))
            seen_urls.add(url)
        candidates.sort(key=lambda candidate: candidate[:4], reverse=True)
        selected = candidates[:limit]
        if not selected:
            return []

        output_dir = Path(output_dir)
        existing_status = _read_json(self.manifest_path.parent / "download_status.json").get("items", {})
        if not isinstance(existing_status, dict):
            existing_status = {}
        completed: list[tuple[Path, DocumentMeta]] = []
        failures: list[dict[str, str]] = []
        context = nullcontext(self._client) if self._client is not None else httpx.Client(
            follow_redirects=False, trust_env=False,
        )
        with context as client:
            for _matched, published, _score, url, item in selected:
                try:
                    _checkpoint(deadline, cancelled)
                    key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
                    path = output_dir / f"official-{key}.pdf"
                    record_path = path.with_suffix(".json")
                    record = _read_json(record_path)
                    cached_path = _verified_cache(path, record, url, deadline, cancelled)
                    if cached_path is None and _SAFE_ID.fullmatch(str(item.get("id", ""))):
                        record = existing_status.get(item["id"], {})
                        if not isinstance(record, dict):
                            record = {}
                        known_path = self.manifest_path.parent / "raw" / f"{item['id']}.pdf"
                        cached_path = _verified_cache(known_path, record, url, deadline, cancelled)
                    if cached_path is None:
                        record = stream_pdf(client, url, path, deadline, cancelled, max_bytes=MAX_PDF_BYTES)
                    else:
                        record = dict(record, status="cached")
                        if cached_path != path:
                            path.parent.mkdir(parents=True, exist_ok=True)
                            temporary = None
                            try:
                                with cached_path.open("rb") as source, tempfile.NamedTemporaryFile(
                                    dir=path.parent, prefix=".cached-", suffix=".part", delete=False,
                                ) as target:
                                    temporary = Path(target.name)
                                    while chunk := source.read(CHUNK_BYTES):
                                        _checkpoint(deadline, cancelled)
                                        target.write(chunk)
                                _checkpoint(deadline, cancelled)
                                temporary.replace(path)
                            finally:
                                if temporary is not None and temporary.exists():
                                    temporary.unlink()
                    _checkpoint(deadline, cancelled)
                    _atomic_write(record_path, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode())
                    metadata = DocumentMeta(
                        company=company, institution=item["institution"], title=item["title"],
                        kind="disclosure", published_at=published, source_url=url,
                        date_note=item.get("verification_note", "已核验目录中的官网披露日期；非全网最早披露时间"),
                    )
                    completed.append((path, metadata))
                except SourceFetchError as exc:
                    exc.completed = completed
                    exc.failures = failures
                    raise
                except (httpx.HTTPError, OSError, ValueError) as exc:
                    failures.append({"source_url": url, "error_type": type(exc).__name__, "error": str(exc)})
        if failures:
            raise SourceFetchError("failed", f"官网目录补查有 {len(failures)} 份材料下载失败",
                                   completed=completed, failures=failures)
        return completed
