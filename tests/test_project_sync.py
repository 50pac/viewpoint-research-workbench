import hashlib
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "sync_project.py"
_spec = importlib.util.spec_from_file_location("project_sync_test_module", MODULE_PATH)
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="Git is required")


def test_development_branch_preserves_own_work_and_merges_latest_main(devices):
    remote, first, second = devices
    git(second, "switch", "-c", "feature/period-analysis")
    own = commit(second, "own.txt", "my development work", "Own change")
    git(second, "push", "-u", "origin", "feature/period-analysis")
    main = commit(first, "collaborator.txt", "main collaborator change", "Collaborator change")
    git(first, "push", "origin", "main")
    assert sync.main(["--project", str(second), "--branch", "feature/period-analysis"]) == 0
    assert (second / "own.txt").read_text() == "my development work"
    assert (second / "collaborator.txt").read_text() == "main collaborator change"
    git(second, "merge-base", "--is-ancestor", own, "HEAD")
    git(second, "merge-base", "--is-ancestor", main, "HEAD")
    assert git(remote, "rev-parse", "refs/heads/main") == main
    assert git(remote, "rev-parse", "refs/heads/feature/period-analysis") == own


def test_development_check_is_read_only_and_reports_missing_main(devices):
    _, first, second = devices
    git(second, "switch", "-c", "feature/period-analysis")
    commit(second, "own.txt", "own", "Own change")
    commit(first, "other.txt", "main", "Main change")
    git(first, "push", "origin", "main")
    before = snapshot_tree(second)
    assert sync.main(["--project", str(second), "--branch", "feature/period-analysis", "--check"]) == 1
    assert snapshot_tree(second) == before


@pytest.mark.parametrize("check", [False, True])
def test_frozen_archive_refuses_before_any_git_operation(devices, capsys, monkeypatch, check):
    remote, first, second = devices
    archive = "archive/pre-slim-20261021"
    original = git(first, "rev-parse", "HEAD")
    git(first, "branch", archive, original)
    git(first, "push", "origin", archive)
    git(second, "switch", "-c", archive, original)
    commit(first, "new-main.txt", "main after slimming\n", "New main")
    git(first, "push", "origin", "main")
    before_local = snapshot_tree(second)
    before_remote = snapshot_tree(remote)
    calls = []
    actual_git = sync._git

    def record_git(*args, **kwargs):
        calls.append(args[1:])
        return actual_git(*args, **kwargs)

    monkeypatch.setattr(sync, "_git", record_git)
    arguments = ["--project", str(second), "--branch", archive]
    if check:
        arguments.append("--check")
    assert sync.main(arguments) == 2
    assert "减量前冻结归档分支不得更新" in capsys.readouterr().out
    assert calls == []
    assert snapshot_tree(second) == before_local
    assert snapshot_tree(remote) == before_remote


@pytest.mark.parametrize("branch", ["main", "feature/current"])
def test_frozen_archive_is_not_a_pending_integration_target(devices, capsys, branch):
    remote, first, second = devices
    archive = "archive/pre-slim-20261021"
    # A non-ancestor deliberately exercises the explicit exclusion, independently of ancestry.
    git(first, "switch", "-c", archive)
    frozen = commit(first, "archive-only.txt", "frozen archive\n", "Frozen snapshot")
    git(first, "push", "origin", archive)
    git(first, "switch", "main")
    target = commit(first, "new-main.txt", "active main\n", "Main update")
    git(first, "push", "origin", "main")
    if branch != "main":
        git(second, "switch", "-c", branch)
    assert sync.main(["--project", str(second), "--branch", branch]) == 0
    output = capsys.readouterr().out
    assert archive not in output
    assert "需审查合并" not in output and "待审查的开发分支" not in output
    assert git(second, "rev-parse", "HEAD") == target
    assert not (second / "archive-only.txt").exists()
    assert git(remote, "rev-parse", "refs/heads/" + archive) == frozen


@pytest.mark.parametrize("other", ["feature/other-developer", "archive/pre-slim-20261022"])
@pytest.mark.parametrize("branch", ["main", "feature/current"])
def test_frozen_archive_exclusion_does_not_hide_other_branches(devices, capsys, branch, other):
    _, first, second = devices
    git(first, "switch", "-c", "archive/pre-slim-20261021")
    commit(first, "archive-only.txt", "frozen archive\n", "Frozen snapshot")
    git(first, "push", "origin", "archive/pre-slim-20261021")
    git(first, "switch", "main")
    git(first, "switch", "-c", other)
    commit(first, "other-only.txt", "needs review\n", "Other work")
    git(first, "push", "origin", other)
    if branch != "main":
        git(second, "switch", "-c", branch)
    before_head = git(second, "rev-parse", "HEAD")
    assert sync.main(["--project", str(second), "--branch", branch]) == 1
    output = capsys.readouterr().out
    assert other in output
    assert "archive/pre-slim-20261021" not in output
    assert git(second, "rev-parse", "HEAD") == before_head
    assert not (second / "other-only.txt").exists()
    assert not (second / "archive-only.txt").exists()


