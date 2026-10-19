"""Keep the single archive service stable across presentation-script reruns."""
from __future__ import annotations

import os
from pathlib import Path

import streamlit as st

from .archive import RunArchive
from .sources import OfficialCatalog


@st.cache_resource
def _archive_resource(root: str, project: str) -> RunArchive:
    project_root = Path(project)
    manifest = project_root / "data" / "sample_manifest.json"
    catalog = None
    if manifest.is_file():
        try:
            catalog = OfficialCatalog(manifest)
        except (OSError, ValueError):
            pass
    financial_config = Path(os.environ.get("VIEWPOINT_FINANCIAL_CONFIG") or project_root / "financial-workspace.json")
    return RunArchive(Path(root), catalog=catalog,
        financial_config=financial_config if financial_config.is_file() else None)


def get_local_archive(root: str, project: str) -> RunArchive:
    return _archive_resource(str(Path(root).resolve()), str(Path(project).resolve()))
