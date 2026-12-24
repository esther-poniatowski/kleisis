"""Typed records used by kleisis."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PurePath, PurePosixPath
from typing import Literal

from kleisis.errors import RecordError
from kleisis.findings import PATH_ESCAPE, KeyPath


def safe_relative_path(value: object, place: KeyPath) -> PurePosixPath:
    """Return a normalized repository-relative path, declared at ``place``."""
    if not isinstance(value, str) or not value.strip():
        raise RecordError(f"{place.label} must be a non-empty string", locus=place.pointer)
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or path == PurePosixPath("."):
        raise RecordError(
            f"{place.label} must stay inside the repository: {value!r}",
            rule=PATH_ESCAPE,
            locus=place.pointer,
        )
    return path


def resolve_inside(
    root: Path,
    relative: PurePosixPath,
    field_name: str,
    *,
    subject: PurePath | None = None,
    locus: str = "",
    discriminator: str = "",
) -> Path:
    """Resolve a relative path and prove that it stays under ``root``.

    ``subject``, ``locus`` and ``discriminator`` name the declaration of the path, which the
    failure reports.
    """
    resolved_root = root.resolve()
    resolved = (resolved_root / Path(relative)).resolve()
    if not resolved.is_relative_to(resolved_root):
        raise RecordError(
            f"{field_name} leaves the repository: {relative}",
            rule=PATH_ESCAPE,
            subject=subject,
            locus=locus,
            discriminator=discriminator,
        )
    return resolved


DEFAULT_SCHEMA_SUFFIXES = (".schema.yaml", ".schema.yml", ".schema.json")
"""The name endings that mark a schema file unless a resource record declares others."""
DEFAULT_BINDING = "_schema"
"""The root property that binds a record to its contract unless a record declares another."""


@dataclass(frozen=True)
class FileNameRule:
    """The pattern that the name of each owned schema file follows, and the files exempt from it.

    ``pattern`` is the name of a file without its suffix, written with the placeholders
    ``{namespace}``, ``{name}`` and ``{version}``, such as ``{name}.v{version}``. ``exclude``
    holds shell-style patterns matched against the path of a file below the owned schemas, such as
    ``index-types/*``; a ``*`` also matches a ``/``.
    """

    pattern: str
    exclude: tuple[str, ...] = ()


@dataclass(frozen=True)
class SchemaConvention:
    """The names by which a source marks its schema files and its contracts.

    A file is a schema candidate when its name ends with one of ``suffixes``. A candidate is a
    contract when its root declares the property ``binding``, fixed by ``const`` to the contract
    identifier, and requires it. ``file_name`` fixes the names of the owned schema files; ``None``
    leaves the names free.
    """

    suffixes: tuple[str, ...] = DEFAULT_SCHEMA_SUFFIXES
    binding: str = DEFAULT_BINDING
    file_name: FileNameRule | None = None


DEFAULT_CONVENTION = SchemaConvention()
"""The schema convention of a resource record that declares none."""


DEFAULT_STATE = PurePosixPath(".kleisis")
"""The state folder of a resource record that declares none."""
RESOURCES_IN_STATE = "resources"
"""The name of the resources folder inside the state folder, unless the record declares one."""
FORMER_RESOURCES = PurePosixPath(".schema-resources")
"""The default resources folder of format 1, which a journal of an earlier release may name."""


@dataclass(frozen=True)
class Paths:
    """Repository paths controlled by the configuration.

    The configuration must declare the folder of the owned schemas and the registry, which are
    content of the consumer. The state folder holds what Kleisis alone reads: the resources folder
    by default, the publication journal and its backups.
    """

    owned_schemas: PurePosixPath
    registry: PurePosixPath
    resources: PurePosixPath = DEFAULT_STATE / RESOURCES_IN_STATE
    state: PurePosixPath = DEFAULT_STATE


@dataclass(frozen=True)
class GitSource:
    """An exact Git source state."""

    kind: Literal["git"]
    repository: str
    commit: str
    credential_env: str | None = None
    archive_roots: tuple[PurePosixPath, ...] = ()


@dataclass(frozen=True)
class ArtifactSource:
    """An immutable retained artifact tied to its source commit."""

    kind: Literal["artifact"]
    locator: str
    source_commit: str
    sha256: str


Source = GitSource | ArtifactSource


@dataclass(frozen=True)
class Dependency:
    """One exact external source, with its selected contracts and resources.

    A selected resource is an absolute ``$id`` of the ``resources`` map of the registry of the
    source; it is materialized with its closure, as a selected contract is, although no owned
    schema references it. A dependency with no selection supplies only the ``resources`` map of
    its registry, to the absolute references of the closure.
    """

    id: str
    source: Source
    registry: PurePosixPath
    contracts: tuple[str, ...]
    binding: str = DEFAULT_BINDING
    resources: tuple[str, ...] = ()


@dataclass(frozen=True)
class Project:
    """A checked-out child repository included in a composite registry.

    ``registry`` names the generated registry of the child, relative to the child, as the child
    declares it in its own configuration.
    """

    path: PurePosixPath
    registry: PurePosixPath
    required: bool = True


@dataclass(frozen=True)
class ResourceRecord:
    """The complete source declaration for one consumer repository, read from `kleisis.yml`."""

    paths: Paths
    schemas: SchemaConvention = DEFAULT_CONVENTION
    exports: tuple[str, ...] = ()
    dependencies: tuple[Dependency, ...] = ()
    projects: tuple[Project, ...] = ()
    keywords: dict[str, str] = field(default_factory=dict)
    """The `x-` keywords that the consumer declares, each with its description."""


@dataclass(frozen=True)
class Registry:
    """A deterministic registry of logical identifiers and absolute schema identifiers.

    ``schema_version`` records the layout read: 1 for a legacy registry without ``resources``,
    2 for a registry declaring ``_schema: kleisis:schema-registry@2`` or the legacy
    ``schema_version: 2``. The serializer always writes the current format.
    """

    schemas: dict[str, PurePosixPath]
    exports: tuple[str, ...] = ()
    resources: dict[str, PurePosixPath] = field(default_factory=dict)
    schema_version: int = 2
    keywords: dict[str, str] = field(default_factory=dict)
    """The `x-` keywords that the repository declares, each with its description."""


@dataclass(frozen=True)
class MaterializedDependency:
    """Registry entries and source facts produced for one dependency."""

    id: str
    schemas: dict[str, PurePosixPath]
    source: dict[str, object]
    files: tuple[PurePosixPath, ...] = field(default_factory=tuple)
