"""Build comparison and blank human-review sheets from explicit AI review data.

Paths inside the review JSON are absolute or relative to the project root.
No model calls, network access, RunArchive initialization or snapshot changes occur.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = {"haier": ("H", "海尔智家"), "midea": ("M", "美的集团")}
TERMINAL = {"completed", "partial", "failed", "cancelled", "interrupted"}
ROW_FIELDS = {"id", "case", "old_finding_id", "new_finding_ids", "old_problem",
              "change", "uncertainty", "ai_status", "review_priority"}


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)


def _path(value: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("材料路径必须是非空字符串")
    path = Path(value)
    return (path if path.is_absolute() else ROOT / path).resolve(strict=True)


def _read(path: Path) -> tuple[dict, dict]:
    raw = path.read_bytes()
    result = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(result, dict):
        raise ValueError(f"JSON必须为对象：{path}")
    return result, {"path": str(path), "sha256": _digest(raw)}


def _snapshot(path: Path) -> tuple[dict, dict]:
    result, provenance = _read(path)
    if not isinstance(result.get("id"), str) or not result["id"]:
        raise ValueError(f"快照缺少运行编号：{path}")
    if result.get("status") not in TERMINAL or not result.get("finished_at"):
        raise ValueError(f"运行尚未终止，不能生成固定复核材料：{path}")
    rows = result.get("findings")
    if not isinstance(rows, list) or any(not isinstance(r, dict) or not r.get("id") for r in rows):
        raise ValueError(f"快照findings无效：{path}")
    ids = [r["id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError(f"快照finding编号重复：{path}")
    return result, provenance


def _citations(finding: dict, side: str) -> list[dict]:
    point = finding.get(side)
    if point is None:
        return []
    expected = point.get("quote", {})
    quote = point.get("verified_quote")
    if quote is None:
        quote = next((q for q in finding.get("quotes", []) if all(
            q.get(k) == expected.get(k) for k in ("document_id", "page", "text"))), None)
    if not isinstance(quote, dict):
        raise ValueError(f"{finding['id']}/{side} 缺少可定位引文")
    text, start, end = quote.get("text"), quote.get("start"), quote.get("end")
    if (not isinstance(text, str) or not text or type(start) is not int or type(end) is not int
            or start < 0 or end != start + len(text) or type(quote.get("page")) is not int
            or quote["page"] < 1 or not quote.get("document_id")
            or any(quote.get(k) != expected.get(k) for k in ("document_id", "page", "text"))):
        raise ValueError(f"{finding['id']}/{side} 引文位置或原文不一致")
    return [{"finding_id": finding["id"], "side": side,
             **{k: quote[k] for k in ("document_id", "page", "start", "end", "text")},
             "source_sha256": quote.get("source_sha256", ""),
             "text_sha256": quote.get("text_sha256", "")}]


def _runtime(archive: Path, snapshot: dict, *, required: bool) -> dict:
    database = archive / "archive.sqlite3"
    if not database.is_file():
        raise ValueError(f"资料库不存在：{database}")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        exists = db.execute("SELECT id FROM runs WHERE id=?", (snapshot["id"],)).fetchone()
        if not exists:
            if required:
                raise ValueError(f"新快照运行不在指定资料库：{snapshot['id']}")
            return {"available": False, "reason": "该资料库没有基线运行，不能推断调用或缓存为零"}
        attempts = db.execute("SELECT id,task,created_at FROM attempts WHERE run_id=? ORDER BY id",
                              (snapshot["id"],)).fetchall()
        events = db.execute("SELECT seq,value,created_at FROM events WHERE run_id=? AND kind='model_cache' ORDER BY seq",
                            (snapshot["id"],)).fetchall()
    caches = [{"seq": seq, "value": json.loads(value), "created_at": at} for seq, value, at in events]
    witness = {"attempts": [list(row) for row in attempts], "cache_events": caches}
    return {"available": True, "new_attempts": len(attempts), "cache_hits": len(caches),
            "cached_tasks": [item["value"].get("task", "unknown") for item in caches],
            "event_witness": witness, "event_witness_sha256": _digest(_json(witness).encode("utf-8"))}


def _markdown(value) -> str:
    return html.escape(str(value), quote=False).replace("\\", "\\\\").replace("|", "\\|").replace(
        "`", "\\`").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")


def _cell(value) -> str:
    value = str(value)
    probe = value.lstrip(" \t\r\n\ufeff\u200b")
    return "'" + value if probe.startswith(("=", "+", "-", "@")) else value


def _elapsed(snapshot: dict) -> str:
    try:
        duration = (datetime.fromisoformat(snapshot["finished_at"]) -
                    datetime.fromisoformat(snapshot["created_at"])).total_seconds()
    except (KeyError, ValueError, TypeError):
        return "未记录"
    return f"{duration:.1f}秒" if duration >= 0 else "时间记录冲突"


def build(review_path: Path, output: Path) -> list[Path]:
    review_path = review_path.resolve(strict=True)
    review, review_provenance = _read(review_path)
    if review.get("reviewer_type") != "AI":
        raise ValueError("此工具只接受reviewer_type=AI，不能伪装人工审核")
    if not isinstance(review.get("reviewed_at"), str):
        raise ValueError("reviewed_at必须明确记录")
    datetime.fromisoformat(review["reviewed_at"].replace("Z", "+00:00"))
    run_notes = review.get("run_notes", [])
    if not isinstance(run_notes, list) or any(not isinstance(s, str) or not s.strip() for s in run_notes):
        raise ValueError("run_notes必须是明确说明的文字列表")
    if not isinstance(review.get("cases"), dict) or set(review["cases"]) != set(CASES):
        raise ValueError("cases必须包含且仅包含haier与midea")
    rows = review.get("rows")
    expected_ids = {f"{prefix}{i:02d}" for prefix, _ in CASES.values() for i in range(1, 9)}
    if (not isinstance(rows, list) or len(rows) != 16 or any(not isinstance(r, dict) for r in rows)
            or {r.get("id") for r in rows} != expected_ids):
        raise ValueError("rows必须恰为H01-H08与M01-M08共16项")
    cases, manifest_cases = {}, {}
    for name, config in review["cases"].items():
        if not isinstance(config, dict) or not {"baseline_snapshot", "new_snapshot", "archive"} <= config.keys():
            raise ValueError(f"{name}缺少快照或资料库路径")
        old, old_hash = _snapshot(_path(config["baseline_snapshot"]))
        new, new_hash = _snapshot(_path(config["new_snapshot"]))
        if len(old["findings"]) != 8:
            raise ValueError(f"{name}基线必须为原来的八条候选")
        if any(not old.get(key) or old[key] != new.get(key) for key in ("old_document_id", "new_document_id")):
            raise ValueError(f"{name}两版运行没有比较相同的两份研报")
        for snapshot in (old, new):
            for key in ("old_document_id", "new_document_id"):
                company = snapshot.get("sources", {}).get(snapshot[key], {}).get("company")
                if company and company != CASES[name][1]:
                    raise ValueError(f"{name}快照公司与指定案例不一致")
        archive = _path(config["archive"])
        if not archive.is_dir():
            raise ValueError(f"archive不是文件夹：{archive}")
        runtime = {"baseline": _runtime(archive, old, required=False),
                   "new": _runtime(archive, new, required=True)}
        cases[name] = {"old": old, "new": new, "runtime": runtime}
        manifest_cases[name] = {"baseline_snapshot": old_hash, "new_snapshot": new_hash,
                                "archive": str(archive), "runtime": runtime}

    fields = ["id", "case", "baseline_run_id", "old_finding_id", "new_run_id", "new_finding_ids",
              "old_problem", "change", "uncertainty", "ai_status", "review_priority",
              "baseline_old_quotes", "baseline_new_quotes", "revised_old_quotes", "revised_new_quotes",
              "reviewed_at", "reviewer_type", "human_label", "reviewer", "review_note", "status"]
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    table = ["| 编号 | 原候选问题 | 本轮变化 | AI初审状态 | 待核不确定性 | 优先级 | 新结果 |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for row in sorted(rows, key=lambda r: r["id"]):
        if set(row) != ROW_FIELDS:
            raise ValueError(f"{row['id']}字段必须恰为{sorted(ROW_FIELDS)}")
        name = row["case"]
        if name not in CASES or not row["id"].startswith(CASES[name][0]):
            raise ValueError(f"{row['id']}与case不对应")
        case = cases[name]
        baseline = case["old"]["findings"][int(row["id"][1:]) - 1]
        if row["old_finding_id"] != baseline["id"]:
            raise ValueError(f"{row['id']}没有保留原顺序及finding编号")
        new_ids = row["new_finding_ids"]
        if not isinstance(new_ids, list) or any(not isinstance(s, str) for s in new_ids) or len(new_ids) != len(set(new_ids)):
            raise ValueError(f"{row['id']}新finding列表无效或重复")
        index = {f["id"]: f for f in case["new"]["findings"]}
        if any(id not in index for id in new_ids):
            raise ValueError(f"{row['id']}引用了不存在的新finding编号")
        for key in ("old_problem", "change", "uncertainty", "ai_status", "review_priority"):
            if not isinstance(row[key], str) or not row[key].strip():
                raise ValueError(f"{row['id']}/{key}必须为明确文字，不能由工具代填结论")
        if row["review_priority"] not in {"high", "medium", "low"}:
            raise ValueError(f"{row['id']}review_priority须为high/medium/low")
        record = {**row, "baseline_run_id": case["old"]["id"], "new_run_id": case["new"]["id"],
                  "new_finding_ids": ",".join(new_ids), "reviewed_at": review["reviewed_at"],
                  "reviewer_type": "AI", "human_label": "", "reviewer": "", "review_note": "", "status": "UNREVIEWED"}
        for side in ("old", "new"):
            record[f"baseline_{side}_quotes"] = _json(_citations(baseline, side))
            record[f"revised_{side}_quotes"] = _json([q for id in new_ids for q in _citations(index[id], side)])
        writer.writerow({key: _cell(record[key]) for key in fields})
        table.append("| " + " | ".join(_markdown(value) for value in (
            row["id"], row["old_problem"], row["change"], row["ai_status"], row["uncertainty"],
            row["review_priority"], ", ".join(new_ids) or "无对应项，待核")) + " |")

    lines = ["# 配对修订前后对照", "", f"AI初审时间：{_markdown(review['reviewed_at'])}。",
             "所有审查判断逐字来自指定review JSON；工具仅核对编号、引文位置并整理材料，不生成金融结论。",
             "", "## 运行情况", "", "| 案例 | 版本 | 运行状态 | 候选数 | 新模型尝试 | 缓存命中 | 任务预算累计 | 耗时 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for name, case in cases.items():
        for key, label in (("old", "基线"), ("new", "修订结果")):
            snap, runtime = case[key], case["runtime"]["baseline" if key == "old" else "new"]
            calls = runtime["new_attempts"] if runtime["available"] else "未查得"
            cache = runtime["cache_hits"] if runtime["available"] else "未查得"
            lines.append("| " + " | ".join(_markdown(v) for v in (
                CASES[name][1], label, snap["status"], len(snap["findings"]), calls, cache,
                snap.get("budget_used", "未记录"), _elapsed(snap))) + " |")
    lines.extend(["", "新模型尝试包含失败调用；任务预算累计可能包含同一任务的前代。缓存次数按model_cache事件计，未查得不等于零。",
                  "完成状态仅说明流程结束，不能证明观点正确。耗时为该次运行墙钟时间；缓存后运行不代表首次处理耗时。",
                  "原始运行编号、快照散列和缓存事件证据见配套manifest。", "",
                  *[_markdown(note) + "\n" for note in run_notes], "## 16条前后对照", "", *table,
                  "", "## 人工审核说明", "", "配套CSV的human_label、reviewer、review_note全部为空，status全部为UNREVIEWED。",
                  "AI状态及优先级只用于安排复核，不是人工金标准，也不是准确率。请对照原文确认配对、变化类型、指标及期间，并补记系统遗漏。",
                  "引用列保存前后两版的旧侧／新侧原文、物理页码、文档编号及冻结文本位置；位置格式校验不等于语义正确或重新核验PDF。",
                  "同一基线候选可拆成多条新结果；新finding为空明确表示当前没有对应项，不推断问题已解决。", ""])
    payloads = {"配对修订前后对照.md": "\n".join(lines).encode("utf-8"),
                "配对修订-人工复核.csv": buffer.getvalue().encode("utf-8-sig")}
    manifest = {"schema_version": 1, "reviewer_type": "AI", "reviewed_at": review["reviewed_at"],
                "review_input": review_provenance, "cases": manifest_cases, "row_count": 16,
                "human_review_status": "UNREVIEWED", "outputs": {name: {"sha256": _digest(raw)} for name, raw in payloads.items()}}
    payloads["配对修订-manifest.json"] = _json(manifest).encode("utf-8")
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    for name, raw in payloads.items():
        (output / name).write_bytes(raw)
    return [output / name for name in payloads]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "outputs")
    args = parser.parse_args()
    for path in build(args.review, args.output):
        print(path)


if __name__ == "__main__":
    main()
