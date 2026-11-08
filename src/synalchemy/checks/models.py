"""Checks on model definitions. No database connection needed."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Column, Table

from synalchemy.checks.rules import CHECKS, rules_of
from synalchemy.model import db_name_of


@dataclass(frozen=True)
class Finding:
    """One problem a check found. ``where`` is ``table.column`` or ``file:line``."""

    code: str
    where: str
    message: str

    @property
    def name(self) -> str:
        return CHECKS[self.code].name

    @property
    def severity(self) -> str:
        return CHECKS[self.code].severity

    def __str__(self) -> str:
        return f"{self.where}: {self.code} {self.message}"


_MONEY_RE = re.compile(
    r"(^|_)(price|amount|cost|total|subtotal|balance|fee|salary|tax|discount|payment|revenue|"
    r"refund|wage|budget)s?($|_)"
)


def leading_columns(table: Table) -> list[list[str]]:
    """Column lists, in order, of every index, primary key and unique constraint."""
    lists = [[c.name for c in index.columns] for index in table.indexes]
    for constraint in table.constraints:
        if isinstance(constraint, (sa.PrimaryKeyConstraint, sa.UniqueConstraint)):
            lists.append([c.name for c in constraint.columns])
    return [cols for cols in lists if cols]


def _covered(columns: Sequence[str], table: Table) -> bool:
    """True when some index starts with ``columns`` (in any order)."""
    n = len(columns)
    return any(set(cols[:n]) == set(columns) for cols in leading_columns(table))


def check_tables(tables: Iterable[Table], ignore: Iterable[str] = ()) -> list[Finding]:
    """Run the model checks on ``tables``. Codes in ``ignore`` are skipped."""
    tables = list(tables)
    ignored = frozenset(ignore)
    findings: list[Finding] = []
    tenant_columns = {name for t in tables for name in rules_of(t).tenant}

    for table in tables:
        rules = rules_of(table)
        skip = ignored | rules.ignore

        def add(code: str, where: str, message: str, skip: frozenset[str] = skip) -> None:
            if code not in skip:
                findings.append(Finding(code, where, message))

        for col in table.columns:
            _check_column(col, add)

        for fk in table.foreign_key_constraints:
            names = [c.name for c in fk.columns]
            if not _covered(names, table):
                add(
                    "SYN102",
                    f"{table.name}.{','.join(names)}",
                    f"foreign key to {fk.referred_table.name} has no index. Joins on it scan "
                    f"the table, and each delete in {fk.referred_table.name} does too; "
                    "add index=True.",
                )

        for name in rules.tenant:
            col = table.c[name]
            if col.nullable:
                add(
                    "SYN110",
                    f"{table.name}.{name}",
                    "is the tenant column but is nullable, so rows can belong to no tenant. "
                    "Make it NOT NULL.",
                )
            if not any(cols[0] == name for cols in leading_columns(table)):
                add(
                    "SYN111",
                    f"{table.name}.{name}",
                    "is the tenant column, so every query filters on it, but no index starts "
                    "with it. Add index=True or a composite Index(name, ...).",
                )

        if not rules.tenant and not rules.tenant_exempt:
            found = sorted(tenant_columns & {c.name for c in table.columns})
            if found:
                add(
                    "SYN112",
                    f"{table.name}.{found[0]}",
                    f"other models use {found[0]!r} as their tenant column, but {table.name} "
                    f'declares no tenant rule. Add __checking_rules__ = {{"tenant": '
                    f'"{found[0]}"}}, or {{"tenant": None}} if it\'s shared by all tenants.',
                )
    return findings


def _check_column(col: Column[Any], add: Any) -> None:
    where = f"{col.table.name}.{col.name}"
    kind = col.type
    if (
        isinstance(kind, sa.String)
        and not isinstance(kind, (sa.Text, sa.Enum))
        and kind.length is None
    ):
        add(
            "SYN101",
            where,
            "String has no length, so any size of input is stored (and MySQL / SQL Server "
            "refuse it). Give it one, e.g. String(255), or use Text when it's meant to be "
            "unbounded.",
        )
    if isinstance(kind, sa.Float) and _MONEY_RE.search(col.name.lower()):
        add(
            "SYN103",
            where,
            "looks like money but is a Float, which rounds (0.1 + 0.2 != 0.3). Use Numeric(12, 2).",
        )
    if isinstance(kind, sa.DateTime) and not kind.timezone:
        add(
            "SYN104",
            where,
            "DateTime without timezone=True: values carry no offset, so times from "
            "different zones mix silently.",
        )


def check_models(app: Any, names: Iterable[str] | None = None) -> list[Finding]:
    """Model checks for the tables of each database in ``names`` (default: all)."""
    selected = set(names or app.names)
    tables = [t for t in app.metadata.sorted_tables if db_name_of(t) in selected]
    return check_tables(tables, ignore=app.config.checks.ignored)
