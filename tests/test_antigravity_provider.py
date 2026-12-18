"""Tests for AntigravityProvider (agy CLI), backend selection, and AI valuation peer attribution."""
from __future__ import annotations

import json
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest

from viewpoint_archive.model_optimization import ModelCallCacheStore
from viewpoint_archive.provider import (
    AntigravityProvider,
    CodexProvider,
    ModelFailure,
    _clean_antigravity_env,
    build_provider,
    default_provider,
)
from viewpoint_archive.valuation_context import (
    DailyMarketPoint,
    PeerValuationSnapshot,
    PointInTimeFinancialRecord,
    ValuationContextGenerator,
)


def _write_fake_agy(tmp_path: Path, script_body: str) -> Path:
    """Create a tiny Python-backed wrapper executable/batch script mimicking `agy` CLI."""
    py_script = tmp_path / "fake_agy.py"
    py_script.write_text(script_body, encoding="utf-8")
    if sys.platform == "win32":
        wrapper = tmp_path / "agy.cmd"
        wrapper.write_text(
            f'@echo off\r\nset PYTHONUTF8=1\r\n"{sys.executable}" "%~dp0fake_agy.py" %*\r\n',
            encoding="mbcs",
        )
        return wrapper
    wrapper = tmp_path / "agy"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {py_script} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


def test_default_provider_is_antigravity_neon_high_and_codex_remains_selectable(monkeypatch):
    monkeypatch.delenv("VIEWPOINT_PROVIDER", raising=False)
    monkeypatch.delenv("VIEWPOINT_AGY_MODEL", raising=False)
    monkeypatch.delenv("VIEWPOINT_AGY_EFFORT", raising=False)
    monkeypatch.delenv("VIEWPOINT_MODEL", raising=False)
    monkeypatch.delenv("VIEWPOINT_REASONING_EFFORT", raising=False)

    prov = default_provider()
    assert isinstance(prov, AntigravityProvider)
    assert prov.model == "gemini-4-neon"
    assert prov.reasoning_effort == "high"

    codex = build_provider("codex")
    assert isinstance(codex, CodexProvider)
    assert codex.model == "gpt-6-astra"
    assert codex.reasoning_effort == "low"

    monkeypatch.setenv("VIEWPOINT_PROVIDER", "codex")
    assert isinstance(default_provider(), CodexProvider)


