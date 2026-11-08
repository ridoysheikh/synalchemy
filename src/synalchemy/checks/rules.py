"""The check catalogue and per-model ``__checking_rules__``."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Column, Table

from synalchemy.exceptions import ConfigError

#: Key in ``Table.info`` that holds a table's :class:`CheckingRules`.
RULES_KEY = "checking_rules"


@dataclass(frozen=True)
class Check:
    code: str
    name: str
    severity: str  # "warning" | "info"
    summary: str


CHECKS: dict[str, Check] = {
    c.code: c
    for c in (
        # models (synalchemy check)
        Check("SYN101", "unbounded-string", "warning", "String column without a length"),
        Check("SYN102", "unindexed-foreign-key", "warning", "foreign key without an index"),
        Check("SYN103", "float-money", "warning", "money-like column stored as Float"),
        Check("SYN104", "naive-datetime", "info", "DateTime without timezone=True"),
        Check("SYN110", "nullable-tenant", "warning", "tenant column is nullable"),
        Check("SYN111", "unindexed-tenant", "warning", "no index starts with the tenant column"),
        Check("SYN112", "missing-tenant-rule", "warning", "has a tenant column but no tenant rule"),
        # databases (synalchemy check --live)
        Check("SYN120", "rls-disabled", "warning", "row level security is not enabled"),
        Check("SYN121", "rls-not-forced", "warning", "RLS not forced, so the table owner skips it"),
        Check("SYN122", "rls-no-policy", "warning", "RLS enabled but no policy: every row hidden"),
        Check("SYN123", "rls-bypassed", "warning", "the app's role bypasses row level security"),
        Check("SYN124", "rls-unsupported", "info", "row level security is PostgreSQL only"),
        # source files (synalchemy check)
        Check("SYN130", "formatted-sql", "warning", "values formatted into a SQL string"),
        # runtime (debug = true)
        Check("SYN201", "tenant-filter-missing", "warning", "query without a tenant filter"),
        Check("SYN202", "tenant-not-set", "warning", "new row without a tenant"),
        Check("SYN203", "tenant-changed", "warning", "a row moved to another tenant"),
        Check("SYN210", "n-plus-one", "warning", "the same relationship lazy-loaded row by row"),
        Check("SYN211", "repeated-query", "warning", "the same query run many times in a session"),
        Check("SYN220", "unbounded-select", "warning", "SELECT without a LIMIT within max_rows"),
        Check("SYN221", "soft-delete-filter-missing", "warning", "deleted rows not filtered out"),
        Check("SYN230", "value-too-long", "warning", "value longer than the column allows"),
        Check("SYN240", "inline-sql-values", "warning", "raw SQL built with inline values"),
        Check("SYN241", "session-set", "warning", "SET outlives the transaction on a pooled conn"),
    )
}
_BY_NAME = {c.name: c.code for c in CHECKS.values()}
GROUPS: dict[str, frozenset[str]] = {
    "tenant": frozenset({"SYN110", "SYN111", "SYN112", "SYN201", "SYN202", "SYN203"}),
    "rls": frozenset({"SYN120", "SYN121", "SYN122", "SYN123", "SYN124"}),
    "soft-delete": frozenset({"SYN221"}),
}


def resolve_codes(values: Iterable[str] | str | None, where: str) -> frozenset[str]:
    """``["SYN101", "n-plus-one", "tenant"]`` -> the check codes they name."""
    if values is None:
        return frozenset()
    if isinstance(values, str):
        values = [values]
    codes: set[str] = set()
    for value in values:
        key = str(value).strip()
        if key.upper() in CHECKS:
            codes.add(key.upper())
        elif key.lower() in _BY_NAME:
            codes.add(_BY_NAME[key.lower()])
        elif key.lower() in GROUPS:
            codes |= GROUPS[key.lower()]
        else:
            raise ConfigError(
                f"{where}: unknown check {value!r}. Use a code like 'SYN101', a name like "
                f"'n-plus-one', or a group ({', '.join(GROUPS)}); see `synalchemy check --list`."
            )
    return frozenset(codes)


_KEYS = {"tenant", "soft_delete", "max_rows", "rls", "ignore"}


@dataclass(frozen=True)
class CheckingRules:
    """What a model promises, so SynAlchemy can catch code that breaks it::

        class Invoice(Model):
            __tablename__ = "invoices"
            __checking_rules__ = {
                "tenant": "org_id",          # every query filters on org_id; rows always have one
                "soft_delete": "deleted_at", # SELECTs must say whether they want deleted rows
                "max_rows": 500,             # SELECTs need a LIMIT up to 500 (or a key lookup)
                "rls": True,                 # `synalchemy check --live` verifies PostgreSQL RLS
                "ignore": ["naive-datetime"],
            }

    ``"tenant": None`` marks a table as shared by every tenant on purpose.
    """

    tenant: tuple[str, ...] = ()
    tenant_exempt: bool = False
    soft_delete: str | None = None
    max_rows: int | None = None
    rls: bool = False
    ignore: frozenset[str] = frozenset()

    @classmethod
    def parse(cls, value: Any, table: Table, owner: Any = None) -> CheckingRules:
        if isinstance(value, CheckingRules):
            return value
        where = f"{getattr(owner, '__name__', table.name)}.__checking_rules__"
        if not isinstance(value, Mapping):
            raise ConfigError(f"{where} must be a dict, got {value!r}.")
        unknown = set(value) - _KEYS
        if unknown:
            raise ConfigError(
                f"{where}: unknown key(s) {', '.join(sorted(unknown))}. "
                f"Known: {', '.join(sorted(_KEYS))}."
            )

        def column(name: Any, key: str) -> str:
            if not isinstance(name, str) or not name:
                raise ConfigError(f"{where}: {key!r} must name a column, got {name!r}.")
            return _column_of(name, table, owner, f"{where}: {key!r}").name

        tenant_value = value.get("tenant", ())
        exempt = "tenant" in value and tenant_value in (None, False)
        if exempt or tenant_value is None:
            tenant_value = ()
        if isinstance(tenant_value, str):
            tenant_value = (tenant_value,)
        tenant = tuple(column(name, "tenant") for name in tenant_value)

        soft_delete = value.get("soft_delete")
        max_rows = value.get("max_rows")
        if max_rows is not None and (
            isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 1
        ):
            raise ConfigError(f"{where}: 'max_rows' must be a positive whole number.")
        rls = value.get("rls", False)
        if not isinstance(rls, bool):
            raise ConfigError(f"{where}: 'rls' must be true or false.")
        return cls(
            tenant=tenant,
            tenant_exempt=exempt,
            soft_delete=column(soft_delete, "soft_delete") if soft_delete is not None else None,
            max_rows=max_rows,
            rls=rls,
            ignore=resolve_codes(value.get("ignore"), where),
        )


def _column_of(name: str, table: Table, owner: Any, where: str) -> Column[Any]:
    """A column by its name in the table, or by the mapped attribute that holds it."""
    if name in table.c:
        return table.c[name]
    mapper = getattr(owner, "__mapper__", None)
    if mapper is not None and name in mapper.columns:
        col = mapper.columns[name]
        if isinstance(col, Column) and col.table is table:
            return col
    raise ConfigError(
        f"{where} names {name!r}, which isn't a column of {table.name!r}. "
        f"Columns: {', '.join(table.c.keys())}."
    )


_NO_RULES = CheckingRules()


def rules_of(table: Any) -> CheckingRules:
    """The rules of ``table`` (empty when none are declared)."""
    info = getattr(table, "info", None)
    if not isinstance(info, dict):
        return _NO_RULES
    rules = info.get(RULES_KEY)
    if rules is None:
        return _NO_RULES
    if not isinstance(rules, CheckingRules):  # a Core Table(info={"checking_rules": {...}})
        rules = info[RULES_KEY] = CheckingRules.parse(rules, table)
    return rules
