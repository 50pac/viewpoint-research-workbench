from copy import deepcopy

import pytest
from test_archive import SyntheticProvider, finish, inputs

from viewpoint_archive.archive import RunArchive


def test_refresh_replays_sources_creates_immutable_child_without_model_or_reading_upgrade(tmp_path):
    provider = SyntheticProvider()
    archive = RunArchive(tmp_path / "store", provider)
    try:
        ids = inputs(archive, tmp_path)
        parent_id = archive.submit(ids[0], ids[1], "source")
        parent = finish(archive, parent_id)
        before = deepcopy(parent)
        calls = len(provider.calls)
        with archive._db() as db:
            snapshots = db.execute("SELECT seq,value,sha256 FROM snapshots WHERE run_id=?", (parent_id,)).fetchall()
            attempts = db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
        child_id = archive.refresh_research_layers(parent_id, "refresh")
        child = archive.replay(child_id)
        assert archive.refresh_research_layers(parent_id, "refresh") == child_id
        assert child_id != parent_id and archive.read(parent_id) == before
        assert len(provider.calls) == calls
        assert child["processing_mode"] == "deterministic_research_refresh"
        assert child["model_new_attempts"] == child["model_cache_hits"] == 0
        assert child["inherited_analysis"]["run_id"] == parent_id
        assert child["coverage"] == parent["coverage"] and child["extractions"] == parent["extractions"]
        assert child["critical_topic_review"]["budget_independent"]
        assert child["investment_research"] and child["chart_coverage"]
        exported = archive.export_snapshot(child_id)
        assert exported["fact_registry"] == child["fact_registry"]
        with archive._db() as db:
            assert db.execute("SELECT seq,value,sha256 FROM snapshots WHERE run_id=?", (parent_id,)).fetchall() == snapshots
            assert db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == attempts
            assert len({r[0] for r in db.execute("SELECT budget_root FROM runs")}) == 1
        with pytest.raises(ValueError, match="不同输入"):
            archive.refresh_research_layers(child_id, "refresh")
    finally:
        archive.close()
