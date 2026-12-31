"""Errors reported by kleisis."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from os import fsdecode
from pathlib import Path, PurePath, PurePosixPath
from typing import ClassVar

from kleisis.findings import (
    DRIFT_RESOURCES,
    RECORD_INVALID,
    REFERENCE_UNRESOLVED,
    REGISTRY_INVALID,
    SOURCE_UNAVAILABLE,
    Diagnostic,
    Finding,
    PendingFinding,
    Rule,
)


class AcquisitionIOError(OSError):
    """A temporary file failed during acquisition, before the provider knew the dependency."""

    def __init__(self, operation: str, error: OSError) -> None:
        self.operation = operation
        self.detail = error.strerror or "OS error"
        super().__init__(f"{operation}: {self.detail}")

    def for_dependency(self, dependency: str) -> OSError:
        """Return a failed operation, preserving the OS failure category."""
        return OSError(f"{self.operation} for dependency {dependency}: {self.detail}")


def os_diagnostic(error: OSError) -> Diagnostic:
    """Keep both filenames as paths and the OS explanation as literal text."""
    if error.filename is None:
        return Diagnostic("{}", (str(error),))
    detail = f"[Errno {error.errno}] {error.strerror}"
    first = Path(fsdecode(error.filename))
    if error.filename2 is None:
        return Diagnostic("{}: {}", (detail, first))
    return Diagnostic("{}: {} -> {}", (detail, first, Path(fsdecode(error.filename2))))


class FilesystemFailure(OSError):
    """An OS failure with a repository-relative explanation and the original error as cause."""

    def __init__(self, error: OSError, roots: Sequence[tuple[Path, PurePosixPath]]) -> None:
        self.diagnostic = os_diagnostic(error)
        super().__init__(self.diagnostic.render(roots))


class SchemaClosureError(Exception):
    """Base class for an invalid record, source, schema, or generated state.

    The message reports the failure to a reader. The findings report the same failure, as one
    finding or as one finding per listed item, each with its rule and its subject. A raise site
    that names no rule takes the default rule of its class.
    """

    default_rule: ClassVar[Rule] = REGISTRY_INVALID
    exit_status: ClassVar[int] = 1
    """The exit status of a command that this failure stops."""

    def __init__(
        self,
        message: str | Diagnostic,
        *,
        rule: Rule | None = None,
        subject: PurePath | None = None,
        locus: str = "",
        discriminator: str = "",
        folder: bool = False,
        findings: Sequence[Finding | PendingFinding] = (),
    ) -> None:
        super().__init__(message)
        self.diagnostic = message
        self._items: tuple[Finding | PendingFinding, ...] = tuple(findings)
        self._single = not self._items
        if self._single:
            selected = rule or self.default_rule
            if isinstance(message, Diagnostic):
                self._items = (
                    PendingFinding(selected, message, subject, locus, discriminator, folder),
                )
            else:
                self._items = (Finding(selected, message, subject, locus, discriminator, folder),)

    @property
    def findings(self) -> tuple[Finding, ...]:
        """Return the findings as text, also for callers of the standalone registry reader."""
        return tuple(
            item.render() if isinstance(item, PendingFinding) else item for item in self._items
        )

    def render(self, roots: Sequence[tuple[Path, PurePosixPath]]) -> None:
        """Freeze the command's text while its staging roots are still available."""
        self._items = tuple(
            item.render(roots) if isinstance(item, PendingFinding) else item for item in self._items
        )
        if self._single:
            self.args = (self._items[0].message,)
        elif isinstance(self.args[0], Diagnostic):
            self.args = (self.args[0].render(roots),)

    def locate(self, subject: PurePath, locus: str = "", discriminator: str = "") -> None:
        """Assign a subject, a locus and a discriminator to each finding that names no subject."""
        self._items = tuple(
            replace(
                finding,
                subject=subject,
                locus=finding.locus or locus,
                discriminator=finding.discriminator or discriminator,
            )
            if finding.subject is None
            else finding
            for finding in self._items
        )

    def map_findings(self, function: Callable[[Finding], Finding]) -> None:
        """Replace each finding by its image under ``function``."""
        self._items = tuple(function(finding) for finding in self.findings)


class RecordError(SchemaClosureError):
    """A resource record violates its declared structure.

    The record is the configuration of the command, so the command stops with status 2.
    """

    default_rule = RECORD_INVALID
    exit_status = 2


class SourceError(SchemaClosureError):
    """An exact dependency source cannot be obtained or verified."""

    default_rule = SOURCE_UNAVAILABLE


class AcquisitionError(SourceError):
    """A provider knows the operation and detail. The caller knows the dependency."""

    def __init__(self, operation: str, detail: str | Diagnostic) -> None:
        self.operation = operation
        self.detail = detail
        super().__init__(Diagnostic("{}: {}", (operation, detail)))

    def for_dependency(self, dependency: str) -> SourceError:
        """Supply the declared dependency without deriving it from a temporary directory."""
        return SourceError(
            Diagnostic("{} for dependency {}: {}", (self.operation, dependency, self.detail))
        )


class RegistryError(SchemaClosureError):
    """A registry or schema declaration violates the registry contract."""


class ReferenceError(SchemaClosureError):
    """A schema reference cannot be materialized safely."""

    default_rule = REFERENCE_UNRESOLVED


class DriftError(SchemaClosureError):
    """Generated files differ from a fresh materialization.

    The check raises it only after comparing every output, so it ends a complete analysis.
    """

    default_rule = DRIFT_RESOURCES
