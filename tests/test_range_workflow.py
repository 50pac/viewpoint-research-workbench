"""Date-range financial analysis keeps source periods and independent history."""

import copy
from contextlib import closing
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from reportlab.pdfgen import canvas
from test_archive import finish
from test_financial_workspace import _build_case
from test_period_workflow import COMPANY, NoModelProvider, _document, _spec, _statement
from test_period_workflow import owner as owner_fixture

from viewpoint_archive.analysis_integrity import validate_operating_period_analysis
from viewpoint_archive.analysis_workflow import normalize_spec
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.report_exports import report_rows
from viewpoint_archive.workflow_exports import export_workflow_html


@pytest.fixture
def owner(tmp_path):
    yield from owner_fixture.__wrapped__(tmp_path)


def _identified_statement(*args):
    original = canvas.Canvas

    class IdentifiedCanvas(original):
        def drawString(self, x, y, text, *rest, **kwargs):
            result = super().drawString(x, y, text, *rest, **kwargs)
            if y == 790:
                super().drawString(40, 778, "证券代码：600001")
            return result

    with patch.object(canvas, "Canvas", IdentifiedCanvas):
        return _statement(*args)


def test_date_range_accepts_mixed_periods_without_a_comparison_type_selection(owner, tmp_path):
    documents = [_document(owner, tmp_path, title, published) for title, published in (
        ("2024年年度报告", "2025-03-20"), ("2025年第一季度报告", "2025-04-20"),
        ("2025年半年度报告", "2025-08-20"))]
    spec = _spec(documents, policy="range_analysis", material_start="2025-03-20", material_end="2025-08-20")
    normalized = normalize_spec(owner, spec)
    assert normalized["mode"] == "financial" and len(normalized["financial_document_ids"]) == 3
    assert normalized["material_start"] == "2025-03-20" and normalized["material_end"] == "2025-08-20"
    with pytest.raises(ValueError, match="公开日期范围"):
        normalize_spec(owner, {**spec, "material_start": "2025-04-01"})


def test_range_cap_counts_all_selected_financial_originals(owner, tmp_path):
    documents = [_document(owner, tmp_path, f"{year}年年度报告", "2025-03-20") for year in range(2010, 2025)]
    assert len(normalize_spec(owner, _spec(documents[:14], policy="range_analysis"))["financial_document_ids"]) == 14
    with pytest.raises(ValueError, match="十四"):
        normalize_spec(owner, _spec(documents, policy="range_analysis"))
    with pytest.raises(ValueError, match="十四"):
        normalize_spec(owner, _spec(documents[:14], policy="range_analysis", supporting=documents[14:]))


def test_range_comprehensive_still_requires_both_financial_and_research_materials(owner, tmp_path):
    financial = _document(owner, tmp_path, "2025年半年度报告")
    with pytest.raises(ValueError, match="综合分析需要"):
        normalize_spec(owner, _spec([financial], mode="comprehensive", policy="range_analysis"))
    research = _document(owner, tmp_path, "半年报点评", kind="report")
    assert normalize_spec(owner, _spec([financial], mode="comprehensive", policy="range_analysis", reports=[research]))


