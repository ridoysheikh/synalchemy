"""SynAlchemy: async multi-database toolkit for SQLAlchemy 2.x."""

from synalchemy.checks.rules import CheckingRules
from synalchemy.config import DEFAULT_DB, ChecksConfig, Config, DatabaseConfig
from synalchemy.core import SynAlchemy
from synalchemy.default import DefaultSynAlchemy, db
from synalchemy.exceptions import (
    ChainError,
    CheckError,
    CheckWarning,
    ConfigError,
    MigrationError,
    RoutingError,
    ScriptError,
    SynAlchemyError,
    SynAlchemyWarning,
)
from synalchemy.model import DB_NAME_KEY, DBNameMixin, Model, db_name_of

__version__ = "0.5.0"

__all__ = [
    "DB_NAME_KEY",
    "DEFAULT_DB",
    "ChainError",
    "CheckError",
    "CheckWarning",
    "CheckingRules",
    "ChecksConfig",
    "Config",
    "ConfigError",
    "DBNameMixin",
    "DatabaseConfig",
    "DefaultSynAlchemy",
    "MigrationError",
    "Model",
    "RoutingError",
    "ScriptError",
    "SynAlchemy",
    "SynAlchemyError",
    "SynAlchemyWarning",
    "__version__",
    "db",
    "db_name_of",
]
