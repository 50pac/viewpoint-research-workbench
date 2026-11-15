"""Small isolated fixtures; never inspect a production workspace or database."""
import importlib.util
import json
import os
import stat
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest


SPEC = importlib.util.spec_from_file_location(
    "archive_inactive_workspaces", Path(__file__).parents[1] / "scripts" / "archive_inactive_workspaces.py"
)
cold = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cold)


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "isolated-workspace"
    source = root / "旧副本"
    (source / "nested" / "空目录").mkdir(parents=True)
    (source / "nested" / "原件.txt").write_text("原始材料\nline two\n", encoding="utf-8")
    # Deliberately not a valid database: the archive must treat it as opaque bytes.
    (source / "archive.sqlite3").write_bytes(b"opaque inactive database\x00\xff" * 100)
    (source / "zero.bin").touch()
    live = root / "current"
    live.mkdir()
    (live / "keep.txt").write_bytes(b"protected")
    frozen_time = 1690000000123456700
    for path in sorted(source.rglob("*"), key=lambda p: len(p.parts), reverse=True) + [source]:
        os.utime(path, ns=(frozen_time, frozen_time))
    plan = root / "selection.json"
    plan.write_text(json.dumps({"workspace_root": str(root), "candidates": [{"path": str(source)}],
                                "protected_paths": [str(live)]}, ensure_ascii=False), encoding="utf-8")
    return SimpleNamespace(root=root, source=source, live=live, plan=plan,
                           archive=root / "cold_archive" / "copies.zip", tmp=tmp_path)


def rewrite_archive(path, transform):
    """Rewrite tiny test ZIPs with valid CRCs, including deliberate bad manifests."""
    with zipfile.ZipFile(path) as source:
        members = [(info, source.read(info)) for info in source.infolist()]
    members = transform(members)
    replacement = path.with_suffix(".rewrite")
    with zipfile.ZipFile(replacement, "w") as output:
        for info, content in members:
            output.writestr(info, content)
    os.replace(replacement, path)


def test_round_trip_preserves_nested_empty_unicode_files_and_timestamps(workspace):
    w = workspace
    original_bytes = {p.relative_to(w.root).as_posix(): p.read_bytes()
                      for p in w.source.rglob("*") if p.is_file()}
    original_times = {p.relative_to(w.root).as_posix(): p.stat().st_mtime_ns
                      for p in [w.source, *w.source.rglob("*")]}
    result = cold.build(w.plan, w.archive)
    checked = cold.verify(w.archive, w.plan, check_sources=True)
    receipt = json.loads(Path(result["receipt"]).read_text(encoding="utf-8"))
    assert result["archive_sha256"] == checked["archive_sha256"] == receipt["archive_sha256"]
    assert result["files"] == 3
    assert receipt["source_checked"] is True
    assert all({"dev", "ino", "mtime_ns", "ctime_ns", "nlink", "file_attributes"}
               <= e["metadata"].keys() for e in receipt["entries"])
    destination = w.tmp / "explicit-restore"
    assert cold.restore(w.archive, destination, dry_run=True)["dry_run"] is True
    assert not destination.exists()
    cold.restore(w.archive, destination)
    for name, content in original_bytes.items():
        assert (destination / name).read_bytes() == content
        assert (w.root / name).read_bytes() == content
    for name, mtime in original_times.items():
        assert (destination / name).stat().st_mtime_ns == mtime
    assert (destination / "旧副本" / "nested" / "空目录").is_dir()
    assert not any((destination / "旧副本" / "nested" / "空目录").iterdir())
    assert (w.live / "keep.txt").read_bytes() == b"protected"


