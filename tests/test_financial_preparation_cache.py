import hashlib
from pathlib import Path

import pytest
from test_financial_dimensions_annual import annual_pdf

from viewpoint_archive import financial_dimensions as module
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.pdf_reading import ReadingMaterial, prepare_material


@pytest.mark.parametrize("dependency", ["_financial_pdf.py", "_research_financial.py"])
def test_parser_code_changes_invalidate_prepared_financial_rules(monkeypatch, dependency):
    previous = module.rules_digest()
    read = Path.read_bytes

    def changed(path):
        source = read(path)
        return source + b"\n# changed parser behavior\n" if path.name == dependency else source

    monkeypatch.setattr(Path, "read_bytes", changed)
    assert module.rules_digest() != previous


def test_reused_preparation_keeps_proofs_independent_and_rejects_changed_sources(tmp_path, monkeypatch):
    source = tmp_path / "annual.pdf"
    evidence = annual_pdf(source)
    reading = tmp_path / "reading"
    metadata = DocumentMeta(company="样本", institution="样本", title="2025年年度报告",
                            kind="disclosure", published_at=None)
    prepare_material(ReadingMaterial("test", source, evidence.pdf_sha256, metadata), reading)
    original, calls = module._prepare_dimensions, []

    def counted(*args):
        calls.append(1)
        return original(*args)

    monkeypatch.setattr(module, "_prepare_dimensions", counted)
    options = {"filing_id": "600001-2025FY", "expected_sha256": evidence.pdf_sha256}
    first = module.prepare_dimensions(source, reading, **options)
    expected = first.model_dump_json()
    first.values[0].relative_proof["title"]["exact_text"] = "caller changed its copy"
    second = module.prepare_dimensions(source, reading, **options)
    assert second.model_dump_json() == expected and len(calls) == 1
    monkeypatch.setattr(module, "rules_digest", lambda: "changed-rules")
    assert module.prepare_dimensions(source, reading, **options).values
    assert len(calls) == 2
    source.write_bytes(source.read_bytes() + b"\n")
    assert hashlib.sha256(source.read_bytes()).hexdigest() != evidence.pdf_sha256
    with pytest.raises(ValueError, match="SHA256"):
        module.prepare_dimensions(source, reading, **options)
    assert len(calls) == 2


def test_reading_packet_is_verified_even_when_preparation_is_cached(tmp_path, monkeypatch):
    source = tmp_path / "annual.pdf"
    evidence = annual_pdf(source)
    metadata = DocumentMeta(company="样本", institution="样本", title="2025年年度报告",
                            kind="disclosure", published_at=None)
    reading = tmp_path / "reading"
    _, receipt = prepare_material(ReadingMaterial("test", source, evidence.pdf_sha256, metadata), reading)
    options = {"filing_id": "600001-2025FY", "expected_sha256": evidence.pdf_sha256}
    module.prepare_dimensions(source, reading, **options)
    (reading / receipt.packet).write_bytes(b"changed")
    with pytest.raises(ValueError, match="散列"):
        module.prepare_dimensions(source, reading, **options)
