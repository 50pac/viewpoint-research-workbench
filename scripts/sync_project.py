"""Check the integrated Git version, or safely fast-forward a clean main branch.

Exit codes: 0 = main matches the remote and all remote branches are integrated;
1 = synchronization or branch review is needed; 2 = refused or failed.
--check queries remote heads without fetching or writing Git/worktree files.
Runtime snapshots, databases and credentials are never synchronized here.
"""
from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path, PurePosixPath

FROZEN_ARCHIVE_BRANCHES = frozenset({"archive/pre-slim-20261021"})


class ProjectSyncError(ValueError):
    """Synchronization cannot proceed without preserving the current state."""


def _git(project: Path, *args: str, allowed=(0,)) -> subprocess.CompletedProcess:
    environment = os.environ.copy()
    environment.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    try:
        result = subprocess.run(
            ["git", "-C", str(project), *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", env=environment, timeout=60,
        )
    except FileNotFoundError as exc:
        raise ProjectSyncError("找不到 Git，请先安装 Git。") from exc
    except subprocess.TimeoutExpired as exc:
        raise ProjectSyncError("Git 操作超时；保留当前文件和提交，请检查网络或本机授权后重试。") from exc
    if result.returncode not in allowed:
        # Git diagnostics may include a credential-bearing URL. Never echo them.
        raise ProjectSyncError("Git 操作失败；保留当前文件和提交，请检查仓库、网络和本机授权后重试。")
    return result


def _require_clean_main(project: Path, expected_branch: str = "main") -> str:
    branch = _git(project, "symbolic-ref", "--quiet", "--short", "HEAD", allowed=(0, 1)).stdout.strip()
    if branch != expected_branch:
        raise ProjectSyncError("当前不在 main；先保留当前改动并审查合并，再切换 main 运行同步。")
    if _git(project, "status", "--porcelain=v1", "-z", "--untracked-files=normal").stdout:
        raise ProjectSyncError("工作区有未提交或未跟踪改动；先保留并提交相关改动，再运行同步。")
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply",
                   "BISECT_START"):
        path = Path(_git(project, "rev-parse", "--git-path", marker).stdout.strip())
        if not path.is_absolute():
            path = project / path
        if path.exists():
            raise ProjectSyncError("存在未完成的合并、变基或历史操作；先保留双方内容并完成处理。")
    return _git(project, "rev-parse", "HEAD").stdout.strip()


def _heads(project: Path, remote: str, *, check: bool) -> dict[str, str]:
    if check:
        result = _git(project, "ls-remote", "--heads", remote)
        prefix = "refs/heads/"
        entries = (line.split("\t", 1) for line in result.stdout.splitlines())
    else:
        # Explicitly fetch every branch, even when this clone originally used --single-branch.
        _git(project, "fetch", "--prune", "--no-tags", remote,
             f"refs/heads/*:refs/remotes/{remote}/*")
        prefix = f"refs/remotes/{remote}/"
        result = _git(project, "for-each-ref", "--format=%(objectname)%09%(refname)%09%(symref)", prefix)
        entries = (line.split("\t", 2) for line in result.stdout.splitlines())
    return {entry[1][len(prefix):]: entry[0] for entry in entries
            if len(entry) >= 2 and entry[1].startswith(prefix) and not (len(entry) > 2 and entry[2])}


def _known(project: Path, revision: str) -> bool:
    return _git(project, "cat-file", "-e", f"{revision}^{{commit}}", allowed=(0, 1, 128)).returncode == 0


def _ancestor(project: Path, before: str, after: str) -> bool:
    return _git(project, "merge-base", "--is-ancestor", before, after, allowed=(0, 1)).returncode == 0


def _protected_path(value: str) -> bool:
    path = PurePosixPath(value.casefold())
    name = path.name
    return (
        (name.startswith(".env") and name != ".env.example")
        or name in {"auth.json", "credentials.json", "credentials", "secrets.toml", "cookies.json",
                    "cookies.txt", "service.lock"}
        or any(suffix in name for suffix in (".sqlite", ".db-wal", ".db-shm", ".db-journal"))
        or path.suffix in {".db", ".key", ".p12", ".pfx", ".pid"}
        or (path.parts and path.parts[0] in {"outputs", ".venv", ".cache", "project-context", "交接"})
        or (path.parts and path.parts[0] == "data"
            and value not in {"data/sample_manifest.json", "data/pairing_checks.json"})
    )


