"""Source scan: SQL strings built with values formatted in (a SQL injection risk)."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from synalchemy.checks.models import Finding

#: Functions whose first argument is SQL text that SQLAlchemy sends as written.
_RAW_SQL = {"text", "literal_column", "exec_driver_sql"}
_SKIP_DIRS = {
    "__pycache__",
    "node_modules",
    "site-packages",
    "venv",
    "env",
    "build",
    "dist",
}
_IGNORE_RE = re.compile(r"#\s*(?:synalchemy:\s*ignore\[([^\]]*)\]|noqa\b(?::\s*([\w, ]+))?)")


def _formatting(node: ast.AST) -> str | None:
    """How ``node`` builds a string from values, or None if it's a plain constant."""
    if isinstance(node, ast.JoinedStr):
        values = [v.value for v in node.values if isinstance(v, ast.FormattedValue)]
        # f"{TABLE}" with module constants is a common, safe pattern
        if values and not all(isinstance(v, ast.Name) and v.id.isupper() for v in values):
            return "an f-string"
    if (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, (ast.Mod, ast.Add))
        and not (isinstance(node.left, ast.Constant) and isinstance(node.right, ast.Constant))
    ):
        return "'%' formatting" if isinstance(node.op, ast.Mod) else "string concatenation"
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
    ):
        return "str.format()"
    return None


def _ignored(line: str) -> bool:
    match = _IGNORE_RE.search(line)
    if not match:
        return False
    codes = match.group(1) if match.group(1) is not None else match.group(2)
    if codes is None:  # a bare noqa comment
        return True
    return any(c.strip().upper() in {"SYN130", "FORMATTED-SQL"} for c in codes.split(","))


def scan_source(source: str, filename: str) -> list[Finding]:
    """Findings for one file's source text."""
    try:
        tree = ast.parse(source, filename)
    except SyntaxError:
        return []
    lines = source.splitlines()
    findings = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name not in _RAW_SQL:
            continue
        how = _formatting(node.args[0])
        if how is None:
            continue
        line = lines[node.lineno - 1] if node.lineno <= len(lines) else ""
        if _ignored(line):
            continue
        findings.append(
            Finding(
                "SYN130",
                f"{filename}:{node.lineno}",
                f"{name}() gets SQL built with {how}. A value from a user can then change "
                f'the query. Use bind parameters: text("... WHERE id = :id").bindparams(id=x).',
            )
        )
    return findings


def iter_python_files(paths: Iterable[Path], exclude: Iterable[Path] = ()) -> Iterator[Path]:
    excluded = [p.resolve() for p in exclude]
    for path in paths:
        if path.is_file() and path.suffix == ".py":
            yield path
            continue
        for file in sorted(path.rglob("*.py")):
            parts = file.relative_to(path).parts[:-1]
            if any(p in _SKIP_DIRS or p.startswith(".") for p in parts):
                continue
            resolved = file.resolve()
            if any(resolved.is_relative_to(e) for e in excluded):
                continue
            yield file


def scan_paths(paths: Iterable[Path], root: Path, exclude: Iterable[Path] = ()) -> list[Finding]:
    """Scan every ``.py`` file under ``paths``; locations are shown relative to ``root``."""
    findings = []
    for file in iter_python_files(paths, exclude):
        try:
            shown = str(file.resolve().relative_to(root.resolve()))
        except ValueError:
            shown = str(file)
        findings.extend(scan_source(file.read_text("utf-8", errors="replace"), shown))
    return findings
