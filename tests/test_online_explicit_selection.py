"""Only the user's confirmed local and remote checklist may enter analysis."""
from dataclasses import asdict
from datetime import date

import pytest
import test_online_analysis as online_test

from viewpoint_archive.domain import Document, DocumentMeta
from viewpoint_archive.online_analysis import _normalize

resources = online_test.resources


class NoSearch:
    def search(self, *args, **kwargs):
        raise AssertionError("用户确认材料后不得隐式搜索或增加资料")


def selection(financial=(), reports=(), **updates):
    return {**online_test.spec("financial", financial_comparison_type="range_analysis",
            material_start="2023-01-01", material_end="2026-09-01"),
        "selected_candidates": {"disclosure": [asdict(value) for value in financial],
                                "report": [asdict(value) for value in reports]}, **updates}


def test_confirmed_checklist_never_searches_downloads_or_substitutes_unselected_material(resources):
    archive, _, make = resources
    selected = [online_test.filing("chosen-annual"), online_test.filing("chosen-half", 2025, "半年度", "2025-08-28")]
    manager = make(discovery=NoSearch())
    job = online_test.run(manager, selection(selected))
    assert job["status"] == "completed"
    assert manager.downloader.calls == ["chosen-annual", "chosen-half"]
    assert len(archive.submissions()[0]["financial_document_ids"]) == 2
    assert not archive.submissions()[0]["supporting_document_ids"]
    assert job["explicit_selection_progress"]["disclosure"] == {"selected": 2, "ready": 2}
    assert any("不额外检索" in note for note in archive.submissions()[0]["online_acquisition"]["notes"])


def test_selected_failure_preserves_successes_and_retries_same_checklist_without_fallback(resources):
    archive, _, make = resources
    selected = [online_test.filing("selected-half", 2026, "半年度", "2026-08-28"),
                online_test.filing("selected-annual")]
    downloader = online_test.Downloader(failures={"selected-half"})
    manager = make(discovery=NoSearch(), downloader=downloader)
    job = online_test.run(manager, selection(selected))
    assert job["status"] == "failed" and "不会改取未勾选资料" in job["error"]
    assert len([x for x in job["materials"] if x["status"] == "ready"]) == 1
    assert not archive.submissions()
    downloader.failures.clear()
    manager.retry(job["id"])
    manager.wait_idle(10)
    retried = manager.get(job["id"])
    assert retried["status"] == "completed" and len(archive.submissions()) == 1
    assert downloader.calls == ["selected-half", "selected-annual", "selected-half"]


def test_verified_publication_change_requires_reconfirmation_even_inside_window(resources):
    archive, _, make = resources
    source = online_test.filing("changed-date")
    manager = make(discovery=NoSearch(), downloader=online_test.Downloader(
        metadata={source.id: {"published_at": date(2026, 3, 21)}}))
    job = online_test.run(manager, selection([source]))
    assert job["status"] == "failed" and not archive.submissions()
    assert "公开日由" in job["materials"][0]["message"] and "重新确认" in job["materials"][0]["message"]


@pytest.mark.parametrize("update", [
    {"code": "000630"}, {"exchange": "深交所"}, {"published_at": "2027-03-20"},
    {"fulltext_available": False}, {"title": "公司2025年年度报告摘要"}, {"title": None},
])
def test_invalid_selected_candidate_is_rejected_before_any_download(update):
    supplied = selection([online_test.filing("chosen")])
    supplied["selected_candidates"]["disclosure"][0].update(update)
    with pytest.raises(ValueError):
        _normalize(supplied)


def test_exact_user_selection_does_not_silently_drop_duplicate_hash(resources):
    archive, _, make = resources
    manager = make(discovery=NoSearch(), downloader=online_test.Downloader(identical=True))
    job = online_test.run(manager, selection([online_test.filing("version1"), online_test.filing("version2")]))
    assert job["status"] == "failed" and not archive.submissions()
    assert job["explicit_selection_progress"]["disclosure"] == {"selected": 2, "ready": 1}
    assert any("重复" in row["reason"] for row in job["explicit_selection_failures"])


