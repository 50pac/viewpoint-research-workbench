"""Fetch selected manifest PDFs with checked redirects and auditable cache states."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from viewpoint_archive.limits import MAX_FILE_BYTES

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ALLOWED_HOSTS = frozenset({"pdf.dfcfw.com", "static.cninfo.com.cn", "www.midea.com.cn", "disc.static.szse.cn"})
MAX_BYTES = MAX_FILE_BYTES
MAX_REDIRECTS = 5
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}\Z")
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                   *(f"LPT{i}" for i in range(1, 10))}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_url(url: str) -> str:
    """Only exact allowed HTTPS origins may receive a request."""
    if any(ord(char) < 32 or char == "\\" for char in url):
        raise ValueError("URL 包含控制字符或反斜杠")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in ALLOWED_HOSTS
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("URL 不在允许的 HTTPS 来源名单中")
    return url


def fetch_pdf(
    client: httpx.Client, url: str, *, max_bytes: int = MAX_BYTES, timeout_seconds: float = 90
) -> tuple[bytes, str]:
    """Check each redirect before following it; cap streamed and declared sizes."""
    deadline = time.monotonic() + timeout_seconds
    current = validate_url(url)
    for redirects in range(MAX_REDIRECTS + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("PDF 下载超过总时限")
        with client.stream(
            "GET", current, follow_redirects=False,
            timeout=httpx.Timeout(min(20.0, remaining)),
            headers={"User-Agent": "viewpoint-archive/0.1 (research sample download)"},
        ) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    raise ValueError("重定向缺少 Location")
                if redirects >= MAX_REDIRECTS:
                    raise ValueError("PDF 下载重定向次数超过上限")
                current = validate_url(urljoin(current, location))
                continue
            response.raise_for_status()
            declared = response.headers.get("content-length")
            if declared is not None and int(declared) > max_bytes:
                raise ValueError("PDF 声明大小超过下载上限")
            content = bytearray()
            for chunk in response.iter_bytes():
                if time.monotonic() >= deadline:
                    raise TimeoutError("PDF 下载超过总时限")
                if len(content) + len(chunk) > max_bytes:
                    raise ValueError("PDF 实际大小超过下载上限")
                content.extend(chunk)
                if len(content) >= 5 and not content.startswith(b"%PDF-"):
                    raise ValueError("下载内容缺少 PDF 文件头")
            if not content.startswith(b"%PDF-"):
                raise ValueError("下载内容为空或缺少 PDF 文件头")
            return bytes(content), str(response.url)
    raise ValueError("PDF 下载重定向次数超过上限")


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.",
                                         suffix=".part", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
        temporary.replace(path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _read_status(path: Path) -> dict:
    if not path.exists():
        return {"schema_version": 1, "items": {}}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("items"), dict):
        raise ValueError("现有下载状态文件格式不受支持，未覆盖")
    return value


def download_samples(
    client: httpx.Client,
    manifest_path: Path,
    output_dir: Path,
    status_path: Path,
    *,
    selected_ids: set[str] | None = None,
    include_unverified: bool = False,
) -> dict:
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("items"), list):
        raise ValueError("样本清单须包含 items 列表")
    entries: dict[str, dict] = {}
    for item in manifest["items"]:
        item_id = item.get("id") if isinstance(item, dict) else None
        if not isinstance(item_id, str) or not _SAFE_ID.fullmatch(item_id):
            raise ValueError("样本 ID 无效，禁止生成文件路径")
        if item_id.split(".")[0].upper() in _RESERVED_NAMES:
            raise ValueError("样本 ID 使用 Windows 保留文件名")
        if item_id in entries:
            raise ValueError(f"样本 ID 重复: {item_id}")
        entries[item_id] = item
    if selected_ids is not None and selected_ids - entries.keys():
        raise ValueError(f"找不到样本 ID: {', '.join(sorted(selected_ids - entries.keys()))}")

    status = _read_status(status_path)
    status["manifest_sha256"] = hashlib.sha256(manifest_bytes).hexdigest()
    for item_id, item in entries.items():
        if selected_ids is not None and item_id not in selected_ids:
            continue
        checked_at = _now()
        previous = status["items"].get(item_id, {})
        record = {"id": item_id, "source_url": item.get("url"), "checked_at": checked_at,
                  "source_verified": item.get("verified") is True}
        if item.get("verified") is not True and not include_unverified:
            record.update(status="skipped_unverified", reason="默认排除未经核验的清单记录")
        else:
            try:
                url = validate_url(item["url"])
                destination = output_dir / f"{item_id}.pdf"
                cached = False
                if destination.exists():
                    with destination.open("rb") as stream:
                        content = stream.read(MAX_BYTES + 1)
                    actual_hash = hashlib.sha256(content).hexdigest()
                    cached = (
                        len(content) <= MAX_BYTES
                        and content.startswith(b"%PDF-")
                        and previous.get("status") in {"downloaded", "cached"}
                        and previous.get("source_url") == url
                        and previous.get("sha256") == actual_hash
                    )
                    record["cache_check"] = "verified" if cached else "unverified_or_hash_mismatch"
                if cached:
                    record.update(status="cached", sha256=actual_hash, size_bytes=len(content),
                                  final_url=previous.get("final_url", url),
                                  acquired_at=previous.get("acquired_at"), path=str(destination))
                else:
                    content, final_url = fetch_pdf(client, url)
                    _atomic_write(destination, content)
                    record.update(status="downloaded", sha256=hashlib.sha256(content).hexdigest(),
                                  size_bytes=len(content), final_url=final_url,
                                  acquired_at=_now(), path=str(destination))
            except Exception as exc:
                record.update(status="failed", error_type=type(exc).__name__, error=str(exc))
        status["items"][item_id] = record
        status["updated_at"] = _now()
        _atomic_write(status_path, (json.dumps(status, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=PROJECT_ROOT / "data" / "sample_manifest.json")
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "data" / "raw")
    parser.add_argument("--status-file", type=Path, default=PROJECT_ROOT / "data" / "download_status.json")
    parser.add_argument("--ids", nargs="+", help="选择样本 ID，可用空格或逗号分隔")
    parser.add_argument("--include-unverified", action="store_true", help="显式纳入未核验记录，状态仍保留其标记")
    args = parser.parse_args(argv)
    selected_ids = {part for value in args.ids for part in value.split(",") if part} if args.ids else None
    try:
        with httpx.Client(follow_redirects=False, trust_env=False) as client:
            status = download_samples(client, args.manifest, args.output_dir, args.status_file,
                                      selected_ids=selected_ids, include_unverified=args.include_unverified)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"无法读取或处理样本清单: {exc}\n")
    selected = [item for key, item in status["items"].items() if selected_ids is None or key in selected_ids]
    for item in selected:
        print(f"{item['id']}: {item['status']}" + (f" ({item['error']})" if "error" in item else ""))
    return 1 if any(item["status"] == "failed" for item in selected) else 0


if __name__ == "__main__":
    raise SystemExit(main())
