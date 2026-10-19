"""Independent workflow review, using temporary archives and synthetic models."""
from test_archive import finish
from test_multi_research_workflow import CollectionSyntheticProvider, _archive, _materials, _spec


def test_local_correction_cannot_clear_another_report_extraction_failure(tmp_path):
    provider = CollectionSyntheticProvider()
    with _archive(tmp_path / "archive", provider) as archive:
        reports, filings = _materials(archive, tmp_path)
        provider.fail_document_id = reports[2].id
        parent = finish(archive, archive.submit_analysis(_spec(reports, filings)))
        assert parent["status"] == "partial"
        assert any("second-report failure" in error for error in parent["errors"])
        target = next(row for row in parent["findings"] if row["origin_document_id"] == reports[0].id)
        provider.fail_document_id = None
        before = len(provider.calls)
        child = finish(archive, archive.fork(parent["id"], target["id"], "Correct the first report only", "local-correction"))
        assert not any(task == "extract" for task, _ in provider.calls[before:])
        # A local first-source correction cannot repair the unread third source.
        assert child["status"] == "partial", child["errors"]
        assert any("second-report failure" in error for error in child["errors"])
        assert archive.read(parent["id"]) == parent