def test_real_range_worker_groups_comparables_derives_ttm_and_survives_replay_export_restart(tmp_path):
    configured = _build_case(tmp_path / "financial-config")
    provider = NoModelProvider()
    root = tmp_path / "range-archive"
    with closing(RunArchive(root, provider, financial_config=configured.root / "workspace.json")) as archive:
        documents = []
        for year, kind, revenues, costs, published in (
            (2024, "FY", (1000, 900), (700, 630), "2025-03-20"),
            (2024, "H1", (550, 500), (385, 350), "2024-08-20"),
            (2025, "Q1", (300, 250), (180, 175), "2025-04-20"),
            (2025, "H1", (700, 550), (420, 385), "2025-08-20"),
        ):
            title = f"{year}年" + {"FY": "年度报告", "H1": "半年度报告", "Q1": "第一季度报告"}[kind]
            source = _identified_statement(tmp_path / f"{year}{kind}.pdf", year, kind, *revenues, *costs)
            documents.append(archive.ingest(source, DocumentMeta(company=COMPANY["name"], institution=COMPANY["name"],
                title=title, kind="disclosure", published_at=date.fromisoformat(published),
                date_note="合成样例明确公开日，仅用于隔离测试")))
        selected = _spec(list(reversed(documents)), policy="range_analysis", material_start="2024-08-20", material_end="2025-08-20",
            request_id="real-range-worker")
        identifier = archive.submit_analysis(selected)
        result = finish(archive, identifier)
        assert result["status"] == "completed", result["errors"]
        assert not provider.calls and len(archive.analysis_runs(mode="financial")) == 1
        financial = result["financial_result"]
        grouped = financial["range_analysis"]
        assert len(financial["reports"]) == 4 and len(grouped["pairs"]) == 1
        assert [report["filing_id"] for report in financial["reports"]] == [
            "600001-2024FY", "600001-2024H1", "600001-2025Q1", "600001-2025H1"]
        assert grouped["material_groups"] == [
            {"key": "annual", "label": "年报", "document_ids": [documents[0].id]},
            {"key": "interim", "label": "季度及中期财报", "document_ids": [row.id for row in documents[1:]]}]
        assert grouped["pairs"][0]["period_kind"] == "H1"
        assert grouped["comparison_groups"][0]["status"] == "completed"
        assert financial["comparison"] == {}
        revenue = next(row for row in grouped["comparison_groups"][0]["comparison"]["comparisons"] if row["metric"] == "revenue")
        assert revenue["difference_cny"] == "150"
        period = financial["period_analysis"]
        assert period["policy"] == "range_analysis"
        assert any(Decimal(row["amount_cny"]) == 400 and row["quarter"] == 2 and row["year"] == 2025
                   for row in period["quarterly_series"] if row["metric"] == "revenue")
        assert any("1150" in str(card.get("calculations", [])) for card in period["cards"] if "ttm" in card["key"])
        assert archive.replay(identifier) == result
        html = export_workflow_html(archive.export_snapshot(identifier)).decode("utf-8")
        assert "资料范围与自动对照" in html and "期间经营分析口径" in html
        assert all(any(gap["reason"] in row["结论与原文"] for row in report_rows(result)) for gap in period["gaps"])
        source_docs = {document.id: document for document in documents}
        altered = copy.deepcopy(result)
        altered["financial_result"]["range_analysis"]["gaps"] = []
        with pytest.raises(ValueError, match="版本或期间警示"):
            validate_operating_period_analysis(altered, source_docs)
        altered = copy.deepcopy(result)
        card = next(row for row in altered["financial_result"]["conclusions"]
                    if row.get("fact_type") == "selected_financial_comparison")
        card["conclusion"] = "主营收入连续翻倍达到999亿元"
        with pytest.raises(ValueError, match="分类结论"):
            validate_operating_period_analysis(altered, source_docs)
        altered = copy.deepcopy(result)
        changed = altered["financial_result"]["range_analysis"]["comparison_groups"][0]["comparison"]["comparisons"]
        next(row for row in changed if row["metric"] == "revenue")["difference_cny"] = "999"
        with pytest.raises(ValueError, match="差额或增幅"):
            validate_operating_period_analysis(altered, source_docs)
        altered = copy.deepcopy(result)
        altered["financial_result"]["range_analysis"]["pairs"][0]["new_document_id"] = documents[0].id
        with pytest.raises(ValueError, match="范围对照计划"):
            validate_operating_period_analysis(altered, source_docs)
        changed_id = archive.submit_analysis({**selected, "parent": identifier, "revision_reason": "按同范围重新复核",
            "request_id": "range-revision"})
        changed_result = finish(archive, changed_id)
        assert changed_result["result_version"] == 2 and archive.read(identifier) == result
    with closing(RunArchive(root, provider, financial_config=configured.root / "workspace.json")) as reopened:
        assert reopened.replay(identifier) == result
        assert len(reopened.analysis_runs(mode="financial")) == 2
