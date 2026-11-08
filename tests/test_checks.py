from __future__ import annotations

import uuid
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import ForeignKey, event, select, text, update
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    selectinload,
    with_loader_criteria,
)
from typer.testing import CliRunner

from synalchemy import CheckError, CheckWarning, Config, ConfigError, DBNameMixin, SynAlchemy
from synalchemy.checks import CheckingRules, check_tables, rules_of
from synalchemy.checks.source import scan_source
from synalchemy.cli import app as cli_app


def build(**extra_rules: Any) -> dict[str, Any]:
    """Fresh models: tenant-scoped Org/Project/Task, a shared Plan."""

    class Base(DBNameMixin, DeclarativeBase):
        pass

    class Tenant:
        __checking_rules__ = {"tenant": "org_id", **extra_rules}
        org_id: Mapped[int] = mapped_column(index=True)

    class Org(Base):
        __tablename__ = "orgs"
        __checking_rules__ = {"tenant": None}
        id: Mapped[int] = mapped_column(primary_key=True)

    class Project(Tenant, Base):
        __tablename__ = "projects"
        id: Mapped[int] = mapped_column(primary_key=True)
        org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), index=True)
        name: Mapped[str] = mapped_column(sa.String(10))
        org: Mapped[Org] = relationship()
        tasks: Mapped[list[Task]] = relationship(back_populates="project")

    class Task(Tenant, Base):
        __tablename__ = "tasks"
        id: Mapped[int] = mapped_column(primary_key=True)
        project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
        project: Mapped[Project] = relationship(back_populates="tasks")

    return {"Base": Base, "Org": Org, "Project": Project, "Task": Task, "Tenant": Tenant}


def make_db(tmp_path: Path, models: dict[str, Any], **checks: Any) -> SynAlchemy:
    config = Config(
        databases={"default": f"sqlite:///{tmp_path / 'app.db'}"},
        root=tmp_path,
        debug=True,
        checks=checks,
    )
    db = SynAlchemy(config=config, metadata=models["Base"].metadata)
    models["Base"].metadata.create_all(db.sync_engine())
    return db


def codes(caught: list[warnings.WarningMessage]) -> list[str]:
    return [w.message.code for w in caught if isinstance(w.message, CheckWarning)]


@pytest.fixture
def m() -> dict[str, Any]:
    return build()


@pytest.fixture
def db(tmp_path: Path, m: dict[str, Any]) -> SynAlchemy:
    db = make_db(tmp_path, m)
    with db.sync_session() as s:
        s.add(m["Org"](id=1))
        for i in range(1, 7):
            s.add(m["Project"](id=i, org_id=1, name=f"p{i}"))
            s.add(m["Task"](id=i, org_id=1, project_id=i))
        s.commit()
    return db


# -- __checking_rules__ ----------------------------------------------------------------


def test_rules_are_stored_and_resolved(m: dict[str, Any]) -> None:
    rules = rules_of(m["Project"].__table__)
    assert rules.tenant == ("org_id",)
    assert rules_of(m["Org"].__table__).tenant_exempt


def test_misspelled_tenant_column_fails_at_import() -> None:
    class Base(DBNameMixin, DeclarativeBase):
        pass

    with pytest.raises(ConfigError, match="'orgid', which isn't a column of 'items'"):

        class Item(Base):
            __tablename__ = "items"
            __checking_rules__ = {"tenant": "orgid"}
            id: Mapped[int] = mapped_column(primary_key=True)
            org_id: Mapped[int]


def test_rules_reject_unknown_keys_and_checks() -> None:
    table = sa.Table("t", sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True))
    with pytest.raises(ConfigError, match="unknown key"):
        CheckingRules.parse({"tenat": "id"}, table)
    with pytest.raises(ConfigError, match="unknown check"):
        CheckingRules.parse({"ignore": ["SYN999"]}, table)
    with pytest.raises(ConfigError, match="max_rows"):
        CheckingRules.parse({"max_rows": 0}, table)


def test_rules_accept_attribute_names() -> None:
    class Base(DBNameMixin, DeclarativeBase):
        pass

    class Item(Base):
        __tablename__ = "items"
        __checking_rules__ = {"tenant": "org"}
        id: Mapped[int] = mapped_column(primary_key=True)
        org: Mapped[int] = mapped_column("org_id")

    assert rules_of(Item.__table__).tenant == ("org_id",)