def _local_access(archive, monkeypatch):
    def documents(ids):
        with archive._db() as db:
            return [Document.model_validate_json(row[0]) for identifier in ids
                    for row in db.execute("SELECT value FROM docs WHERE id=?", (identifier,))]
    monkeypatch.setattr(archive, "documents", documents, raising=False)
    monkeypatch.setattr(archive, "source_path", lambda doc: archive.root / "sources" / f"{doc.sha256}.txt", raising=False)


def _local(archive, library, tmp_path, *, kind="disclosure", title="陌生科技2025年年度报告", company=None):
    source = tmp_path / f"local-{kind}.txt"
    source.write_text("用户上传并选定的" + title + (company or online_test.COMPANY["short_name"]), encoding="utf-8")
    metadata = DocumentMeta(company=company or online_test.COMPANY["short_name"], title=title, kind=kind,
                            institution=online_test.COMPANY["name"] if kind == "disclosure" else "本地券商",
                            published_at=date(2026, 3, 20))
    job = library.enqueue_batch([{"name": source.name, "path": source, "metadata": metadata.model_dump(mode="json")}])[0]
    library.wait_idle(10)
    return library.get(job["id"])["document_id"]


def test_mixed_local_financial_and_selected_online_report_satisfies_comprehensive_without_extra_evidence(resources, monkeypatch, tmp_path):
    archive, library, make = resources
    _local_access(archive, monkeypatch)
    local_id = _local(archive, library, tmp_path)
    manager = make(discovery=NoSearch())
    supplied = selection(reports=[online_test.candidate("chosen-report")], mode="comprehensive", financial_document_ids=[local_id])
    assert _normalize(supplied)["financial_count"] == 1
    job = online_test.run(manager, supplied)
    assert job["status"] == "completed" and manager.downloader.calls == ["chosen-report"]
    submitted = archive.submissions()[0]
    assert submitted["financial_document_ids"] == [local_id] and len(submitted["report_document_ids"]) == 1
    assert not submitted["supporting_document_ids"] and len(job["selected_local_materials"]) == 1


def test_local_wrong_company_or_changed_original_stops_before_remote_download(resources, monkeypatch, tmp_path):
    archive, library, make = resources
    _local_access(archive, monkeypatch)
    wrong = _local(archive, library, tmp_path, company="另一家公司")
    manager = make(discovery=NoSearch())
    supplied = selection(reports=[online_test.candidate("remote")], mode="comprehensive", financial_document_ids=[wrong])
    job = online_test.run(manager, supplied)
    assert job["status"] == "failed" and not manager.downloader.calls and not archive.submissions()
    valid = _local(archive, library, tmp_path)
    document = archive.documents(ids=[valid])[0]
    archive.source_path(document).write_text("已被改变的原件", encoding="utf-8")
    changed = online_test.run(manager, {**supplied, "request_id": "changed-local", "financial_document_ids": [valid]})
    assert changed["status"] == "failed" and "指纹" in changed["error"] and not manager.downloader.calls


def test_combined_local_and_remote_count_limit_is_checked_before_download():
    supplied = selection([online_test.filing(f"remote-{i}") for i in range(14)], financial_document_ids=["local"])
    with pytest.raises(ValueError, match="合计"):
        _normalize(supplied)


def test_explicit_checklist_preserves_aggregate_capacity_limit(resources, monkeypatch):
    archive, _, make = resources
    monkeypatch.setattr("viewpoint_archive.online_analysis.MAX_BATCH_BYTES", 1)
    manager = make(discovery=NoSearch())
    job = online_test.run(manager, selection([online_test.filing("selected")]))
    assert job["status"] == "failed" and "1GB" in job["error"] and not archive.submissions()
