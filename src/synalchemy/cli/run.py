"""``synalchemy run``: run SQL by hand."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from synalchemy.cli._common import (
    ConfigOption,
    handle_errors,
    load_app,
    run,
    run_scripts,
    select_databases,
)
from synalchemy.config import DEFAULT_DB
from synalchemy.exceptions import ConfigError
from synalchemy.scripts import Script, load_script


@handle_errors
def run_command(
    sql: Annotated[str | None, typer.Option("--sql", "-s", help="SQL to run.")] = None,
    file: Annotated[Path | None, typer.Option("--file", "-d", help="A .sql file to run.")] = None,
    db: Annotated[
        list[str] | None,
        typer.Option("--db", help=f"Database name; repeat for several. Default: {DEFAULT_DB}."),
    ] = None,
    config: ConfigOption = None,
) -> None:
    """Run SQL (-s) or one .sql file (-d)."""
    if (sql is None) == (file is None):
        raise ConfigError("Pass exactly one of -s and -d.")
    script = Script("SQL", sql) if sql is not None else load_script(file, str(file))
    app = load_app(config)
    names = select_databases(app, db or [DEFAULT_DB])
    run(app, run_scripts(app, {name: [script] for name in names}))
