"""Running ``.sql`` scripts."""

from __future__ import annotations

import inspect
import re
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from synalchemy.exceptions import ScriptError

# `/*! ... */` is left alone: MySQL and MariaDB execute it
_COMMENTS = re.compile(r"--[^\n]*|/\*(?!M?!).*?\*/", re.DOTALL)


@dataclass(frozen=True)
class Script:
    label: str
    sql: str


def load_script(path: Path, label: str) -> Script:
    if path.suffix.lower() != ".sql":
        raise ScriptError(f"{label}: expected a .sql file.")
    if not path.is_file():
        raise ScriptError(f"Script not found: {path}")
    try:
        return Script(label, path.read_text("utf-8-sig"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ScriptError(f"Can't read {path}: {exc}") from exc


async def _maybe(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


async def execute(conn: AsyncConnection, sql: str) -> None:
    """Send ``sql`` to the driver as written and commit it.

    SQLAlchemy would prepare it, which allows one statement only, and splitting it
    here would break ``$$`` function bodies.
    """
    if not _COMMENTS.sub("", sql).strip():
        return  # most drivers reject an empty statement
    driver = (await conn.get_raw_connection()).driver_connection
    assert driver is not None
    name = conn.dialect.driver
    try:
        if name == "asyncpg":
            await driver.execute(sql)
            if driver.is_in_transaction():  # the script's own BEGIN
                await driver.execute("COMMIT")
            return
        if name == "aiosqlite":
            await driver.executescript(sql)
        else:
            cursor = await _maybe(driver.cursor())
            await _maybe(cursor.execute(sql))
            # an error in a later statement only shows when its result is read
            while conn.dialect.name != "oracle" and await _maybe(cursor.nextset()):
                pass
            if conn.dialect.name == "mssql":
                # BEGIN TRANSACTION nests inside the driver's, so one commit isn't enough
                await _maybe(cursor.execute("WHILE @@TRANCOUNT > 0 COMMIT"))
            await _maybe(cursor.close())
        await driver.commit()
    except BaseException:
        with suppress(Exception):
            await (driver.execute("ROLLBACK") if name == "asyncpg" else driver.rollback())
        raise
