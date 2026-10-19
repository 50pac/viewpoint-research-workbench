"""New-company intake is an independent, hash-bound and replayed preparation."""

import json

import pytest
from test_financial_dimensions import statement_pdf

from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.filing_intake import list_intakes, load_intake, prepare_intake, register_filing
from viewpoint_archive.pdf_reading import financial_materials


def setup(tmp_path):
    config = tmp_path / "financial-workspace.json"
    config.write_text(json.dumps({"financial_root": "financial"}), encoding="utf-8")
    root = tmp_path / "financial"
    root.mkdir()
    (root / "manifest.json").write_text('{"items":[]}', encoding="utf-8")
    (root / "download-status.json").write_text('{"items":{}}', encoding="utf-8")
    source = tmp_path / "new-company.pdf"
    statement_pdf(source)
    meta = DocumentMeta(
        company="新样本公司",
        institution="新样本公司",
        title="2025年年报",
        kind="disclosure",
        published_at=None,
    )
    return config, source, meta


def test_new_company_enters_reading_and_deterministic_analysis_without_touching_old_ledger(tmp_path):
    config, source, meta = setup(tmp_path)
    before = config.read_bytes()
    record = register_filing(config, source, meta, filing_id="600001-2025FY", document_id="document-1")
    assert (
        register_filing(config, source, meta, filing_id="600001-2025FY", document_id="document-1") == record
    )
    assert list_intakes(config) == (record,)
    assert financial_materials(config)[0].id == record.id
    result = prepare_intake(config, record.id)
    assert result.state == "source_bound_partial"
    assert result.reading_pages == 3 and result.coverage["calculated_dimensions"] >= 10
    assert result.dimension_report["pdf_sha256"] == record.source_sha256
    assert config.read_bytes() == before
    assert record.historical_eligibility == "not_verified"


def test_unknown_period_keeps_reading_but_no_invented_period_or_ratios(tmp_path):
    config, source, meta = setup(tmp_path)
    record = register_filing(config, source, meta, document_id="document-auto")
    assert record.filing_id is None and record.state == "needs_period_confirmation"
    result = prepare_intake(config, record.id)
    assert result.reading_pages == 3 and result.dimension_report is None
    assert result.state == "needs_period_confirmation"
    new = register_filing(config, source, meta, filing_id="600001-2025FY", document_id=record.document_id)
    assert new.id != record.id and len(list_intakes(config)) == 2


def test_concurrent_identical_imports_share_one_original_and_registration(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    config, source, meta = setup(tmp_path)
    with ThreadPoolExecutor(max_workers=3) as pool:
        records = list(
            pool.map(lambda _: register_filing(config, source, meta, filing_id="600001-2025FY"), range(6))
        )
    assert len({r.id for r in records}) == 1
    assert len(list_intakes(config)) == 1
    assert len(list((tmp_path / "data/filing-intake-v1/objects").glob("*.pdf"))) == 1


def test_source_or_registration_mutation_is_rejected(tmp_path):
    config, source, meta = setup(tmp_path)
    record = register_filing(config, source, meta, filing_id="600001-2025FY")
    original = tmp_path / record.pdf_relative_path
    original.write_bytes(original.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="散列"):
        prepare_intake(config, record.id)


@pytest.mark.parametrize("identifier", ["../../outside", "intake-../bad", "600001-2025FY"])
def test_registry_path_cannot_escape(tmp_path, identifier):
    config, _, _ = setup(tmp_path)
    with pytest.raises(ValueError):
        load_intake(config, identifier)


def test_report_document_not_registered_as_financial_disclosure(tmp_path):
    config, source, meta = setup(tmp_path)
    with pytest.raises(ValueError):
        register_filing(config, source, meta.model_copy(update={"kind": "report"}))


def test_new_company_preparation_is_visible_in_analysis_page(tmp_path):
    from streamlit.testing.v1 import AppTest
    from test_financial_workspace import _build_case

    case = _build_case(tmp_path / "workspace")
    config = case.root / "workspace.json"
    source = tmp_path / "new-company.pdf"
    statement_pdf(source)
    meta = DocumentMeta(
        company="新增公司", institution="新增公司", title="新增2025年报", kind="disclosure", published_at=None
    )
    record = register_filing(config, source, meta, filing_id="600001-2025FY")
    test = AppTest.from_string(
        "from pathlib import Path\n"
        "from viewpoint_archive.financial_analysis_page import analysis_page\n"
        f"analysis_page(Path({str(config)!r}))",
        default_timeout=60,
    ).run()
    assert not test.exception and not test.error
    test.button(key=f"intake-prepare-{record.id}").click().run()
    assert not test.exception and not test.error
    assert any("完整读取3页" in item.value for item in test.info)
    assert any("分析维度" in item.value.columns for item in test.dataframe)