def test_core_table_rules() -> None:
    table = sa.Table(
        "t",
        sa.MetaData(),
        sa.Column("org_id", sa.Integer, primary_key=True),
        info={"checking_rules": {"tenant": "org_id"}},
    )
    assert rules_of(table).tenant == ("org_id",)


# -- model checks -------------------------------------------------------------------


def test_model_checks() -> None:
    class Base(DBNameMixin, DeclarativeBase):
        pass

    class Parent(Base):
        __tablename__ = "parents"
        __checking_rules__ = {"tenant": "org_id"}
        id: Mapped[int] = mapped_column(primary_key=True)
        org_id: Mapped[int | None]
        name: Mapped[str] = mapped_column(sa.String)
        bio: Mapped[str] = mapped_column(sa.Text)
        price: Mapped[float] = mapped_column(sa.Float)
        at: Mapped[datetime] = mapped_column(sa.DateTime)

    class Child(Base):
        __tablename__ = "children"
        id: Mapped[int] = mapped_column(primary_key=True)
        org_id: Mapped[int]
        parent_id: Mapped[int] = mapped_column(ForeignKey("parents.id"))

    found = {(f.code, f.where) for f in check_tables(Base.metadata.sorted_tables)}
    assert found == {
        ("SYN101", "parents.name"),
        ("SYN103", "parents.price"),
        ("SYN104", "parents.at"),
        ("SYN110", "parents.org_id"),
        ("SYN111", "parents.org_id"),
        ("SYN102", "children.parent_id"),
        ("SYN112", "children.org_id"),
    }
    quiet = check_tables(Base.metadata.sorted_tables, ignore={"SYN101", "SYN104", "SYN112"})
    assert "SYN101" not in {f.code for f in quiet}


def test_model_checks_pass_on_clean_models(m: dict[str, Any]) -> None:
    assert check_tables(m["Base"].metadata.sorted_tables) == []


def test_per_model_ignore() -> None:
    class Base(DBNameMixin, DeclarativeBase):
        pass

    class Note(Base):
        __tablename__ = "notes"
        __checking_rules__ = {"ignore": ["unbounded-string"]}
        id: Mapped[int] = mapped_column(primary_key=True)
        body: Mapped[str] = mapped_column(sa.String)

    assert check_tables(Base.metadata.sorted_tables) == []


# -- source scan ----------------------------------------------------------------------


def test_source_scan() -> None:
    source = """
from sqlalchemy import text
TABLE = "users"
a = text(f"SELECT * FROM users WHERE name = '{name}'")
b = text("SELECT * FROM users WHERE id = %s" % user_id)
c = conn.exec_driver_sql("DELETE FROM t WHERE id = " + raw)
d = text("SELECT {}".format(x))
ok1 = text("SELECT * FROM users WHERE id = :id").bindparams(id=1)
ok2 = text(f"SELECT * FROM {TABLE}")
ok3 = text(f"SELECT {cols}")  # synalchemy: ignore[SYN130]
"""
    lines = [f.where for f in scan_source(source, "app.py")]
    assert lines == ["app.py:4", "app.py:5", "app.py:6", "app.py:7"]


# -- runtime: tenants -----------------------------------------------------------------


def test_tenant_filter_missing(db: SynAlchemy, m: dict[str, Any]) -> None:
    Project = m["Project"]
    with db.sync_session() as s, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        s.scalars(select(Project)).all()
        s.get(Project, 1)
        s.execute(update(Project).where(Project.id == 1).values(name="x"))
    assert codes(caught) == ["SYN201", "SYN201", "SYN201"]
    assert caught[0].filename == __file__  # points at the line that ran the query


def test_tenant_filter_present(db: SynAlchemy, m: dict[str, Any]) -> None:
    Project, Task = m["Project"], m["Task"]
    with db.sync_session() as s, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        s.scalars(select(Project).where(Project.org_id == 1)).all()
        s.scalars(select(Project).where(Project.org_id.in_([1, 2]))).all()
        s.scalars(
            select(Project)
            .where(Project.org_id == 1)
            .options(selectinload(Project.tasks))  # relationship loads follow the parent
        ).all()
        s.scalars(
            select(Task).options(with_loader_criteria(m["Tenant"], lambda c: c.org_id == 1))
        ).all()
        s.scalars(select(Project).execution_options(synalchemy_ignore=["tenant"])).all()
        s.scalars(select(m["Org"])).all()
    assert codes(caught) == []


