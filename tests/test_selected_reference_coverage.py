from copy import deepcopy
from datetime import date
from types import SimpleNamespace

import pytest

from viewpoint_archive.chart_financial_sources import prepare_chart_financial_sources


@pytest.mark.parametrize("extension,status,stage", [
    ({"values": [], "refusals": [{"physical_page": 88, "reason": "未找到同页原生表格"}]}, "not_bound", "partial"),
    ({"values": [], "refusals": []}, "not_bound", "partial"),
    ({"values": [{"amount": "120"}], "refusals": []}, "bound", "completed"),
    ({"values": [{"amount": "120"}], "refusals": [{"physical_page": 89, "reason": "列头不完整"}]}, "partial", "partial"),
])
def test_extended_gaps_are_visible_without_repreparing_or_mutating_primary_values(tmp_path, monkeypatch, extension, status, stage):
    import viewpoint_archive.analysis_workflow as workflow
    import viewpoint_archive.chart_financial_sources as sources

    def source(identifier, kind, published):
        return SimpleNamespace(id=identifier, sha256=identifier * 8, meta=SimpleNamespace(
            company="样本公司", title=identifier, kind=kind, published_at=published, date_conflict=False))
    docs = {"filing": source("filing", "disclosure", date(2026, 8, 28)),
            "broker": source("broker", "report", date(2026, 9, 22))}
    row = {"document_id": "filing", "filing_id": "600001-2026H1", "analysis": {},
        "dimensions": {"values": [{"raw_value": "120", "amount_cny": "120000000"}]}, "issues": []}
    original = deepcopy(row)
    snapshot = {"financial_result": {"reports": [row]}, "stages": {}, "limitations": []}
    selected = {"financial_document_ids": ["filing"], "report_document_ids": ["broker"],
        "supporting_document_ids": [], "company": {"name": "样本公司"}, "cutoff": "2026-10-21"}
    monkeypatch.setattr(workflow, "_financial_document", lambda *args: pytest.fail("已有主表不能重复准备"))
    monkeypatch.setattr(sources, "_extended", lambda *args: deepcopy(extension))
    owner = SimpleNamespace(root=tmp_path, _save=lambda snapshot: None)
    prepare_chart_financial_sources(owner, snapshot, selected, docs, lambda: None)
    assert row == original
    actual = snapshot["financial_analysis"]
    assert actual["reports"][0]["analysis"]["dimensions"] == original["dimensions"]
    assert actual["reference_scope"]["sources"][0]["extended_status"] == status
    assert snapshot["stages"]["financial_reference"] == stage
    assert bool(actual["reference_scope"]["gaps"]) == (stage == "partial")
