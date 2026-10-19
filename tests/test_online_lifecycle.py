"""The online coordinator must stop before its parser and archive disappear."""
from test_archive import SyntheticProvider

from viewpoint_archive.archive import RunArchive


def test_archive_close_drains_online_workers_before_parser_and_database(tmp_path):
    archive = RunArchive(tmp_path / "archive", SyntheticProvider())
    calls = []

    class Online:
        def close(self, *, wait):
            assert wait is True
            assert archive._closed is False
            with archive._db() as db:
                assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
            calls.append("online")

    class Materials:
        def close(self):
            assert calls == ["online"]
            assert archive._closed is False
            calls.append("materials")

    archive._online_analysis = Online()
    archive._materials = Materials()
    archive.close()
    assert archive._closed is True
    assert calls == ["online", "materials"]
    archive.close()
    assert calls == ["online", "materials"]
