"""The doctor command must leave even unusable indexes untouched."""

import json
import sqlite3
from contextlib import closing

import pytest

from litecodegraph import __version__, cli, core


@pytest.fixture
def index(tmp_path):
    root = tmp_path / "demo"
    root.mkdir()
    (root / "demo.py").write_text("def a(): pass\ndef b(): a()\n")
    db = tmp_path / "demo.db"
    core.index_project(str(root), str(db))
    return db


def test_healthy(index, monkeypatch, capsys):
    before = index.read_bytes()
    argv = ["codegraph", "doctor", "--db", str(index)]
    monkeypatch.setattr("sys.argv", argv)
    cli.main()
    text = capsys.readouterr().out
    assert "Status: ok" in text and str(index) in text
    monkeypatch.setattr("sys.argv", argv + ["--json"])
    cli.main()
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "ok" and report["error"] is None
    assert report["versions"]["litecodegraph"] == __version__
    assert report["versions"]["tree-sitter-python"]
    assert report["schema_version"] == "current"
    assert report["id_version"] == core.ID_VERSION
    assert report["resolver_version"] == core.RESOLVER_VERSION
    assert report["project_root"] == str(index.parent / "demo")
    assert report["index_complete"] is True and report["index_failed"] == []
    assert report["foreign_key_violations"] == 0
    assert report["counts"]["files"] == 1
    assert report["counts"]["symbols"] == 2
    assert report["counts"]["edges"] == sum(report["edges_by_kind"].values()) > 0
    assert index.read_bytes() == before


@pytest.mark.parametrize("status", ["missing", "unreadable", "broken", "outdated", "incomplete"])
def test_unhealthy(index, status, monkeypatch, capsys):
    if status == "missing":
        index.unlink()
    elif status == "unreadable":
        index.write_bytes(b"not a database")
    else:
        with closing(sqlite3.connect(index)) as conn:
            conn.execute("PRAGMA foreign_keys = OFF")
            if status == "broken":
                conn.execute("DELETE FROM files")
            elif status == "outdated":
                conn.execute("UPDATE meta SET value='old' WHERE key='resolver_version'")
            else:
                conn.execute("UPDATE meta SET value='0' WHERE key='index_complete'")
            conn.commit()
    before = index.read_bytes() if index.exists() else None
    monkeypatch.setattr("sys.argv", ["codegraph", "doctor", "--db", str(index), "--json"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == status and report["error"]
    if status == "broken":
        assert report["foreign_key_violations"] > 0
    if before is None:
        assert not index.exists()
    else:
        assert index.read_bytes() == before


@pytest.mark.parametrize("sql", [
    "UPDATE meta SET value=x'41' WHERE key='project_root'",
    "UPDATE meta SET value=x'41' WHERE key='id_version'",
    "UPDATE edges SET kind=x'41'",
    "DELETE FROM meta WHERE key='project_root'",
    "UPDATE meta SET value=NULL WHERE key='project_root'",
    "DELETE FROM meta WHERE key='index_complete'",
    "DELETE FROM meta WHERE key='index_failed'",
    "UPDATE meta SET value='invalid' WHERE key='index_failed'",
    """UPDATE meta SET value='["failed.py"]' WHERE key='index_failed'""",
])
def test_unverifiable_metadata(index, sql, monkeypatch, capsys):
    with closing(sqlite3.connect(index)) as conn:
        conn.execute(sql)
        conn.commit()
    before = index.read_bytes()
    argv = ["codegraph", "doctor", "--db", str(index)]
    for options in ([], ["--json"]):
        monkeypatch.setattr("sys.argv", argv + options)
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1
        output = capsys.readouterr().out
        if options:
            report = json.loads(output)
            assert report["status"] == "unreadable"
            if "index_" in sql:
                assert report["index_complete"] is None
                assert report["index_failed"] != []
        else:
            assert "Status: unreadable" in output
    assert index.read_bytes() == before


def test_corrupt_page(index):
    with closing(sqlite3.connect(index)) as conn:
        size = conn.execute("PRAGMA page_size").fetchone()[0]
        page = conn.execute("SELECT rootpage FROM sqlite_master WHERE name='files'").fetchone()[0]
    data = bytearray(index.read_bytes())
    data[(page - 1) * size] = 0
    index.write_bytes(data)
    assert core.diagnose_index(str(index))["status"] == "broken"
    assert index.read_bytes() == data
