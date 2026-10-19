"""Windows-owned workbench supervisor, independent of temporary terminals."""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import re
import socket
import sqlite3
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from contextlib import closing
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / ".audit" / "service"
ADDRESS = "http://127.0.0.1:8501"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
APP = ROOT / "app.py"
STOP = SERVICE / "stop.request"
STATE = SERVICE / "supervisor.json"
INTERVAL = 5
CONFIG_KEYS = {"VIEWPOINT_ARCHIVE_DIR", "VIEWPOINT_FINANCIAL_CONFIG", "VIEWPOINT_MODEL",
               "VIEWPOINT_ALIGNMENT", "VIEWPOINT_CALL_TIMEOUT", "VIEWPOINT_CHART_TIMEOUT",
               "VIEWPOINT_REASONING_EFFORT", "VIEWPOINT_CODEX_EXECUTABLE"}


def _tcp_listener_pids() -> list[int]:
    """Read IPv4/IPv6 listener owners without starting a slow CIM network query."""
    query = ctypes.WinDLL("iphlpapi.dll").GetExtendedTcpTable
    query.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int,
                      ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    query.restype = ctypes.c_uint32
    owners = set()
    for family, layout, state_index, pid_index in (
            (socket.AF_INET, struct.Struct("=6I"), 0, 5),
            (socket.AF_INET6, struct.Struct("=16sII16sIIII"), 6, 7)):
        size = ctypes.c_uint32()
        result = query(None, ctypes.byref(size), False, family, 3, 0)
        for _ in range(3):
            if result not in (0, 122):  # NO_ERROR / ERROR_INSUFFICIENT_BUFFER
                raise OSError(result, "Cannot read Windows TCP listener ownership")
            if not size.value:
                break
            buffer = ctypes.create_string_buffer(size.value)
            result = query(buffer, ctypes.byref(size), False, family, 3, 0)
            if result == 122:  # A listener appeared between the sizing/read calls.
                continue
            if result:
                raise OSError(result, "Cannot read Windows TCP listener ownership")
            table = buffer.raw
            count = struct.unpack_from("=I", table)[0]
            if 4 + count * layout.size > len(table):
                raise RuntimeError("Windows returned an incomplete TCP listener table")
            for index in range(count):
                row = layout.unpack_from(table, 4 + index * layout.size)
                if row[state_index] == 2 and socket.ntohs(row[2] & 0xFFFF) == 8501:
                    owners.add(row[pid_index])
            break
        else:
            raise RuntimeError("Windows TCP listener table kept changing; retry startup shortly")
    return sorted(owners)


def _same_path(value: str, expected: Path) -> bool:
    return os.path.normcase(os.path.abspath(value)) == os.path.normcase(str(expected))


def _arguments(command: str) -> list[str]:
    argc = ctypes.c_int()
    parse = ctypes.windll.shell32.CommandLineToArgvW
    parse.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    parse.restype = ctypes.POINTER(ctypes.c_wchar_p)
    argv = parse(command, ctypes.byref(argc))
    if not argv:
        return []
    try:
        return [argv[index] for index in range(argc.value)]
    finally:
        release = ctypes.windll.kernel32.LocalFree
        release.argtypes = [ctypes.c_void_p]
        release.restype = ctypes.c_void_p
        release(argv)


def _listeners() -> list[dict]:
    # Query only the listening processes and their ancestors, never other apps.
    owners = _tcp_listener_pids()
    if not owners:
        return []
    prefix = "$owners = @(" + ",".join(str(int(pid)) for pid in owners) + ")\n"
    prefix += "$ProjectPython = '" + str(PYTHON).replace("'", "''") + "'\n"
    script = prefix + r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$rows = @()
