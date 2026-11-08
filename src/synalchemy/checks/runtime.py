"""Runtime checks, on while ``debug = true``: they watch every session query and flush.

Each problem is a :class:`~synalchemy.exceptions.CheckWarning` pointing at the line of
your code that ran the query (or a :class:`~synalchemy.exceptions.CheckError` with
``[checks] mode = "raise"``). Skip checks for one query or one session with::

    select(Invoice).execution_options(synalchemy_ignore=["tenant"])
    db.session(info={"synalchemy_ignore": ["n-plus-one"]})
"""

from __future__ import annotations

import os
import re
import sys
import warnings
from collections import Counter
from collections.abc import Iterable
from types import FrameType
from typing import Any

import sqlalchemy
from sqlalchemy import Column, Table, inspect
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.sql import operators, visitors
from sqlalchemy.sql.elements import (
    BinaryExpression,
    ColumnClause,
    TextClause,
)
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.sql.selectable import Select
from sqlalchemy.sql.util import find_tables

import synalchemy
from synalchemy.checks.rules import CheckingRules, resolve_codes, rules_of
from synalchemy.config import ChecksConfig
from synalchemy.exceptions import CheckError, CheckWarning

IGNORE_OPTION = "synalchemy_ignore"
_STATE_KEY = "synalchemy.checks"
_INTERNAL_DIRS = tuple(
    os.path.dirname(m.__file__) + os.sep
    for m in (sqlalchemy, synalchemy, __import__("asyncio"), __import__("contextlib"))
    if m.__file__
)
_LITERAL_RE = re.compile(r"'(?:[^']|'')*'|\b\d+(?:\.\d+)?\b")
_SESSION_SET_RE = re.compile(
    r"^\s*SET\s+(?!LOCAL\b)(?:SESSION\s+)?[A-Za-z_][\w]*\.[A-Za-z_][\w]*\s*(?:=|\bTO\b)"
    r"|set_config\s*\([^)]*,\s*false\s*\)",
    re.IGNORECASE,
)
_MAX_TEXT_SHAPES = 2000


def _user_frame() -> FrameType | None:
    """The innermost frame outside SQLAlchemy, SynAlchemy and asyncio.

    Async sessions run SQLAlchemy in a greenlet whose stack stops at the greenlet, so
    the caller is found on the parent greenlet's stack.
    """
    frame: FrameType | None = sys._getframe(1)
    stacks = [frame]
    try:
        import greenlet

        current = greenlet.getcurrent()
        while current.parent is not None:
            current = current.parent
            stacks.append(current.gr_frame)
    except ImportError:  # pragma: no cover
        pass
    for frame in stacks:
        while frame is not None:
            if not frame.f_code.co_filename.startswith(_INTERNAL_DIRS) and not (
                frame.f_code.co_filename.startswith("<")
            ):
                return frame
            frame = frame.f_back
    return None


