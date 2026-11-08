"""``synalchemy check``: look for common mistakes in models, source files and databases."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Annotated

import typer

from synalchemy.checks.models import Finding, check_models
from synalchemy.checks.rules import CHECKS, GROUPS
from synalchemy.checks.source import scan_paths
from synalchemy.cli._common import (
    ConfigOption,
    DbOption,
    handle_errors,
    load_app,
    run,
    select_databases,
)
from synalchemy.core import SynAlchemy


def _default_paths(app: SynAlchemy) -> list[Path]:
    """``[checks] paths``, else the top-level packages of the ``models`` modules."""
    root = app.config.root
    if app.config.checks.paths:
        return [root / raw for raw in app.config.checks.paths]  # an absolute path stays as is
    paths: list[Path] = []
    for module in app.config.models:
        spec = importlib.util.find_spec(module.split(".")[0])
        if spec is None:
            continue
        if spec.submodule_search_locations:
            paths.extend(Path(p) for p in spec.submodule_search_locations)
        elif spec.origin and spec.origin.endswith(".py"):
            paths.append(Path(spec.origin))
    return list(dict.fromkeys(paths))


def _print_list() -> None:
    for check in CHECKS.values():
        typer.echo(f"{check.code}  {check.name:<28} {check.severity:<8} {check.summary}")
    typer.echo("")
    for group, codes in GROUPS.items():
        typer.echo(f"group {group!r}: {', '.join(sorted(codes))}")


def check(
    paths: Annotated[
        list[Path] | None,
        typer.Argument(
            help="Files or folders to scan for SQL built by formatting. "
            "Default: [checks] paths, else the packages of `models`."
        ),
    ] = None,
    db: DbOption = None,
    live: Annotated[
        bool,
        typer.Option("--live", help="Also connect and check row level security (PostgreSQL)."),
    ] = False,
    show_info: Annotated[
        bool, typer.Option("--info", help="Also show info-level findings.")
    ] = False,
    list_checks: Annotated[bool, typer.Option("--list", help="List every check and exit.")] = False,
    config: ConfigOption = None,
) -> None:
    """Check models (and sources, and with --live databases) for common mistakes.

    Exits 1 when a warning is found. Silence a check with `[checks] ignore`, a model's
    `__checking_rules__ = {"ignore": [...]}`, or `# synalchemy: ignore[SYN130]` on a line.
    """
    if list_checks:
        _print_list()
        return
    app = load_app(config)
    names = select_databases(app, db)
    findings: list[Finding] = check_models(app, names)
    scan = paths or _default_paths(app)
    if scan:
        findings += [
            f
            for f in scan_paths(scan, app.config.root, exclude=[app.config.migrations_path])
            if f.code not in app.config.checks.ignored
        ]
    if live:
        from synalchemy.checks.live import check_live

        findings += run(app, check_live(app, names))

    shown = [f for f in findings if show_info or f.severity == "warning"]
    for finding in shown:
        color = typer.colors.YELLOW if finding.severity == "warning" else None
        typer.secho(str(finding), fg=color)
    warnings = sum(f.severity == "warning" for f in findings)
    infos = len(findings) - warnings
    hidden = "" if show_info or not infos else f" (and {infos} info; see --info)"
    if warnings:
        typer.secho(f"\n{warnings} warning(s){hidden}.", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(1)
    typer.secho(f"No problems found{hidden}.", fg=typer.colors.GREEN, err=True)


check_command = handle_errors(check)
