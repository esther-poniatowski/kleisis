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


MIN_ATTEMPTS = 1
"""The fewest attempts of a network operation; one attempt disables the retry."""
MIN_WAIT_FACTOR = 1.0
"""The smallest growth factor of the waits, which keeps each wait at least as long as the last."""


@dataclass(frozen=True)
class RetryPolicy:
    """Bound the attempts of a network operation that fails on a transient error.

    The configuration sets the policy under ``sources.retry`` in format 3; every earlier format,
    and a format 3 that omits a key, takes the default of that key.

    Parameters
    ----------
    attempts : int
        The number of attempts, at least ``MIN_ATTEMPTS``.
    first_wait_seconds : float
        The wait after the first failed attempt, at least 0.
    wait_factor : float
        The factor by which each later wait grows, at least ``MIN_WAIT_FACTOR``.

    Raises
    ------
    ValueError
        If a value lies below its bound.

    Examples
    --------
    >>> policy = RetryPolicy()
    >>> [policy.wait(attempt) for attempt in range(1, policy.attempts)]
    [2.0, 4.0]
    >>> RetryPolicy(attempts=4, first_wait_seconds=1.0, wait_factor=3.0).wait(3)
    9.0
    """

    attempts: int = 3
    first_wait_seconds: float = 2.0
    wait_factor: float = 2.0

    def __post_init__(self) -> None:
        if self.attempts < MIN_ATTEMPTS:
            raise ValueError(f"a retry needs at least {MIN_ATTEMPTS} attempt, not {self.attempts}")
        if self.first_wait_seconds < 0:
            raise ValueError(f"a retry wait cannot be negative: {self.first_wait_seconds}")
        if self.wait_factor < MIN_WAIT_FACTOR:
            raise ValueError(
                f"the wait factor must be at least {MIN_WAIT_FACTOR}, not {self.wait_factor}"
            )

    def wait(self, attempt: int) -> float:
        """Return the seconds to wait after the failed attempt number ``attempt``, from 1."""
        return float(self.first_wait_seconds * self.wait_factor ** (attempt - 1))


DEFAULT_RETRY = RetryPolicy()
"""The retry policy of a configuration that sets none."""


@dataclass(frozen=True)
class TimeoutPolicy:
    """Bound each attempt of a network operation, whether or not the retry repeats it.

    The configuration sets the limits under ``sources.timeout`` in format 3.

    Parameters
    ----------
    git_seconds : float
        The longest run of one Git fetch, above 0.
    download_seconds : float
        The longest run of one artifact download, above 0, from the start of the request to the
        last byte read, except the name resolution, which the resolver of the system bounds.

    Raises
    ------
    ValueError
        If a limit is not above 0.

    Examples
    --------
    >>> TimeoutPolicy()
    TimeoutPolicy(git_seconds=120.0, download_seconds=30.0)
    """

    git_seconds: float = 120.0
    download_seconds: float = 30.0

    def __post_init__(self) -> None:
        for name, value in (
            ("git_seconds", self.git_seconds),
            ("download_seconds", self.download_seconds),
        ):
            if not value > 0:
                raise ValueError(f"the time limit {name} must be above 0, not {value}")


DEFAULT_TIMEOUT = TimeoutPolicy()
"""The time limits of a configuration that sets none."""


@dataclass(frozen=True)
class SourcePolicy:
    """Govern the network operations that acquire every source of a consumer.

    The section ``sources`` of the configuration, in format 3, holds both policies.
    """

    retry: RetryPolicy = DEFAULT_RETRY
    timeout: TimeoutPolicy = DEFAULT_TIMEOUT


DEFAULT_SOURCE_POLICY = SourcePolicy()
"""The policy of the sources of a configuration that sets none."""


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
    sources: SourcePolicy = DEFAULT_SOURCE_POLICY
    """The policy of the network operations that acquire every source."""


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
