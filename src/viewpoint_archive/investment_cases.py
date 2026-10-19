"""Immutable, integrity-checked local valuation case history; no model calls."""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path

MAX_CASE_BYTES = 5 * 1024 * 1024
_ID = re.compile(r"[0-9a-f]{64}\Z")


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), default=str, allow_nan=False).encode()).hexdigest()


def load_investment_case(root, case_id):
    if not isinstance(case_id, str) or not _ID.fullmatch(case_id):
        raise ValueError("估值案例编号无效")
    path = Path(root) / "investment-cases" / (case_id + ".json")
    if path.is_symlink() or path.stat().st_size > MAX_CASE_BYTES:
        raise ValueError("估值案例不是受支持的本地记录")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != case_id:
        raise ValueError("估值案例文件散列不一致")
    value = json.loads(data)
    proof = value.get("calculation_sha256")
    original = {key: item for key, item in value.items() if key != "calculation_sha256"}
    if not proof or _digest(original) != proof:
        raise ValueError("估值案例计算记录校验失败")
    if not all(key in value for key in ("company", "security_id", "scenarios", "view", "inputs")):
        raise ValueError("估值案例缺少必要内容")
    return value


def save_investment_case(root, value):
    original = {key: item for key, item in value.items() if key != "calculation_sha256"}
    if value.get("calculation_sha256") != _digest(original):
        raise ValueError("不能保存未通过计算记录校验的估值案例")
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode()
    if len(data) > MAX_CASE_BYTES:
        raise ValueError("估值案例超过支持大小")
    identifier = hashlib.sha256(data).hexdigest()
    folder = Path(root) / "investment-cases"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (identifier + ".json")
    if path.exists():
        load_investment_case(root, identifier)
        return identifier
    with tempfile.NamedTemporaryFile(dir=folder, prefix="case-", suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(data)
    try:
        # Immutable identity: a pre-existing target must contain identical bytes.
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError("同编号估值案例内容冲突")
        else:
            temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return identifier


def list_investment_cases(root, *, limit=200):
    folder = Path(root) / "investment-cases"
    if not folder.is_dir():
        return {"cases": [], "issues": []}
    rows, issues = [], []
    paths = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in paths[:limit]:
        try:
            value = load_investment_case(root, path.stem)
            rows.append({"id": path.stem, **{k: value.get(k) for k in
                ("company", "security_id", "as_of", "method", "version")},
                "source_snapshot_id": value.get("inputs", {}).get("source_snapshot_id", "")})
        except (OSError, ValueError, TypeError) as error:
            issues.append({"filename": path.name, "reason": str(error)})
    return {"cases": rows, "issues": issues, "more_records": len(paths) > limit}
