"""Schema discovery and deterministic registry serialization."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Any, cast

import yaml

from kleisis.contracts import is_contract_identifier
from kleisis.domain.documents import load_document, read_error
from kleisis.domain.keywords import KEYWORD
from kleisis.domain.models import (
    DEFAULT_BINDING,
    DEFAULT_CONVENTION,
    DEFAULT_SCHEMA_SUFFIXES,
    Registry,
    SchemaConvention,
    safe_relative_path,
)
from kleisis.domain.references import is_absolute_uri, root_identifier
from kleisis.errors import RegistryError, SchemaClosureError
from kleisis.findings import (
    CONTRACT_BINDING,
    CONTRACT_DUPLICATE,
    CONTRACT_IDENTIFIER,
    PATH_ABSENT,
    PATH_ESCAPE,
    REGISTRY_INVALID,
    RESOURCES_CONFLICTING_BYTES,
    SCHEMA_UNREADABLE,
    Diagnostic,
    KeyPath,
    Rule,
    pointer,
)


def binding_locus(binding: str = DEFAULT_BINDING) -> str:
    """Return the locus of the contract identifier that a schema declares under ``binding``."""
    return pointer("properties", binding, "const")


BINDING_LOCUS = binding_locus()
"""The locus of the contract identifier that a schema declares under the default binding."""
IDENTIFIER_LOCUS = pointer("$id")
"""The locus of the absolute identifier that a schema declares at its root."""
REGISTRY_FORMAT = "kleisis:schema-registry@2"
"""The format identifier that a registry declares in its first key ``_schema``."""
_REGISTRY_FIELDS = {"_schema", "schemas", "exports", "resources", "keywords"}
_LEGACY_REGISTRY_FIELDS = {
    1: {"schema_version", "schemas", "exports"},
    2: {"schema_version", "schemas", "exports", "resources"},
}


def _load_mapping(path: Path, rule: Rule) -> dict[str, Any]:
    try:
        value = load_document(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        raise RegistryError(
            Diagnostic("cannot read {}: {}", (path, read_error(exc))), rule=rule, subject=path
        ) from exc
    except (KeyError, IndexError) as exc:
        # The constructors of PyYAML raise these on a malformed tagged scalar, such as
        # `!!bool maybe`, instead of a YAMLError.
        raise RegistryError(
            Diagnostic("cannot read {}: malformed tagged scalar ({!r})", (path, str(exc))),
            rule=rule,
            subject=path,
        ) from exc
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise RegistryError(
            Diagnostic("{} must contain a mapping", (path,)), rule=rule, subject=path
        )
    return cast(dict[str, Any], value)


def schema_identifier(path: Path, binding: str = DEFAULT_BINDING) -> str | None:
    """Read the logical contract of a concrete schema, or identify a support schema.

    ``binding`` names the root property that carries the contract identifier.
    """
    schema = _load_mapping(path, SCHEMA_UNREADABLE)
    properties = schema.get("properties")
    required = schema.get("required")
    has_property = isinstance(properties, dict) and binding in properties
    requires_property = isinstance(required, list) and binding in required
    if not has_property and not requires_property:
        return None
    if not isinstance(properties, dict) or binding not in properties:
        raise RegistryError(
            Diagnostic("{} requires {} but has no {} property mapping", (path, binding, binding)),
            rule=CONTRACT_BINDING,
            subject=path,
            locus=pointer("properties", binding),
        )
    declared = properties[binding]
    if not isinstance(declared, dict):
        raise RegistryError(
            Diagnostic("{} has an invalid {} property mapping", (path, binding)),
            rule=CONTRACT_BINDING,
            subject=path,
            locus=pointer("properties", binding),
        )
    identifier = declared.get("const")
    if not isinstance(identifier, str) or not identifier.strip():
        raise RegistryError(
            Diagnostic("{} has no non-empty properties.{}.const", (path, binding)),
            rule=CONTRACT_BINDING,
            subject=path,
            locus=binding_locus(binding),
        )
    if not is_contract_identifier(identifier):
        raise RegistryError(
            Diagnostic(
                "{} binds {!r}, which is no contract identifier: "
                "write <namespace>:<name>@<version>",
                (path, identifier),
            ),
            rule=CONTRACT_IDENTIFIER,
            subject=path,
            locus=binding_locus(binding),
        )
    if not requires_property:
        raise RegistryError(
            Diagnostic("{} does not require {} at the root", (path, binding)),
            rule=CONTRACT_BINDING,
            subject=path,
            locus=pointer("required"),
        )
    return identifier


def discover_owned_schemas(
    project_root: Path, schema_root: Path, convention: SchemaConvention = DEFAULT_CONVENTION
) -> dict[str, PurePosixPath]:
    """Discover every concrete schema below the configured owned-schema root.

    ``convention`` fixes the name endings of the schema files and the binding of a contract.
    The absence of that root is reported without subject; the caller names its declaration.
    """
    if not schema_root.is_dir():
        raise RegistryError(
            Diagnostic("owned schema directory is absent: {}", (schema_root,)),
            rule=PATH_ABSENT,
            locus=pointer("paths", "owned_schemas"),
        )
    result: dict[str, PurePosixPath] = {}
    for path in sorted(candidate_schemas(schema_root, convention.suffixes)):
        identifier = schema_identifier(path, convention.binding)
        if identifier is None:
            continue
        relative = PurePosixPath(path.relative_to(project_root).as_posix())
        previous = result.get(identifier)
        if previous is not None:
            raise RegistryError(
                f"duplicate schema identifier {identifier!r}: {previous} and {relative}",
                rule=CONTRACT_DUPLICATE,
                subject=path,
                locus=binding_locus(convention.binding),
            )
        result[identifier] = relative
    return result


def candidate_schemas(
    root: Path, suffixes: tuple[str, ...] = DEFAULT_SCHEMA_SUFFIXES
) -> list[Path]:
    """Return files whose names end with one of ``suffixes``, which mark JSON Schema candidates."""
    return [
        path
        for path in root.rglob("*")
        if path.is_file() and any(path.name.endswith(suffix) for suffix in suffixes)
    ]


def _registry_paths(path: Path, value: object, field_name: str) -> dict[str, PurePosixPath]:
    if not isinstance(value, dict):
        raise RegistryError(
            Diagnostic("{} must contain a {} mapping", (path, field_name)),
            subject=path,
            locus=pointer(field_name),
        )
    result: dict[str, PurePosixPath] = {}
    for key, target in value.items():
        if not isinstance(key, str) or not key:
            raise RegistryError(
                Diagnostic("{} contains an invalid {} key", (path, field_name)),
                subject=path,
                locus=pointer(field_name),
            )
        place = KeyPath((field_name, key))
        try:
            result[key] = safe_relative_path(target, place)
        except SchemaClosureError as exc:
            # An escape keeps its rule; any other fault of a path is a fault of the registry.
            rule = exc.findings[0].rule
            raise RegistryError(
                str(exc),
                rule=rule if rule is PATH_ESCAPE else REGISTRY_INVALID,
                subject=path,
                locus=place.pointer,
            ) from exc
    return result


def _registry_version(path: Path, root: dict[str, Any]) -> tuple[int, set[str]]:
    """Return the layout version of a registry and the fields that this layout admits.

    A registry declares ``_schema: kleisis:schema-registry@2``. The legacy marker
    ``schema_version`` of value 1 or 2 is still read, since a consumer cannot regenerate the
    registry of a dependency or a child repository.
    """
    expected = f"write _schema: {REGISTRY_FORMAT}"
    if "_schema" in root:
        if "schema_version" in root:
            raise RegistryError(
                Diagnostic(
                    "{} declares both _schema and schema_version; {} alone", (path, expected)
                ),
                subject=path,
                locus=pointer("schema_version"),
            )
        if root["_schema"] != REGISTRY_FORMAT:
            raise RegistryError(
                Diagnostic("{} declares _schema {}; {}", (path, repr(root["_schema"]), expected)),
                subject=path,
                locus=pointer("_schema"),
            )
        return 2, _REGISTRY_FIELDS
    if "schema_version" not in root:
        raise RegistryError(
            Diagnostic("{} declares no _schema; {}", (path, expected)),
            subject=path,
            locus=pointer("_schema"),
        )
    version = root["schema_version"]
    if type(version) is not int or version not in _LEGACY_REGISTRY_FIELDS:
        raise RegistryError(
            Diagnostic(
                "{} declares an unsupported schema_version {}; {}", (path, repr(version), expected)
            ),
            subject=path,
            locus=pointer("schema_version"),
        )
    return version, _LEGACY_REGISTRY_FIELDS[version]


def _require_identifiers(path: Path, identifiers: Iterable[str], field_name: str) -> None:
    """Reject the first key of ``schemas`` or entry of ``exports`` outside the grammar."""
    for identifier in identifiers:
        if not is_contract_identifier(identifier):
            raise RegistryError(
                Diagnostic(
                    "{} {} holds {!r}, which is no contract identifier: "
                    "write <namespace>:<name>@<version>",
                    (path, field_name, identifier),
                ),
                rule=CONTRACT_IDENTIFIER,
                subject=path,
                locus=pointer(field_name),
            )


def load_registry(path: Path) -> Registry:
    """Load and validate a generated registry, in its current or its legacy format."""
    root = _load_mapping(path, REGISTRY_INVALID)
    version, fields = _registry_version(path, root)
    unknown = sorted(set(root) - fields)
    if unknown:
        raise RegistryError(
            Diagnostic("{} contains unknown fields: {}", (path, ", ".join(unknown))), subject=path
        )
    schemas = _registry_paths(path, root.get("schemas"), "schemas")
    _require_identifiers(path, schemas, "schemas")
    raw_exports = root.get("exports", [])
    if not isinstance(raw_exports, list) or not all(
        isinstance(identifier, str) and identifier for identifier in raw_exports
    ):
        raise RegistryError(
            Diagnostic("{} exports must be a sequence of identifiers", (path,)),
            subject=path,
            locus=pointer("exports"),
        )
    exports = tuple(cast(list[str], raw_exports))
    _require_identifiers(path, exports, "exports")
    if len(exports) != len(set(exports)):
        raise RegistryError(
            Diagnostic("{} exports contains duplicates", (path,)),
            subject=path,
            locus=pointer("exports"),
        )
    missing = sorted(set(exports) - set(schemas))
    if missing:
        raise RegistryError(
            Diagnostic(
                "{} exports identifiers absent from schemas: {}", (path, ", ".join(missing))
            ),
            subject=path,
            locus=pointer("exports"),
        )
    resources: dict[str, PurePosixPath] = {}
    if version >= 2:
        # An absent map reads as an empty one, as the decision on tool roles states for readers.
        resources = _registry_paths(path, root.get("resources", {}), "resources")
        relative = sorted(uri for uri in resources if not is_absolute_uri(uri))
        if relative:
            raise RegistryError(
                Diagnostic(
                    "{} resources keys must be absolute URIs: {}", (path, ", ".join(relative))
                ),
                subject=path,
                locus=pointer("resources"),
            )
    return Registry(
        schemas=schemas,
        exports=exports,
        resources=resources,
        schema_version=version,
        keywords=_registry_keywords(path, root.get("keywords", {})),
    )


def _registry_keywords(path: Path, value: object) -> dict[str, str]:
    """Return the keywords of a registry, each named `x-<words>` with a non-empty description."""
    if not isinstance(value, dict):
        raise RegistryError(
            Diagnostic("{} must contain a keywords mapping", (path,)),
            subject=path,
            locus=pointer("keywords"),
        )
    for name, description in value.items():
        valid_name = isinstance(name, str) and KEYWORD.fullmatch(name) is not None
        if not valid_name or not isinstance(description, str) or not description.strip():
            raise RegistryError(
                Diagnostic(
                    "{} keywords holds {}, which must be named x-<words> and described",
                    (path, repr(name)),
                ),
                subject=path,
                locus=pointer("keywords", str(name)),
            )
    return cast(dict[str, str], dict(value))


def resource_map(root: Path, files: Iterable[Path]) -> dict[str, PurePosixPath]:
    """Map each absolute root ``$id`` among ``files`` to its path relative to ``root``.

    The first file declaring an identifier keeps the entry. A later file may declare the same
    identifier only with identical bytes.
    """
    result: dict[str, PurePosixPath] = {}
    resolved_root = root.resolve()
    for path in files:
        identifier = root_identifier(_load_mapping(path, SCHEMA_UNREADABLE))
        if identifier is None:
            continue
        relative = PurePosixPath(path.resolve().relative_to(resolved_root).as_posix())
        previous = result.get(identifier)
        if previous is None:
            result[identifier] = relative
        elif (resolved_root / Path(previous)).read_bytes() != path.read_bytes():
            raise RegistryError(
                f"duplicate $id {identifier!r} names different bytes: {previous} and {relative}",
                rule=RESOURCES_CONFLICTING_BYTES,
                subject=path,
                locus=IDENTIFIER_LOCUS,
            )
    return result


def registry_bytes(registry: Registry) -> bytes:
    """Serialize a registry in its current format, with ``_schema`` first and stable key order."""
    lines = ["# Generated by kleisis; do not edit by hand.", f"_schema: {REGISTRY_FORMAT}"]
    if registry.schemas:
        lines.append("schemas:")
        for identifier, target in sorted(registry.schemas.items()):
            lines.append(f"  {json.dumps(identifier)}: {json.dumps(target.as_posix())}")
    else:
        lines.append("schemas: {}")
    if registry.exports:
        lines.append("exports:")
        for identifier in sorted(registry.exports):
            lines.append(f"  - {json.dumps(identifier)}")
    else:
        lines.append("exports: []")
    if registry.resources:
        lines.append("resources:")
        for uri, target in sorted(registry.resources.items()):
            lines.append(f"  {json.dumps(uri)}: {json.dumps(target.as_posix())}")
    else:
        lines.append("resources: {}")
    # Written only when declared, so that a registry without keywords keeps its bytes.
    if registry.keywords:
        lines.append("keywords:")
        for name, description in sorted(registry.keywords.items()):
            lines.append(f"  {json.dumps(name)}: {json.dumps(description)}")
    return ("\n".join(lines) + "\n").encode()
