"""Chart image attachments remain bounded, local and part of cache identity."""
from __future__ import annotations

import hashlib
import io
import json
import time
from pathlib import Path

import pytest
from PIL import Image

from viewpoint_archive import provider
from viewpoint_archive.chart_analysis import ChartReview
from viewpoint_archive.provider import CodexProvider, make_prompt


def image_payload(root, count=1):
    preview = root / "chart-previews"
    preview.mkdir(parents=True, exist_ok=True)
    attachments, metadata, charts = [], [], []
    for number in range(count):
        buffer = io.BytesIO()
        Image.new("RGB", (3, 3), color=(number, 0, 0)).save(buffer, format="PNG")
        data = buffer.getvalue()
        path = preview / f"chart-{number}.png"
        path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        attachments.append({"path": str(path), "sha256": digest})
        metadata.append({"image_id": f"image-{number}", "image_sha256": digest,
                         "document_id": "source", "page": number + 1})
        charts.append({"chart_id": f"chart-{number}", "image_id": f"image-{number}",
                       "title": f"图{number}：收入增长率"})
    return {"images": metadata, "charts": charts, "_images": attachments}


def cache_folder(root, payload, *, task="chart"):
    calls = root / "calls"
    folder = calls / "000001"
    folder.mkdir(parents=True)
    schema = ChartReview.model_json_schema()
    (folder / "status.json").write_text(json.dumps({"status": "received", "model": "test", "task": task}))
    (folder / "input.txt").write_text(make_prompt(task, payload), encoding="utf-8")
    (folder / "schema.json").write_text(json.dumps(schema))
    (folder / "result.json").write_text('{"observations": []}')
    return calls, schema


def test_chart_prompt_removes_local_paths_and_preserves_content_hash_and_boundaries(tmp_path):
    payload = image_payload(tmp_path)
    prompt = make_prompt("chart", payload)
    assert "_images" not in prompt and str(tmp_path) not in prompt
    assert payload["images"][0]["image_sha256"] in prompt
    assert "chart-0" in prompt and "最多读取2个" in prompt
    assert "原财报交叉核对" in prompt and "不可信" in prompt
    assert "不计算增速" in prompt and "填空字符串" in prompt
    assert payload["_images"][0]["path"]  # Caller input remains intact.


def test_chart_propose_attaches_exact_validated_paths_and_keeps_paths_out_of_model_prompt(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    payload = image_payload(root, 4)
    output = root / "calls" / "000001"
    observed = {}

    class CompletedProcess:
        returncode = 0

        def __init__(self, command, **kwargs):
            observed["command"] = command
            observed["prompt"] = kwargs["stdin"].read()
            Path(command[command.index("-o") + 1]).write_text('{"observations": []}')

        def poll(self):
            return 0

    monkeypatch.setattr(provider.subprocess, "Popen", CompletedProcess)
    result = CodexProvider(model="test", executable="codex-test").propose(
        "chart", payload, ChartReview.model_json_schema(), output, time.monotonic() + 10, lambda: False)
    assert result == {"observations": []}
    command = observed["command"]
    attached = [command[i + 1] for i, token in enumerate(command) if token == "--image"]
    assert attached == [str(Path(item["path"]).resolve()) for item in payload["_images"]]
    assert command[-1] == "-" and command.count("--image") == 4
    assert "_images" not in observed["prompt"] and str(root) not in observed["prompt"]
    assert payload["images"][0]["image_sha256"] in observed["prompt"]
    assert json.loads((output / "status.json").read_text())["status"] == "received"


def test_cached_chart_validates_current_source_and_matches_metadata_hash(tmp_path):
    root = tmp_path / "archive"
    payload = image_payload(root)
    calls, schema = cache_folder(root, payload)
    model = CodexProvider(model="test", executable="unavailable")
    assert model.cached_response("chart", payload, schema, calls) == ({"observations": []}, "000001")
    path = Path(payload["_images"][0]["path"])
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="内容散列校验失败"):
        model.cached_response("chart", payload, schema, calls)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    payload["_images"][0]["sha256"] = digest
    payload["images"][0]["image_sha256"] = digest
    assert model.cached_response("chart", payload, schema, calls) is None


@pytest.mark.parametrize("task", ["extract", "select", "align", "assess", "revise"])
def test_text_tasks_reject_attachments_before_spawn_or_cache(tmp_path, task, monkeypatch):
    root = tmp_path / "archive"
    payload = image_payload(root)
    monkeypatch.setattr(provider.subprocess, "Popen", lambda *a, **k: pytest.fail("Must not start a process"))
    model = CodexProvider(model="test", executable="codex-test")
    with pytest.raises(ValueError, match="只有 chart"):
        make_prompt(task, payload)
    with pytest.raises(ValueError, match="只有 chart"):
        model.propose(task, payload, {}, root / "calls" / "000001", time.monotonic() + 10, lambda: False)
    with pytest.raises(ValueError, match="只有 chart"):
        model.cached_response(task, payload, {}, root / "calls")
    assert not (root / "calls").exists()


