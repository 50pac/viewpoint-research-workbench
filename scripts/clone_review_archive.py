"""Copy a quiescent local archive into a separate experiment, preserving the baseline."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    source, destination = args.source.resolve(), args.destination.resolve()
    data_root = Path(__file__).resolve().parents[1] / "data"
    if not source.is_relative_to(data_root) or not destination.is_relative_to(data_root):
        raise ValueError("评测资料库必须位于本项目 data 目录")
    if destination.exists():
        raise ValueError("目标已存在，拒绝覆盖历史实验")
    if not (source / "archive.sqlite3").is_file():
        raise ValueError("源资料库不存在")
    with sqlite3.connect((source / "archive.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
        if db.execute("SELECT COUNT(*) FROM runs WHERE status IN ('queued','running')").fetchone()[0]:
            raise ValueError("源资料库有未完成任务，暂不复制")
        destination.mkdir(parents=True)
        with sqlite3.connect(destination / "archive.sqlite3") as target:
            db.backup(target)
    for folder in ("sources", "calls"):
        if (source / folder).is_dir():
            shutil.copytree(source / folder, destination / folder)
    with sqlite3.connect(destination / "archive.sqlite3") as db:
        for (value,) in db.execute("SELECT value FROM documents"):
            doc = json.loads(value)
            if hashlib.sha256((destination / "sources" / f"{doc['sha256']}.pdf").read_bytes()).hexdigest() != doc["sha256"]:
                raise ValueError("副本资料校验失败，保留副本供排查")
    (destination / "experiment-origin.json").write_text(json.dumps({
        "source": str(source), "purpose": "原始记录只读保留；新实验单独记账",
        "copied_history": True, "human_verified": False,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Prepared independent experiment: {destination}")


if __name__ == "__main__":
    main()