def test_session_level_ignore(db: SynAlchemy, m: dict[str, Any]) -> None:
    with (
        db.sync_session(info={"synalchemy_ignore": ["SYN201"]}) as s,
        warnings.catch_warnings(record=True) as caught,
    ):
        warnings.simplefilter("always")
        s.scalars(select(m["Project"])).all()
    assert codes(caught) == []


def test_criteria_added_by_an_app_listener(db: SynAlchemy, m: dict[str, Any]) -> None:
    def scope(state: Any) -> None:
        if state.is_select:
            state.statement = state.statement.options(
                with_loader_criteria(m["Tenant"], lambda c: c.org_id == 1)
            )

    event.listen(Session, "do_orm_execute", scope)
    try:
        with db.sync_session() as s, warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            s.scalars(select(m["Project"])).all()
        assert codes(caught) == []
    finally:
        event.remove(Session, "do_orm_execute", scope)


def test_tenant_on_new_and_changed_rows(db: SynAlchemy, m: dict[str, Any]) -> None:
    Project, Org = m["Project"], m["Org"]
    with db.sync_session() as s, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        s.add(Project(id=50, name="no org"))
        with pytest.raises(sa.exc.IntegrityError):
            s.flush()
        s.rollback()
        s.add(Project(id=51, name="via rel", org=s.get(Org, 1)))
        s.flush()
        p = s.scalars(select(Project).where(Project.org_id == 1, Project.id == 1)).one()
        s.add(Org(id=2))
        p.org_id = 2
        s.flush()
    assert codes(caught) == ["SYN202", "SYN203"]


# -- runtime: performance ---------------------------------------------------------------


def test_n_plus_one(db: SynAlchemy, m: dict[str, Any]) -> None:
    Project = m["Project"]
    with db.sync_session() as s, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for p in s.scalars(select(Project).where(Project.org_id == 1)).all():
            p.tasks  # noqa: B018
    assert codes(caught) == ["SYN210"]
    assert "Project.tasks" in str(caught[0].message)


def test_no_n_plus_one_with_selectinload(db: SynAlchemy, m: dict[str, Any]) -> None:
    Project = m["Project"]
    with db.sync_session() as s, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        stmt = select(Project).where(Project.org_id == 1).options(selectinload(Project.tasks))
        for p in s.scalars(stmt).all():
            p.tasks  # noqa: B018
    assert codes(caught) == []


def test_repeated_query(tmp_path: Path, m: dict[str, Any]) -> None:
    db = make_db(tmp_path, m, repeated=3)
    Task = m["Task"]
    with db.sync_session() as s, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for i in range(5):
            s.scalars(select(Task).where(Task.org_id == 1, Task.project_id == i)).all()
    assert codes(caught) == ["SYN211"]


def test_max_rows_and_soft_delete(tmp_path: Path) -> None:
    m = build(max_rows=100, soft_delete="org_id")  # any column works for the test
    db = make_db(tmp_path, m)
    Task = m["Task"]
    with db.sync_session() as s, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        s.scalars(select(Task).where(Task.org_id == 1)).all()  # no LIMIT
        s.scalars(select(Task).where(Task.org_id == 1).limit(500)).all()  # above max_rows
        s.scalars(select(Task).where(Task.org_id == 1).limit(50)).all()
        s.scalars(select(Task).where(Task.org_id == 1, Task.id == 3)).all()  # key lookup
        s.scalar(select(sa.func.count()).select_from(Task).where(Task.org_id == 1))
    assert codes(caught) == ["SYN220", "SYN220"]


def test_value_too_long(db: SynAlchemy, m: dict[str, Any]) -> None:
    with db.sync_session() as s, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        s.add(m["Project"](id=99, org_id=1, name="x" * 11))
        s.flush()
    assert codes(caught) == ["SYN230"]


# -- runtime: raw SQL -------------------------------------------------------------------


def test_inline_values_in_raw_sql(db: SynAlchemy) -> None:
    with db.sync_session() as s, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for name in ("p1", "p2", "p3"):
            s.execute(text(f"SELECT id FROM projects WHERE name = '{name}'"))
        for name in ("p1", "p2"):
            s.execute(text("SELECT id FROM projects WHERE name = :n"), {"n": name})
        s.execute(text("SELECT 1"))
        s.execute(text("SELECT 1"))
    assert codes(caught) == ["SYN240"]


def test_session_level_set() -> None:
    from synalchemy.checks.runtime import _SESSION_SET_RE

    assert _SESSION_SET_RE.search("SET app.org_id = 5")
    assert _SESSION_SET_RE.search("set session app.org_id to '5'")
    assert _SESSION_SET_RE.search("SELECT set_config('app.org_id', '5', false)")
    assert not _SESSION_SET_RE.search("SET LOCAL app.org_id = 5")
    assert not _SESSION_SET_RE.search("SELECT set_config('app.org_id', '5', true)")
    assert not _SESSION_SET_RE.search("SET search_path = public")


