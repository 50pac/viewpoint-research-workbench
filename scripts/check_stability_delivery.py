"""Read-only health probes and repeated reuse of the ready managed service."""
from __future__ import annotations

import hashlib
import json
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / ".audit/service"


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    output = ROOT / ".audit/stability-delivery-20261019"
    output.mkdir(exist_ok=True)
    state = json.loads((SERVICE / "supervisor.json").read_text(encoding="utf-8"))
    assert state["status"] == "running"
    process = state["child_pid"]
    protected = {path: fingerprint(path) for path in (SERVICE / "scheduled-task.json", SERVICE / "runtime-config.json") if path.exists()}
    starts = []
    for _ in range(5):
        began = time.perf_counter()
        result = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/start_background.py"), "--no-browser"],
            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=30, check=False)
        elapsed = round(time.perf_counter() - began, 3)
        assert result.returncode == 0, result.stderr or result.stdout
        current = json.loads((SERVICE / "supervisor.json").read_text(encoding="utf-8"))
        assert current["child_pid"] == process and current["status"] == "running", "Healthy open unexpectedly replaced the service"
        starts.append(elapsed)
    probes = []
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(20):
        began = time.perf_counter()
        with opener.open("http://127.0.0.1:8501/_stcore/health", timeout=5) as response:
            assert response.status == 200 and response.read().strip() == b"ok"
        probes.append(round((time.perf_counter() - began) * 1000, 3))
    assert all(fingerprint(path) == digest for path, digest in protected.items()), "Hot open rewrote the task or runtime settings"
    record = {"hot_opens": len(starts), "hot_open_seconds": starts, "same_service_pid": process,
        "scheduled_task_and_runtime_config_unchanged": True, "health_successes": len(probes),
        "health_median_ms": statistics.median(probes), "health_max_ms": max(probes),
        "new_model_calls": 0, "new_analysis_runs": 0, "browser_test": False}
    (output / "service-check.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(record, ensure_ascii=False))


if __name__ == "__main__":
    main()
