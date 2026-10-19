"""Validate the installed Codex CLI with a small, explicitly synthetic task."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import time
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--model", default="gpt-6-astra")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    out = root / "artifacts" / "model-probe"
    out.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    user_dir = env.get("USERPROFILE")
    if not env.get("CODEX_HOME") and user_dir:
        canonical_home = Path(user_dir) / ".codex"
        if canonical_home.is_dir():
            env["CODEX_HOME"] = str(canonical_home)
    executable = shutil.which("codex")
    if not executable:
        print("Codex CLI not found")
        return 1
    if not args.live:
        result = subprocess.run(
            [executable, "login", "status"], env=env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=20,
        )
        print(result.stdout)
        print(result.stderr)
        return result.returncode
    schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "company": {"type": "string"},
            "old_value": {"type": "number"},
            "new_value": {"type": "number"},
            "change_percent": {"type": "number"},
            "evidence_status": {"type": "string"},
        },
        "required": ["company", "old_value", "new_value", "change_percent", "evidence_status"],
    }
    schema_path = out / "schema.json"
    schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
    prompt = (
        "这是模型接入测试，材料完全模拟，不代表真实公司。不要调用任何工具，不读文件，不联网。"
        "公司名称：模拟公司。旧研报预测同口径2027年归母净利润10亿元，新研报预测12亿元。"
        "返回原值、新值、修订百分比。没有提供财报或公告，evidence_status必须为INSUFFICIENT。"
        "只返回指定JSON结构。"
    )
    (out / "input.txt").write_text(prompt, encoding="utf-8")
    context = out / "context"
    context.mkdir(exist_ok=True)
    command = [
        executable, "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
        "--sandbox", "read-only", "--json", "--color", "never", "--model", args.model,
        "-c", 'model_reasoning_effort="high"',
        "-c", 'approval_policy="never"',
        "-c", "features.shell_tool=false", "-c", "features.unified_exec=false",
        "-c", 'web_search="disabled"',
        "--cd", str(context), "--output-schema", str(schema_path),
        "-o", str(out / "result.json"), "-",
    ]
    started = time.monotonic()
    try:
        result = subprocess.run(
            command, input=prompt, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
    except subprocess.TimeoutExpired:
        (out / "status.json").write_text(
            json.dumps({"status": "TIMEOUT", "model": args.model}), encoding="utf-8",
        )
        print("TIMEOUT: no validated model result")
        return 1
    (out / "events.jsonl").write_text(result.stdout, encoding="utf-8")
    (out / "stderr.txt").write_text(result.stderr, encoding="utf-8")
    status = {"model": args.model, "exit_code": result.returncode,
              "elapsed_seconds": round(time.monotonic() - started, 2), "status": "FAILED"}
    result_path = out / "result.json"
    if result.returncode == 0 and result_path.exists():
        parsed = json.loads(result_path.read_text(encoding="utf-8"))
        expected = {"company": "模拟公司", "old_value": 10, "new_value": 12,
                    "change_percent": 20, "evidence_status": "INSUFFICIENT"}
        status["status"] = "VERIFIED" if parsed == expected else "WRONG_RESULT"
        status["result"] = parsed
    (out / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(status, ensure_ascii=False, indent=2))
    if result.returncode:
        print(result.stderr[-2000:])
    return 0 if status["status"] == "VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