# -- modes, async, config -----------------------------------------------------------------


def test_raise_mode(tmp_path: Path, m: dict[str, Any]) -> None:
    db = make_db(tmp_path, m, mode="raise")
    with db.sync_session() as s, pytest.raises(CheckError, match="SYN201"):
        s.scalars(select(m["Project"])).all()


def test_off_without_debug(tmp_path: Path, m: dict[str, Any]) -> None:
    config = Config(databases={"default": f"sqlite:///{tmp_path / 'a.db'}"}, root=tmp_path)
    db = SynAlchemy(config=config, metadata=m["Base"].metadata)
    m["Base"].metadata.create_all(db.sync_engine())
    with db.sync_session() as s, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        s.scalars(select(m["Project"])).all()
    assert codes(caught) == []


async def test_async_session_points_at_caller(db: SynAlchemy, m: dict[str, Any]) -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        async with db.session() as s:
            (await s.scalars(select(m["Project"]))).all()
    await db.dispose()
    assert codes(caught) == ["SYN201"]
    assert caught[0].filename == __file__


def test_debug_warns_about_models_on_first_session(tmp_path: Path) -> None:
    class Base(DBNameMixin, DeclarativeBase):
        pass

    class Note(Base):
        __tablename__ = "notes"
        id: Mapped[int] = mapped_column(primary_key=True)
        body: Mapped[str] = mapped_column(sa.String)

    config = Config(databases={"default": "sqlite://"}, root=tmp_path, debug=True)
    db = SynAlchemy(config=config, metadata=Base.metadata)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        db.sync_session().close()
        db.sync_session().close()
    assert codes(caught) == ["SYN101"]


def test_config_debug_and_checks(tmp_path: Path) -> None:
    (tmp_path / "synalchemy.toml").write_text(
        'DEBUG = true\n[databases]\ndefault = "sqlite://"\n'
        '[checks]\nmode = "raise"\nignore = ["n-plus-one", "rls"]\n'
    )
    cfg = Config.load(tmp_path / "synalchemy.toml", env={})
    assert cfg.debug and cfg.checks.mode == "raise"
    assert "SYN210" in cfg.checks.ignored and "SYN121" in cfg.checks.ignored
    env = Config.load(tmp_path / "synalchemy.toml", env={"SYNALCHEMY_DEBUG": "false"})
    assert env.debug is False
    with pytest.raises(ConfigError, match="mode"):
        Config(databases={"default": "sqlite://"}, checks={"mode": "loud"})
    with pytest.raises(ConfigError, match="Unknown \\[checks\\]"):
        Config(databases={"default": "sqlite://"}, checks={"modes": "warn"})


# -- CLI --------------------------------------------------------------------------------


def test_cli_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = f"chk_{uuid.uuid4().hex[:8]}"
    (tmp_path / pkg).mkdir()
    (tmp_path / pkg / "__init__.py").write_text("")
    (tmp_path / pkg / "models.py").write_text(
        """
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from synalchemy import DBNameMixin

class Base(DBNameMixin, DeclarativeBase):
    pass

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(sa.String)
"""
    )
    (tmp_path / pkg / "services.py").write_text(
        'from sqlalchemy import text\nq = text(f"SELECT * FROM users WHERE id = {uid}")\n'
    )
    (tmp_path / "synalchemy.toml").write_text(
        f'models = ["{pkg}.models"]\nmetadata = "{pkg}.models:Base.metadata"\n'
        '[databases]\ndefault = "sqlite:///main.db"\n'
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SYNALCHEMY_CONFIG", raising=False)
    runner = CliRunner()

    result = runner.invoke(cli_app, ["check"])
    assert result.exit_code == 1, result.output
    assert "users.name: SYN101" in result.output
    assert f"{pkg}/services.py:2: SYN130" in result.output

    (tmp_path / "synalchemy.toml").write_text(
        (tmp_path / "synalchemy.toml").read_text()
        + '[checks]\nignore = ["SYN101", "formatted-sql"]\n'
    )
    result = runner.invoke(cli_app, ["check"])
    assert result.exit_code == 0, result.output

    listing = runner.invoke(cli_app, ["check", "--list"])
    assert "SYN201  tenant-filter-missing" in listing.output
