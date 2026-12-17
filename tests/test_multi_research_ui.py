"""Multi-institution UI acceptance over a temporary synthetic-only archive."""
from __future__ import annotations

import io

import pdfplumber
from streamlit.testing.v1 import AppTest
from test_archive import finish
from test_multi_research_workflow import CollectionSyntheticProvider, _archive, _materials, _spec

from viewpoint_archive.report_center import _CACHE_KEY
from viewpoint_archive.workflow_state import DraftStore, scope_key


def _assert_clean(app):
    assert not app.exception, [element.message for element in app.exception]
    assert not app.error, [element.value for element in app.error]


def test_three_institution_brief_review_switch_pdf_and_local_correction(tmp_path, monkeypatch):
    provider = CollectionSyntheticProvider()
    with _archive(tmp_path / "synthetic-ui-archive", provider) as archive:
        reports, filings = _materials(archive, tmp_path)
        parent = finish(archive, archive.submit_analysis(_spec(reports, filings, request="synthetic-ui-three-institutions")))
        assert parent["status"] == "completed", parent["errors"]
        assert parent["research_submode"] == "synthesis"
        task_id = parent["id"]
        store = DraftStore(archive)
        store.save("global", company=parent["company"], mode="research", view="新建分析")
        store.save(scope_key("research", parent["company"]), panel="结果与复核", selected_run=task_id)
        source = (
            "import app\nimport streamlit as st\n"
            "from viewpoint_archive.workflow_page import workflow_page\n"
            "workflow_page(st.session_state.owner, {'pair_results': app.results_page, "
            "'show_quote': app.show_quote, 'show_chart_observation': app.show_chart_observation})\n"
        )
        ui = AppTest.from_string(source, default_timeout=60)
        ui.session_state["owner"] = archive
        ui.session_state["workflow-entered"] = True
        ui.run()
        _assert_clean(ui)
        assert any(element.value == "本次分析要点" for element in ui.subheader)
        assert not any(element.label == "逐机构查看原文观点与核验" for element in ui.selectbox)
        assert not ui.get("download_button")
        assert not ui.checkbox(key=task_id + "-full-workpaper").value

        ui.checkbox(key=task_id + "-full-workpaper").check().run()
        _assert_clean(ui)
        assert any(element.value == "逐机构观点、原文及复核" for element in ui.subheader)
        by_source = {row["origin_document_id"]: row for row in parent["findings"]}
        report_selector = task_id + "-institution-report"
        for index, report in enumerate(reports):
            ui.selectbox(key=report_selector).select_index(index).run()
            _assert_clean(ui)
            assert ui.selectbox(key=report_selector).value == report.id
            finding = by_source[report.id]
            local_key = task_id + "-institution-" + report.id
            assert ui.radio(key=local_key + "-single-category")
            correction = ui.text_area(key=local_key + "-single-correction-" + finding["id"])
            assert correction.label == "本条观点的具体纠正意见"
            assert ui.button(key=local_key + "-single-revise-" + finding["id"]).disabled
            assert any(f"synthetic report {index}" in element.value for element in ui.text)

        # Generate the real PDF through the production report-center route.
        calls_before_export = len(provider.calls)
        next(button for button in ui.button if button.label == "生成下载文件").click().run()
        _assert_clean(ui)
        assert len(provider.calls) == calls_before_export
        downloads = ui.get("download_button")
        assert len(downloads) == 1 and downloads[0].label == "下载 PDF 报告"
        records = list(ui.session_state[_CACHE_KEY].values())
        generated = next(record for record in records if record["data"].startswith(b"%PDF"))
        assert task_id[:8] in generated["filename"] and generated["filename"].endswith(".pdf")
        with pdfplumber.open(io.BytesIO(generated["data"])) as document:
            text = "\n".join(page.extract_text() or "" for page in document.pages)
        assert "多篇研报综合分析" in text
        assert all(report.meta.institution in text for report in reports)

        # Exercise the actual per-source correction button. The recorded parent
        # must be the archive task ID, never an institution-specific widget key.
        observed = []
        original_fork = archive.fork

        def traced_fork(run_id, finding_id, correction, request_id):
            child_id = original_fork(run_id, finding_id, correction, request_id)
            observed.append((run_id, finding_id, correction, child_id))
            return child_id

        monkeypatch.setattr(archive, "fork", traced_fork)
        chosen_report = reports[1]
        target = by_source[chosen_report.id]
        ui.selectbox(key=report_selector).select_index(1).run()
        local_key = task_id + "-institution-" + chosen_report.id
        ui.text_area(key=local_key + "-single-correction-" + target["id"]).set_value("Synthetic UI correction for Broker B only").run()
        _assert_clean(ui)
        ui.button(key=local_key + "-single-revise-" + target["id"]).click().run()
        _assert_clean(ui)
        assert len(observed) == 1
        assert observed[0][:3] == (task_id, target["id"], "Synthetic UI correction for Broker B only")
        child = finish(archive, observed[0][3])
        assert child["status"] == "completed", child["errors"]
        assert child["parent"] == task_id
        corrected = next(row for row in child["findings"] if row["id"] == target["id"])
        assert corrected["origin_document_id"] == chosen_report.id
        assert corrected["new"]["quote"]["document_id"] == chosen_report.id
        assert archive.read(task_id) == parent
