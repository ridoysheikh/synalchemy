"""Exception types raised by SynAlchemy."""

from __future__ import annotations


class SynAlchemyError(Exception):
    """Base class for every SynAlchemy error."""


class ConfigError(SynAlchemyError):
    """The configuration is missing, malformed, or refers to an unknown database."""


class RoutingError(SynAlchemyError):
    """A statement can't be routed to exactly one database."""


class ChainError(SynAlchemyError):
    """The revision files of a database don't form a single linear chain."""


class MigrationError(SynAlchemyError):
    """Applying, reverting, or generating a migration failed."""


class ScriptError(SynAlchemyError):
    """A ``.sql`` script couldn't be read, or failed."""


class CheckError(SynAlchemyError):
    """A runtime check failed while ``[checks] mode = "raise"``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code} {message}")
        self.code = code


class SynAlchemyWarning(UserWarning):
    """Base class for every warning SynAlchemy emits."""


class CheckWarning(SynAlchemyWarning):
    """A check found a likely mistake. ``code`` is the check, e.g. ``"SYN201"``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code} {message}")
        self.code = code
