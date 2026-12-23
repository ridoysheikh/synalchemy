from __future__ import annotations

import uuid
from collections.abc import Iterable
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from typer.testing import CliRunner

from synalchemy.config import to_async_url

MODELS = """
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from synalchemy import DBNameMixin

class Base(DBNameMixin, DeclarativeBase):
    pass

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    {extra}

class Event(Base):
    __tablename__ = "events"
    __db_name__ = "analytics"
    id: Mapped[int] = mapped_column(primary_key=True)
"""


def write_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra_toml: str = ""
) -> tuple[Path, str]:
    """A models module and config file in ``tmp_path``, made the current folder."""
    module = f"cli_models_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{module}.py").write_text(MODELS.format(extra=""))
    (tmp_path / "synalchemy.toml").write_text(
        f"""
models = ["{module}"]
metadata = "{module}:Base.metadata"
[databases]
default = "sqlite:///main.db"
analytics = "sqlite:///analytics.db"
{extra_toml}"""
    )
    monkeypatch.chdir(tmp_path)
    for var in ("SYNALCHEMY_CONFIG", "DATABASE_URL"):
        monkeypatch.delenv(var, raising=False)
    return tmp_path, module


def invoke(cli, *args: str) -> str:
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.output
    return result.output


async def drop_databases(server: URL, names: Iterable[str]) -> None:
    server = make_url(to_async_url(server.render_as_string(hide_password=False)))
    backend = server.get_backend_name()
    admin_db = {"postgresql": "postgres", "mssql": "master"}.get(backend)
    force = " WITH (FORCE)" if backend == "postgresql" else ""
    # set(database=None) keeps the URL's own database
    admin = create_async_engine(server.set(database=admin_db), isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        for name in names:
            quoted = conn.dialect.identifier_preparer.quote(name)
            await conn.execute(sa.text(f"DROP DATABASE IF EXISTS {quoted}{force}"))
    await admin.dispose()