class Monitor:
    """Installs the runtime checks on session classes and reports what they find."""

    def __init__(self, settings: ChecksConfig) -> None:
        self.settings = settings
        self._text_shapes: dict[str, set[str]] = {}
        self._codes_cache: dict[Any, frozenset[str]] = {}

    def install(self, *session_classes: type[Session]) -> None:
        """Watch every session of these :class:`~synalchemy.session.RoutingSession` classes."""
        for cls in session_classes:
            cls._monitor = self  # type: ignore[attr-defined]

    # -- reporting -----------------------------------------------------------

    def report(self, code: str, message: str, skip: frozenset[str] = frozenset()) -> None:
        if code in self.settings.ignored or code in skip:
            return
        if self.settings.mode == "raise":
            raise CheckError(code, message)
        frame = _user_frame()
        if frame is None:  # pragma: no cover
            warnings.warn(CheckWarning(code, message), stacklevel=2)
            return
        warnings.warn_explicit(
            CheckWarning(code, message),
            CheckWarning,
            frame.f_code.co_filename,
            frame.f_lineno,
            module=frame.f_globals.get("__name__"),
            registry=frame.f_globals.setdefault("__warningregistry__", {}),
        )

    def _codes(self, value: Any) -> frozenset[str]:
        if not value:
            return frozenset()
        key = value if isinstance(value, str) else tuple(value)
        codes = self._codes_cache.get(key)
        if codes is None:
            codes = self._codes_cache[key] = resolve_codes(value, IGNORE_OPTION)
        return codes

    @staticmethod
    def _state(session: Session) -> dict[str, Any]:
        state = session.info.get(_STATE_KEY)
        if state is None:
            state = session.info[_STATE_KEY] = {
                "lazy": Counter(),
                "repeated": Counter(),
                "reported": set(),
            }
        return state

    # -- queries -------------------------------------------------------------

    def on_execute(self, orm_state: ORMExecuteState) -> None:
        if orm_state.is_select and orm_state.is_column_load:
            return  # reloading expired attributes of a row already loaded
        session = orm_state.session
        skip = self._codes(session.info.get(IGNORE_OPTION)) | self._codes(
            orm_state.execution_options.get(IGNORE_OPTION)
        )
        stmt = orm_state.statement
        if isinstance(stmt, TextClause):
            self._check_text(stmt, skip)
            return
        if orm_state.is_relationship_load:
            if orm_state.is_select and orm_state.lazy_loaded_from is not None:
                self._count_lazy_load(orm_state, skip)
            return  # scoped by the parent row, which was checked when it was loaded
        if orm_state.is_insert:
            return  # ORM inserts are checked at flush
        self._count_repeats(orm_state, skip)

        tables: dict[str, Table] = {}
        for table in find_tables(stmt, include_crud=True):
            if isinstance(table, Table):
                tables.setdefault(table.fullname, table)
        criteria = _loader_criteria_tables(orm_state)
        for table in tables.values():
            rules = rules_of(table)
            if rules is _EMPTY or table in criteria:
                continue
            self._check_table(stmt, table, rules, orm_state, skip | rules.ignore)

    def _check_table(
        self,
        stmt: Any,
        table: Table,
        rules: CheckingRules,
        orm_state: ORMExecuteState,
        skip: frozenset[str],
    ) -> None:
        verb = "SELECT" if orm_state.is_select else "UPDATE" if orm_state.is_update else "DELETE"
        for name in rules.tenant:
            if not _filters_by_value(stmt, table.c[name]):
                self.report(
                    "SYN201",
                    f"{verb} on {table.name} doesn't filter on the tenant column {name!r}, so "
                    f"it can reach other tenants' rows. Add .where({table.name}.{name} == ...), "
                    f"or execution_options({IGNORE_OPTION}=['tenant']) when that's intended.",
                    skip,
                )
        if not orm_state.is_select or not isinstance(stmt, Select):
            return
        if rules.soft_delete and not _mentions(stmt, table.c[rules.soft_delete]):
            self.report(
                "SYN221",
                f"SELECT on {table.name} doesn't mention {rules.soft_delete!r}, so deleted rows "
                f"come back. Add .where({table.name}.{rules.soft_delete}.is_(None)), or "
                f"execution_options({IGNORE_OPTION}=['soft-delete']) to include them.",
                skip,
            )
        if rules.max_rows is not None and _unbounded(stmt, table, rules.max_rows):
            self.report(
                "SYN220",
                f"SELECT on {table.name} has no LIMIT up to max_rows={rules.max_rows}, so it "
                f"loads however many rows the table holds. Add .limit(...) (paginate), or "
                f"filter by a key.",
                skip,
            )

    def _count_lazy_load(self, orm_state: ORMExecuteState, skip: frozenset[str]) -> None:
        parent = orm_state.lazy_loaded_from
        target = orm_state.bind_mapper
        if parent is None or target is None:
            return
        names = sorted(
            rel.key for rel in parent.mapper.relationships if rel.mapper.isa(target)
        ) or ["?"]
        key = f"{parent.class_.__name__}.{'/'.join(names)}"
        state = self._state(orm_state.session)
        state["lazy"][key] += 1
        if (
            state["lazy"][key] == self.settings.n_plus_one
            and ("lazy", key) not in state["reported"]
        ):
            state["reported"].add(("lazy", key))
            self.report(
                "SYN210",
                f"{key} was lazy-loaded {self.settings.n_plus_one} times in one session, one "
                f"query per {parent.class_.__name__} (N+1). Load it with the first query: "
                f".options(selectinload({parent.class_.__name__}.{names[0]})).",
                skip,
            )

    def _count_repeats(self, orm_state: ORMExecuteState, skip: frozenset[str]) -> None:
        cache_key = orm_state.statement._generate_cache_key()
        if cache_key is None:
            return
        state = self._state(orm_state.session)
        key = cache_key.key
        state["repeated"][key] += 1
        if state["repeated"][key] == self.settings.repeated:
            sql = " ".join(str(orm_state.statement).split())
            self.report(
                "SYN211",
                f"the same query ran {self.settings.repeated} times in one session, likely in a "
                f"loop: {sql[:160]}{'...' if len(sql) > 160 else ''}. Fetch the rows in one "
                "query (WHERE ... IN, or selectinload).",
                skip,
            )

    def _check_text(self, stmt: TextClause, skip: frozenset[str]) -> None:
        sql = stmt.text
        if _SESSION_SET_RE.search(sql):
            self.report(
                "SYN241",
                f"{sql.strip()[:80]!r} keeps its value after the transaction. The connection "
                "goes back to the pool (or PgBouncer) with it and serves the next request, "
                "which then sees this tenant. Use SET LOCAL, or set_config(..., true).",
                skip,
            )
        if stmt._bindparams or ("'" not in sql and not any(ch.isdigit() for ch in sql)):
            return
        shape = _LITERAL_RE.sub("?", sql)
        if shape == sql:
            return
        seen = self._text_shapes.get(shape)
        if seen is None:
            if len(self._text_shapes) >= _MAX_TEXT_SHAPES:
                return
            seen = self._text_shapes[shape] = set()
        if sql in seen:
            return
        seen.add(sql)
        if len(seen) == 2:
            self.report(
                "SYN240",
                "the same raw SQL ran with different inline values, so values are being "
                f"formatted into the string: {shape.strip()[:120]!r}. That's open to SQL "
                'injection; use bind parameters: text("... = :value").bindparams(value=x).',
                skip,
            )

    # -- flush ---------------------------------------------------------------

    def on_flush(self, session: Session, _context: Any, _instances: Any) -> None:
        skip_session = self._codes(session.info.get(IGNORE_OPTION))
        for obj in session.new:
            self._check_row(obj, new=True, skip=skip_session)
        for obj in session.dirty:
            self._check_row(obj, new=False, skip=skip_session)

    def _check_row(self, obj: Any, *, new: bool, skip: frozenset[str]) -> None:
        state = inspect(obj)
        mapper = state.mapper
        for table in mapper.tables:
            rules = rules_of(table)
            table_skip = skip | rules.ignore
            for col in table.columns:
                try:
                    prop = mapper.get_property_by_column(col)
                except Exception:
                    continue
                key = prop.key
                if not new and not state.attrs[key].history.has_changes():
                    continue
                value = state.dict.get(key)
                length = getattr(col.type, "length", None)
                if isinstance(value, str) and isinstance(length, int) and len(value) > length:
                    self.report(
                        "SYN230",
                        f"{mapper.class_.__name__}.{key} is {len(value)} characters but the "
                        f"column holds {length}. PostgreSQL refuses it at flush, MySQL may cut "
                        "it and SQLite keeps it: check the length before saving.",
                        table_skip,
                    )
                if col.name not in rules.tenant:
                    continue
                if new and value is None and not _set_elsewhere(state, col):
                    self.report(
                        "SYN202",
                        f"new {mapper.class_.__name__} has no {key!r} (its tenant column). Set "
                        "it from the current tenant before adding the row.",
                        table_skip,
                    )
                elif not new:
                    history = state.attrs[key].history
                    if any(old is not None for old in history.deleted):
                        self.report(
                            "SYN203",
                            f"{mapper.class_.__name__}.{key} changed from "
                            f"{history.deleted[0]!r} to {value!r}, which moves the row to "
                            "another tenant. Tenant columns are normally never updated.",
                            table_skip,
                        )


