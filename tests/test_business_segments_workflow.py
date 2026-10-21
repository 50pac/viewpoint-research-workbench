import io
import zipfile
from copy import deepcopy
from xml.etree import ElementTree as ET

import pytest

from test_financial_segment_analysis import make_packet
from viewpoint_archive.analysis_workflow import verify_business_segment_proofs
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.financial_segment_analysis import analyze_financial_segments
from viewpoint_archive.reading_brief import build_reading_brief
from viewpoint_archive.report_exports import export_report
from viewpoint_archive.report_presentation import build_report_model


def test_fixed_business_proof_replays_original_metadata_and_exports_natural_conclusions(tmp_path):
    document, directory, _, filing = make_packet(tmp_path)
    archive = RunArchive(tmp_path / "archive")
    try:
        original = archive.ingest(tmp_path / "classification.pdf", document.meta.model_copy(update={"company": "样本股份"}))
        reading = archive.reading_record(original.id)
        segments = analyze_financial_segments(original, archive.root / "readings", reading, filing_id=filing)
        report = {"document_id": original.id, "source_sha256": original.sha256, "filing_id": filing,
                  "reading": reading.model_dump(mode="json"), "business_segments": segments}
        snapshot = {"id": "business-test", "mode": "financial", "status": "partial",
            "company": {"name": "样本股份有限公司", "code": "600001"},
            "analysis_spec": {"financial_document_ids": [original.id]},
            "financial_result": {"reports": [report], "conclusions": []}, "errors": [],
            "sources": {original.id: {**original.meta.model_dump(mode="json"), "format": "pdf", "sha256": original.sha256}}}
        canonical = original.model_copy(update={"meta": original.meta.model_copy(update={"company": "样本股份有限公司"})})
        assert verify_business_segment_proofs(archive, snapshot, {original.id: canonical}) == 1
        before = deepcopy(snapshot)
        brief = build_reading_brief(build_report_model(snapshot))
        assert any("业务甲" in row["text"] and "20.00%" in row["text"] for row in brief["findings"])
        assert all("{'" not in item["period"] for item in brief["findings"])
        assert brief["counts"]["current_actual"] == 0
        html = export_report(snapshot, "html", profile="reading").decode()
        assert "20.00%" in html and "PDF物理页" in html and "业务甲" in html
        with zipfile.ZipFile(io.BytesIO(export_report(snapshot, "docx", profile="reading"))) as package:
            text = "".join(ET.fromstring(package.read("word/document.xml")).itertext())
            assert "20.00%" in text and "业务甲" in text
        assert snapshot == before
        tampered = deepcopy(snapshot)
        tampered["financial_result"]["reports"][0]["business_segments"]["rows"][0]["values"]["revenue"]["amount_cny"] = "1"
        with pytest.raises(ValueError):
            verify_business_segment_proofs(archive, tampered, {original.id: canonical})
    finally:
        archive.close()


def test_historical_task_without_business_module_has_no_new_reading_or_recalculation():
    class HistoricalArchive:
        def documents(self, *, ids):
            assert ids == []
            return []
    assert verify_business_segment_proofs(HistoricalArchive(), {"financial_result": {"reports": []}}, {}) == 0
