"""Plan and prune result history while preserving originals and evidence files.

Default: print a dry-run plan. Save it with --plan PATH. Apply that exact plan
only after stopping the workbench: --apply --plan PATH --backup-dir DIRECTORY.
No source, reading packet, proof, preparation, configuration or cache is removed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from package_github_snapshot import backup_database, database_fingerprint, digest

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "result-history-retention-v1"
ACTIVE = {"queued", "running", "saving", "parsing", "uploading"}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def fingerprint(db):
    return {"schema": db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall(),
            "tables": database_fingerprint(db)}


def assert_idle(db):
    for table in tables(db) & {"runs", "material_jobs", "online_analysis_jobs"}:
        rows = db.execute(f'SELECT status FROM "{table}"').fetchall()
        if any(row[0] in ACTIVE for row in rows):
            raise ValueError("仍有分析、上传或联网任务，不能清理历史")
    known = {"runs", "snapshots", "attempts", "events", "lookups"}
    for table in tables(db) - known:
        if "run_id" in {r[1] for r in db.execute(f'PRAGMA table_info("{table}")')}:
            raise ValueError("发现尚未支持的任务关联表，拒绝清理：" + table)


def meaningful(value):
    if value.get("status") not in {"completed", "complete", "partial"}:
        return False
    if value.get("findings"):
        return True
    if value.get("legacy") and value.get("legacy_kind") != "analysis":
        return False
    financial = value.get("financial_result") or {}
    for report in financial.get("reports", []):
        if any(v.get("amount_cny") is not None for v in (report.get("dimensions") or {}).get("values", [])):
            return True
        for row in (report.get("analysis") or {}).get("comparisons", []):
            result = row.get("result") or {}
            if result.get("status") == "calculated":
                return True
    return False


def records(db):
    runs = {}
    for identifier, budget, raw, checksum in db.execute(
            "SELECT r.id,r.budget_root,s.value,s.sha256 FROM runs r JOIN snapshots s ON s.seq="
            "(SELECT MAX(seq) FROM snapshots WHERE run_id=r.id)"):
        if hashlib.sha256(raw.encode()).hexdigest() != checksum:
            raise ValueError("当前结果快照校验失败：" + identifier)
        value = json.loads(raw)
        if value.get("id") != identifier:
            raise ValueError("结果编号与索引不一致")
        if not value.get("company"):
            row = db.execute("SELECT json_extract(value,'$.meta.company') FROM documents WHERE id=?",
                             (value.get("new_document_id"),)).fetchone()
            value["company"] = {"name": row[0] if row else ""}
        runs[identifier] = {"value": value, "budget_root": budget}
    if len(runs) != db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]:
        raise ValueError("存在没有结果快照的任务，拒绝裁剪不完整索引")
    legacy = {}
    if "legacy_analysis_index" in tables(db):
        for identifier, path, checksum, raw in db.execute("SELECT id,path,sha256,value FROM legacy_analysis_index"):
            legacy[identifier] = {"value": json.loads(raw), "path": path, "sha256": checksum}
    return runs, legacy


def make_plan(archive, *, selected=None, companies=None, per_company=3):
    archive = Path(archive).resolve()
    if not (archive / "archive.sqlite3").is_file():
        raise ValueError("指定资料库不存在")
    with closing(sqlite3.connect((archive / "archive.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        assert_idle(db)
        runs, legacy = records(db)
        all_records = runs | legacy
        if selected is None:
            selected = []
            for company in companies or ["铜陵有色", "海尔智家", "美的集团"]:
                candidates = []
                for identifier, row in all_records.items():
                    value = row["value"]
                    names = {str(x) for x in (value.get("company") or {}).values() if isinstance(x, str)}
                    if meaningful(value) and any(company in name for name in names):
                        candidates.append((identifier, value))
                candidates.sort(key=lambda r: r[1].get("created_at", ""), reverse=True)
                choices, modes = [], set()
                for identifier, value in candidates:
                    mode = value.get("mode") or "research"
                    if mode not in modes and len(choices) < per_company:
                        choices.append(identifier)
                        modes.add(mode)
                choices.extend(identifier for identifier, _ in candidates
                               if identifier not in choices and len(choices) < per_company)
                selected.extend(choices)
        visible = sorted(set(selected))
        if not visible or any(i not in all_records or not meaningful(all_records[i]["value"]) for i in visible):
            raise ValueError("只能保留存在且有实质分析的已完成或部分完成结果")
        retained = set(i for i in visible if i in runs)
        while True:
            previous = retained.copy()
            for identifier in previous:
                value = runs[identifier]["value"]
                for dependency in (value.get("parent"), runs[identifier]["budget_root"],
                                   (value.get("inherited_analysis") or {}).get("run_id")):
                    if dependency:
                        if dependency not in runs:
                            raise ValueError("修订或预算父任务缺失，不能裁剪")
                        retained.add(dependency)
            budgets = {runs[i]["budget_root"] for i in retained}
            for table in sorted(tables(db) & {"attempts", "lookups"}):
                for run_id, budget in db.execute(f'SELECT run_id,budget_root FROM "{table}"'):
                    if budget in budgets:
                        if run_id not in runs:
                            raise ValueError("预算调用来源任务缺失，不能裁剪")
                        retained.add(run_id)
            if previous == retained:
                break
        for identifier in visible:
            if identifier in legacy:
                row = legacy[identifier]
                if digest(Path(row["path"])) != row["sha256"]:
                    raise ValueError("旧分析原文件与索引不一致")
        summary = [{"id": i, "company": all_records[i]["value"].get("company"),
                    "mode": all_records[i]["value"].get("mode") or "research",
                    "created_at": all_records[i]["value"].get("created_at"),
                    "status": all_records[i]["value"].get("status")} for i in visible]
        return {"schema_version": SCHEMA, "archive": str(archive), "before": fingerprint(db),
                "visible_ids": visible, "retained_run_ids": sorted(retained),
                "hidden_dependency_ids": sorted(retained - set(visible)),
                "retained_legacy_ids": sorted(set(visible) & set(legacy)), "visible_results": summary,
                "delete_run_ids": sorted(set(runs) - retained),
                "delete_legacy_ids": sorted(set(legacy) - set(visible)),
                "files_policy": "不删除任何原件、阅读包、证据、财务准备、配置及模型缓存文件"}


@contextmanager
def service_lock(archive):
    path = archive / "service.lock"
    stream = path.open("a+b")
    try:
        if not path.stat().st_size:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError("请先停止工作台服务，再执行清理") from error
        yield
    finally:
        stream.close()


def immutable_inventory(archive):
    records = []
    for base, directories, files in os.walk(archive):
        for name in directories:
            path = Path(base) / name
            if path.is_symlink() or path.is_junction():
                raise ValueError("资料库包含目录链接，拒绝清理")
        for name in sorted(files):
            path = Path(base) / name
            if path.is_symlink():
                raise ValueError("资料库包含文件链接，拒绝清理")
            if name == "service.lock" or name.startswith("archive.sqlite3"):
                continue
            records.append({"path": path.relative_to(archive).as_posix(),
                            "bytes": path.stat().st_size, "sha256": digest(path)})
    return sorted(records, key=lambda r: r["path"])


def apply_plan(plan, backup_dir):
    if plan.get("schema_version") != SCHEMA:
        raise ValueError("清理计划版本不受支持")
    archive = Path(plan["archive"]).resolve()
    backup_dir = Path(backup_dir).resolve()
    if backup_dir.is_relative_to(archive):
        raise ValueError("备份目录必须位于资料库之外")
    plan_sha = hashlib.sha256(encoded(plan).encode()).hexdigest()
    receipt_path = backup_dir / "prune-receipt.json"
    with service_lock(archive):
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            with closing(sqlite3.connect((archive / "archive.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
                assert_idle(db)
                if receipt.get("plan_sha256") == plan_sha and receipt.get("after") == json.loads(encoded(fingerprint(db))):
                    return dict(receipt, already_applied=True)
            raise ValueError("该备份目录已用于不同状态的清理，不覆盖原备份")
        current = make_plan(archive, selected=plan["visible_ids"])
        if encoded(current) != encoded(plan):
            raise ValueError("资料库或保留策略已变化，请重新生成清理计划")
        if backup_dir.exists() and any(backup_dir.iterdir()):
            raise ValueError("备份目录非空，拒绝覆盖")
        inventory = immutable_inventory(archive)
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / "archive.sqlite3"
        backup_fingerprint = backup_database(archive / "archive.sqlite3", backup)
        manifest = {"created_at": datetime.now(timezone.utc).isoformat(), "plan_sha256": plan_sha,
                    "database": {"path": backup.name, "bytes": backup.stat().st_size,
                                 "sha256": digest(backup), "tables": backup_fingerprint},
                    "unchanged_files": inventory, "restore": "停服后在新目录复制原件与证据，并以此数据库备份恢复；不合并SQLite。"}
        (backup_dir / "backup-manifest.json").write_text(encoded(manifest), encoding="utf-8")
        (backup_dir / "prune-plan.json").write_text(encoded(plan), encoding="utf-8")
        database = archive / "archive.sqlite3"
        before_bytes = database.stat().st_size
        with closing(sqlite3.connect(database, timeout=30)) as db:
            db.execute("BEGIN IMMEDIATE")
            assert_idle(db)
            if encoded(fingerprint(db)) != encoded(plan["before"]):
                raise ValueError("备份后资料库已变化，未执行删除")
            retained = plan["retained_run_ids"]
            db.execute("CREATE TEMP TABLE keep_runs(id TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO keep_runs VALUES(?)", [(i,) for i in retained])
            for table in ("events", "lookups", "attempts"):
                if table in tables(db):
                    condition = " AND run_id!='library'" if table == "events" else ""
                    db.execute(f'DELETE FROM "{table}" WHERE run_id NOT IN (SELECT id FROM keep_runs)' + condition)
            db.execute("DELETE FROM snapshots WHERE run_id NOT IN (SELECT id FROM keep_runs) OR seq NOT IN "
                       "(SELECT MAX(seq) FROM snapshots GROUP BY run_id)")
            db.execute("DELETE FROM runs WHERE id NOT IN (SELECT id FROM keep_runs)")
            if "legacy_analysis_index" in tables(db):
                keep_legacy = set(plan["retained_legacy_ids"])
                for identifier, in db.execute("SELECT id FROM legacy_analysis_index").fetchall():
                    if identifier not in keep_legacy:
                        db.execute("DELETE FROM legacy_analysis_index WHERE id=?", (identifier,))
            if "online_analysis_jobs" in tables(db):
                deleted_jobs = set()
                for identifier, raw in db.execute("SELECT id,value FROM online_analysis_jobs").fetchall():
                    if json.loads(raw).get("analysis_run_id") not in retained:
                        deleted_jobs.add(identifier)
                        db.execute("DELETE FROM online_analysis_jobs WHERE id=?", (identifier,))
            else:
                deleted_jobs = set()
            if "workflow_drafts" in tables(db):
                deleted = set(plan["delete_run_ids"] + plan["delete_legacy_ids"]) | deleted_jobs
                for scope, raw in db.execute("SELECT scope,value FROM workflow_drafts").fetchall():
                    value = json.loads(raw)
                    if any(scope.endswith(":" + identifier) for identifier in deleted):
                        db.execute("DELETE FROM workflow_drafts WHERE scope=?", (scope,))
                        continue
                    cleaned = {key: item for key, item in value.items() if not
                             (isinstance(item, str) and any(item == i or item.endswith(":" + i) for i in deleted))}
                    if cleaned != value:
                        db.execute("UPDATE workflow_drafts SET value=? WHERE scope=?", (encoded(cleaned), scope))
            db.execute("CREATE TABLE IF NOT EXISTS history_retention_hidden(id TEXT PRIMARY KEY,reason TEXT NOT NULL)")
            db.execute("DELETE FROM history_retention_hidden")
            db.executemany("INSERT INTO history_retention_hidden VALUES(?,?)",
                           [(i, "保留结果的修订或预算依赖") for i in plan["hidden_dependency_ids"]])
            db.commit()
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("VACUUM")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("清理后的数据库完整性检查未通过，请保留备份并恢复")
            after = fingerprint(db)
        if inventory != immutable_inventory(archive):
            raise ValueError("清理期间原件或证据文件发生变化，请从备份清单复核")
        receipt = {"schema_version": SCHEMA, "plan_sha256": plan_sha, "before_bytes": before_bytes,
                   "after_bytes": database.stat().st_size, "after": after, "visible_ids": plan["visible_ids"],
                   "retained_run_ids": retained, "hidden_dependency_ids": plan["hidden_dependency_ids"],
                   "originals_and_evidence_unchanged": True, "integrity_check": "ok", "backup": str(backup)}
        receipt_path.write_text(encoded(receipt), encoding="utf-8")
        return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ROOT / "data/archive")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--keep", action="append", help="Explicit visible result ID; repeat for every retained result")
    parser.add_argument("--company", action="append")
    parser.add_argument("--per-company", type=int, default=3)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup-dir", type=Path)
    args = parser.parse_args()
    if not 1 <= args.per_company <= 20:
        parser.error("--per-company must be 1–20")
    if args.apply:
        if not args.plan or not args.backup_dir or args.keep or args.company:
            parser.error("Apply requires --plan and --backup-dir; selection must come from the saved plan")
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        if Path(plan["archive"]).resolve() != args.archive.resolve():
            parser.error("Plan archive does not match --archive")
        result = apply_plan(plan, args.backup_dir)
    else:
        result = make_plan(args.archive, selected=args.keep, companies=args.company, per_company=args.per_company)
        if args.plan:
            if args.plan.exists():
                parser.error("Plan already exists; use a new filename")
            args.plan.parent.mkdir(parents=True, exist_ok=True)
            args.plan.write_text(encoded(result), encoding="utf-8")
    print(encoded(result))


if __name__ == "__main__":
    main()
