"""Acquisition scope follows the immutable result without inflating findings."""
import pytest
from test_analysis_workflow import spec
from test_archive import SyntheticProvider, finish, inputs

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.report_exports import metadata_lines, report_rows


def test_online_scope_survives_analysis_replay_and_report_metadata(tmp_path):
    archive = RunArchive(tmp_path / "archive", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        selected = spec("research", ids, "online-scope")
        scope = {"job_id": "a" * 32, "requested_financial_count": 0, "requested_report_count": 2,
                 "notes": ["计划财报0份、研报2份；实际全文财报0份、研报1份。",
                           "计划2份研报，实际可用1份，开展单篇分析。", "已排除3份只有摘要的候选。"]}
        selected["online_acquisition"] = scope
        result = finish(archive, archive.submit_analysis(selected))
        assert result["status"] == "completed"
        assert result["online_acquisition"] == scope
        assert result["analysis_spec"]["online_acquisition"] == scope
        assert scope["notes"][1] in result["limitations"]
        assert scope["notes"][0] not in result["limitations"]
        assert scope["notes"][2] not in result["limitations"]
        assert archive.replay(result["id"]) == result
        assert any(scope["notes"][0] in line for line in metadata_lines(result))
        assert any(scope["notes"][1] in row["结论与原文"] for row in report_rows(result))
    finally:
        archive.close()


@pytest.mark.parametrize("update", [{"job_id": "wrong"}, {"notes": "wrong"},
    {"requested_financial_count": 3}, {"requested_report_count": -1}, {"requested_report_count": True}])
def test_invalid_online_scope_is_not_saved_as_a_successful_request(tmp_path, update):
    archive = RunArchive(tmp_path / "archive", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        selected = spec("research", ids, "invalid-online-scope")
        selected["online_acquisition"] = {"job_id": "a" * 32, "requested_financial_count": 0,
                                         "requested_report_count": 1, "notes": [], **update}
        with pytest.raises(ValueError, match="联网取材"):
            archive.submit_analysis(selected)
        assert archive.runs() == []
    finally:
        archive.close()
