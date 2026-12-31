"""Names of the owned schema files, checked against the pattern of the configuration.

The key ``schemas.file_name`` of a configuration of format ``kleisis:configuration@2`` fixes the
name of each owned schema file, without its suffix. A contract file takes the name that the pattern
renders from the identifier of its binding: the pattern ``{name}.v{version}`` names the contract
``lab:configuration@2`` ``configuration.v2``. A support file, which binds no contract, carries a
version counter of its own, so its name follows the pattern with each placeholder read as its
grammar. Either name may end with one role, a word after a dot, such as ``declaration.v1.base``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import Path

from kleisis.contracts import parse_contract_identifier
from kleisis.domain.models import SchemaConvention
from kleisis.domain.registry import candidate_schemas, schema_identifier
from kleisis.findings import SCHEMA_FILE_NAME, Diagnostic, Finding, PendingFinding, pointer

PLACEHOLDERS = ("namespace", "name", "version")
"""The placeholders of a pattern, each the part of a contract identifier that it renders."""
REQUIRED_PLACEHOLDERS = ("name", "version")
"""The placeholders that each pattern holds, so that the name states the contract and its major."""

_WORD = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
_GRAMMAR = {
    "namespace": _WORD,
    "name": rf"{_WORD}(?:\.{_WORD})*",
    "version": r"[1-9][0-9]*",
}
"""The grammar of each placeholder, as the grammar of a contract identifier states it."""
_ROLE = rf"(?:\.(?!v[0-9]+\Z){_WORD})?"
"""An optional role after the versioned name: one word, which is no version segment."""
_TOKEN = re.compile(r"\{([^{}]*)\}")
_LITERAL = re.compile(r"[A-Za-z0-9_.-]*")


def pattern_defect(pattern: str) -> str | None:
    """Return the defect of a pattern as a clause, or ``None`` for a valid pattern.

    A valid pattern holds ``{name}`` and ``{version}`` once each, ``{namespace}`` at most once,
    and between them only letters, digits, ``_``, ``.`` and ``-``.
    """
    names = _TOKEN.findall(pattern)
    unknown = sorted(set(names) - set(PLACEHOLDERS))
    if unknown:
        return f"holds unknown placeholders: {', '.join(unknown)}"
    for placeholder in PLACEHOLDERS:
        count = names.count(placeholder)
        if count > 1 or (count == 0 and placeholder in REQUIRED_PLACEHOLDERS):
            return f"must hold {{{placeholder}}} once"
    if not all(_LITERAL.fullmatch(part) for part in _TOKEN.split(pattern)[::2]):
        return "may hold only letters, digits, '_', '.' and '-' beside its placeholders"
    return None


def _expression(pattern: str, values: dict[str, str]) -> re.Pattern[str]:
    """Return the expression of the names that ``pattern`` admits, each with an optional role.

    A placeholder with a value in ``values`` matches that value; any other matches its grammar.
    """
    parts = _TOKEN.split(pattern)
    pieces = [
        re.escape(part)
        if index % 2 == 0
        else re.escape(values[part])
        if part in values
        else f"(?:{_GRAMMAR[part]})"
        for index, part in enumerate(parts)
    ]
    return re.compile("".join(pieces) + _ROLE)


def render(pattern: str, identifier: str) -> str:
    """Return the name, without suffix, that ``pattern`` gives the contract ``identifier``.

    Examples
    --------
    >>> render("{name}.v{version}", "lab:configuration@2")
    'configuration.v2'
    >>> render("{name}.v{version}", "lab:view.next-act@8")
    'view.next-act.v8'
    """
    parts = parse_contract_identifier(identifier)
    values = {"namespace": parts.namespace, "name": parts.name, "version": str(parts.version)}
    return _TOKEN.sub(lambda match: values[match.group(1)], pattern)


def _stem(name: str, suffixes: Iterable[str]) -> tuple[str, str]:
    """Split a file name into its stem and the longest of ``suffixes`` that ends it."""
    suffix = max((item for item in suffixes if name.endswith(item)), key=len, default="")
    return name[: len(name) - len(suffix)], suffix


def name_finding(
    path: Path,
    schema_root: Path,
    identifier: str | None,
    pattern: str,
    exclude: Iterable[str],
    suffixes: Iterable[str],
    binding: str,
) -> PendingFinding | None:
    """Return the finding of a schema file whose name departs from ``pattern``, or ``None``.

    ``identifier`` is the contract that the file binds, or ``None`` for a support file. A file
    whose path below ``schema_root`` matches a pattern of ``exclude`` keeps any name.
    """
    relative = path.relative_to(schema_root).as_posix()
    if any(fnmatchcase(relative, item) for item in exclude):
        return None
    stem, suffix = _stem(path.name, suffixes)
    if identifier is None:
        if _expression(pattern, {}).fullmatch(stem):
            return None
        return PendingFinding(
            rule=SCHEMA_FILE_NAME,
            message=Diagnostic(
                "{} binds no contract, so its name must follow {}{}, "
                "with a version counter of its own and an optional role",
                (path, pattern, suffix),
            ),
            subject=path,
        )
    parts = parse_contract_identifier(identifier)
    values = {"namespace": parts.namespace, "name": parts.name, "version": str(parts.version)}
    if _expression(pattern, values).fullmatch(stem):
        return None
    return PendingFinding(
        rule=SCHEMA_FILE_NAME,
        message=Diagnostic(
            "{} binds {}, so its name must be {}{}, with an optional role before the suffix",
            (path, identifier, render(pattern, identifier), suffix),
        ),
        subject=path,
        locus=pointer("properties", binding, "const"),
    )


def pending_file_names(schema_root: Path, convention: SchemaConvention) -> list[PendingFinding]:
    """Return one finding per owned schema file whose name departs from the convention.

    A convention without ``file_name`` leaves every name free, so it yields no finding.
    """
    rule = convention.file_name
    if rule is None:
        return []
    findings = (
        name_finding(
            path,
            schema_root,
            schema_identifier(path, convention.binding),
            rule.pattern,
            rule.exclude,
            convention.suffixes,
            convention.binding,
        )
        for path in sorted(candidate_schemas(schema_root, convention.suffixes))
    )
    return [finding for finding in findings if finding is not None]


def file_name_findings(schema_root: Path, convention: SchemaConvention) -> list[Finding]:
    """Return the standalone reader's findings with their messages formatted."""
    return [finding.render() for finding in pending_file_names(schema_root, convention)]
