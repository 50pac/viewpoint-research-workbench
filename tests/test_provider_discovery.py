from viewpoint_archive.provider import resolve_codex_executable


def test_scheduler_discovers_installed_cli_without_injected_path(tmp_path, monkeypatch):
    monkeypatch.delenv("VIEWPOINT_CODEX_EXECUTABLE", raising=False)
    monkeypatch.setattr("viewpoint_archive.provider.shutil.which", lambda _: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    executable = tmp_path / "OpenAI/Codex/bin/version/codex.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    assert resolve_codex_executable() == str(executable.resolve())


def test_invalid_explicit_path_does_not_silently_select_different_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("VIEWPOINT_CODEX_EXECUTABLE", str(tmp_path / "missing.exe"))
    monkeypatch.setattr("viewpoint_archive.provider.shutil.which", lambda _: "some-other-cli")
    assert resolve_codex_executable() is None
