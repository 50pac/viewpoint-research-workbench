"""Physical-page progress is observable, cancellable and distinct from verification."""
import pytest

from test_corpus import _meta, _pdf
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.corpus import parse_pdf
from viewpoint_archive.materials import MaterialLibrary


def test_page_progress_keeps_blank_and_last_page_without_changing_source(tmp_path):
    path = tmp_path / "pages.pdf"
    path.write_bytes(_pdf(["首页123.45", None, "末页678.90"]))
    observed = []
    result = parse_pdf(path, _meta(), progress=lambda done, total: observed.append((done, total)))
    assert observed == [(0, 3), (1, 3), (2, 3), (3, 3)]
    assert result.pages[1].status == "needs_ocr"
    assert "678.90" in result.pages[2].text
    assert result == parse_pdf(path, _meta()).model_copy(update={"acquired_at": result.acquired_at})


def test_cancel_after_progress_does_not_publish_partial_document(tmp_path):
    path = tmp_path / "pages.pdf"
    path.write_bytes(_pdf(["首页", "第二页", "末页"]))
    observed = []
    archive = RunArchive(tmp_path / "archive")
    try:
        with pytest.raises(Exception, match="取消"):
            archive.ingest(path, _meta(), progress=lambda done, total: observed.append(done),
                           cancelled=lambda: observed and observed[-1] == 1)
        assert observed == [0, 1]
        assert not archive.documents()
        assert list((archive.root / "sources").glob("*.pdf"))
    finally:
        archive.close()


def test_queue_saves_real_physical_page_total_without_claiming_fact_verification(tmp_path):
    path = tmp_path / "pages.pdf"
    path.write_bytes(_pdf(["首页", None, "末页"]))
    archive = RunArchive(tmp_path / "archive")
    library = MaterialLibrary(archive)
    try:
        job = library.enqueue_batch([{"name": path.name, "path": path,
                                      "metadata": _meta().model_dump(mode="json")}])[0]
        library.wait_idle()
        saved = library.get(job["id"])
        assert saved["status"] == "completed"
        assert saved["parsing_progress"] == {"completed_pages": 3, "total_pages": 3,
                                             "scope": "physical_pages_read"}
        document = next(d for d in archive.documents() if d.id == saved["document_id"])
        assert document.pages[1].status == "needs_ocr"
        assert saved["gaps"] and "OCR" in " ".join(saved["gaps"])
        assert archive.reading_record(document.id).pages == 3
    finally:
        library.close()
        archive.close()
