"""Compact persistence must preserve, and never bypass, original source proofs."""

import base64
import copy
import hashlib
import json
import zlib

import pytest
from test_financial_dimensions_quarter import quarter_pdf

from viewpoint_archive.financial_dimensions import DimensionValue, analyze_dimension_evidence
from viewpoint_archive.financial_proof_codec import (
    CODEC,
    MAX_PROOF_BYTES,
    decode_relative_proof,
    encode_relative_proof,
)


def _envelope(raw):
    return {"storage_codec": CODEC, "sha256": hashlib.sha256(raw).hexdigest(),
            "uncompressed_bytes": len(raw), "data": base64.b64encode(zlib.compress(raw)).decode("ascii")}


def test_json_roundtrip_restores_full_values_and_summary_anchors_without_shared_mutation(tmp_path):
    report = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf"), "600001-2025Q1")
    for value in report.values:
        encoded = value.model_dump(mode="json")
        assert encoded["relative_proof"]["storage_codec"] == CODEC
        restored = DimensionValue.model_validate(encoded)
        assert restored == value and restored.relative_proof == value.relative_proof
        assert DimensionValue.model_validate_json(value.model_dump_json()) == value
    value = report.values[0]
    first = DimensionValue.model_validate_json(value.model_dump_json())
    second = DimensionValue.model_validate_json(value.model_dump_json())
    first.relative_proof["currency_basis"] = "changed"
    assert second.relative_proof == value.relative_proof


def test_old_inline_proof_and_missing_proof_remain_supported(tmp_path):
    value = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf"), "600001-2025Q1").values[0]
    assert DimensionValue.model_validate(value.model_dump(mode="python")) == value
    assert decode_relative_proof(None) is None and encode_relative_proof(None) is None
    tiny = {"version": "legacy"}
    assert encode_relative_proof(tiny) == tiny and decode_relative_proof(tiny) == tiny


@pytest.mark.parametrize("change", ["codec", "checksum", "length", "base64", "truncated", "trailing", "extra"])
def test_corrupt_storage_envelopes_are_rejected(change):
    proof = {"version": "test", "original": "原格" * 2000}
    encoded = encode_relative_proof(proof)
    if change == "codec":
        encoded["storage_codec"] = "unknown"
    elif change == "checksum":
        encoded["sha256"] = "0" * 64
    elif change == "length":
        encoded["uncompressed_bytes"] -= 1
    elif change == "base64":
        encoded["data"] = "!!!"
    elif change == "truncated":
        encoded["data"] = base64.b64encode(base64.b64decode(encoded["data"])[:-1]).decode("ascii")
    elif change == "trailing":
        encoded["data"] = base64.b64encode(base64.b64decode(encoded["data"]) + zlib.compress(b"{}")).decode("ascii")
    else:
        encoded["extra"] = "cannot be ignored"
    with pytest.raises(ValueError, match="财务原格证明"):
        decode_relative_proof(encoded)


def test_expansion_is_bounded_even_when_attacker_lies_about_original_length():
    encoded = _envelope(b"x" * (MAX_PROOF_BYTES + 1))
    encoded["uncompressed_bytes"] = 8
    with pytest.raises(ValueError, match="展开长度"):
        decode_relative_proof(encoded)
    encoded["uncompressed_bytes"] = MAX_PROOF_BYTES + 1
    with pytest.raises(ValueError, match="长度"):
        decode_relative_proof(encoded)


def test_validly_encoded_modified_source_still_fails_original_evidence_validation(tmp_path):
    value = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf"), "600001-2025Q1").values[0]
    raw = value.model_dump(mode="json")
    altered = copy.deepcopy(value.relative_proof)
    altered["dated_table"]["regions"][0]["exact_text"] = "2024年1-3月"
    raw["relative_proof"] = encode_relative_proof(altered)
    with pytest.raises(ValueError, match="原文、坐标或原件身份"):
        DimensionValue.model_validate(raw)


def test_compact_json_does_not_discard_any_source_fields(tmp_path):
    value = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf"), "600001-2025Q1").values[0]
    inline = value.model_dump(mode="python")
    compact = value.model_dump(mode="json")
    assert decode_relative_proof(compact["relative_proof"]) == inline["relative_proof"]
    raw_bytes = json.dumps(inline["relative_proof"], ensure_ascii=False).encode("utf-8")
    stored_bytes = json.dumps(compact["relative_proof"], ensure_ascii=False).encode("utf-8")
    assert len(stored_bytes) < len(raw_bytes) // 3


def test_summary_cannot_recursively_expand_more_summary_anchor_proofs(tmp_path):
    report = analyze_dimension_evidence(quarter_pdf(tmp_path / "quarter.pdf"), "600001-2025Q1")
    summary = next(value for value in report.values if value.metric == "parent_profit_ex_nonrecurring")
    raw = summary.model_dump(mode="python")
    # A self-containing summary would recurse forever if anchor validation ran
    # before the strict native-statement proof-version check.
    raw["relative_proof"]["anchors"] = [raw] * 6
    with pytest.raises(ValueError, match="不能嵌套摘要"):
        DimensionValue.model_validate(raw)
