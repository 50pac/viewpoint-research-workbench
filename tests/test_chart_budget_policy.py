"""New chart batches get a frozen allowance; existing roots never gain quota."""
from contextlib import closing
from copy import deepcopy

import pytest
from test_analysis_workflow import spec
from test_archive import SyntheticProvider, finish, inputs

from viewpoint_archive.analysis_workflow import model_attempt_limit, normalize_spec
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.provider import CodexProvider


@pytest.mark.parametrize("count,limit", [(1, 8), (2, 12), (3, 18), (6, 32), (1000, 32)])
def test_new_frozen_chart_budget_is_bounded(count, limit):
    value = {"report_document_ids": list(range(count)), "model_budget_policy": "chart-batches-v1"}
    assert model_attempt_limit(value) == limit
    value["model_budget_policy"] = "unrecognized"
    assert model_attempt_limit(value) == 8
    value["research_submode"] = "synthesis"
    assert model_attempt_limit(value) == min(24, max(8, count * 4))


def test_policy_comes_from_server_and_old_request_and_correction_keep_original_budget(tmp_path):
    with closing(RunArchive(tmp_path / "archive", SyntheticProvider())) as archive:
        ids = inputs(archive, tmp_path)
        selected = spec("research", ids, "old-request", single=False)
        parent = finish(archive, archive.submit_analysis(selected))
        assert parent["status"] == "completed" and parent["budget_limit"] == 8
        original = deepcopy(parent)
        archive.provider = CodexProvider(executable="unused-in-normalization-only")
        assert normalize_spec(archive, selected) == parent["analysis_spec"]
        assert archive.submit_analysis(selected) == parent["id"]
        changed = {**selected, "request_id": "new-request", "model_budget_policy": "unlimited"}
        normalized = normalize_spec(archive, changed)
        assert normalized["model_budget_policy"] == "chart-batches-v1"
        assert model_attempt_limit(normalized) == 12
        correction = {**selected, "request_id": "old-correction", "parent": parent["id"],
                      "revision_reason": "核对原文", "finding_id": parent["findings"][0]["id"],
                      "correction": "核对依据"}
        child = normalize_spec(archive, correction)
        assert "model_budget_policy" not in child and model_attempt_limit(child) == 8
        assert archive.read(parent["id"]) == original
        archive.provider = SyntheticProvider()
        assert "model_budget_policy" not in normalize_spec(archive, changed)
