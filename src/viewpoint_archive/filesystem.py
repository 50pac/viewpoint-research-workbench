"""Native filesystem paths; logical paths and containment checks stay with callers."""

import os
from pathlib import Path


def native_path(path: Path) -> Path:
    path = Path(path)
    if os.name != "nt":
        return path
    value = str(path)
    if value.startswith("\\\\?\\"):
        return path
    value = os.path.abspath(path)
    return Path("\\\\?\\UNC\\" + value[2:] if value.startswith("\\\\") else "\\\\?\\" + value)
