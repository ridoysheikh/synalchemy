"""Configuration loading."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

from synalchemy.engines import POOL_KINDS, for_driver, sqlite_file
from synalchemy.exceptions import ConfigError

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

DEFAULT_DB = "default"

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ENV_DB_URL_RE = re.compile(r"^SYNALCHEMY_DB_(?P<name>[A-Z][A-Z0-9_]*)_URL$")
_INTERPOLATION_RE = re.compile(r"\$\{(?P<var>[A-Za-z_][A-Za-z0-9_]*)(?::-(?P<default>[^}]*))?\}")

# Driver picked when a URL names only the backend, e.g. ``postgresql://``.
_ASYNC_DRIVERS = {
    "postgresql": "asyncpg",
    "sqlite": "aiosqlite",
    "mysql": "aiomysql",
    "mariadb": "aiomysql",
    "mssql": "aioodbc",
    "oracle": "oracledb",
}

# Engine options that environment variables can set; their text is converted to the type.
_INT_OPTIONS = {"pool_size", "max_overflow", "pool_timeout", "pool_recycle"}
_BOOL_OPTIONS = {
    "echo",
    "echo_pool",
    "pool_pre_ping",
    "pool_use_lifo",
    "create_if_missing",
    "export",
    "debug",
}
_TRUE, _FALSE = {"1", "true", "yes", "on"}, {"0", "false", "no", "off", ""}


def _coerce(key: str, value: Any, where: str) -> Any:
    """Turn ``"5"`` / ``"true"`` from an environment variable into ``5`` / ``True``."""
    if not isinstance(value, str):
        return value
    text = value.strip().lower()
    if key in _INT_OPTIONS:
        try:
            return int(text)
        except ValueError:
            raise ConfigError(f"{where}: {key} must be a whole number, got {value!r}.") from None
    if key in _BOOL_OPTIONS:
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
        raise ConfigError(f"{where}: {key} must be true or false, got {value!r}.")
    return value


def _reject_unknown(cls: type, data: Mapping[str, Any], label: str) -> None:
    """Config keys are the fields of ``cls``, except ``root``, which is set by the loader."""
    unknown = set(data) - ({f.name for f in fields(cls)} - {"root"})
    if unknown:
        raise ConfigError(f"Unknown {label} key(s): {', '.join(sorted(unknown))}.")


def _sql_files(value: Any, where: str) -> list[str]:
    """``after_migrate``: a ``.sql`` path or a list of them; empty entries mean not set."""
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not all(
        isinstance(item, str) and (not item or item.lower().endswith(".sql")) for item in items
    ):
        raise ConfigError(f"{where}: after_migrate takes .sql file paths, got {value!r}.")
    return [item for item in items if item]


def to_async_url(url: str) -> str:
    """Return ``url`` with an async driver filled in when none is given."""
    try:
        parsed = make_url(url)
    except Exception as exc:
        raise ConfigError(f"Invalid database URL {url!r}: {exc}") from exc
    backend, _, driver = parsed.drivername.partition("+")
    if backend == "postgres":
        backend = "postgresql"
    if not driver:
        driver = _ASYNC_DRIVERS.get(backend, "")
    drivername = f"{backend}+{driver}" if driver else backend
    return for_driver(parsed.set(drivername=drivername)).render_as_string(hide_password=False)


@dataclass(repr=False)
class DatabaseConfig:
    """Settings for one named database."""

    name: str
    url: str
    sync_url: str | None = None
    migration_url: str | None = None
    pool: str | None = None
    create_if_missing: bool = False
    engine_options: dict[str, Any] = field(default_factory=dict)
    after_migrate: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not _NAME_RE.match(self.name):
            raise ConfigError(
                f"Invalid database name {self.name!r}: use lowercase letters, digits and "
                "underscores, starting with a letter."
            )
        self.url = to_async_url(self.url)
        # An empty value (an unset ``${VAR:-}``) means "not set".
        if self.sync_url:
            self.sync_url = for_driver(make_url(self.sync_url)).render_as_string(
                hide_password=False
            )
        else:
            self.sync_url = None
        self.migration_url = to_async_url(self.migration_url) if self.migration_url else None
        self.pool = (self.pool or "").strip().lower() or None
        self.create_if_missing = _coerce("create_if_missing", self.create_if_missing, self.name)
        self.engine_options = {
            key: _coerce(key, value, self.name) for key, value in self.engine_options.items()
        }
        _check_pool(self.pool, self.name)
        self.after_migrate = _sql_files(self.after_migrate, self.name)

    def __repr__(self) -> str:
        safe_url = make_url(self.url).render_as_string(hide_password=True)
        return f"DatabaseConfig(name={self.name!r}, url={safe_url!r})"

    @property
    def backend(self) -> str:
        return make_url(self.url).get_backend_name()

    @classmethod
    def parse(cls, name: str, value: Any) -> DatabaseConfig:
        """Build from a URL string, a mapping, or an existing ``DatabaseConfig``."""
        if isinstance(value, DatabaseConfig):
            return value
        if isinstance(value, str):
            return cls(name=name, url=value)
        if isinstance(value, Mapping):
            options = dict(value)
            url = options.pop("url", None)
            if not url:
                raise ConfigError(f"Database {name!r} has no 'url'.")
            engine_options = dict(options.pop("engine_options", {}))
            keys = ("sync_url", "migration_url", "pool", "after_migrate")
            known = {k: options.pop(k) for k in keys if k in options}
            create = options.pop("create_if_missing", False)
            engine_options.update(options)  # any other key goes to the engine
            return cls(
                name=name,
                url=url,
                create_if_missing=create,
                engine_options=engine_options,
                **known,
            )
        raise ConfigError(f"Database {name!r} must be a URL string or a table, got {value!r}.")


@dataclass
class SchemaConfig:
    """``[schema]``: the JSON schema files other services read."""

    export: bool = False
    dir: Path = Path("schema")
    root: Path = field(default_factory=Path.cwd, repr=False)

    def __post_init__(self) -> None:
        self.export = _coerce("export", self.export, "schema")
        self.dir = Path(self.dir)

    @property
    def path(self) -> Path:
        return self.dir if self.dir.is_absolute() else self.root / self.dir

    @classmethod
    def parse(cls, value: Any, root: Path) -> SchemaConfig:
        if isinstance(value, SchemaConfig):
            value.root = root
            return value
        if not isinstance(value, Mapping):
            raise ConfigError("'schema' must be a table: export = true, dir = \"schema\".")
        _reject_unknown(cls, value, "[schema]")
        return cls(**value, root=root)


_CHECK_MODES = ("warn", "raise")


@dataclass
class ChecksConfig:
    """``[checks]``: how ``synalchemy check`` and the ``debug = true`` warnings behave."""

    mode: str = "warn"
    ignore: list[str] = field(default_factory=list)
    n_plus_one: int = 5
    repeated: int = 10
    paths: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        from synalchemy.checks.rules import resolve_codes

        self.mode = str(self.mode).strip().lower()
        if self.mode not in _CHECK_MODES:
            raise ConfigError(f"checks: mode must be 'warn' or 'raise', got {self.mode!r}.")
        if isinstance(self.ignore, str):
            self.ignore = [self.ignore]
        if isinstance(self.paths, str):
            self.paths = [self.paths]
        self.ignored = resolve_codes(self.ignore, "checks.ignore")
        for key in ("n_plus_one", "repeated"):
            value = getattr(self, key)
            if isinstance(value, bool) or not isinstance(value, int) or value < 2:
                raise ConfigError(f"checks: {key} must be a whole number of at least 2.")

    @classmethod
    def parse(cls, value: Any) -> ChecksConfig:
        if isinstance(value, ChecksConfig):
            return value
        if not isinstance(value, Mapping):
            raise ConfigError("'checks' must be a table, e.g. mode = \"warn\".")
        _reject_unknown(cls, value, "[checks]")
        return cls(**value)


@dataclass
class Config:
    """Full SynAlchemy configuration."""

    databases: dict[str, DatabaseConfig]
    models: list[str] = field(default_factory=list)
    env_file: str | None = None
    app: str | None = None
    metadata: str | None = None
    migrations_dir: Path = Path("migrations")
    version_table: str = "synalchemy_version"
    exclude_tables: list[str] = field(default_factory=list)
    engine_defaults: dict[str, Any] = field(default_factory=dict)
    schema: SchemaConfig = field(default_factory=SchemaConfig)
    debug: bool = False
    checks: ChecksConfig = field(default_factory=ChecksConfig)
    after_migrate: list[str] = field(default_factory=list)
    root: Path = field(default_factory=Path.cwd)

    def __post_init__(self) -> None:
        self.databases = {
            name: DatabaseConfig.parse(name, value) for name, value in self.databases.items()
        }
        if DEFAULT_DB not in self.databases:
            raise ConfigError(
                f"A {DEFAULT_DB!r} database is required. Set it in the config file, "
                f"SYNALCHEMY_DB_DEFAULT_URL or DATABASE_URL."
            )
        defaults = {
            key: _coerce(key, value, "engine_defaults")
            for key, value in self.engine_defaults.items()
        }
        default_pool = (defaults.pop("pool", None) or "").strip().lower() or None
        _check_pool(default_pool, "engine_defaults")
        for db in self.databases.values():
            db.engine_options = {**defaults, **db.engine_options}
            if db.pool is None:
                db.pool = default_pool
        self.migrations_dir = Path(self.migrations_dir)
        self.root = Path(self.root)
        self.schema = SchemaConfig.parse(self.schema, self.root)
        self.debug = _coerce("debug", self.debug, "debug")
        self.checks = ChecksConfig.parse(self.checks)
        self.after_migrate = _sql_files(self.after_migrate, "config")
        # A relative SQLite file is relative to the config file, like `migrations_dir`,
        # so the app and the CLIs find it from any folder.
        for db in self.databases.values():
            db.url = _anchor_sqlite(db.url, self.root)
            if db.sync_url:
                db.sync_url = _anchor_sqlite(db.sync_url, self.root)
            if db.migration_url:
                db.migration_url = _anchor_sqlite(db.migration_url, self.root)

    @property
    def migrations_path(self) -> Path:
        if self.migrations_dir.is_absolute():
            return self.migrations_dir
        return self.root / self.migrations_dir

    def after_migrate_scripts(self, name: str) -> list[Path]:
        """Scripts to run on ``name``: the shared ones, then its own."""
        files = [*self.after_migrate, *self.database(name).after_migrate]
        return [self.root / file for file in files]

    def label(self, path: Path) -> str:
        """``path`` as shown to the user: relative to the config file when inside it."""
        return str(path.relative_to(self.root) if path.is_relative_to(self.root) else path)

    @property
    def names(self) -> list[str]:
        return list(self.databases)

    def database(self, name: str) -> DatabaseConfig:
        try:
            return self.databases[name]
        except KeyError:
            known = ", ".join(sorted(self.databases))
            raise ConfigError(f"Unknown database {name!r}. Configured: {known}.") from None

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], *, root: Path | None = None) -> Config:
        data = {("debug" if key == "DEBUG" else key): value for key, value in data.items()}
        _reject_unknown(cls, data, "config")
        values = dict(data)
        databases = values.pop("databases", None) or {}
        if not isinstance(databases, Mapping):
            raise ConfigError("'databases' must be a table of name = url / options.")
        models = values.pop("models", [])
        if isinstance(models, str):
            models = [models]
        return cls(
            databases=dict(databases),
            models=list(models),
            root=root or Path.cwd(),
            **values,
        )

    @classmethod
    def load(
        cls,
        path: str | os.PathLike[str] | None = None,
        *,
        env: Mapping[str, str] | None = None,
        **overrides: Any,
    ) -> Config:
        """Load config from file, environment and ``overrides``; later sources win."""
        env = os.environ if env is None else env
        file_data, root = _read_file(path, env)
        env_file = file_data.get("env_file")
        if env_file:
            env = {**read_env_file(root / _interpolate(env_file, env)), **env}
        data = _interpolate(file_data, env)
        data["databases"] = dict(data.get("databases") or {})

        for key, value in env.items():
            match = _ENV_DB_URL_RE.match(key)
            if match and value:
                name = match["name"].lower()
                current = data["databases"].get(name)
                if isinstance(current, Mapping):
                    data["databases"][name] = {**current, "url": value}
                else:
                    data["databases"][name] = value
        if DEFAULT_DB not in data["databases"] and env.get("DATABASE_URL"):
            data["databases"][DEFAULT_DB] = env["DATABASE_URL"]
        if env.get("SYNALCHEMY_MODELS"):
            data["models"] = [m.strip() for m in env["SYNALCHEMY_MODELS"].split(",") if m.strip()]
        if env.get("SYNALCHEMY_APP"):
            data["app"] = env["SYNALCHEMY_APP"]
        if env.get("SYNALCHEMY_DEBUG"):
            data["debug"] = env["SYNALCHEMY_DEBUG"]
        if env.get("SYNALCHEMY_MIGRATIONS_DIR"):
            data["migrations_dir"] = env["SYNALCHEMY_MIGRATIONS_DIR"]

        for key, value in overrides.items():
            if key == "databases":
                data["databases"].update(value)
            else:
                data[key] = value
        return cls.from_mapping(data, root=root)


def _anchor_sqlite(url: str, root: Path) -> str:
    file = sqlite_file(url)
    if file is None or Path(file).is_absolute():
        return url
    return make_url(url).set(database=str(root / file)).render_as_string(hide_password=False)


def _check_pool(pool: str | None, where: str) -> None:
    if pool is not None and pool not in POOL_KINDS:
        raise ConfigError(f"{where}: pool must be one of {', '.join(POOL_KINDS)}; got {pool!r}.")


def find_config_file(env: Mapping[str, str] | None = None) -> Path | None:
    """Return the config file that :meth:`Config.load` would read, if any.

    Looks in the current folder, then each parent, for ``synalchemy.toml`` or a
    ``pyproject.toml`` with a ``[tool.synalchemy]`` table.
    """
    env = os.environ if env is None else env
    if env.get("SYNALCHEMY_CONFIG"):
        return Path(env["SYNALCHEMY_CONFIG"])
    for folder in (Path.cwd(), *Path.cwd().parents):
        candidate = folder / "synalchemy.toml"
        if candidate.is_file():
            return candidate
        candidate = folder / "pyproject.toml"
        if candidate.is_file() and _section(candidate, explicit=False) is not None:
            return candidate
    return None


def read_env_file(path: Path) -> dict[str, str]:
    """``KEY=value`` lines of a ``.env`` file. A missing file reads as empty.

    Blank lines and ``#`` comments are skipped, ``export`` is allowed, and matching
    quotes around a value are removed.
    """
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw in path.read_text("utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


def _read_file(
    path: str | os.PathLike[str] | None, env: Mapping[str, str]
) -> tuple[dict[str, Any], Path]:
    if path is None:
        found = find_config_file(env)
        if found is None:
            return {}, Path.cwd()
        explicit = bool(env.get("SYNALCHEMY_CONFIG"))
    else:
        found, explicit = Path(path), True
    if not found.is_file():
        raise ConfigError(f"Config file not found: {found}")
    return dict(_section(found, explicit=explicit) or {}), found.resolve().parent


def _section(path: Path, *, explicit: bool) -> dict[str, Any] | None:
    try:
        raw = tomllib.loads(path.read_text("utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Can't parse {path}: {exc}") from exc
    if path.name == "pyproject.toml":
        section = raw.get("tool", {}).get("synalchemy")
        if section is None and explicit:
            raise ConfigError(f"{path} has no [tool.synalchemy] table.")
        return section
    return raw.get("synalchemy", raw)


def _interpolate(value: Any, env: Mapping[str, str]) -> Any:
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            var, default = match["var"], match["default"]
            value = env.get(var)
            if default is not None:
                return value or default  # like the shell: unset or empty -> fallback
            if value is not None:
                return value
            raise ConfigError(f"Environment variable {var!r} is not set (used in config).")

        return _INTERPOLATION_RE.sub(replace, value)
    if isinstance(value, Mapping):
        return {key: _interpolate(item, env) for key, item in value.items()}
    if isinstance(value, list):
        return [_interpolate(item, env) for item in value]
    return value
