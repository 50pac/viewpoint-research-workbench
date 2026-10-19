import importlib.util
import json
import sqlite3
import zipfile
from pathlib import Path


def load_script(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_repack_regenerates_manifest_without_self_reference(tmp_path, monkeypatch):
    package = load_script("package_handoff")
    verifier = load_script("verify_handoff")
    monkeypatch.setattr(package, "ROOT", tmp_path)
    (tmp_path / "交接").mkdir()
    (tmp_path / "交接/文件清单.json").write_text('{"old":true}', encoding="utf8")
    (tmp_path / "app.py").write_text('print("handoff")', encoding="utf8")
    data = tmp_path / "data"
    data.mkdir()
    with sqlite3.connect(data / "archive.sqlite3") as db:
        db.execute("create table runs (id text, status text)")
        db.execute("insert into runs values ('frozen', 'completed')")
    output = tmp_path / "outputs/观点变迁档案_完整开发交接_test.zip"
    result = package.build(output, tmp_path / "tmp/staged", [])
    assert result["zip_crc"] == "passed"
    assert result["sqlite_backups"] == 1
    with zipfile.ZipFile(output) as archive:
        archive.extractall(tmp_path / "moved")
    project = tmp_path / "moved/观点变迁档案"
    assert verifier.verify_files(project)["hashes"] == "passed"
    manifest = json.loads((project / package.MANIFEST).read_text(encoding="utf8"))
    assert package.MANIFEST not in {item["path"] for item in manifest["files"]}
    with sqlite3.connect(project / "data/archive.sqlite3") as db:
        assert db.execute("select * from runs").fetchall() == [("frozen", "completed")]
