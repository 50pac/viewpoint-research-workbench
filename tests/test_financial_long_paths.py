import os

import pytest
from test_financial_dimensions_annual import annual_pdf

from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.filesystem import native_path
from viewpoint_archive.filing_intake import prepare_intake, register_filing
from viewpoint_archive.pdf_reading import (
    ReadingMaterial,
    load_reading_record,
    prepare_material,
    verify_packet,
)
from viewpoint_archive.prepared_ledger import load_latest_preparation

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows MAX_PATH regression")


def long_directory(tmp_path):
    path = tmp_path
    while len(str(path)) < 210:
        path /= "financial-folder"
        path.mkdir()
    return path


def metadata():
    return DocumentMeta(company="样本股份有限公司", institution="样本股份有限公司", title="2025年年度报告",
                        kind="disclosure", published_at=None)


def test_long_reading_packet_can_be_saved_reopened_and_still_detects_tampering(tmp_path):
    source = tmp_path / "annual.pdf"
    evidence = annual_pdf(source)
    reading = long_directory(tmp_path)
    material = ReadingMaterial("test", source, evidence.pdf_sha256, metadata())
    document, receipt = prepare_material(material, reading)
    assert len(str(reading / receipt.packet)) > 260
    assert load_reading_record(reading) == (document, receipt)
    assert prepare_material(material, reading) == (document, receipt)
    packet = verify_packet(reading, receipt)
    packet.write_bytes(packet.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="散列"):
        prepare_material(material, reading)


def test_long_intake_preparation_reopens_with_identical_facts_and_proof(tmp_path):
    source = tmp_path / "annual.pdf"
    annual_pdf(source)
    project = long_directory(tmp_path)
    config = project / "workspace.json"
    config.write_text("{}", encoding="utf-8")
    record = register_filing(config, source, metadata(), filing_id="600001-2025FY")
    prepared = prepare_intake(config, record.id, request_id="long-path-test")
    restored, digest, document = load_latest_preparation(config, record.id, request_id="long-path-test")
    assert restored.model_dump(mode="json") == prepared.model_dump(mode="json") and len(digest) == 64
    assert restored.coverage["bound_values"] > 0
    assert document.sha256 == record.source_sha256
    assert register_filing(config, source, metadata(), filing_id="600001-2025FY") == record
    assert prepare_intake(config, record.id, request_id="long-path-test").model_dump(mode="json") == prepared.model_dump(mode="json")


def test_native_path_is_idempotent_and_keeps_parent_segments_equivalent(tmp_path):
    (tmp_path / "child").mkdir()
    source = tmp_path / "original.txt"
    source.write_bytes(b"original")
    native = native_path(tmp_path / "child" / ".." / source.name)
    assert native_path(native) == native
    assert native.read_bytes() == source.read_bytes()


def test_unc_native_path_conversion_preserves_the_share_and_is_idempotent():
    path = native_path(r"\\server\share\financial\report.pdf")
    assert str(path) == r"\\?\UNC\server\share\financial\report.pdf"
    assert native_path(path) == path


def test_long_path_conversion_does_not_allow_registry_path_escape(tmp_path):
    from viewpoint_archive.filing_intake import _path

    project = long_directory(tmp_path)
    with pytest.raises(ValueError, match="越界"):
        _path(project, "../outside.pdf")
