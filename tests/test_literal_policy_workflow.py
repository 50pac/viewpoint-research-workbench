import hashlib
import json

import pytest
from test_analysis_workflow import spec
from test_archive import SyntheticProvider, finish, inputs

from viewpoint_archive.analysis_workflow import normalize_spec
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.literal_income_review import POLICY, POLICY_FIELD, REVIEW_FIELD


@pytest.mark.parametrize("value", [None, "", "unknown"])
def test_supplied_unknown_literal_policy_is_rejected_before_request_reuse(value):
    with pytest.raises(ValueError, match="策略无法识别"):
        normalize_spec(None, {POLICY_FIELD: value})


def test_new_report_task_freezes_required_policy_and_nonbank_scope_is_explicit(tmp_path):
    archive = RunArchive(tmp_path / "store", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        selected = spec("research", ids, "literal-required")
        identifier = archive.submit_analysis(selected)
        result = finish(archive, identifier)
        assert result["status"] == "completed", result["errors"]
        assert result["analysis_spec"][POLICY_FIELD] == POLICY
        assert result[POLICY_FIELD] == POLICY
        assert result[REVIEW_FIELD]["status"] == "not_evaluated"
        assert result[REVIEW_FIELD]["observations"] == []
        assert archive.submit_analysis(selected) == identifier
        assert archive.replay(identifier) == result
    finally:
        archive.close()


def test_retry_of_recorded_old_request_does_not_add_policy(tmp_path):
    archive = RunArchive(tmp_path / "store", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        selected = spec("research", ids, "old-literal-request")
        old = normalize_spec(archive, selected)
        old.pop(POLICY_FIELD)
        frozen = json.dumps({"id": "old-request", "status": "completed", "analysis_spec": old},
                            ensure_ascii=False, sort_keys=True)
        with archive._db() as db:
            db.execute("INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
                       ("old-request", selected["request_id"], json.dumps(old, ensure_ascii=False, sort_keys=True),
                        "old-request", "completed"))
            db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                       ("old-request", frozen, hashlib.sha256(frozen.encode()).hexdigest()))
        assert normalize_spec(archive, selected) == old
    finally:
        archive.close()
