"""Build a source-only handoff without model logs, documents or account data."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    dependencies = []
    for line in (root / "requirements.lock").read_text(encoding="utf-8").splitlines():
        if "==" not in line or line.startswith("#"):
            continue
        name, version = line.split("==", 1)
        metadata = importlib.metadata.metadata(name)
        classifiers = [c for c in metadata.get_all("Classifier", []) if c.startswith("License ::")]
        distribution = importlib.metadata.distribution(name)
        license_files = [str(f) for f in distribution.files or [] if "license" in str(f).lower()
                         and ".dist-info/" in str(f)]
        dependencies.append({"name": name, "version": version,
            "source": f"https://pypi.org/project/{name}/{version}/",
            "license": metadata.get("License-Expression") or metadata.get("License") or
                       "; ".join(classifiers) or "UNKNOWN",
            "installed_license_files": license_files,
            "project_urls": metadata.get_all("Project-URL", []),
            "usage": "Python dependency; exact installation set is requirements.lock"})
    (root / "docs" / "dependencies.json").write_text(
        json.dumps(dependencies, ensure_ascii=False, indent=2), encoding="utf-8")
    files = [root / name for name in ("README.md", "Start.ps1", "pyproject.toml", "requirements.lock", "financial-workspace.json",
             ".gitignore", "app.py", "data/sample_manifest.json", "data/pairing_checks.json")]
    for folder, suffix in (("src", ".py"), ("tests", ".py"), ("scripts", ".py"), ("docs", ".md"),
                           ("docs", ".json")):
        files.extend(sorted((root / folder).rglob(f"*{suffix}")))
    files.extend(root / name for name in (".audit/implementation-review.md", ".audit/viewpoint-mvp.tsv"))
    files.extend(root / ".audit" / "pairing-review" / name for name in
                 ("decision.md", "source-audit.md", "integration-audit.md", "after-review.md"))
    files.extend(root / ".audit" / "pairing-review-round2" / name for name in
                 ("decision.md", "design-judge.md", "source-targets.md", "source-targets.json",
                  "integration-audit.md", "after-review.md", "after-review.json",
                  "program-audit.md", "program-audit.json", "run-config-final.json"))
    output = root / "outputs"
    output.mkdir(exist_ok=True)
    package = output / "viewpoint-archive-source.zip"
    manifest = {"created_at": datetime.now(timezone.utc).isoformat(), "files": []}
    with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            content = path.read_bytes()
            archive.writestr(relative, content)
            manifest["files"].append({"path": relative, "sha256": hashlib.sha256(content).hexdigest()})
    manifest["zip_sha256"] = hashlib.sha256(package.read_bytes()).hexdigest()
    (output / "source-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Packaged {len(manifest['files'])} files: {package}")


if __name__ == "__main__":
    main()
