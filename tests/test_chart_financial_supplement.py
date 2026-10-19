from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest
from test_chart_grounding import value

from viewpoint_archive.research_financial_bridge import (
    _attributable_income_values,
    _supplemental_extended,
    collect_supplemental_reports,
)


def ownership_capture(*, minority="40", swap=False):
    labels = ["五、净利润（净亏损以“－”号填列）", "（一）按经营持续性分类",
        "1.持续经营净利润（净亏损以“－”号填列）", "2.终止经营净利润（净亏损以“－”号填列）",
        "（二）按所有权归属分类", "1.归属于母公司股东的净利润（净亏损以“-”号填列）",
        "2.少数股东损益（净亏损以“-”号填列）"]
    if swap:
        labels[4], labels[5] = labels[5], labels[4]
    texts = {f"label-{i}": label for i, label in enumerate(labels)}
    texts.update(parent="60", minority=minority)
    regions = [SimpleNamespace(id=key, exact_text=text, kind="cell", physical_page=3, bbox=(1, 1, 100, 20))
               for key, text in texts.items()]
    grid = [[f"label-{i}", "parent" if i == 5 else "minority" if i == 6 else None, None] for i in range(7)]
    evidence = SimpleNamespace(pages=[SimpleNamespace(tables=[SimpleNamespace(id="table", grid=grid)], regions=regions)])
    net = value("consolidated_net_profit", 100, 2025, extended=True)
    net["row"]["row_id"] = "table:row:0"
    return evidence, {"values": [net]}


def test_h1_parent_profit_is_bound_only_through_an_ordered_ownership_split():
    evidence, extended = ownership_capture()
    values = _attributable_income_values(evidence, "600690-2025FY", extended)
    assert len(values) == 1
    assert values[0]["metric"] == "parent_profit"
    assert values[0]["amount_cny"] == "60"
    assert values[0]["row"]["row_id"] == "table:row:5"
    assert any(p["exact_text"] == "40" and p["role"] == "continuation" for p in values[0]["evidence"])


@pytest.mark.parametrize("minority,swap", [("39", False), ("—", False), ("40", True)])
def test_ownership_arithmetic_or_row_order_failure_is_isolated(minority, swap):
    evidence, extended = ownership_capture(minority=minority, swap=swap)
    assert not _attributable_income_values(evidence, "600690-2025FY", extended)


def test_existing_supplemental_capture_must_match_its_pinned_hash(tmp_path):
    (tmp_path / "capture.json").write_bytes(b"{}")
    workspace = SimpleNamespace(root=tmp_path)
    analysis = {"source_review": {"supplemental_proof": {"path": "capture.json", "sha256": "0" * 64}}}
    with pytest.raises(ValueError, match="散列不符"):
        _supplemental_extended(tmp_path / "archive", workspace, "600690-2025H1", "a" * 64, analysis)


def test_frozen_fact_fallback_uses_configured_content_pin(tmp_path):
    (tmp_path / "custom-facts.json").write_bytes(b"{}")
    workspace = SimpleNamespace(root=tmp_path, config=SimpleNamespace(
        facts=SimpleNamespace(path="custom-facts.json", sha256="0" * 64)))
    with pytest.raises(ValueError, match="事实包散列不符"):
        _supplemental_extended(tmp_path / "archive", workspace, "600690-2025H1", "a" * 64, {})


def test_supplemental_selection_keeps_per_report_availability_and_qualification(monkeypatch, tmp_path):
    import viewpoint_archive.research_financial_bridge as bridge
    reports = [SimpleNamespace(id="old", meta=SimpleNamespace(company="海尔", published_at=date(2025, 11, 3))),
               SimpleNamespace(id="new", meta=SimpleNamespace(company="海尔", published_at=date(2026, 4, 4)))]
    document = SimpleNamespace(id="h1", sha256="a" * 64,
        meta=SimpleNamespace(kind="disclosure", company="海尔", published_at=date(2025, 8, 30)))
    material = SimpleNamespace(period="2025H1", source=SimpleNamespace(filing_id="600690-2025H1", pdf_sha256="a" * 64))
    decisions = [SimpleNamespace(filing_id="600690-2025H1", code="selected")]
    calls = []
    workspace = SimpleNamespace(catalog=lambda **_: SimpleNamespace(materials=[material], decisions=decisions),
        review=lambda selection: calls.append(selection) or SimpleNamespace(token="token"),
        analyze=lambda *_: SimpleNamespace(model_dump=lambda **_: {"source_review": {}}))
    monkeypatch.setattr(bridge, "_supplemental_extended", lambda *_: ({"values": []}, [], []))
    entries, issues = collect_supplemental_reports(tmp_path, workspace, reports,
        [{"filing_id": "600690-2025FY"}], {"h1": document})
    assert not issues and len(entries) == 1 and len(calls) == 1
    assert entries[0]["available_before"] == ["new", "old"]
    assert calls[0].cutoff == date(2026, 4, 4)
    decisions[0].code = "rejected"
    assert collect_supplemental_reports(tmp_path, workspace, reports, [{"filing_id": "600690-2025FY"}], {"h1": document}) == ([], [])


def test_future_h1_is_never_loaded_even_if_the_catalog_contains_it(tmp_path):
    report = SimpleNamespace(id="old", meta=SimpleNamespace(company="海尔", published_at=date(2025, 8, 1)))
    document = SimpleNamespace(id="h1", sha256="a" * 64,
        meta=SimpleNamespace(kind="disclosure", company="海尔", published_at=date(2025, 8, 30)))
    material = SimpleNamespace(period="2025H1", source=SimpleNamespace(filing_id="600690-2025H1", pdf_sha256="a" * 64))
    workspace = SimpleNamespace(catalog=lambda **_: SimpleNamespace(materials=[material],
        decisions=[SimpleNamespace(filing_id="600690-2025H1", code="selected")]))
    assert collect_supplemental_reports(tmp_path, workspace, [report], [{"filing_id": "600690-2025FY"}], {"h1": document}) == ([], [])


def test_supplemental_catalog_failure_does_not_erase_primary_results(tmp_path):
    report = SimpleNamespace(id="research", meta=SimpleNamespace(company="海尔", published_at=date(2026, 4, 1)))
    def broken_catalog(**_):
        raise ValueError("该补充来源资格证据不可用")
    entries, issues = collect_supplemental_reports(tmp_path, SimpleNamespace(catalog=broken_catalog), [report],
        [{"filing_id": "600690-2025FY"}], {})
    assert entries == [] and "资格证据不可用" in issues[0]
