from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from synalchemy.cli import app, migrate_app, migrations_app

from .helpers import invoke, write_project

CREATE = "CREATE TABLE IF NOT EXISTS log (line TEXT);\n"


def note(line: str) -> str:
    return f"{CREATE}INSERT INTO log VALUES ('{line}');\n"


def lines(database: Path) -> list[str]:
    with sqlite3.connect(database) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'log'").fetchone():
            return []
        return [row[0] for row in conn.execute("SELECT line FROM log ORDER BY rowid")]


def failure(cli, *args: str) -> str:
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code != 0, result.output
    return result.output


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root, _ = write_project(tmp_path, monkeypatch)
    return root


@pytest.fixture
def hooked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root, _ = write_project(tmp_path, monkeypatch)
    config = root / "synalchemy.toml"
    text = (
        config.read_text().replace('default = "sqlite:///main.db"\n', "")
        + '[databases.default]\nurl = "sqlite:///main.db"\nafter_migrate = "own.sql"\n'
    )
    config.write_text(f'after_migrate = ["shared.sql"]\n{text}')
    (root / "shared.sql").write_text(note("shared"))
    (root / "own.sql").write_text(note("own"))
    invoke(migrations_app, "make", "initial")
    return root


def test_run_text_and_file(project: Path) -> None:
    out = invoke(app, "run", "-s", note("a") + note("b"))
    assert "default: ran SQL" in out
    (project / "more.sql").write_text(note("c"))
    assert "default: ran more.sql" in invoke(app, "run", "-d", "more.sql")
    assert lines(project / "main.db") == ["a", "b", "c"]
    assert not (project / "analytics.db").exists()


def test_run_picks_databases(project: Path) -> None:
    invoke(app, "run", "-s", note("x"), "--db", "analytics", "--db", "default")
    assert lines(project / "analytics.db") == ["x"]
    assert lines(project / "main.db") == ["x"]


def test_run_keeps_an_open_transaction(project: Path) -> None:
    invoke(app, "run", "-s", f"BEGIN;\n{note('kept')}")
    assert lines(project / "main.db") == ["kept"]


def test_run_errors(project: Path) -> None:
    assert "exactly one of -s and -d" in failure(app, "run")
    assert "exactly one of -s and -d" in failure(app, "run", "-s", "SELECT 1", "-d", "a.sql")
    assert "not found" in failure(app, "run", "-d", "missing.sql")
    (project / "a.txt").write_text("SELECT 1")
    assert ".sql file" in failure(app, "run", "-d", "a.txt")
    out = failure(app, "run", "-s", "SELECT 1; SELECT * FROM nowhere;")
    assert "Error: default: SQL failed" in out and "nowhere" in out


def test_after_migrate_runs_shared_then_own(hooked: Path) -> None:
    out = invoke(migrate_app)
    assert "ran shared.sql" in out and "ran own.sql" in out
    assert lines(hooked / "main.db") == ["shared", "own"]
    assert lines(hooked / "analytics.db") == ["shared"]

    invoke(migrate_app, "--db", "default")  # nothing pending
    assert lines(hooked / "main.db") == ["shared", "own"] * 2


def test_after_migrate_only_at_head(hooked: Path) -> None:
    assert "ran" not in invoke(migrate_app, "up", "--sql")
    assert lines(hooked / "main.db") == []
    invoke(migrate_app)
    assert "ran" not in invoke(migrate_app, "down", "--db", "default")
    assert "ran" not in invoke(migrate_app, "to", "base", "--db", "default")
    assert "ran own.sql" in invoke(migrate_app, "to", "head", "--db", "default")


def test_missing_script_stops_before_migrating(hooked: Path) -> None:
    (hooked / "own.sql").unlink()
    assert "not found" in failure(migrate_app)
    (hooked / "own.sql").write_text(note("own"))
    assert "1 pending" in invoke(migrate_app, "status", "--db", "default")


def test_failing_script_keeps_migrations(hooked: Path) -> None:
    (hooked / "own.sql").write_text("SELECT * FROM nowhere;")
    assert "own.sql failed" in failure(migrate_app)
    assert "up to date" in invoke(migrate_app, "status", "--db", "default")


def test_down_ignores_scripts(hooked: Path) -> None:
    invoke(migrate_app)
    (hooked / "own.sql").unlink()
    assert "down" in invoke(migrate_app, "down", "--db", "default")
