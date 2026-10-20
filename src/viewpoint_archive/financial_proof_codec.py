"""Lossless storage for repeated relative-column source proofs.

Only JSON persistence is compressed. Consumers validate the complete restored
source proof as before; this envelope never substitutes for original evidence.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import zlib
from functools import lru_cache

CODEC = "relative-proof-zlib-v1"
MAX_PROOF_BYTES = 16 * 1024 * 1024
MAX_CACHED_PROOF_BYTES = 256 * 1024
_KEYS = {"storage_codec", "sha256", "uncompressed_bytes", "data"}


def _compress(raw: bytes):
    payload = zlib.compress(raw)
    return base64.b64encode(payload).decode("ascii"), hashlib.sha256(raw).hexdigest()


# At most 6MiB of source bytes plus their compressed strings; no mutable proof
# dictionaries are cached or shared between separate results.
_compressed = lru_cache(maxsize=24)(_compress)


def encode_relative_proof(proof):
    if proof is None:
        return None
    raw = json.dumps(proof, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    if len(raw) > MAX_PROOF_BYTES:
        # Keep unusually large proofs whole instead of dropping their sources.
        return proof
    data, digest = _compressed(raw) if len(raw) <= MAX_CACHED_PROOF_BYTES else _compress(raw)
    if len(data) + 180 >= len(raw):
        return proof
    return {"storage_codec": CODEC, "sha256": digest, "uncompressed_bytes": len(raw), "data": data}


def decode_relative_proof(proof):
    if not isinstance(proof, dict) or "storage_codec" not in proof:
        return proof
    if set(proof) != _KEYS or proof.get("storage_codec") != CODEC:
        raise ValueError("财务原格证明存储格式不受支持")
    size, encoded, digest = proof["uncompressed_bytes"], proof["data"], proof["sha256"]
    if (type(size) is not int or not 0 < size <= MAX_PROOF_BYTES or not isinstance(encoded, str)
            or len(encoded) > 4 * ((MAX_PROOF_BYTES + 2) // 3)
            or not isinstance(digest, str) or len(digest) != 64):
        raise ValueError("财务原格证明长度或校验值不完整")
    try:
        payload = base64.b64decode(encoded, validate=True)
        if len(payload) > MAX_PROOF_BYTES:
            raise ValueError("财务原格证明压缩长度超限")
        stream = zlib.decompressobj()
        raw = stream.decompress(payload, size + 1)
        if (len(raw) != size or not stream.eof or stream.unconsumed_tail or stream.unused_data
                or hashlib.sha256(raw).hexdigest() != digest):
            raise ValueError("财务原格证明被改动、截断或展开长度不一致")
        restored = json.loads(raw)
    except (binascii.Error, zlib.error, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("财务原格证明压缩内容无法完整读取") from error
    if not isinstance(restored, dict) or "storage_codec" in restored:
        raise ValueError("财务原格证明展开后不是完整原文证明")
    return restored
