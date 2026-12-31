"""Strict loading of YAML and JSON documents."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from io import StringIO
from pathlib import Path
from typing import Any

import yaml

from kleisis.errors import os_diagnostic
from kleisis.findings import Diagnostic, parser_path

MERGE_TAG = "tag:yaml.org,2002:merge"


class NonFiniteNumber(ValueError):
    """A document holds a number that JSON cannot represent, such as ``.inf`` or ``.nan``.

    Parameters
    ----------
    keys : tuple[str | int, ...]
        The keys and the positions that lead from the root of the document to the number.
    """

    def __init__(self, keys: tuple[str | int, ...]) -> None:
        self.keys = keys
        place = "/".join(str(key) for key in keys) or "the root"
        super().__init__(f"the number at {place} is not finite, which JSON cannot represent")


def _non_finite(
    value: object, keys: tuple[str | int, ...] = (), path: frozenset[int] = frozenset()
) -> Iterator[tuple[str | int, ...]]:
    """Yield the keys of each number that is not finite, in document order.

    ``path`` holds the identities of the containers above ``value``. A YAML alias can make a
    container hold itself, and the walk does not enter a container twice on one path.

    Examples
    --------
    >>> next(_non_finite({"a": [1, float("inf")]}))
    ('a', 1)
    >>> cycle: list[object] = [float("nan")]
    >>> cycle.append(cycle)
    >>> list(_non_finite(cycle))
    [(0,)]
    """
    if isinstance(value, float) and not math.isfinite(value):
        yield keys
    elif isinstance(value, dict | list) and id(value) not in path:
        inner = path | {id(value)}
        items = value.items() if isinstance(value, dict) else enumerate(value)
        for key, item in items:
            yield from _non_finite(item, (*keys, key), inner)


class UniqueKeyLoader(yaml.SafeLoader):
    """A safe YAML loader that rejects duplicate mapping keys and merge keys."""


def _unique_mapping(
    loader: UniqueKeyLoader, node: yaml.nodes.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        if key_node.tag == MERGE_TAG:
            # A merge key belongs to YAML 1.1: a YAML 1.2 reader takes `<<` as an ordinary key, so
            # the document would state different keys to different readers.
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "found a merge key `<<`, which a YAML 1.2 reader reads as an ordinary key; "
                "write the merged keys out",
                key_node.start_mark,
            )
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _unique_mapping,
)


class _YamlStream(StringIO):
    """Supply PyYAML with the repository name for each mark in a parser diagnostic."""

    def __init__(self, path: Path) -> None:
        super().__init__(path.read_text(encoding="utf-8"))
        self.name = parser_path(path)


def read_error(error: Exception) -> str | Diagnostic:
    """Keep OS filenames separate from the parser's already named marks."""
    return os_diagnostic(error) if isinstance(error, OSError) else str(error)


def load_document(path: Path) -> Any:
    """Load JSON strictly and YAML without duplicate mapping keys or merge keys.

    Raises
    ------
    NonFiniteNumber
        If the document holds a number that is not finite; the error names its keys.
    ValueError
        If the document holds another value that JSON cannot represent.
    """
    if path.suffix.lower() == ".json":
        value = json.loads(path.read_text(encoding="utf-8"))
    else:
        with _YamlStream(path) as stream:
            value = yaml.load(stream, Loader=UniqueKeyLoader)
    try:
        json.dumps(value, allow_nan=False)
    except ValueError:
        for keys in _non_finite(value):
            raise NonFiniteNumber(keys) from None
        raise
    return value