def test_build_rejects_source_changes_before_publication(workspace, monkeypatch):
    w = workspace
    original_write = cold.write_source
    mutated = False

    def mutate_after_capture(zf, root, entry):
        nonlocal mutated
        original_write(zf, root, entry)
        if not mutated:
            mutated = True
            (w.source / "late-file.bin").write_bytes(b"arrived while archiving")

    monkeypatch.setattr(cold, "write_source", mutate_after_capture)
    with pytest.raises(ValueError, match="Source file set or metadata changed"):
        cold.build(w.plan, w.archive)
    assert not w.archive.exists()
    assert not Path(str(w.archive) + ".part").exists()
    assert (w.source / "late-file.bin").read_bytes() == b"arrived while archiving"


def test_reparse_points_and_hardlinks_are_refused(workspace, monkeypatch):
    w = workspace
    victim = w.source / "nested"
    real_lstat = Path.lstat

    def reparse_lstat(path):
        details = real_lstat(path)
        if path == victim:
            attrs = {name: getattr(details, name) for name in dir(details) if name.startswith("st_")}
            attrs["st_file_attributes"] = attrs.get("st_file_attributes", 0) | cold.REPARSE
            return SimpleNamespace(**attrs)
        return details

    monkeypatch.setattr(Path, "lstat", reparse_lstat)
    with pytest.raises(ValueError, match="reparse point refused"):
        cold.build(w.plan, w.archive)
    monkeypatch.setattr(Path, "lstat", real_lstat)
    os.link(w.source / "zero.bin", w.tmp / "external-hardlink.bin")
    with pytest.raises(ValueError, match="Hard-linked source file refused"):
        cold.build(w.plan, w.archive)
    assert not w.archive.exists()


@pytest.mark.parametrize("member_name", ["../escaped.txt", "C:/escaped.txt", "旧副本/../escaped.txt"])
def test_restore_rejects_zip_path_traversal_before_creating_destination(workspace, member_name):
    w = workspace
    cold.build(w.plan, w.archive)

    def inject(members):
        manifest = next((i, b) for i, b in members if i.filename == cold.MANIFEST)
        data = json.loads(manifest[1])
        target = next(e for e in data["entries"] if e["type"] == "file")
        old_name = target["path"]
        target["path"] = member_name
        return [(zipfile.ZipInfo(member_name), content) if info.filename == old_name else
                (info, cold.encoded(data)) if info.filename == cold.MANIFEST else (info, content)
                for info, content in members]

    rewrite_archive(w.archive, inject)
    destination = w.tmp / "should-not-exist"
    with pytest.raises(ValueError, match="Unsafe archive member"):
        cold.restore(w.archive, destination)
    assert not destination.exists()
    assert not (w.tmp / "escaped.txt").exists()


def test_verify_detects_content_corruption_even_with_valid_zip_crc(workspace):
    w = workspace
    cold.build(w.plan, w.archive)

    def corrupt(members):
        return [(info, bytes([content[0] ^ 1]) + content[1:])
                if info.filename.endswith("archive.sqlite3") else (info, content)
                for info, content in members]

    rewrite_archive(w.archive, corrupt)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        cold.verify(w.archive)


