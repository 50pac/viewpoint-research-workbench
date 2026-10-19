import copy
import hashlib
import json

import pytest
from test_archive import SyntheticProvider
from test_financial_values import _synthetic_pair

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.workflow_reviews import cell_choices, compare_cells


def test_trial_rejects_mixed_periods_and_retains_exact_arithmetic():
    before, after = _synthetic_pair()
    result = compare_cells(before.model_dump(mode="json"), after.model_dump(mode="json"))
    assert result["difference_cny"] == "20"
    short, annual = _synthetic_pair(old_end="2024-09-30")
    result = compare_cells(short.model_dump(mode="json"), annual.model_dump(mode="json"))
    assert result["kind"] == "refused"


def test_trial_adds_idempotent_revision_and_never_mutates_parent(tmp_path, monkeypatch):
    archive = RunArchive(tmp_path / "archive", SyntheticProvider())
    try:
        before, after = _synthetic_pair()
        parent = {"id": "original", "status": "completed", "mode": "financial", "company": {"name": "Company"},
                  "analysis_spec": {"mode": "financial"}, "result_version": 1, "source_ids": [],
                  "financial_result": {"reports": [{"document_id": "source", "receipt": {
                      "values": [before.model_dump(mode="json"), after.model_dump(mode="json")]}}]}}
        raw = json.dumps(parent, ensure_ascii=False, sort_keys=True)
        with archive._db() as db:
            db.execute("INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
                       ("original", "original", "{}", "original", "completed"))
            db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                       ("original", raw, hashlib.sha256(raw.encode()).hexdigest()))
        monkeypatch.setattr(archive, "replay", lambda _: copy.deepcopy(parent))
        keys = list(cell_choices(parent))
        child = archive.record_analysis_review("original", {"prior": keys[0], "current": keys[1]}, "复核列示增幅", "one-review")
        assert archive.record_analysis_review("original", {"prior": keys[0], "current": keys[1]}, "复核列示增幅", "one-review") == child
        assert archive.read("original") == parent
        revision = archive.read(child)
        assert revision["parent"] == "original" and revision["result_version"] == 2
        assert revision["cell_reviews"][0]["outcome"]["difference_cny"] == "20"
        with pytest.raises(ValueError, match="绑定证据"):
            archive.record_analysis_review("original", {"prior": "invented", "current": keys[1]}, "外来金额", "bad")
    finally:
        archive.close()
