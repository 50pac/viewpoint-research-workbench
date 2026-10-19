"""Exercise the five published real results in an isolated UI preference store.

No model calls, no production writes, and no browser automation. Source archives
are opened only through the published read-only trial catalogue.
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "src"))


def main():
    from test_archive import SyntheticProvider

    from viewpoint_archive import local_service
    from viewpoint_archive.archive import RunArchive
    from viewpoint_archive.results_catalog import load_trial_catalog

    catalog = load_trial_catalog(ROOT)
    assert len(catalog) == 5
    databases = {owner.root / "archive.sqlite3" for owner, _ in catalog}
    hashes = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in databases}
    folder = Path(tempfile.mkdtemp(prefix="result-center-ui-", dir=ROOT / ".audit"))
    owner = RunArchive(folder / "preferences", SyntheticProvider())
    original_getter = local_service.get_local_archive
    local_service.get_local_archive = lambda *args: owner
    checks = []
    try:
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=90).run()
        assert not app.exception, str(app.exception)
        app.button(key="workflow-go-查询结果").click().run()
        assert not app.exception, str(app.exception)
        assert len(app.selectbox(key="result-query-selected").options) == 5
        for archive, summary in catalog:
            run_id = summary["id"]
            app.selectbox(key="result-query-selected").set_value("trial:" + run_id).run()
            assert not app.exception, str(app.exception)
            assert any("试运行记录" in item.value for item in app.info)
            forbidden = ("创建本次复核修订", "纠正这条观点并另存修订", "取消本次分析", "用当前规则重新分析这两份研报")
            assert not any(button.label in forbidden for button in app.button)
            next(button for button in app.button if button.label == "生成下载文件").click().run()
            assert not app.exception, str(app.exception)
            assert app.get("download_button"), "PDF download absent"
            assert not any("报告生成未完成" in error.value for error in app.error)
            next(button for button in app.button if button.label == "打开打印预览").click().run()
            assert not app.exception, str(app.exception)
            assert any("window.print()" in element.proto.srcdoc for element in app.get("iframe"))
            app.radio(key=run_id + "-result-view").set_value("分析流程").run()
            assert not app.exception, str(app.exception)
            progress_text = "\n".join(str(item.value) for item in app.markdown)
            assert "wb-flow-card" in progress_text
            if summary["status"] == "partial":
                assert "未完成" in progress_text
            app.radio(key=run_id + "-result-view").set_value("证据原文").run()
            assert not app.exception, str(app.exception)
            assert any(box.label == "本次引用原件" for box in app.selectbox)
            app.radio(key=run_id + "-result-view").set_value("结论与复核").run()
            assert not app.exception, str(app.exception)
            checks.append({"id": run_id, "scenario": summary["scenario"], "analysis_status": summary["status"],
                           "result_display": True, "pdf_download": True, "print_preview": True,
                           "print_dialog": "not_browser_verified", "evidence_view": True,
                           "workflow_view": True, "readonly": True})
            print(json.dumps(checks[-1], ensure_ascii=False), flush=True)
        assert all(hashlib.sha256(Path(path).read_bytes()).hexdigest() == value for path, value in hashes.items())
        with owner._db() as db:
            assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
        output = {"checks": checks, "trial_databases_unchanged": True, "new_model_calls": 0,
                  "new_analysis_runs": 0, "browser_verification": "Not performed; AppTest only"}
        (ROOT / ".audit/result-center-delivery-20261018.json").write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        local_service.get_local_archive = original_getter
        owner.close()


if __name__ == "__main__":
    main()