foreach ($ownerId in $owners) {
    $chain = @()
    $currentId = [int]$ownerId
    for ($depth = 0; $depth -lt 8 -and $currentId -gt 0; $depth++) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$currentId" -ErrorAction SilentlyContinue
        if ($null -eq $process) { break }
        $chain += [pscustomobject]@{
            pid = [int]$process.ProcessId
            executable = [string]$process.ExecutablePath
            command = [string]$process.CommandLine
        }
        # The venv forwarding process is sufficient for the Python-side exact
        # command/path check. Do not keep walking through Task Scheduler/Explorer.
        if ([string]$process.ExecutablePath -eq $ProjectPython) { break }
        $currentId = [int]$process.ParentProcessId
    }
    $rows += [pscustomobject]@{ owner = [int]$ownerId; chain = $chain }
}
ConvertTo-Json -InputObject $rows -Depth 5 -Compress
"""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True, encoding="utf-8", errors="replace", timeout=20,
        creationflags=subprocess.CREATE_NO_WINDOW, check=False,
    )
    if result.returncode:
        raise RuntimeError("Cannot verify the owner of port 8501; no process was started.")
    return json.loads(result.stdout.lstrip("\ufeff"))


def _project_process(listener: dict) -> int | None:
    candidate = None
    for process in listener["chain"]:
        args = _arguments(process["command"])
        if len(args) < 5 or args[1:4] != ["-m", "streamlit", "run"]:
            continue
        app_arg = args[4]
        project_venv = _same_path(process["executable"], PYTHON)
        absolute_app = Path(app_arg).is_absolute() and _same_path(app_arg, APP)
        if absolute_app or (project_venv and app_arg == "app.py"):
            candidate = process["pid"]
            if project_venv:
                return candidate
    return candidate


def _is_our_service(listeners: list[dict]) -> bool:
    return bool(listeners) and all(_project_process(listener) is not None for listener in listeners)


def _healthy() -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(ADDRESS + "/_stcore/health", timeout=2) as response:
            return response.status == 200 and response.read(32).strip().lower() == b"ok"
    except (OSError, urllib.error.URLError):
        return False


def _lock():
    import msvcrt

    handle = (SERVICE / "startup.lock").open("a+b")
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"0")
        handle.flush()
    deadline = time.monotonic() + 90
    while True:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return handle
        except OSError:
            if time.monotonic() >= deadline:
                handle.close()
                raise RuntimeError("Another startup is still running. Please try again shortly.")
            time.sleep(0.5)


def _spawn() -> subprocess.Popen:
    if not PYTHON.is_file() or not APP.is_file():
        raise RuntimeError("Project files or .venv Python are missing. Install the project dependencies first.")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S") + f"_{os.getpid()}"
    out_path = SERVICE / f"managed-streamlit-{stamp}.out.log"
    err_path = SERVICE / f"managed-streamlit-{stamp}.err.log"
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    environment = _service_environment()
    environment["PYTHONUTF8"] = "1"
    with out_path.open("wb") as output, err_path.open("wb") as errors:
        process = subprocess.Popen(
            [str(PYTHON), "-m", "streamlit", "run", str(APP),
             "--server.address", "127.0.0.1", "--server.port", "8501",
             "--server.headless", "true", "--server.fileWatcherType", "none",
             "--browser.gatherUsageStats", "false"],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
            env=environment, close_fds=True, startupinfo=startup,
            # The Task Scheduler owns this process tree, not the calling tool.
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    (SERVICE / "streamlit.pid").write_text(str(process.pid) + "\n", encoding="ascii")
    _event("child_started", pid=process.pid, stdout=str(out_path), stderr=str(err_path))
    _prune_logs()
    return process


def _prune_logs(keep: int = 30) -> None:
    pattern = re.compile(r"managed-streamlit-\d{8}_\d{6}_\d+\.out\.log\Z")
    files = sorted((path for path in SERVICE.glob("managed-streamlit-*.out.log")
                    if pattern.fullmatch(path.name)), key=lambda path: path.name, reverse=True)
    for output in files[keep:]:
        for path in (output, output.with_name(output.name.replace(".out.log", ".err.log"))):
            # Prune only this launcher's generated logs, never audit sources,
            # arbitrary matching symlinks or logs created by older launchers.
            if path.resolve().parent == SERVICE.resolve() and path.is_file():
                try:
                    path.unlink()
                except OSError:
                    pass


def _atomic_json(path: Path, value: dict) -> None:
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _event(event: str, **details) -> None:
    path = SERVICE / "supervisor-events.jsonl"
    if path.exists() and path.stat().st_size > 1_000_000:
        os.replace(path, SERVICE / "supervisor-events.previous.jsonl")
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": datetime.now().astimezone().isoformat(),
                                 "event": event, **details}, ensure_ascii=False) + "\n")


def _config() -> dict:
    path = SERVICE / "runtime-config.json"
    value = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(value, dict) or set(value) - CONFIG_KEYS or any(
            not isinstance(item, str) for item in value.values()):
        raise ValueError("Invalid workbench runtime config; no environment settings were applied.")
    return value


def _service_environment() -> dict:
    environment = os.environ.copy()
    for key, value in _config().items():
        if value:
            environment[key] = value
        else:
            environment.pop(key, None)
    return environment


def _active_runs() -> int:
    # Do not interrupt an active model job when the user asks to stop/restart.
    root = Path(_service_environment().get("VIEWPOINT_ARCHIVE_DIR") or ROOT / "data" / "archive")
    if not root.is_absolute():
        root = ROOT / root
    database = root / "archive.sqlite3"
    if not database.exists():
        return 0
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        count = 0
        for table, states in (("runs", ("queued", "running")),
                              ("material_jobs", ("saving", "queued", "parsing")),
                              ("online_analysis_jobs", ("queued", "running"))):
            if table in tables:
                marks = ",".join("?" for _ in states)
                count += connection.execute(f"SELECT count(*) FROM {table} WHERE status IN ({marks})", states).fetchone()[0]
        return count


def _stop_owned() -> None:
    listeners = _listeners()
    if not listeners:
        return
    if not _is_our_service(listeners):
        raise RuntimeError("Port 8501 belongs to another/unverified app; it will not be stopped.")
    for pid in {_project_process(listener) for listener in listeners}:
        # Ownership was checked immediately above from the live command line,
        # never from a stale PID file. No unrelated Python process is targeted.
        result = subprocess.run(["taskkill.exe", "/PID", str(pid), "/T", "/F"],
                                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
                                timeout=20, check=False)
        if result.returncode and _listeners():
            raise RuntimeError("The verified workbench could not be stopped.")


class Supervisor:
    def __init__(self):
        self.child = None
        self.verified = False
        self.starts = 0
        self.failures = 0
        self.next_start = 0.0
        self.last_healthy = None
        self.status = None
        self.next_verification = 0.0

    def report(self, status: str, **details) -> None:
        now = datetime.now().astimezone().isoformat()
        value = {"schema": 1, "project": str(ROOT), "supervisor_pid": os.getpid(),
                 "heartbeat": now, "status": status, "child_pid": self.child.pid if self.child else None,
                 "starts": self.starts, "restarts": max(0, self.starts - 1),
                 "last_healthy": self.last_healthy, **details}
        if status == "running":
            self.last_healthy = value["last_healthy"] = now
        _atomic_json(STATE, value)
        if status != self.status:
            _event("status", **value)
            self.status = status

    def step(self) -> bool:
        if STOP.exists():
            if _active_runs():
                self.report("stop_deferred", reason="An analysis is still active; existing process retained")
                return True
            _stop_owned()
            self.report("stopped", reason="explicit_stop")
            return False
        if self.child is not None:
            code = self.child.poll()
            if code is None:
                healthy = _healthy()
                if healthy and (not self.verified or time.monotonic() >= self.next_verification):
                    self.verified = _is_our_service(_listeners())
                    self.next_verification = time.monotonic() + 30
                self.report("running" if healthy and self.verified else "starting_or_unresponsive",
                            reason=None if healthy else "Existing process retained; no forced health restart")
                # Long analyses or temporary slow responses are never killed.
                if healthy and self.verified:
                    self.failures = 0
                return True
            self.child = None
            self.verified = False
            self.failures += 1
            delay = min(60, 5 * 2 ** min(self.failures - 1, 4))
            self.next_start = time.monotonic() + delay
            self.report("restart_wait", exit_code=code, retry_seconds=delay)
            return True
        if time.monotonic() < self.next_start:
            self.report("restart_wait", retry_seconds=round(self.next_start - time.monotonic(), 1))
            return True
        listeners = _listeners()
        if listeners:
            if not _is_our_service(listeners):
                self.report("port_conflict", reason="Unrelated/unverified port owner left untouched")
            else:
                self.report("running" if _healthy() else "starting_or_unresponsive",
                            reused=True, owner_pid=_project_process(listeners[0]))
            return True
        # Protect against another manual launcher racing this supervisor.
        with _lock():
            if not _listeners() and not STOP.exists():
                self.child = _spawn()
                self.starts += 1
                self.report("starting")
        return True


def _supervise() -> int:
    import msvcrt

    with (SERVICE / "supervisor.lock").open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return 0
        _event("supervisor_started", pid=os.getpid(), parent=os.getppid())
        supervisor = Supervisor()
        while True:
            try:
                if not supervisor.step():
                    break
            except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.SubprocessError) as error:
                # A transient Windows process-query failure must not remove
                # supervision or terminate an already running analysis.
                supervisor.report("monitor_error", reason=str(error))
            time.sleep(INTERVAL)
    return 0


def _task(action: str) -> dict:
    if action not in {"Start", "Stop", "Status"}:
        raise ValueError("Unknown service action")
    prefix = "$ProjectRoot = '" + str(ROOT).replace("'", "''") + "'\n"
    script = prefix + f"$RequestedAction = '{action}'\n" + (ROOT / "scripts" / "manage_service.ps1").read_text(
        encoding="utf-8-sig")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                            capture_output=True, encoding="utf-8", errors="replace", timeout=45,
                            creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    if result.returncode:
        raise RuntimeError("Windows service task failed: " + result.stderr.strip()[-2500:])
    return json.loads(result.stdout.lstrip("\ufeff"))


def _fresh_state() -> dict | None:
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
        heartbeat = datetime.fromisoformat(state["heartbeat"])
        age = (datetime.now().astimezone() - heartbeat).total_seconds()
        # A future timestamp after sleep or a system-clock correction is not a
        # live heartbeat. Existing healthy processes are still never killed.
        if 0 <= age < 20:
            return state
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _start() -> None:
    started_at = time.monotonic()
    if not PYTHON.is_file() or not PYTHONW.is_file() or not APP.is_file():
        raise RuntimeError("Project Python/PythonW or app.py is missing; install dependencies first.")
    listeners = _listeners()
    if listeners and not _is_our_service(listeners):
        raise RuntimeError("Port 8501 is occupied by another/unverified app. Nothing was changed.")
    # Never wait for the scheduler-owned supervisor while holding startup.lock.
    with _lock():
        config = _config()
        updated = {**config, **{key: os.environ[key] for key in CONFIG_KEYS if key in os.environ}}
        if listeners and updated != config:
            raise RuntimeError("Runtime configuration changed; use --restart after active work completes.")
        state = _fresh_state()
        if listeners and not STOP.exists() and state and state.get("status") == "running" and _healthy():
            # Opening an already healthy workbench must not re-register its task
            # or wait for another supervisor/Windows process-query cycle.
            _event("ready_reused", ready_seconds=round(time.monotonic() - started_at, 3))
            print("Workbench ready. Existing healthy Windows-managed service reused.")
            return
        _atomic_json(SERVICE / "runtime-config.json", updated)
        STOP.unlink(missing_ok=True)
        task = _task("Start")
        _atomic_json(SERVICE / "scheduled-task.json", task)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        state = _fresh_state()
        if state:
            if state.get("status") == "port_conflict":
                raise RuntimeError("Port 8501 is occupied by an unverified app; it was left untouched.")
            # The child may already answer health checks while its supervisor is
            # waiting for the next five-second monitor cycle. Verify ownership
            # directly, then open only when both are ready.
            if state.get("status") in {"running", "starting", "starting_or_unresponsive"} and (
                    _healthy() and _is_our_service(_listeners())):
                _event("ready_started", ready_seconds=round(time.monotonic() - started_at, 3))
                print("Workbench ready. Windows-managed supervisor and health check verified.")
                return
        time.sleep(1)
    raise RuntimeError("Service did not become ready. See .audit/service/supervisor.json and logs.")


def _stop() -> None:
    if _active_runs():
        raise RuntimeError("An analysis is active. Wait for completion or cancel it in the workbench first.")
    STOP.write_text(datetime.now().astimezone().isoformat(), encoding="utf-8")
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if not _listeners():
            break
        time.sleep(1)
    if _active_runs():
        STOP.unlink(missing_ok=True)
        raise RuntimeError("An analysis became active; the stop was cancelled to preserve it.")
    _stop_owned()
    _task("Stop")
    print("Workbench stopped intentionally; automatic restart is paused until the next start.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="Do not open the default browser")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--supervise", action="store_true", help=argparse.SUPPRESS)
    actions.add_argument("--stop", action="store_true")
    actions.add_argument("--restart", action="store_true")
    actions.add_argument("--status", action="store_true")
    args = parser.parse_args()
    if os.name != "nt":
        print("This startup helper requires Windows.", file=sys.stderr)
        return 1
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    SERVICE.mkdir(parents=True, exist_ok=True)
    try:
        if args.supervise:
            return _supervise()
        if args.status:
            print(json.dumps({"task": _task("Status"),
                              "service": json.loads(STATE.read_text(encoding="utf-8"))
                              if STATE.exists() else None}, ensure_ascii=False, indent=2))
            return 0
        if args.stop or args.restart:
            _stop()
            if args.stop:
                return 0
        print("正在检查工作台服务，连接就绪后将自动打开页面……", flush=True)
        _start()
        print(ADDRESS)
        if not args.no_browser:
            webbrowser.open(ADDRESS)
        return 0
    except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.SubprocessError) as error:
        _event("service_error", error=str(error))
        if sys.stderr is not None:
            print(f"Service failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
