"""Supervisor safety and recovery tests; no real task, process or service is touched."""

import importlib.util
import json
import socket
import sqlite3
import struct
import subprocess
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def service(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts" / "workbench_service.py"
    spec = importlib.util.spec_from_file_location("isolated_workbench_service", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "project with spaces"
    runtime = root / "service"
    runtime.mkdir(parents=True)
    python = root / "venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    pythonw = python.with_name("pythonw.exe")
    pythonw.touch()
    app = root / "app.py"
    app.touch()
    for key, value in {"ROOT": root, "SERVICE": runtime, "STOP": runtime / "stop.request",
                       "STATE": runtime / "supervisor.json", "PYTHON": python,
                       "PYTHONW": pythonw, "APP": app}.items():
        monkeypatch.setattr(module, key, value)
    for key in module.CONFIG_KEYS:
        monkeypatch.delenv(key, raising=False)
    clock = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(module, "_listeners", lambda: [])
    monkeypatch.setattr(module, "_healthy", lambda: False)
    monkeypatch.setattr(module, "_lock", nullcontext)
    real_active_runs = module._active_runs
    module.test_listeners = module._listeners
    monkeypatch.setattr(module, "_active_runs", lambda: 0)

    def forbidden(*args, **kwargs):
        pytest.fail("A real process/task/network operation must be mocked in supervisor tests")

    monkeypatch.setattr(module, "_spawn", forbidden)
    monkeypatch.setattr(module, "_task", forbidden)
    monkeypatch.setattr(module.subprocess, "run", forbidden)
    monkeypatch.setattr(module.subprocess, "Popen", forbidden)
    monkeypatch.setattr(module.urllib.request, "build_opener", forbidden)
    module.test_clock = clock
    module.test_active_runs = real_active_runs
    return module


def child(pid=345, code=None):
    return SimpleNamespace(pid=pid, poll=lambda: code)


def state(service):
    return json.loads(service.STATE.read_text(encoding="utf-8"))


def listener(service, pid=345, app=None, executable=None):
    executable = str(executable or service.PYTHON)
    args = [executable, "-m", "streamlit", "run", str(app or service.APP)]
    return {"owner": pid, "chain": [{"pid": pid, "executable": executable,
                                      "command": subprocess.list2cmdline(args)}]}


def test_exited_child_waits_before_restarting_and_then_recovers(service, monkeypatch):
    supervisor = service.Supervisor()
    supervisor.child = child(code=7)
    supervisor.starts = 1
    spawned = []
    monkeypatch.setattr(service, "_spawn", lambda: spawned.append(child(678)) or spawned[-1])
    assert supervisor.step()
    assert state(service)["status"] == "restart_wait"
    assert state(service)["exit_code"] == 7
    assert state(service)["retry_seconds"] == 5
    assert supervisor.child is None
    service.test_clock[0] += 4
    assert supervisor.step()
    assert spawned == []
    service.test_clock[0] += 1
    assert supervisor.step()
    assert supervisor.child.pid == 678
    assert state(service)["status"] == "starting"
    assert state(service)["restarts"] == 1
    monkeypatch.setattr(service, "_healthy", lambda: True)
    monkeypatch.setattr(service, "_listeners", lambda: [listener(service, pid=678)])
    assert supervisor.step()
    assert state(service)["status"] == "running"
    assert supervisor.failures == 0


@pytest.mark.parametrize("failures,delay", [(0, 5), (1, 10), (2, 20), (3, 40), (4, 60), (40, 60)])
def test_repeated_crashes_have_bounded_backoff(service, failures, delay):
    supervisor = service.Supervisor()
    supervisor.child = child(code=1)
    supervisor.failures = failures
    assert supervisor.step()
    assert state(service)["retry_seconds"] == delay
    assert supervisor.next_start == service.test_clock[0] + delay


def test_live_slow_child_is_never_killed_or_duplicated(service):
    supervisor = service.Supervisor()
    process = supervisor.child = child()
    supervisor.verified = True
    for _ in range(4):
        service.test_clock[0] += 300
        assert supervisor.step()
        assert supervisor.child is process
        assert state(service)["status"] == "starting_or_unresponsive"
    assert supervisor.starts == 0
    assert supervisor.failures == 0


def test_foreign_listener_is_left_untouched(service, monkeypatch):
    other = listener(service, app=service.ROOT / "unrelated.py", executable="C:/other/python.exe")
    monkeypatch.setattr(service, "_listeners", lambda: [other])
    assert service.Supervisor().step()
    assert state(service)["status"] == "port_conflict"
    assert state(service)["starts"] == 0


def test_existing_owned_listener_is_reused_without_spawn(service, monkeypatch):
    monkeypatch.setattr(service, "_listeners", lambda: [listener(service)])
    monkeypatch.setattr(service, "_healthy", lambda: True)
    assert service.Supervisor().step()
    assert state(service)["status"] == "running"
    assert state(service)["reused"] is True
    assert state(service)["starts"] == 0


def test_listener_appearing_during_startup_lock_prevents_duplicate(service, monkeypatch):
    observations = iter([[], [listener(service)]])
    monkeypatch.setattr(service, "_listeners", lambda: next(observations))
    supervisor = service.Supervisor()
    assert supervisor.step()
    assert supervisor.child is None
    assert supervisor.starts == 0


def test_live_owner_is_reverified_after_thirty_seconds(service, monkeypatch):
    queries = []

    def owners():
        queries.append(service.test_clock[0])
        return [listener(service)] if len(queries) == 1 else [
            listener(service, app=service.ROOT / "other.py", executable="C:/other/python.exe")]

    monkeypatch.setattr(service, "_listeners", owners)
    monkeypatch.setattr(service, "_healthy", lambda: True)
    supervisor = service.Supervisor()
    supervisor.child = child()
    assert supervisor.step()
    assert state(service)["status"] == "running"
    service.test_clock[0] += 29
    assert supervisor.step()
    assert len(queries) == 1
    service.test_clock[0] += 1
    assert supervisor.step()
    assert len(queries) == 2
    assert not supervisor.verified
    assert state(service)["status"] != "running"


def test_stale_pid_file_cannot_authorize_killing_foreign_process(service, monkeypatch):
    (service.SERVICE / "streamlit.pid").write_text("99999\n", encoding="ascii")
    monkeypatch.setattr(service, "_listeners", lambda: [
        listener(service, pid=99999, app=service.ROOT / "other.py", executable="C:/other/python.exe")])
    with pytest.raises(RuntimeError, match="another/unverified"):
        service._stop_owned()


def test_stop_targets_verified_live_owner_instead_of_stale_pid_file(service, monkeypatch):
    (service.SERVICE / "streamlit.pid").write_text("99999\n", encoding="ascii")
    monkeypatch.setattr(service, "_listeners", lambda: [listener(service, pid=456)])
    calls = []
    monkeypatch.setattr(service.subprocess, "run", lambda args, **kwargs: (
        calls.append(args) or SimpleNamespace(returncode=0)))
    service._stop_owned()
    assert calls == [["taskkill.exe", "/PID", "456", "/T", "/F"]]


def test_mixed_port_owners_never_authorize_a_stop(service, monkeypatch):
    monkeypatch.setattr(service, "_listeners", lambda: [listener(service),
        listener(service, pid=456, app=service.ROOT / "other.py", executable="C:/other/python.exe")])
    with pytest.raises(RuntimeError, match="another/unverified"):
        service._stop_owned()


def test_explicit_supervisor_stop_is_terminal(service, monkeypatch):
    service.STOP.write_text("intentional", encoding="utf-8")
    stops = []
    monkeypatch.setattr(service, "_stop_owned", lambda: stops.append(True))
    supervisor = service.Supervisor()
    supervisor.child = child()
    assert supervisor.step() is False
    assert stops == [True]
    assert state(service)["status"] == "stopped"
    assert state(service)["reason"] == "explicit_stop"


def test_active_analysis_defers_stop_request_and_retains_child(service, monkeypatch):
    service.STOP.write_text("intentional", encoding="utf-8")
    monkeypatch.setattr(service, "_active_runs", lambda: 1)
    monkeypatch.setattr(service, "_stop_owned", lambda: pytest.fail("Active analysis was killed"))
    supervisor = service.Supervisor()
    process = supervisor.child = child()
    assert supervisor.step()
    assert supervisor.child is process
    assert state(service)["status"] == "stop_deferred"


def test_stop_command_refuses_active_analysis_before_writing_request(service, monkeypatch):
    monkeypatch.setattr(service, "_active_runs", lambda: 1)
    with pytest.raises(RuntimeError, match="analysis is active"):
        service._stop()
    assert not service.STOP.exists()


def test_stop_command_respects_intentional_stop_and_disables_task(service, monkeypatch):
    tasks = []
    monkeypatch.setattr(service, "_task", lambda action: tasks.append(action) or {})
    service._stop()
    assert service.STOP.exists()
    assert tasks == ["Stop"]


def test_stop_rechecks_active_work_started_during_shutdown(service, monkeypatch):
    checks = iter([0, 1])
    monkeypatch.setattr(service, "_active_runs", lambda: next(checks))
    with pytest.raises(RuntimeError, match="analysis|Analysis"):
        service._stop()


@pytest.mark.parametrize("value", [["VIEWPOINT_MODEL"], {"PATH": "untrusted"},
                                   {"VIEWPOINT_MODEL": 7}, {"OPENAI_API_KEY": "do-not-persist"}])
def test_runtime_config_rejects_nonallowlisted_or_nonstring_values(service, value):
    (service.SERVICE / "runtime-config.json").write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid workbench runtime config"):
        service._service_environment()


def test_saved_environment_overrides_allowlisted_values_and_can_clear_them(service, monkeypatch):
    monkeypatch.setenv("VIEWPOINT_MODEL", "old-model")
    monkeypatch.setenv("VIEWPOINT_ARCHIVE_DIR", "old-archive")
    monkeypatch.setenv("UNCHANGED_SERVICE_TEST", "inherited")
    saved = {"VIEWPOINT_MODEL": "new-model", "VIEWPOINT_ARCHIVE_DIR": ""}
    (service.SERVICE / "runtime-config.json").write_text(json.dumps(saved), encoding="utf-8")
    environment = service._service_environment()
    assert environment["VIEWPOINT_MODEL"] == "new-model"
    assert "VIEWPOINT_ARCHIVE_DIR" not in environment
    assert environment["UNCHANGED_SERVICE_TEST"] == "inherited"
    assert service.os.environ["VIEWPOINT_MODEL"] == "old-model"


def test_start_persists_only_supported_project_settings_and_clears_stop(service, monkeypatch):
    monkeypatch.setenv("VIEWPOINT_ARCHIVE_DIR", "persisted-archive")
    monkeypatch.setenv("VIEWPOINT_MODEL", "model-for-test")
    monkeypatch.setenv("UNRELATED_SECRET_FOR_TEST", "never-save-me")
    service.STOP.write_text("old stop", encoding="utf-8")
    tasks = []

    def start_task(action):
        tasks.append(action)
        service._atomic_json(service.STATE, {"heartbeat": datetime.now().astimezone().isoformat(),
                                            "status": "running"})
        return {"state": "running"}

    observations = iter([[], [listener(service)]])
    monkeypatch.setattr(service, "_listeners", lambda: next(observations))
    monkeypatch.setattr(service, "_healthy", lambda: True)
    monkeypatch.setattr(service, "_task", start_task)
    service._start()
    assert tasks == ["Start"]
    assert not service.STOP.exists()
    assert service._config() == {"VIEWPOINT_ARCHIVE_DIR": "persisted-archive",
                                 "VIEWPOINT_MODEL": "model-for-test"}
    assert "never-save-me" not in (service.SERVICE / "runtime-config.json").read_text(encoding="utf-8")


def test_start_does_not_change_running_service_configuration(service, monkeypatch):
    service._atomic_json(service.SERVICE / "runtime-config.json", {"VIEWPOINT_MODEL": "old"})
    monkeypatch.setenv("VIEWPOINT_MODEL", "different")
    monkeypatch.setattr(service, "_listeners", lambda: [listener(service)])
    with pytest.raises(RuntimeError, match="configuration changed"):
        service._start()
    assert service._config() == {"VIEWPOINT_MODEL": "old"}


def test_healthy_hot_start_reuses_service_without_rewriting_task_or_config(service, monkeypatch):
    service._atomic_json(service.STATE, {"heartbeat": datetime.now().astimezone().isoformat(),
                                        "status": "running"})
    service._atomic_json(service.SERVICE / "runtime-config.json", {"VIEWPOINT_MODEL": "saved-model"})
    original = (service.SERVICE / "runtime-config.json").stat().st_mtime_ns
    monkeypatch.setattr(service, "_listeners", lambda: [listener(service)])
    monkeypatch.setattr(service, "_healthy", lambda: True)
    service._start()  # _task is forbidden by the fixture, including Status.
    assert (service.SERVICE / "runtime-config.json").stat().st_mtime_ns == original
    assert service.test_clock[0] == 100.0
    events = (service.SERVICE / "supervisor-events.jsonl").read_text(encoding="utf-8")
    assert '"event": "ready_reused"' in events


def test_ready_child_does_not_wait_for_next_supervisor_status_cycle(service, monkeypatch):
    def start_task(action):
        service._atomic_json(service.STATE, {"heartbeat": datetime.now().astimezone().isoformat(),
                                            "status": "starting"})
        return {"state": "Running"}

    observations = iter([[], [listener(service)]])
    monkeypatch.setattr(service, "_listeners", lambda: next(observations))
    monkeypatch.setattr(service, "_healthy", lambda: True)
    monkeypatch.setattr(service, "_task", start_task)
    service._start()
    assert service.test_clock[0] == 100.0


@pytest.mark.parametrize("heartbeat", [
    (datetime.now().astimezone() + timedelta(hours=2)).isoformat(),
    (datetime.now().astimezone() - timedelta(minutes=3)).isoformat(),
    "not-a-date", "2026-10-19T10:00:00", None])
def test_clock_jumps_and_invalid_or_naive_heartbeat_are_not_fresh(service, heartbeat):
    service._atomic_json(service.STATE, {"heartbeat": heartbeat, "status": "running"})
    assert service._fresh_state() is None


def test_launcher_does_not_open_browser_when_readiness_check_fails(service, monkeypatch):
    monkeypatch.setattr(service.sys, "argv", ["start_background.py"])

    def unavailable():
        raise RuntimeError("not ready")

    monkeypatch.setattr(service, "_start", unavailable)
    monkeypatch.setattr(service.webbrowser, "open", lambda *args: pytest.fail("Opened an unavailable app"))
    assert service.main() == 1


def _fake_tcp_query(service, monkeypatch, tables, *, grow_once=False, error=0):
    class Query:
        calls = []

        def __call__(self, buffer, size, ordered, family, kind, reserved):
            self.calls.append((family, buffer is None))
            assert kind == 3 and reserved == 0 and not ordered
            if error:
                return error
            data = tables[family]
            if buffer is None:
                size._obj.value = 4 if grow_once else len(data)
                return 122
            if len(buffer) < len(data):
                size._obj.value = len(data)
                return 122
            service.ctypes.memmove(buffer, data, len(data))
            return 0

    query = Query()
    monkeypatch.setattr(service.ctypes, "WinDLL", lambda name: SimpleNamespace(GetExtendedTcpTable=query))
    return query


def test_native_tcp_lookup_handles_ipv4_ipv6_and_only_matching_live_listeners(service, monkeypatch):
    v4 = [
        (2, 0, socket.htons(8501), 0, 0, 456),
        (2, 0, socket.htons(8502), 0, 0, 777),
        (5, 0, socket.htons(8501), 0, 0, 888)]
    v6 = [(b"\0" * 16, 0, socket.htons(8501), b"\0" * 16, 0, 0, 2, pid)
          for pid in (456, 999)]
    tables = {socket.AF_INET: struct.pack("=I", len(v4)) + b"".join(struct.pack("=6I", *row) for row in v4),
              socket.AF_INET6: struct.pack("=I", len(v6)) + b"".join(
                  struct.pack("=16sII16sIIII", *row) for row in v6)}
    _fake_tcp_query(service, monkeypatch, tables)
    assert service._tcp_listener_pids() == [456, 999]


def test_native_tcp_table_growth_between_sizing_and_read_is_retried(service, monkeypatch):
    table = struct.pack("=7I", 1, 2, 0, socket.htons(8501), 0, 0, 456)
    query = _fake_tcp_query(service, monkeypatch,
                            {socket.AF_INET: table, socket.AF_INET6: struct.pack("=I", 0)}, grow_once=True)
    assert service._tcp_listener_pids() == [456]
    assert len([call for call in query.calls if call[0] == socket.AF_INET]) == 3


def test_native_tcp_query_failure_never_assumes_an_unoccupied_port(service, monkeypatch):
    _fake_tcp_query(service, monkeypatch, {}, error=5)
    with pytest.raises(OSError, match="ownership"):
        service._tcp_listener_pids()


def test_no_matching_listener_skips_powershell_process_queries(service, monkeypatch):
    monkeypatch.setattr(service, "_tcp_listener_pids", lambda: [])
    assert service.test_listeners() == []  # fixture forbids subprocess.run.


def test_start_refuses_foreign_listener_before_persisting_or_scheduling(service, monkeypatch):
    monkeypatch.setattr(service, "_listeners", lambda: [
        listener(service, app=service.ROOT / "other.py", executable="C:/other/python.exe")])
    with pytest.raises(RuntimeError, match="another/unverified"):
        service._start()
    assert not (service.SERVICE / "runtime-config.json").exists()


def test_start_rejects_stale_ready_state(service, monkeypatch):
    service._atomic_json(service.STATE, {"heartbeat": (datetime.now().astimezone() - timedelta(minutes=5))
                        .isoformat(), "status": "running"})
    monkeypatch.setattr(service, "_task", lambda action: {})
    monkeypatch.setattr(service, "_healthy", lambda: True)
    with pytest.raises(RuntimeError, match="did not become ready"):
        service._start()


def test_active_runs_reads_persisted_relative_archive_and_counts_only_pending(service):
    archive = service.ROOT / "relative archive"
    archive.mkdir()
    with sqlite3.connect(archive / "archive.sqlite3") as connection:
        connection.execute("CREATE TABLE runs (status TEXT)")
        connection.executemany("INSERT INTO runs VALUES (?)", [(item,) for item in
                               ["queued", "running", "completed", "failed", "cancelled"]])
    service._atomic_json(service.SERVICE / "runtime-config.json", {"VIEWPOINT_ARCHIVE_DIR": "relative archive"})
    assert service.test_active_runs() == 2


def test_service_restart_defers_while_material_original_is_saving_or_parsing(service):
    folder = service.ROOT / "data" / "archive"
    folder.mkdir(parents=True)
    with sqlite3.connect(folder / "archive.sqlite3") as connection:
        connection.execute("CREATE TABLE runs(status TEXT)")
        connection.execute("CREATE TABLE material_jobs(status TEXT)")
        connection.executemany("INSERT INTO material_jobs VALUES(?)", [("saving",), ("parsing",), ("completed",)])
    assert service.test_active_runs() == 2


def test_service_restart_defers_for_online_lookup_download_and_analysis_handoff(service):
    folder = service.ROOT / "data" / "archive"
    folder.mkdir(parents=True)
    with sqlite3.connect(folder / "archive.sqlite3") as connection:
        connection.execute("CREATE TABLE runs(status TEXT)")
        connection.execute("INSERT INTO runs VALUES('running')")
        connection.execute("CREATE TABLE online_analysis_jobs(status TEXT)")
        connection.executemany("INSERT INTO online_analysis_jobs VALUES(?)", [
            (status,) for status in ("queued", "running", "completed", "failed", "interrupted", "cancelled")])
    assert service.test_active_runs() == 3


@pytest.mark.parametrize("error", [RuntimeError("temporary process query failure"),
                                  sqlite3.OperationalError("temporary archive read failure")])
def test_supervisor_survives_transient_windows_or_archive_query_failure(service, monkeypatch, error):
    import msvcrt

    monkeypatch.setattr(msvcrt, "locking", lambda *args: None)
    steps = []

    def intermittent_step(self):
        steps.append(True)
        if len(steps) == 1:
            raise error
        return False

    monkeypatch.setattr(service.Supervisor, "step", intermittent_step)
    assert service._supervise() == 0
    assert len(steps) == 2
    assert state(service)["status"] == "monitor_error"
    assert "temporary" in state(service)["reason"]


def test_report_updates_heartbeat_without_spamming_identical_status_events(service):
    supervisor = service.Supervisor()
    supervisor.starts = 3
    supervisor.report("running")
    supervisor.report("running")
    supervisor.report("starting_or_unresponsive")
    current = state(service)
    assert current["restarts"] == 2
    assert current["last_healthy"] is not None
    events = (service.SERVICE / "supervisor-events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(events) == 2
    assert not list(service.SERVICE.glob("*.tmp"))


def test_prune_logs_keeps_newest_thirty_complete_managed_log_pairs(service):
    groups = []
    for index in range(35):
        stamp = (datetime(2026, 10, 1) + timedelta(hours=index)).strftime("%Y%m%d_%H%M%S")
        paths = [service.SERVICE / f"managed-streamlit-{stamp}_{1000 + index}.{kind}.log"
                 for kind in ("out", "err")]
        for path in paths:
            path.write_text(f"log group {index}", encoding="utf-8")
        groups.append(paths)
    service._prune_logs()
    assert all(not path.exists() for group in groups[:5] for path in group)
    assert all(path.is_file() for group in groups[5:] for path in group)
    assert len(list(service.SERVICE.glob("managed-streamlit-*.log"))) == 60


def test_prune_logs_preserves_legacy_unknown_audit_and_outside_resolved_paths(service, monkeypatch):
    preserved = [service.SERVICE / name for name in (
        "streamlit-20261001_000000_123.out.log", "streamlit-20261001_000000_123.err.log",
        "managed-streamlit-manual.out.log", "managed-streamlit-20261001_000000_x.out.log",
        "managed-streamlit-20261001_000000_123.out.log.backup", "audit-evidence.json",
        "managed-streamlit-20261001_000000_123.out.log",
        "managed-streamlit-20261001_000000_123.err.log")]
    for path in preserved:
        path.write_text("keep this source", encoding="utf-8")
    outside = service.ROOT / "outside-log-target"
    outside.mkdir()
    original_resolve = Path.resolve
    guarded = set(preserved[-2:])

    def resolve(path, *args, **kwargs):
        if path in guarded:
            # Simulate a symlink escape without requiring Windows symlink privileges.
            return outside / path.name
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    service._prune_logs(keep=0)
    assert all(path.read_text(encoding="utf-8") == "keep this source" for path in preserved)