def test_no_overwrite_and_protected_boundaries(workspace):
    w = workspace
    cold.build(w.plan, w.archive)
    checksum = cold.file_digest(w.archive)
    with pytest.raises(ValueError, match="Refusing to overwrite"):
        cold.build(w.plan, w.archive)
    destination = w.tmp / "nonempty"
    destination.mkdir()
    keep = destination / "keep"
    keep.write_bytes(b"do not overwrite")
    with pytest.raises(ValueError, match="new or empty"):
        cold.restore(w.archive, destination)
    assert keep.read_bytes() == b"do not overwrite"
    plan = json.loads(w.plan.read_text(encoding="utf-8"))
    plan["protected_paths"] = [str(w.source / "nested")]
    w.plan.write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(ValueError, match="protected path"):
        cold.build(w.plan, w.root / "cold_archive" / "other.zip")
    assert cold.file_digest(w.archive) == checksum
    # An ordinary repository can use its ignored cold_archive directory, while
    # accidental archives in tracked/unignored locations are still refused.
    git_root = w.tmp / "isolated-git"
    subprocess.run(["git", "init", "--quiet", str(git_root)], check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    (git_root / ".gitignore").write_text("cold_archive/\ntmp/\n", encoding="utf-8")
    cold.not_in_git_tree(git_root / "cold_archive" / "archive.zip")
    cold.not_in_git_tree(git_root / "tmp" / "restored")
    with pytest.raises(ValueError, match="must be ignored"):
        cold.not_in_git_tree(git_root / "unignored.zip")


def test_manifest_case_collisions_and_symlink_members_are_refused(workspace):
    w = workspace
    cold.build(w.plan, w.archive)

    def insert_case_collision(members):
        data = json.loads(next(content for info, content in members if info.filename == cold.MANIFEST))
        target = next(e for e in data["entries"] if e["path"].endswith("zero.bin"))
        duplicate = dict(target, path=target["path"].replace("zero.bin", "ZERO.bin"))
        data["entries"].append(duplicate)
        return [(info, cold.encoded(data)) if info.filename == cold.MANIFEST else (info, content)
                for info, content in members] + [(zipfile.ZipInfo(duplicate["path"]), b"")]

    original = w.archive.read_bytes()
    rewrite_archive(w.archive, insert_case_collision)
    with pytest.raises(ValueError, match="case-colliding"):
        cold.verify(w.archive)
    w.archive.write_bytes(original)

    def insert_link(members):
        for info, _ in members:
            if info.filename.endswith("zero.bin"):
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
        return members

    rewrite_archive(w.archive, insert_link)
    with pytest.raises(ValueError, match="Link or special ZIP member refused"):
        cold.verify(w.archive)


def test_source_check_rehashes_inactive_files_and_plan_is_bound(workspace):
    w = workspace
    cold.build(w.plan, w.archive)
    path = w.source / "archive.sqlite3"
    before = path.stat()
    content = path.read_bytes()
    path.write_bytes(bytes([content[0] ^ 1]) + content[1:])
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(ValueError, match="Source"):
        cold.verify(w.archive, w.plan, check_sources=True)
    assert cold.verify(w.archive)["source_checked"] is False
    plan = json.loads(w.plan.read_text(encoding="utf-8"))
    plan["protected_paths"].append(str(w.root / "additional-protected-path"))
    w.plan.write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(ValueError, match="does not match the selected plan"):
        cold.verify(w.archive, w.plan)


def test_mixed_file_and_directory_candidates_preserve_protected_sibling(workspace):
    w = workspace
    selected_file = w.source / "archive.sqlite3"
    selected_directory = w.source / "nested"
    protected_sibling = w.source / "zero.bin"
    plan = json.loads(w.plan.read_text(encoding="utf-8"))
    plan["candidates"] = [{"path": str(selected_file)}, {"path": str(selected_directory)}]
    plan["protected_paths"].append(str(protected_sibling))
    w.plan.write_text(json.dumps(plan), encoding="utf-8")
    result = cold.build(w.plan, w.archive)
    assert result["files"] == 2
    verified = cold.verify(w.archive, w.plan, check_sources=True)
    names = {entry["path"] for entry in verified["manifest"]["entries"]}
    assert selected_file.relative_to(w.root).as_posix() in names
    assert selected_directory.relative_to(w.root).as_posix() in names
    assert protected_sibling.relative_to(w.root).as_posix() not in names
    destination = w.tmp / "mixed-restore"
    cold.restore(w.archive, destination)
    assert (destination / selected_file.relative_to(w.root)).read_bytes() == selected_file.read_bytes()
    assert (destination / selected_directory.relative_to(w.root) / "空目录").is_dir()
    assert not (destination / protected_sibling.relative_to(w.root)).exists()
    assert protected_sibling.exists()


def test_ntfs_directory_size_change_is_ignored_but_mtime_change_is_refused(workspace, monkeypatch):
    w = workspace
    empty = w.source / "nested" / "空目录"
    enumerated = set()
    real_lstat = Path.lstat
    real_scandir = os.scandir

    def directory_size_after_enumeration(path):
        details = real_lstat(path)
        if path == empty:
            attrs = {name: getattr(details, name) for name in dir(details) if name.startswith("st_")}
            attrs["st_size"] = 16384 if path in enumerated else 0
            return SimpleNamespace(**attrs)
        return details

    def enumerate_directory(path):
        enumerated.add(Path(path))
        return real_scandir(path)

    monkeypatch.setattr(Path, "lstat", directory_size_after_enumeration)
    monkeypatch.setattr(os, "scandir", enumerate_directory)
    cold.build(w.plan, w.archive)
    verified = cold.verify(w.archive, w.plan, check_sources=True)
    assert all(e["metadata"]["size"] == 0 for e in verified["manifest"]["entries"]
               if e["type"] == "directory")
    destination = w.tmp / "directory-size-restore"
    cold.restore(w.archive, destination)
    assert (destination / empty.relative_to(w.root)).is_dir()
    assert (destination / "旧副本" / "archive.sqlite3").read_bytes() == (w.source / "archive.sqlite3").read_bytes()

    def mutate_directory_mtime(path):
        if Path(path) == empty:
            before = real_lstat(empty)
            os.utime(empty, ns=(before.st_atime_ns, before.st_mtime_ns + 5_000_000_000))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", mutate_directory_mtime)
    with pytest.raises(ValueError, match="Source directory changed while scanning"):
        cold.build(w.plan, w.archive.with_name("must-refuse-changed-directory.zip"))
    assert not w.archive.with_name("must-refuse-changed-directory.zip").exists()


def test_cmd_and_opaque_exe_round_trip_and_early_handle_preflight(workspace, monkeypatch):
    w = workspace
    cmd = w.source / "Start-Background.cmd"
    executable = w.source / "opaque.exe"
    cmd.write_bytes(b"@echo off\r\necho isolated archive fixture\r\n")
    executable.write_bytes(b"MZ\x00opaque executable bytes, never executed\xff")
    cold.build(w.plan, w.archive)
    destination = w.tmp / "windows-executable-name-restore"
    cold.restore(w.archive, destination)
    assert (destination / cmd.relative_to(w.root)).read_bytes() == cmd.read_bytes()
    assert (destination / executable.relative_to(w.root)).read_bytes() == executable.read_bytes()

    real_open = cold.open_source
    opened = []
    second_archive = w.archive.with_name("preflight-refused.zip")

    def refuse_late_file(path, expected):
        opened.append(path)
        assert not Path(str(second_archive) + ".part").exists()
        if path == executable:
            raise ValueError("Synthetic handle incompatibility before body reads")
        return real_open(path, expected)

    def unexpected_write(*args):
        pytest.fail("Compression must not start before all handle preflight checks pass")

    monkeypatch.setattr(cold, "open_source", refuse_late_file)
    monkeypatch.setattr(cold, "write_source", unexpected_write)
    with pytest.raises(ValueError, match="before body reads"):
        cold.build(w.plan, second_archive)
    assert executable in opened and cmd in opened
    assert not second_archive.exists()
    assert not Path(str(second_archive) + ".part").exists()


@pytest.mark.parametrize("selection", ["duplicate", "parent-first", "child-first"])
def test_candidate_overlap_is_refused_in_either_order(workspace, selection):
    w = workspace
    parent, child = str(w.source), str(w.source / "nested")
    paths = {"duplicate": [parent, parent], "parent-first": [parent, child],
             "child-first": [child, parent]}[selection]
    plan = json.loads(w.plan.read_text(encoding="utf-8"))
    plan["candidates"] = [{"path": path} for path in paths]
    w.plan.write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(ValueError, match="Candidate paths overlap"):
        cold.build(w.plan, w.archive)
    assert not w.archive.exists()
