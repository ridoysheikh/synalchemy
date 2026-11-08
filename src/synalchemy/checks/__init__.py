"""Checks for common mistakes: in models (``synalchemy check``), in source files, in the
database (``--live``), and while the app runs (``debug = true``)."""

from synalchemy.checks.rules import CHECKS, GROUPS, RULES_KEY, Check, CheckingRules, rules_of

__all__ = [
    "CHECKS",
    "GROUPS",
    "RULES_KEY",
    "Check",
    "CheckingRules",
    "Finding",
    "check_live",
    "check_models",
    "check_tables",
    "rules_of",
    "scan_paths",
]


def __getattr__(name: str):  # the rest needs the model module, imported lazily
    if name in {"Finding", "check_models", "check_tables"}:
        from synalchemy.checks import models

        return getattr(models, name)
    if name == "check_live":
        from synalchemy.checks.live import check_live

        return check_live
    if name == "scan_paths":
        from synalchemy.checks.source import scan_paths

        return scan_paths
    raise AttributeError(name)
