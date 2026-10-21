"""Failed identity checks retain inspectable originals without granting readiness."""
import copy
import hashlib
import json
from dataclasses import replace

import httpx
import test_online_analysis as shared
from streamlit.testing.v1 import AppTest
from test_online_analysis import candidate, run
from test_online_explicit_selection import NoSearch, selection
from test_online_local_reuse import _pdf

from viewpoint_archive.company_sources import download_candidate

resources = shared.resources


def start_failed_original(resources):
    archive, library, make = resources
    expected = candidate("identity-blocked", institution="国信证券")
    payload = _pdf(replace(expected, institution="国金证券"))
    requests = []

    def handle(request):
        requests.append(str(request.url))
        return httpx.Response(200, content=payload, headers={"content-type": "application/pdf"})

    client = httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=False)
    manager = make(discovery=NoSearch(), downloader=lambda value, directory, **kwargs:
        download_candidate(value, directory, client=client, **kwargs))
    parent = run(manager, selection(reports=[expected], mode="research"))
    return archive, library, manager, parent, client, requests


def test_failed_verification_keeps_original_reference_and_retry_uses_cache_without_ingest(resources):
    archive, library, manager, parent, client, requests = start_failed_original(resources)
    try:
        material = parent["materials"][0]
        assert parent["status"] == material["status"] == "failed" and not parent["analysis_run_id"]
        assert material["original_reference_recovered"]
        assert material["provenance"]["source_reference_status"] == "saved_unverified"
        path = archive.root / material["path"]
        assert path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == material["provenance"]["sha256"]
        assert material["provenance"]["verification_error"]
        assert not material.get("metadata") and not library.jobs() and not archive.submissions()
        assert manager.date_corrections(parent["id"]) == []
        manager.retry(parent["id"])
        manager.wait_idle(10)
        retried = manager.get(parent["id"])
        assert retried["status"] == "failed" and retried["attempt"] == 2
        assert retried["spec"] == parent["spec"] and len(requests) == 1
        assert not library.jobs() and not archive.submissions()
    finally:
        client.close()


def test_old_failed_job_reference_is_recovered_read_only_and_wrong_candidate_cache_is_not_reused(resources):
    archive, _, manager, parent, client, _ = start_failed_original(resources)
    try:
        old = copy.deepcopy(parent)
        material = old["materials"][0]
        old_path = archive.root / material["path"]
        for key in ("path", "provenance", "bytes", "original_reference_recovered"):
            material.pop(key, None)
        manager._save(old)
        with archive._db() as db:
            before = db.execute("SELECT value FROM online_analysis_jobs WHERE id=?", (old["id"],)).fetchone()
        projected = manager.get(old["id"])
        assert projected["materials"][0]["path"] and projected["status"] == "failed"
        with archive._db() as db:
            assert db.execute("SELECT value FROM online_analysis_jobs WHERE id=?", (old["id"],)).fetchone() == before
        sidecar = old_path.with_suffix(".json")
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        data["candidate"]["institution"] = "另一证券"
        sidecar.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        assert not manager.get(old["id"])["materials"][0].get("path")
        data["candidate"] = ["malformed cache metadata"]
        sidecar.write_text(json.dumps(data), encoding="utf-8")
        assert not manager.get(old["id"])["materials"][0].get("path")
    finally:
        client.close()


def test_original_download_is_explicit_unverified_and_rejects_changed_bytes_or_escaping_path(tmp_path):
    root = tmp_path / "archive"
    source = root / "online-sources" / "original.pdf"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"%PDF-1.4 saved identity-failed original")
    material = {"candidate": {"id": "saved", "title": "所选原文"}, "status": "failed",
                "path": "online-sources/original.pdf", "provenance": {"sha256": hashlib.sha256(source.read_bytes()).hexdigest()}}

    def ui(value):
        script = ("import json\nfrom types import SimpleNamespace\nfrom viewpoint_archive.workflow_page import _online_saved_original\n"
            + "_online_saved_original(SimpleNamespace(root=" + repr(str(root)) + "),json.loads("
            + repr(json.dumps(value, ensure_ascii=True)) + "))\n")
        return AppTest.from_string(script, default_timeout=30).run()

    good = ui(material)
    assert not good.exception and len(good.get("download_button")) == 1
    assert any("不表示" in item.value and "已全部核实" in item.value for item in good.caption)
    source.write_bytes(b"changed")
    altered = ui(material)
    assert not altered.get("download_button") and any("指纹不一致" in item.value for item in altered.warning)
    outside = copy.deepcopy(material)
    outside["path"] = "../outside.pdf"
    escaped = ui(outside)
    assert not escaped.get("download_button") and escaped.warning


def test_date_confirmation_ui_does_not_call_confirm_until_explicit_click():
    from viewpoint_archive.workflow_page import _online_date_confirmation
    assert callable(_online_date_confirmation)
    script = ("from types import SimpleNamespace\nfrom viewpoint_archive.workflow_page import _online_date_confirmation\n"
        "manager=SimpleNamespace(date_corrections=lambda key:[{'title':'日期样本','listing_date':'2026-08-25',"
        "'verified_date':'2026-08-24','basis':'原文首页唯一日期'}],confirm_dates=lambda key:(_ for _ in ()).throw(AssertionError('must click')))\n"
        "_online_date_confirmation(manager,{'id':'failed-date','status':'failed'},SimpleNamespace(save=lambda *a,**k:None),'date-ui')\n")
    app = AppTest.from_string(script, default_timeout=30).run()
    assert not app.exception
    assert any("普通重试" in item.value and "不会自动接受" in item.value for item in app.caption)
    assert app.button(key="date-ui-online-confirm-dates")