_EMPTY = rules_of(None)


def _set_elsewhere(state: Any, col: Column[Any]) -> bool:
    """A default fills the column, or a relationship that sets it at flush holds a row."""
    if col.default is not None or col.server_default is not None:
        return True
    return any(
        col in rel.local_columns and state.dict.get(rel.key) is not None
        for rel in state.mapper.relationships
    )


def _is_column_of(element: Any, column: Column[Any]) -> bool:
    return isinstance(element, ColumnClause) and element.shares_lineage(column)


def _binaries(stmt: Any) -> Iterable[BinaryExpression[Any]]:
    return (el for el in visitors.iterate(stmt) if isinstance(el, BinaryExpression))


def _filters_by_value(stmt: Any, column: Column[Any]) -> bool:
    """``column`` is compared with a value, a parameter, or a subquery somewhere in ``stmt``."""
    for binary in _binaries(stmt):
        for side, other in ((binary.left, binary.right), (binary.right, binary.left)):
            if _is_column_of(side, column) and not isinstance(other, ColumnClause):
                return True
    return False


def _mentions(stmt: Any, column: Column[Any]) -> bool:
    return any(
        _is_column_of(binary.left, column) or _is_column_of(binary.right, column)
        for binary in _binaries(stmt)
    )


def _unbounded(stmt: Select[Any], table: Table, max_rows: int) -> bool:
    limit = stmt._limit
    if limit is not None and limit <= max_rows:
        return False
    if not stmt._group_by_clauses and all(
        isinstance(getattr(col, "element", col), FunctionElement) for col in stmt.selected_columns
    ):
        return False  # count(), max(): one row
    keys = [list(table.primary_key.columns)] + [
        list(c.columns) for c in table.constraints if isinstance(c, sqlalchemy.UniqueConstraint)
    ]
    compared = {
        col.name
        for binary in _binaries(stmt)
        if binary.operator is operators.eq
        for col in table.columns
        if _is_column_of(binary.left, col) or _is_column_of(binary.right, col)
    }
    return not any(key and all(c.name in compared for c in key) for key in keys)


def _loader_criteria_tables(orm_state: ORMExecuteState) -> set[Table]:
    """Tables a ``with_loader_criteria(...)`` option on the statement filters."""
    options = [
        o
        for o in getattr(orm_state.statement, "_with_options", ())
        if type(o).__name__ == "LoaderCriteriaOption"
    ]
    if not options:
        return set()
    tables: set[Table] = set()
    for mapper in orm_state.all_mappers:
        for option in options:
            base, target = option.root_entity, option.entity
            if (base is not None and issubclass(mapper.class_, base)) or (
                target is not None and mapper.isa(target.mapper)
            ):
                tables.update(t for t in mapper.tables if isinstance(t, Table))
    return tables
