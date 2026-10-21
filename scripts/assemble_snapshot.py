"""Reconstruct verified private snapshot volumes without replacing local files.

Download this script, snapshot-volumes.json and every listed .zip.part file into
one folder. Run ``python assemble_snapshot.py`` there, then use the project's
restore_runtime_snapshot.py to validate and restore only runtime materials.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import zipfile
from pathlib import Path

RELEASE_ASSET_LIMIT = 2 * 1024**3
MAX_VOLUME_MANIFEST_BYTES = 32 * 1024**2


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def _safe_name(name):
    if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,179}", name)
            or Path(name).name != name):
        raise ValueError("Invalid snapshot filename; all parts must stay in the download folder")
    return name


def _size(value, *, asset=False):
    if (isinstance(value, bool) or not isinstance(value, int) or value <= 0
            or asset and value >= RELEASE_ASSET_LIMIT):
        raise ValueError("Invalid snapshot byte count or oversized Release asset")
    return value


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Invalid snapshot SHA256")
    return value


def _publish_new_file(source, target):
    if os.name == "nt":
        os.rename(source, target)
    else:
        os.link(source, target)
        source.unlink()


def assemble_snapshot(folder):
    folder = Path(folder).resolve()
    manifest_path = folder / "snapshot-volumes.json"
    if (manifest_path.is_symlink() or manifest_path.is_junction()
            or manifest_path.stat().st_size > MAX_VOLUME_MANIFEST_BYTES):
        raise ValueError("Invalid snapshot volume manifest")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != "workbench-snapshot-volumes-v1":
        raise ValueError("Unsupported snapshot volume manifest")
    output_name = _safe_name(manifest["output_name"])
    if not output_name.endswith(".zip"):
        raise ValueError("Reconstructed snapshot must be a .zip file")
    expected_bytes, expected_sha = _size(manifest["output_bytes"]), _sha(manifest["output_sha256"])
    parts = manifest["parts"]
    if not isinstance(parts, list) or not parts:
        raise ValueError("Snapshot manifest has no volumes")
    for index, row in enumerate(parts, 1):
        if _safe_name(row["name"]) != output_name + f".part{index:02d}":
            raise ValueError("Snapshot volume sequence is missing, duplicated or reordered")
        _size(row["bytes"], asset=True)
        _sha(row["sha256"])
    if sum(row["bytes"] for row in parts) != expected_bytes:
        raise ValueError("Snapshot volume byte counts do not match the complete ZIP")
    target = folder / output_name
    if target.exists() or target.is_symlink():
        if (target.is_symlink() or target.is_junction() or target.stat().st_size != expected_bytes
                or digest(target) != expected_sha):
            raise ValueError("Existing ZIP differs; refusing to overwrite it")
        with zipfile.ZipFile(target) as archive:
            if archive.testzip() is not None:
                raise ValueError("Existing ZIP failed CRC verification")
        return {"zip": str(target), "bytes": expected_bytes, "sha256": expected_sha, "reused": True}
    temporary = target.with_suffix(".zip.partial")
    # Leave an existing interrupted reconstruction available for inspection.
    if temporary.exists() or temporary.is_symlink():
        raise ValueError("An unfinished reconstruction already exists; it has not been overwritten")
    whole, total = hashlib.sha256(), 0
    try:
        with temporary.open("xb") as output:
            for row in parts:
                source = folder / row["name"]
                if source.is_symlink() or source.is_junction() or source.stat().st_size != row["bytes"]:
                    raise ValueError("Snapshot volume is missing or has a different size: " + row["name"])
                value, size = hashlib.sha256(), 0
                with source.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        output.write(block)
                        whole.update(block)
                        value.update(block)
                        size += len(block)
                if size != row["bytes"] or value.hexdigest() != row["sha256"]:
                    raise ValueError("Snapshot volume failed SHA256 verification: " + row["name"])
                total += size
        if total != expected_bytes or whole.hexdigest() != expected_sha:
            raise ValueError("Reconstructed ZIP failed length or SHA256 verification")
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() is not None:
                raise ValueError("Reconstructed ZIP failed CRC verification")
        _publish_new_file(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return {"zip": str(target), "bytes": total, "sha256": expected_sha,
            "parts": len(parts), "reused": False, "zip_crc": "passed"}


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(assemble_snapshot(Path(__file__).resolve().parent), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
