"""Task deadlines remain fixed across stages and scale only with report count."""
from types import SimpleNamespace

import pytest

from test_analysis_workflow import spec
from test_archive import SyntheticProvider, finish, inputs
from viewpoint_archive.archive import RunArchive


@pytest.mark.parametrize("mode,base_timeout", [
    ("research", 300), ("comprehensive", 300), ("research", 0.5),
])
def test_pair_has_one_fixed_deadline_across_stages(tmp_path, monkeypatch, mode, base_timeout):
    import viewpoint_archive.analysis_workflow as workflow
    import viewpoint_archive.archive as archive_module

    clock = SimpleNamespace(now=100.0)
    timer = SimpleNamespace(monotonic=lambda: clock.now)
    monkeypatch.setattr(workflow, "time", timer)
    monkeypatch.setattr(archive_module, "time", timer)
    archive = RunArchive(tmp_path / "archive", SyntheticProvider(), timeout=base_timeout)
    observed = []

    def financial_stage(owner, snapshot, selected, documents, checkpoint):
        clock.now = 100.0 + base_timeout / 3
        checkpoint()
        snapshot["financial_result"] = {"conclusions": []}

    def pair_stage(identifier, stage_spec):
        snapshot = archive.read(identifier)
        # Accumulated parsing, extraction, and assessment time exceeds the old
        # one-report allowance while the two-report task still has time left.
        for elapsed in (base_timeout + base_timeout / 3, base_timeout * 1.99):
            clock.now = 100.0 + elapsed
            observed.append(stage_spec["deadline"])
            archive._checkpoint(snapshot, stage_spec["deadline"])
        snapshot["research_stage_status"] = "completed"
        archive._save(snapshot)

    monkeypatch.setattr(workflow, "financial_analysis", financial_stage)
    monkeypatch.setattr(archive, "_work", pair_stage)
    try:
        ids = inputs(archive, tmp_path)
        result = finish(archive, archive.submit_analysis(spec(mode, ids, "fixed-pair", single=False)))
        assert result["status"] == "completed", result["errors"]
        assert result["timeout_seconds"] == 2 * base_timeout
        assert observed == [100.0 + 2 * base_timeout] * 2
        assert result["elapsed_seconds"] == pytest.approx(base_timeout * 1.99)
    finally:
        archive.close()


@pytest.mark.parametrize("mode,single,base_timeout,cancel,expected", [
    ("research", False, 300, False, "timeout"),
    ("comprehensive", False, 300, False, "timeout"),
    ("research", True, 300, False, "timeout"),
    ("financial", True, 300, False, "timeout"),
    ("research", False, 0.5, False, "timeout"),
    ("research", False, 300, True, "cancelled"),
])
def test_actual_limit_expires_and_cancel_takes_priority(
        tmp_path, monkeypatch, mode, single, base_timeout, cancel, expected):
    import viewpoint_archive.analysis_workflow as workflow
    import viewpoint_archive.archive as archive_module

    clock = SimpleNamespace(now=100.0)
    timer = SimpleNamespace(monotonic=lambda: clock.now)
    monkeypatch.setattr(workflow, "time", timer)
    monkeypatch.setattr(archive_module, "time", timer)
    archive = RunArchive(tmp_path / "archive", SyntheticProvider(), timeout=base_timeout)
    limit = base_timeout * (2 if not single and mode != "financial" else 1)

    def expire(snapshot, deadline):
        clock.now = 100.0 + limit
        if cancel:
            archive.cancel(snapshot["id"])
        archive._checkpoint(snapshot, deadline)
        pytest.fail("The fixed task deadline must expire at the boundary")

    def financial_stage(owner, snapshot, selected, documents, checkpoint):
        if mode == "financial":
            clock.now = 100.0 + limit
            checkpoint()

    def single_stage(owner, snapshot, selected, documents, deadline):
        expire(snapshot, deadline)

    def pair_stage(identifier, stage_spec):
        expire(archive.read(identifier), stage_spec["deadline"])

    monkeypatch.setattr(workflow, "financial_analysis", financial_stage)
    monkeypatch.setattr(workflow, "single_research", single_stage)
    monkeypatch.setattr(archive, "_work", pair_stage)
    try:
        ids = inputs(archive, tmp_path)
        result = finish(archive, archive.submit_analysis(spec(mode, ids, "boundary", single=single)))
        assert result["timeout_seconds"] == limit
        assert result["status"] == ("cancelled" if cancel else "failed")
        assert result["errors"] == (["cancelled: 用户取消了任务"] if cancel else
            [f"timeout: 任务已达{limit:g}秒执行上限，保留部分结果"])
        assert result["elapsed_seconds"] == limit
        assert not archive.provider.calls
    finally:
        archive.close()