def test_development_dirty_work_is_retained(devices):
    _, _, second = devices
    git(second, "switch", "-c", "feature/period-analysis")
    (second / "source.txt").write_text("uncommitted work", encoding="utf-8")
    before = snapshot_tree(second)
    assert sync.main(["--project", str(second), "--branch", "feature/period-analysis"]) == 2
    assert snapshot_tree(second) == before


def test_development_merge_conflict_preserves_both_commits(devices):
    remote, first, second = devices
    git(second, "switch", "-c", "feature/period-analysis")
    own = commit(second, "source.txt", "own change\n", "Own change")
    main = commit(first, "source.txt", "collaborator change\n", "Main change")
    git(first, "push", "origin", "main")
    assert sync.main(["--project", str(second), "--branch", "feature/period-analysis"]) == 2
    assert git(second, "rev-parse", "HEAD") == own
    assert git(second, "rev-parse", "MERGE_HEAD") == main
    assert "<<<<<<<" in (second / "source.txt").read_text()
    assert git(remote, "rev-parse", "refs/heads/main") == main


def git(project, *args):
    environment = os.environ.copy()
    environment.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1")
    result = subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", env=environment, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def commit(project, filename, content, message):
    path = project / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    git(project, "add", "--", filename)
    git(project, "commit", "-m", message)
    return git(project, "rev-parse", "HEAD")


@pytest.fixture
def devices(tmp_path):
    remote = tmp_path / "shared.git"
    remote.mkdir()
    git(remote, "init", "--bare", "--initial-branch=main")
    first = tmp_path / "device-one"
    git(tmp_path, "clone", str(remote), str(first))
    for key, value in (("user.name", "Sync test"), ("user.email", "sync-test@example.invalid"),
                       ("commit.gpgsign", "false"), ("core.autocrlf", "false")):
        git(first, "config", key, value)
    commit(first, ".gitignore", "data/\n.env\n*.sqlite3*\n", "Ignore local runtime files")
    commit(first, "source.txt", "initial\n", "Initial source")
    git(first, "push", "-u", "origin", "main")
    second = tmp_path / "device-two"
    git(tmp_path, "clone", str(remote), str(second))
    for key, value in (("user.name", "Sync test"), ("user.email", "sync-test@example.invalid"),
                       ("commit.gpgsign", "false"), ("core.autocrlf", "false")):
        git(second, "config", key, value)
    return remote, first, second


def snapshot_tree(project):
    """Record contents and mtimes, including Git refs, index and FETCH_HEAD."""
    return {path.relative_to(project).as_posix(): (hashlib.sha256(path.read_bytes()).hexdigest(),
                                                  path.stat().st_mtime_ns)
            for path in project.rglob("*") if path.is_file()}


def test_fast_forward_preserves_ignored_database_credentials_and_sidecars(devices):
    _, first, second = devices
    saved = {}
    for filename in ("data/history.sqlite3", "data/history.sqlite3-wal", "data/history.sqlite3-shm", ".env"):
        path = second / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"local device state, never synchronize")
        saved[filename] = (path.read_bytes(), path.stat().st_mtime_ns)
    target = commit(first, "source.txt", "other device update\n", "Other device update")
    git(first, "push", "origin", "main")
    assert sync.main(["--project", str(second)]) == 0
    assert git(second, "rev-parse", "HEAD") == target
    assert (second / "source.txt").read_text(encoding="utf-8") == "other device update\n"
    for filename, before in saved.items():
        path = second / filename
        assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_check_reads_live_remote_without_writing_refs_index_or_worktree(devices, capsys):
    _, first, second = devices
    before_head = git(second, "rev-parse", "HEAD")
    commit(first, "source.txt", "new remote version\n", "Remote update")
    git(first, "push", "origin", "main")
    before = snapshot_tree(second)
    assert sync.main(["--project", str(second), "--check"]) == 1
    assert "需同步" in capsys.readouterr().out
    assert snapshot_tree(second) == before
    assert git(second, "rev-parse", "HEAD") == before_head


@pytest.mark.parametrize("dirty", ["source.txt", "untracked.txt"])
def test_dirty_worktree_refuses_before_fetch(devices, dirty, capsys):
    _, first, second = devices
    commit(first, "source.txt", "remote\n", "Remote update")
    git(first, "push", "origin", "main")
    (second / dirty).write_text("keep my edit\n", encoding="utf-8")
    before = snapshot_tree(second)
    assert sync.main(["--project", str(second)]) == 2
    assert "未提交或未跟踪" in capsys.readouterr().out
    assert snapshot_tree(second) == before


