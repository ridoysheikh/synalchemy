"""Checks that read the database: PostgreSQL row level security for ``"rls": True`` tables."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from sqlalchemy import text

from synalchemy.checks.models import Finding
from synalchemy.checks.rules import rules_of

if TYPE_CHECKING:
    from synalchemy.core import SynAlchemy

_TABLE_SQL = text(
    "SELECT c.relrowsecurity, c.relforcerowsecurity, "
    "(SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) "
    "FROM pg_class c WHERE c.oid = to_regclass(:name)"
)
_ROLE_SQL = text(
    "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
)


def _quoted(schema: str | None, name: str) -> str:
    ident = '"' + name.replace('"', '""') + '"'
    return ident if schema is None else '"' + schema.replace('"', '""') + '".' + ident


async def check_live(app: SynAlchemy, names: Iterable[str] | None = None) -> list[Finding]:
    """RLS checks for each database in ``names`` (default: all). Tables not created yet
    are skipped."""
    findings: list[Finding] = []
    ignored = app.config.checks.ignored

    def add(code: str, where: str, message: str, skip: frozenset[str]) -> None:
        if code not in ignored and code not in skip:
            findings.append(Finding(code, where, message))

    for name in names or app.names:
        tables = [t for t in app.tables_for(name) if rules_of(t).rls]
        if not tables:
            continue
        if app.config.database(name).backend != "postgresql":
            for table in tables:
                add(
                    "SYN124",
                    table.name,
                    f'has "rls": True, but database {name!r} isn\'t PostgreSQL, so nothing '
                    "enforces it there; filter by tenant in every query.",
                    rules_of(table).ignore,
                )
            continue
        async with app.engine(name).connect() as conn:
            role = (await conn.execute(_ROLE_SQL)).first()
            if role is not None and (role[1] or role[2]):
                why = "is a superuser" if role[1] else "has BYPASSRLS"
                add(
                    "SYN123",
                    f"{name}: role {role[0]}",
                    f"{why}, so row level security never applies to the app. Connect with a "
                    "role without it.",
                    frozenset(),
                )
            for table in tables:
                row = (
                    await conn.execute(_TABLE_SQL, {"name": _quoted(table.schema, table.name)})
                ).first()
                if row is None:
                    continue
                skip = rules_of(table).ignore
                enabled, forced, policies = row
                if not enabled:
                    add(
                        "SYN120",
                        table.name,
                        "row level security is off. In a migration: "
                        f'op.execute("ALTER TABLE {table.name} ENABLE ROW LEVEL SECURITY") '
                        "and CREATE POLICY ...",
                        skip,
                    )
                    continue
                if not forced:
                    add(
                        "SYN121",
                        table.name,
                        "RLS is on but not forced, so the table's owner (often the app's own "
                        f"role) skips it. Run ALTER TABLE {table.name} FORCE ROW LEVEL SECURITY.",
                        skip,
                    )
                if not policies:
                    add(
                        "SYN122",
                        table.name,
                        "RLS is on but there's no policy, so every row is hidden from the app. "
                        "Add one: CREATE POLICY ... USING "
                        "(org_id = current_setting('app.org_id')::int).",
                        skip,
                    )
    return findings
