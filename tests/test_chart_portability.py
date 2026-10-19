"""Relocated chart archives resolve local content without rewriting history."""
from __future__ import annotations

import copy
import hashlib
from types import SimpleNamespace

import pytest

from viewpoint_archive.chart_analysis import resolve_chart_image, verify_chart_sources

_DATA = b"immutable chart fixture"
_HASH = hashlib.sha256(_DATA).hexdigest()


def local_image(root, recorded=None, *, name=None):
    preview = root / "chart-previews"
    preview.mkdir(parents=True, exist_ok=True)
    path = preview / (name or f"{_HASH}.png")
    path.write_bytes(_DATA)
    return path, {"image_path": str(path) if recorded is None else recorded, "image_sha256": _HASH,
                  "document_id": "report", "pdf_sha256": "a" * 64, "page": 1}


def test_moved_archive_replays_after_old_image_is_unavailable_without_mutating_snapshot(tmp_path):
    old_path, image = local_image(tmp_path / "old-archive")
    new_root = tmp_path / "new-archive"
    new_path, _ = local_image(new_root)
    before = copy.deepcopy(image)
    old_path.unlink()
    review = {"images": [image], "observations": [{"source": copy.deepcopy(image)}]}
    snapshot_before = copy.deepcopy(review)
    assert not old_path.exists()
    assert resolve_chart_image(new_root, image) == new_path
    verify_chart_sources(new_root, review, {"report": SimpleNamespace(sha256="a" * 64, pages=[None])})
    assert image == before and review == snapshot_before


@pytest.mark.parametrize("recorded", [f"Z:\\old-machine\\archive\\chart-previews\\{_HASH}.png",
    f"/unavailable/old-machine/archive/chart-previews/{_HASH}.png",
    f"Z:/old-machine/archive/chart-previews/{_HASH}.png"])
def test_windows_and_posix_historical_paths_use_only_current_local_content(tmp_path, recorded):
    root = tmp_path / "current"
    path, image = local_image(root, recorded)
    assert resolve_chart_image(root, image) == path


@pytest.mark.parametrize("recorded", [f"chart-previews/{_HASH}.png", f"chart-previews\\{_HASH}.png"])
def test_current_archive_relative_paths_use_the_archive_instead_of_process_directory(tmp_path, recorded):
    root = tmp_path / "current"
    path, image = local_image(root, recorded)
    assert resolve_chart_image(root, image) == path


def test_original_within_archive_non_hash_fixture_stays_compatible(tmp_path):
    path, image = local_image(tmp_path, name="page.png")
    assert resolve_chart_image(tmp_path, image) == path


@pytest.mark.parametrize("recorded", ["/outside/outside.png", f"/outside/not-chart-previews/{_HASH}.png",
    "/old/chart-previews/different.png", f"../chart-previews/{_HASH}.png",
    f"Z:\\old\\..\\chart-previews\\{_HASH}.png", ""])
def test_arbitrary_external_paths_or_traversal_do_not_gain_permission_from_existing_local_hash(tmp_path, recorded):
    _, image = local_image(tmp_path, recorded)
    with pytest.raises(ValueError):
        resolve_chart_image(tmp_path, image)


def test_local_content_tampering_is_rejected_even_if_old_original_remains_valid(tmp_path):
    old_path, image = local_image(tmp_path / "old")
    new_root = tmp_path / "new"
    new_path, _ = local_image(new_root)
    new_path.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="改变"):
        resolve_chart_image(new_root, image)
    assert old_path.read_bytes() == _DATA


def test_missing_local_content_never_falls_back_to_old_original_file(tmp_path):
    old_path, image = local_image(tmp_path / "old")
    with pytest.raises(FileNotFoundError, match="当前归档缺少"):
        resolve_chart_image(tmp_path / "new", image)
    assert old_path.is_file()


@pytest.mark.parametrize("link_directory", [False, True])
def test_local_symlinks_cannot_widen_archive_boundary(tmp_path, link_directory):
    root = tmp_path / "archive"
    root.mkdir()
    outside = tmp_path / "outside"
    external, _ = local_image(outside)
    metadata = {"image_path": f"Z:/history/chart-previews/{_HASH}.png", "image_sha256": _HASH}
    try:
        if link_directory:
            (root / "chart-previews").symlink_to(external.parent, target_is_directory=True)
        else:
            (root / "chart-previews").mkdir()
            (root / "chart-previews" / f"{_HASH}.png").symlink_to(external)
    except OSError:
        pytest.skip("Creating symlinks is not permitted on this Windows host")
    with pytest.raises(ValueError, match="链接跳出"):
        resolve_chart_image(root, metadata)


@pytest.mark.parametrize("digest", ["", "abc", "z" * 64, "a" * 63, None])
def test_invalid_content_address_is_rejected_before_resolving_any_path(tmp_path, digest):
    with pytest.raises(ValueError, match="散列格式"):
        resolve_chart_image(tmp_path, {"image_sha256": digest, "image_path": "outside.png"})