def test_antigravity_provider_stream_json_execution_and_cache_reuse(tmp_path: Path):
    fake_agy = _write_fake_agy(
        tmp_path,
        """
import json, sys
args = sys.argv[1:]
line = sys.stdin.readline()
msg = json.loads(line)
assert msg["event"] == "user"
assert "--input-format" in args and "stream-json" in args
assert "--output-format" in args
assert "--json-schema" in args
assert "--model" in args and "gemini-4-neon" in args
assert "--effort" in args and "high" in args
out = {"headline": "测试结论", "decomposition_note": "盈利贡献为主", "peer_note": "相对同行享有合理溢价", "limitations": []}
print(json.dumps({"event": "init", "conversation_id": "conv-1", "init": {"cwd": "."}}, ensure_ascii=False))
print(json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE"}}, ensure_ascii=False))
print(json.dumps({
    "event": "result",
    "result": {
        "conversation_id": "conv-1",
        "status": "SUCCESS",
        "response": json.dumps(out, ensure_ascii=False),
        "structured_output": out,
        "usage": {"input_tokens": 120, "output_tokens": 45, "total_tokens": 165},
    }
}, ensure_ascii=False))
""",
    )
    calls_dir = tmp_path / "archive" / "calls"
    calls_dir.mkdir(parents=True)
    prov = AntigravityProvider(executable=str(fake_agy))
    schema = {
        "type": "object",
        "properties": {
            "headline": {"type": "string"},
            "decomposition_note": {"type": "string"},
            "peer_note": {"type": "string"},
            "limitations": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["headline", "decomposition_note", "peer_note", "limitations"],
    }
    payload = {"company": "华工科技", "stock_code": "000988"}
    result = prov.propose(
        "valuation_context",
        payload,
        schema,
        calls_dir / "000001",
        deadline=time.monotonic() + 30,
        cancelled=lambda: False,
    )
    assert result["headline"] == "测试结论"
    assert result["peer_note"] == "相对同行享有合理溢价"
    status = json.loads((calls_dir / "000001" / "status.json").read_text(encoding="utf-8"))
    assert status["status"] == "received"
    assert status["provider"] == "antigravity"
    assert status["model"] == "gemini-4-neon"
    assert status["reasoning_effort"] == "high"
    assert status["usage"]["total_tokens"] == 165

    cached = prov.cached_response("valuation_context", payload, schema, calls_dir)
    assert cached is not None
    assert cached[0] == result and cached[1] == "000001"


def test_antigravity_provider_rejects_unexpected_tool_and_reports_auth_error(tmp_path: Path):
    tool_dir = tmp_path / "tool"
    tool_dir.mkdir(exist_ok=True)
    tool_agy = _write_fake_agy(
        tool_dir,
        """
import json, sys
sys.stdin.readline()
print(json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "run_command", "state": "DONE"}}))
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "structured_output": {"ok": True}}}))
""",
    )
    calls_dir = tmp_path / "archive_err" / "calls"
    calls_dir.mkdir(parents=True)
    prov = AntigravityProvider(executable=str(tool_agy))
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    with pytest.raises(ModelFailure) as exc_info:
        prov.propose("valuation_context", {"a": 1}, schema, calls_dir / "000001", time.monotonic() + 20, lambda: False)
    assert exc_info.value.status == "unexpected_tool"

    auth_dir = tmp_path / "auth"
    auth_dir.mkdir(exist_ok=True)
    auth_agy = _write_fake_agy(
        auth_dir,
        """
import sys
sys.stderr.write("Error: not signed in; run 'agy login' to sign in\\n")
sys.exit(1)
""",
    )
    prov2 = AntigravityProvider(executable=str(auth_agy))
    with pytest.raises(ModelFailure) as auth_exc:
        prov2.propose("valuation_context", {"a": 1}, schema, calls_dir / "000002", time.monotonic() + 20, lambda: False)
    assert "agy login" in str(auth_exc.value)


def test_valuation_ai_peer_attribution_receives_operational_review(tmp_path: Path):
    seen_payloads: list[dict] = []

    class _RecordingProvider:
        model = "gemini-4-neon"
        reasoning_effort = "high"

        def propose(self, task, payload, schema, output_dir, deadline, cancelled, **kwargs):
            assert task == "valuation_context"
            seen_payloads.append(payload)
            return {
                "headline": "华工科技估值处于近两年偏高区间，光联接业务放量支撑部分溢价。",
                "decomposition_note": "市值上涨由盈利扩张与估值提升共同驱动。",
                "peer_note": "结合两年经营复盘，联接业务高增及毛利率改善解释了相对同行中位数约20%的PE溢价。",
                "limitations": [],
            }

    cache = ModelCallCacheStore(tmp_path / "cache.sqlite3")
    gen = ValuationContextGenerator(cache=cache, provider=_RecordingProvider())
    financials = [
        PointInTimeFinancialRecord(
            period="2024FY",
            published_at="2025-03-25",
            revenue_cny=Decimal("11709000000"),
            parent_profit_cny=Decimal("1221000000"),
            shareholders_equity_cny=Decimal("10000000000"),
            total_shares=Decimal("1005502707"),
            gross_margin_pct=Decimal("21.5"),
        ),
        PointInTimeFinancialRecord(
            period="2025FY",
            published_at="2026-03-25",
            revenue_cny=Decimal("14355000000"),
            parent_profit_cny=Decimal("1471000000"),
            shareholders_equity_cny=Decimal("11200000000"),
            total_shares=Decimal("1005502707"),
            gross_margin_pct=Decimal("22.8"),
        ),
    ]
    market = [
        DailyMarketPoint(trade_date="2025-04-01", close_price=Decimal("35.0"), total_shares=Decimal("1005502707")),
        DailyMarketPoint(trade_date="2025-10-01", close_price=Decimal("42.0"), total_shares=Decimal("1005502707")),
        DailyMarketPoint(trade_date="2026-04-01", close_price=Decimal("55.0"), total_shares=Decimal("1005502707")),
    ]
    peers = [
        PeerValuationSnapshot(
            company="中际旭创",
            stock_code="300308",
            pe_ttm=Decimal("30.0"),
            pb=Decimal("4.8"),
            revenue_growth_pct=Decimal("25.0"),
            roe_pct=Decimal("16.0"),
            gross_margin_pct=Decimal("32.0"),
        ),
        PeerValuationSnapshot(
            company="新易盛",
            stock_code="300502",
            pe_ttm=Decimal("28.0"),
            pb=Decimal("4.5"),
            revenue_growth_pct=Decimal("20.0"),
            roe_pct=Decimal("15.0"),
            gross_margin_pct=Decimal("30.0"),
        ),
    ]
    op_review = {
        "headline": "两年内联接业务高速光模块放量带动营收增长22.6%，毛利率提升1.3个百分点。",
        "how_it_makes_money": "核心收入来自光联接与传感器两大主线。",
    }
    report = gen.generate(
        "华工科技",
        financials,
        market,
        stock_code="000988",
        peers=peers,
        use_ai=True,
        operational_review_summary=op_review,
        output_dir=tmp_path / "val-calls",
    )
    assert report.generation_mode == "ai_synthesized"
    assert report.model_calls == 1
    assert seen_payloads and seen_payloads[0]["operational_review"] == op_review
    assert report.peer_comparison is not None
    assert "联接业务高增" in report.peer_comparison.summary


def test_clean_antigravity_env_strips_t3_isolation_vars():
    polluted = {
        "PATH": "C:\\Windows\\System32",
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1",
        "AGY_ACP_FORCE_FILE_STORAGE": "1",
        "ANTIGRAVITY_AGENT": "1",
        "ANTIGRAVITY_APP_DATA_DIR": "C:/Users/demo/.t3/userdata/providers/antigravity/abc",
        "GEMINI_HOME": "C:\\Users\\demo\\.t3\\userdata\\providers\\antigravity\\abc",
        "SSH_CONNECTION": "127.0.0.1 0 127.0.0.1 0",
        "T3CODE_THREAD_ID": "thread-1",
    }
    cleaned = _clean_antigravity_env(polluted)
    assert cleaned["PATH"] == "C:\\Windows\\System32"
    for key in (
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE",
        "AGY_ACP_FORCE_FILE_STORAGE",
        "ANTIGRAVITY_AGENT",
        "ANTIGRAVITY_APP_DATA_DIR",
        "GEMINI_HOME",
        "SSH_CONNECTION",
    ):
        assert key not in cleaned