def _development_baseline(root, local, heads, remote, branch, check):
    """Bring main into an explicitly selected development branch, never the reverse."""
    target = heads["main"]
    if not _known(root, target):
        print("需同步：远程 main 已变化；只读检查未获取对象。")
        return 1
    if not _ancestor(root, target, local):
        if check:
            print("需同步：当前开发分支尚未包含最新 main；保留开发提交并合入主分支更新。")
            return 1
        base = _git(root, "merge-base", local, target).stdout.strip()
        changed = _git(root, "diff", "--name-only", "-z", base, target).stdout.split("\0")
        if any(_protected_path(path) for path in changed if path):
            raise ProjectSyncError("主分支更新包含运行资料或凭据路径；需审查，开发分支保持原样。")
        if _require_clean_main(root, branch) != local:
            raise ProjectSyncError("同步期间本地提交已变化，请保留并重新检查。")
        _git(root, "merge", "--no-edit", "--no-overwrite-ignore", target)
        local = _require_clean_main(root, branch)
        if not _ancestor(root, target, local):
            raise ProjectSyncError("开发分支尚未包含目标主分支，请保留双方提交并检查合并。")
        print("已将最新 main 合入当前开发分支，保留开发提交；没有更新或推送 main。")
    pending = [name for name, revision in heads.items()
               if name not in {"main", branch} and name not in FROZEN_ARCHIVE_BRANCHES
               and (not _known(root, revision) or not _ancestor(root, revision, local))]
    if _require_clean_main(root, branch) != local:
        raise ProjectSyncError("检查期间当前开发分支已变化，请重新检查。")
    print(f"开发基线已同步：{branch} 已包含 {remote}/main ({target[:12]})。")
    if pending:
        print("另有待审查的开发分支：" + "、".join(sorted(pending)) + "；没有自动合并或推送主分支。")
        return 1
    return 0


def synchronize(project: Path, *, remote: str = "origin", check: bool = False, branch: str = "main") -> int:
    """Print a concise readiness report; never switch branches, reset or push."""
    if branch in FROZEN_ARCHIVE_BRANCHES:
        raise ProjectSyncError("减量前冻结归档分支不得更新或作为同步目标；请切回 main 或开发分支。")
    project = project.resolve()
    root = Path(_git(project, "rev-parse", "--show-toplevel").stdout.strip()).resolve()
    local = _require_clean_main(root, branch)
    if remote not in _git(root, "remote").stdout.splitlines():
        raise ProjectSyncError("指定的远程名称不存在；请检查本机仓库配置。")
    heads = _heads(root, remote, check=check)
    if "main" not in heads:
        raise ProjectSyncError("远程没有 main；请核对集成分支，当前 main 保持原样。")
    if branch != "main":
        return _development_baseline(root, local, heads, remote, branch, check)
    target = heads["main"]
    target_known = _known(root, target)
    pending = []
    for branch, revision in sorted(heads.items()):
        if branch == "main" or branch in FROZEN_ARCHIVE_BRANCHES or revision == target:
            continue
        if not target_known or not _known(root, revision):
            pending.append(f"{remote}/{branch}（只读检查尚无完整对象，需同步后核实）")
        elif not _ancestor(root, revision, target):
            pending.append(f"{remote}/{branch}")

    if target != local:
        if not target_known:
            if not check:
                raise ProjectSyncError("远程提交对象不完整；main 保持原样，请检查 Git 获取结果。")
            print("需同步：远程 main 已变化；--check 未获取或写入任何提交对象。")
        elif _ancestor(root, local, target):
            if check:
                print("需同步：main 可以安全快进；运行不带 --check 的命令完成同步。")
            else:
                changed = _git(root, "diff", "--name-only", "-z", local, target).stdout.split("\0")
                if any(_protected_path(path) for path in changed if path):
                    raise ProjectSyncError("待同步提交包含运行资料、数据库或凭据路径；需审查，未更新 main。")
                if _require_clean_main(root) != local:
                    raise ProjectSyncError("同步期间本地提交已变化；main 未由本工具更新，请重新检查。")
                _git(root, "merge", "--ff-only", "--no-overwrite-ignore", target)
                if _require_clean_main(root) != target:
                    raise ProjectSyncError("更新后的 main 与目标不一致，请保留当前状态并检查。")
                local = target
                print(f"已快进同步：main = {remote}/main ({target[:12]})。")
        elif _ancestor(root, target, local):
            raise ProjectSyncError("本地 main 领先远程，尚未同步；保留本地提交，审查后推送并核对远端。")
        else:
            raise ProjectSyncError("本地 main 与远程已分叉；保留双方提交，审查合并并测试后推送。")
    else:
        print(f"主分支已一致：main = {remote}/main ({target[:12]})。")

    if pending:
        print("需审查合并：以下远程分支尚未确认纳入远程 main（本工具不会自动合并）：")
        for branch in pending:
            print(f"  {branch}")
    if _require_clean_main(root) != local:
        raise ProjectSyncError("检查期间本地提交已变化；请保留当前状态并重新检查。")
    if target == local and not pending:
        print("开工检查通过：主分支与远程一致，未发现未合入的远程开发分支。")
        return 0
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--remote", default="origin", help="configured remote name (default: origin)")
    parser.add_argument("--branch", default="main", help="explicit current development branch; merge main into it, never push main")
    parser.add_argument("--check", action="store_true", help="read-only remote check; never fetch or update files")
    arguments = parser.parse_args(argv)
    try:
        return synchronize(arguments.project, remote=arguments.remote, check=arguments.check, branch=arguments.branch)
    except ProjectSyncError as exc:
        print(f"未同步：{exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