def test_divergence_retains_both_histories_and_does_not_merge(devices, capsys):
    _, first, second = devices
    local = commit(second, "local.txt", "local commit\n", "Local work")
    remote = commit(first, "remote.txt", "remote commit\n", "Other device work")
    git(first, "push", "origin", "main")
    assert sync.main(["--project", str(second)]) == 2
    assert "已分叉" in capsys.readouterr().out
    assert git(second, "rev-parse", "HEAD") == local
    assert git(second, "rev-parse", "origin/main") == remote
    assert not (second / "remote.txt").exists()
    assert (second / "local.txt").read_text(encoding="utf-8") == "local commit\n"


def test_local_ahead_is_not_reported_synchronized(devices, capsys):
    _, _, second = devices
    local = commit(second, "local.txt", "local commit\n", "Local work")
    assert sync.main(["--project", str(second)]) == 2
    assert "领先远程，尚未同步" in capsys.readouterr().out
    assert git(second, "rev-parse", "HEAD") == local


def test_unmerged_remote_branch_requires_review_without_auto_merge(devices, capsys):
    _, first, second = devices
    target = git(second, "rev-parse", "HEAD")
    git(first, "switch", "-c", "feature/other-developer")
    feature = commit(first, "feature.txt", "unfinished work\n", "Feature work")
    git(first, "push", "-u", "origin", "feature/other-developer")
    # A clone configured to fetch only main must still discover the other branch.
    git(second, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
    assert sync.main(["--project", str(second)]) == 1
    output = capsys.readouterr().out
    assert "需审查合并" in output and "origin/feature/other-developer" in output
    assert git(second, "rev-parse", "origin/feature/other-developer") == feature
    assert git(second, "rev-parse", "HEAD") == target
    assert not (second / "feature.txt").exists()


def test_merged_remote_branch_is_ready(devices):
    _, first, second = devices
    git(first, "switch", "-c", "feature/integrated")
    commit(first, "feature.txt", "reviewed work\n", "Feature work")
    git(first, "push", "-u", "origin", "feature/integrated")
    git(first, "switch", "main")
    git(first, "merge", "--ff-only", "feature/integrated")
    git(first, "push", "origin", "main")
    assert sync.main(["--project", str(second)]) == 0


def test_remote_failure_preserves_main_and_does_not_echo_credentials(devices, capsys):
    _, _, second = devices
    target = git(second, "rev-parse", "HEAD")
    git(second, "remote", "set-url", "origin", "https://secret-token@example.invalid/nonexistent.git")
    git(second, "config", "url." + str(second / "missing") + ".insteadOf", "https://")
    before = (second / "source.txt").read_bytes()
    assert sync.main(["--project", str(second)]) == 2
    output = capsys.readouterr().out
    assert "Git 操作失败" in output
    assert "secret-token" not in output
    assert git(second, "rev-parse", "HEAD") == target
    assert (second / "source.txt").read_bytes() == before


def test_new_remote_runtime_or_credential_paths_are_refused(devices, capsys):
    _, first, second = devices
    target = git(second, "rev-parse", "HEAD")
    path = first / "data" / "history.sqlite3"
    path.parent.mkdir()
    path.write_bytes(b"must not be pulled as runtime data")
    git(first, "add", "--force", "data/history.sqlite3")
    git(first, "commit", "-m", "Accidental runtime commit")
    git(first, "push", "origin", "main")
    assert sync.main(["--project", str(second)]) == 2
    assert "数据库或凭据路径" in capsys.readouterr().out
    assert git(second, "rev-parse", "HEAD") == target
    assert not (second / "data/history.sqlite3").exists()


def test_non_main_is_not_switched_automatically(devices, capsys):
    _, _, second = devices
    git(second, "switch", "-c", "feature/local")
    before = snapshot_tree(second)
    assert sync.main(["--project", str(second)]) == 2
    assert "当前不在 main" in capsys.readouterr().out
    assert snapshot_tree(second) == before


def test_remote_source_does_not_overwrite_a_local_ignored_file(devices):
    _, first, second = devices
    target = git(second, "rev-parse", "HEAD")
    ignored = second / "local-only.txt"
    ignored.write_bytes(b"keep this local file")
    (second / ".git" / "info" / "exclude").write_text("local-only.txt\n", encoding="utf-8")
    commit(first, "local-only.txt", "remote source file\n", "New source file")
    git(first, "push", "origin", "main")
    assert sync.main(["--project", str(second)]) == 2
    assert git(second, "rev-parse", "HEAD") == target
    assert ignored.read_bytes() == b"keep this local file"
