"""A local viewpoint correction must retain its paired financial/chart proof."""
from __future__ import annotations

import copy

from test_archive import SyntheticProvider, finish, inputs

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.chart_coverage import build_chart_coverage
from viewpoint_archive.chart_grounding import ground_chart_review
from viewpoint_archive.chart_value_inference import build_chart_value_readouts
from viewpoint_archive.research_financial_bridge import _encoded, _publish


def test_parent_correction_reuses_financial_bundle_with_its_chart_review(tmp_path, monkeypatch):
    archive = RunArchive(tmp_path / "archive", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        parent = finish(archive, archive.submit(ids[0], ids[1], "parent-chart-proof"))
        assert parent["status"] == "completed", parent["errors"]
        # This deliberately empty, source-pinned packet tests proof lifecycle,
        # not financial accuracy (which has separate original-grid tests).
        bundle = {"schema_version": "research-financial-v1", "reports": [], "conclusions": [],
                  "issues": [], "fixture_identity": "parent-proof-must-not-refresh"}
        bundle["proof"] = _publish(archive.root, _encoded(bundle))
        review = ground_chart_review({"images": [], "observations": [{"chart_id": "parent-chart",
            "title": "Original visual scope", "period": "2024", "reading": "No source comparison available",
            "source": {"document_id": ids[0]}}]}, bundle)
        review["value_readouts"] = build_chart_value_readouts(bundle)
        parent["financial_analysis"], parent["chart_review"] = bundle, review
        # This test replaces the review directly, so its derived coverage must
        # be regenerated just as the archive does before saving a real run.
        parent["chart_coverage"] = build_chart_coverage(review)
        archive._save(parent)
        saved_parent = copy.deepcopy(archive.replay(parent["id"]))

        def forbidden_refresh(*args, **kwargs):
            raise AssertionError("A local viewpoint correction must not rebuild its financial packet")

        import viewpoint_archive.research_financial_bridge as bridge
        monkeypatch.setattr(bridge, "build_financial_bundle", forbidden_refresh)
        archive.financial_config = tmp_path / "configuration-exists-but-not-needed.json"
        child = finish(archive, archive.fork(parent["id"], "f1", "Reassess only this viewpoint", "child-chart-proof"))
        assert child["status"] == "completed", child["errors"]
        assert child["financial_analysis"] == bundle
        assert child["chart_review"] == review
        assert set(saved_parent["source_ids"]) <= set(child["source_ids"])
        assert archive.replay(child["id"]) == child
        assert archive.export_snapshot(child["id"])["chart_review"] == review
        assert archive.read(parent["id"]) == saved_parent
    finally:
        archive.close()