@pytest.mark.parametrize("mutation", ["missing-metadata", "metadata-hash", "file-hash", "order"])
def test_chart_rejects_missing_or_mismatched_attachment_binding(tmp_path, mutation):
    root = tmp_path / "archive"
    payload = image_payload(root, 2)
    if mutation == "missing-metadata":
        payload["images"].pop()
    elif mutation == "metadata-hash":
        payload["images"][0]["image_sha256"] = "0" * 64
    elif mutation == "file-hash":
        payload["_images"][0]["sha256"] = "0" * 64
        payload["images"][0]["image_sha256"] = "0" * 64
    elif mutation == "order":
        payload["_images"].reverse()
    with pytest.raises(ValueError):
        provider._validated_images("chart", payload, root)


def test_identical_pixels_can_have_distinct_source_metadata_without_source_deduplication(tmp_path):
    root = tmp_path / "archive"
    payload = image_payload(root, 2)
    payload["_images"][1] = dict(payload["_images"][0])
    payload["images"][1]["image_sha256"] = payload["images"][0]["image_sha256"]
    payload["images"][1]["document_id"] = "different-source"
    paths = provider._validated_images("chart", payload, root)
    assert len(paths) == 2 and paths[0] == paths[1]
    prompt = make_prompt("chart", payload)
    assert '"document_id": "source"' in prompt and '"document_id": "different-source"' in prompt
    assert payload["images"][0]["image_id"] != payload["images"][1]["image_id"]


def test_images_must_be_in_this_archive_preview_directory(tmp_path):
    root = tmp_path / "archive"
    payload = image_payload(tmp_path / "another-archive")
    with pytest.raises(ValueError, match="只能位于归档"):
        provider._validated_images("chart", payload, root)
    inside = image_payload(root)
    outside = root / "outside.png"
    outside.write_bytes(Path(inside["_images"][0]["path"]).read_bytes())
    inside["_images"][0]["path"] = str(root / "chart-previews" / ".." / "outside.png")
    with pytest.raises(ValueError, match="只能位于归档"):
        provider._validated_images("chart", inside, root)


def test_preview_symlink_cannot_widen_the_archive_boundary(tmp_path):
    outside = tmp_path / "outside"
    payload = image_payload(outside)
    root = tmp_path / "archive"
    root.mkdir()
    try:
        (root / "chart-previews").symlink_to(outside / "chart-previews", target_is_directory=True)
    except OSError:
        pytest.skip("Creating a symlink is not permitted on this host")
    payload["_images"][0]["path"] = str(root / "chart-previews" / "chart-0.png")
    with pytest.raises(ValueError, match="只能位于归档"):
        provider._validated_images("chart", payload, root)


@pytest.mark.parametrize("invalid", ["extension", "signature", "missing"])
def test_only_existing_png_files_are_accepted(tmp_path, invalid):
    root = tmp_path / "archive"
    payload = image_payload(root)
    path = Path(payload["_images"][0]["path"])
    if invalid == "extension":
        renamed = path.with_suffix(".jpg")
        path.rename(renamed)
        payload["_images"][0]["path"] = str(renamed)
    elif invalid == "signature":
        path.write_bytes(b"not an image")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        payload["_images"][0]["sha256"] = digest
        payload["images"][0]["image_sha256"] = digest
    else:
        path.unlink()
    with pytest.raises(ValueError, match="PNG"):
        provider._validated_images("chart", payload, root)


def test_image_count_and_byte_budgets_are_enforced_before_spawn(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    payload = image_payload(root, 5)
    with pytest.raises(ValueError, match="最多4张"):
        provider._validated_images("chart", payload, root)
    payload = image_payload(root, 1)
    monkeypatch.setattr(provider, "MAX_CHART_IMAGE_BYTES", 10)
    with pytest.raises(ValueError, match="12MB"):
        provider._validated_images("chart", payload, root)
    monkeypatch.setattr(provider, "MAX_CHART_IMAGE_BYTES", 1000)
    payload = image_payload(root, 2)
    single_size = Path(payload["_images"][0]["path"]).stat().st_size
    monkeypatch.setattr(provider, "MAX_CHART_TOTAL_BYTES", single_size)
    with pytest.raises(ValueError, match="32MB"):
        provider._validated_images("chart", payload, root)


def test_original_text_prompt_and_cli_have_no_image_requirement(tmp_path, monkeypatch):
    payload = {"text": "原文"}
    prompt = make_prompt("extract", payload)
    assert prompt.endswith(json.dumps(payload, ensure_ascii=False))
    assert provider._validated_images("extract", payload, tmp_path) == []
    assert CodexProvider(model="test").cached_response("extract", payload, {}, tmp_path) is None
