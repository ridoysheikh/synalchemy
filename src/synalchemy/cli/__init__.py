"""Command-line entry points: ``migrations``, ``migrate`` and ``synalchemy``."""

from __future__ import annotations

import typer

from synalchemy import __version__
from synalchemy.cli.check import check_command
from synalchemy.cli.migrate import migrate_app
from synalchemy.cli.migrations import migrations_app
from synalchemy.cli.run import run_command

app = typer.Typer(
    name="synalchemy",
    help="SynAlchemy: async multi-database migrations and checks for SQLAlchemy.",
    no_args_is_help=True,
    add_completion=False,
)
app.add_typer(migrations_app, name="migrations")
app.add_typer(migrate_app, name="migrate")
app.command("check")(check_command)
app.command("run")(run_command)


@app.command()
def version() -> None:
    """Print the installed version."""
    typer.echo(__version__)


__all__ = ["app", "migrate_app", "migrations_app"]
