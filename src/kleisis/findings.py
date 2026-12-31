"""Findings reported by kleisis, and the catalogue of their rules.

A finding names the kind of failure by its rule, and the file that the failure concerns by its
subject. The locus places the failure inside that file; the discriminator separates two
failures of one rule at one locus. These four values form the identity of the finding, so none
of them depends on the wording of the message or on a staging directory.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path, PurePath, PurePosixPath


@dataclass(frozen=True)
class Rule:
    """One kind of failure, with its stable identifier."""

    id: str
    description: str


RECORD_UNREADABLE = Rule("record/unreadable", "The configuration file cannot be read or parsed.")
RECORD_INVALID = Rule(
    "record/invalid", "A field of the configuration file violates its declared structure."
)
RECORD_PATH_OVERLAP = Rule(
    "record/path-overlap",
    "The resource directory overlaps a source or control path, or the registry is the record.",
)
PATH_ESCAPE = Rule("path/escape", "A declared path leaves its repository or source.")
PATH_ABSENT = Rule("path/absent", "A declared file or directory is absent.")
SOURCE_UNAVAILABLE = Rule(
    "source/unavailable", "An exact dependency source cannot be acquired or verified."
)
REGISTRY_INVALID = Rule(
    "registry/invalid", "A registry cannot be read or violates the registry format."
)
SCHEMA_UNREADABLE = Rule("schema/unreadable", "A schema file cannot be read as a document.")
SCHEMA_LINK = Rule(
    "schema/link", "A schema tree or a materialized target is a link or a non-regular file."
)
SCHEMA_FILE_NAME = Rule(
    "schema/file-name",
    "The name of an owned schema file departs from the pattern `schemas.file_name` of the "
    "configuration.",
)
CONTRACT_BINDING = Rule(
    "contract/binding", "A schema declares an incomplete or invalid `_schema` binding."
)
CONTRACT_IDENTIFIER = Rule(
    "contract/identifier",
    "A contract identifier departs from the grammar `<namespace>:<name>@<version>`.",
)
CONTRACT_BINDING_MISMATCH = Rule(
    "contract/binding-mismatch",
    "A dependency registry maps a contract to a schema declaring another identifier.",
)
CONTRACT_DUPLICATE = Rule(
    "contract/duplicate", "Two schemas or two sources provide one contract identifier."
)
CONTRACT_UNEXPORTED = Rule(
    "contract/unexported", "An owned contract is absent from the exports of the record."
)
CONTRACT_UNOWNED_EXPORT = Rule(
    "contract/unowned-export", "An export of the record names no owned contract."
)
CONTRACT_UNPROVIDED = Rule(
    "contract/unprovided", "A dependency registry does not provide a selected contract."
)
KEYWORD_DUPLICATE = Rule(
    "keyword/duplicate", "Two sources declare one `x-` keyword: the configuration or a dependency."
)
KEYWORD_UNDECLARED = Rule(
    "keyword/undeclared",
    "An owned schema uses an `x-` keyword declared neither by the configuration nor by a "
    "dependency.",
)
RESOURCE_UNPROVIDED = Rule(
    "resource/unprovided",
    "A dependency registry does not map a selected resource to a file of the source.",
)
DEPENDENCY_NO_RESOURCES = Rule(
    "dependency/no-resources",
    "A dependency that selects no contract has a registry without resources.",
)
DEPENDENCY_UNUSED = Rule(
    "dependency/unused",
    "A dependency that selects neither a contract nor a resource serves no reference.",
)
REFERENCE_UNMAPPED = Rule(
    "reference/unmapped", "Neither the source nor a declared dependency maps an absolute `$ref`."
)
REFERENCE_CONFLICTING_BYTES = Rule(
    "reference/conflicting-bytes", "Two dependencies map one absolute `$ref` to different bytes."
)
REFERENCE_IDENTIFIER_MISMATCH = Rule(
    "reference/identifier-mismatch", "A resources map names a file that declares another `$id`."
)
REFERENCE_LEAVES_SOURCE = Rule(
    "reference/leaves-source", "A `$ref` designates a file outside the source of its file."
)
REFERENCE_VAULT_ROOTED = Rule(
    "reference/vault-rooted", "A published or materialized file holds a vault-rooted `$ref`."
)
REFERENCE_TARGET_ABSENT = Rule(
    "reference/target-absent", "A `$ref` or an entrypoint designates no regular file."
)
REFERENCE_UNRESOLVED = Rule(
    "reference/unresolved",
    "A `$ref` designates no loaded file, or its fragment or anchor does not exist.",
)
REFERENCE_CHAIN_TOO_LONG = Rule(
    "reference/chain-too-long", "A chain of `$ref` exceeds the step limit."
)
RESOURCES_CONFLICTING_BYTES = Rule(
    "resources/conflicting-bytes", "Two files declare one absolute `$id` with different bytes."
)
CHILD_MISSING_DEPENDENCY = Rule(
    "child/missing-dependency", "A child project uses a contract absent from the parent registry."
)
CHILD_SHARED_BYTES = Rule(
    "child/shared-bytes", "A contract shared by the parent and a child has different bytes."
)
DRIFT_RESOURCES = Rule(
    "drift/resources", "The materialized resources are absent or differ from a fresh build."
)
DRIFT_REGISTRY = Rule(
    "drift/registry", "The generated registry is absent or differs from a fresh build."
)

RULES: tuple[Rule, ...] = (
    RECORD_UNREADABLE,
    RECORD_INVALID,
    RECORD_PATH_OVERLAP,
    PATH_ESCAPE,
    PATH_ABSENT,
    SOURCE_UNAVAILABLE,
    REGISTRY_INVALID,
    SCHEMA_UNREADABLE,
    SCHEMA_LINK,
    SCHEMA_FILE_NAME,
    CONTRACT_BINDING,
    CONTRACT_IDENTIFIER,
    CONTRACT_BINDING_MISMATCH,
    CONTRACT_DUPLICATE,
    CONTRACT_UNEXPORTED,
    CONTRACT_UNOWNED_EXPORT,
    CONTRACT_UNPROVIDED,
    RESOURCE_UNPROVIDED,
    DEPENDENCY_NO_RESOURCES,
    DEPENDENCY_UNUSED,
    KEYWORD_DUPLICATE,
    KEYWORD_UNDECLARED,
    REFERENCE_UNMAPPED,
    REFERENCE_CONFLICTING_BYTES,
    REFERENCE_IDENTIFIER_MISMATCH,
    REFERENCE_LEAVES_SOURCE,
    REFERENCE_VAULT_ROOTED,
    REFERENCE_TARGET_ABSENT,
    REFERENCE_UNRESOLVED,
    REFERENCE_CHAIN_TOO_LONG,
    RESOURCES_CONFLICTING_BYTES,
    CHILD_MISSING_DEPENDENCY,
    CHILD_SHARED_BYTES,
    DRIFT_RESOURCES,
    DRIFT_REGISTRY,
)


@dataclass(frozen=True)
class Diagnostic:
    """A fixed message template with literal values and paths awaiting relocation."""

    template: str
    fields: tuple[str | int | PurePath | Diagnostic, ...]
    standalone: str | None = None

    def render(self, roots: Sequence[tuple[Path, PurePosixPath]] = ()) -> str:
        """Resolve only path fields, preserving input literals such as a written reference."""
        if not roots and self.standalone is not None:
            return self.standalone
        values: list[str | int] = []
        for value in self.fields:
            if isinstance(value, PurePath):
                values.append(reported_path(value, roots))
            elif isinstance(value, Diagnostic):
                values.append(value.render(roots))
            else:
                values.append(value)
        return self.template.format(*values)

    def __str__(self) -> str:
        """Format a diagnostic from a standalone reader with its original paths."""
        return self.render()


@dataclass(frozen=True)
class _Finding[Message]:
    """One failure: its rule, its explanation, and the file and the locus that it concerns.

    ``subject`` is the file or folder concerned. Inside the build it may be an absolute path in
    a staging tree; the service relocates it to a repository-relative path. ``None`` stands for
    a failure whose subject the caller supplies. ``locus`` is empty for the whole subject, a
    JSON Pointer for a key path, or ``link:<$ref as written>`` for a reference.
    """

    rule: Rule
    message: Message
    subject: PurePath | None = None
    locus: str = ""
    discriminator: str = ""
    folder: bool = False


class Finding(_Finding[str]):
    """A finding with its message ready for the reader."""


class PendingFinding(_Finding[Diagnostic]):
    """A finding whose path fields still refer to the files used by the build."""

    def render(self, roots: Sequence[tuple[Path, PurePosixPath]] = ()) -> Finding:
        """Format the diagnostic in the current repository coordinates."""
        return Finding(
            rule=self.rule,
            message=self.message.render(roots),
            subject=self.subject,
            locus=self.locus,
            discriminator=self.discriminator,
            folder=self.folder,
        )


def pointer(*keys: str | int) -> str:
    """Return the JSON Pointer of a key path, escaping ``~`` and ``/`` in each key."""
    return "".join("/" + str(key).replace("~", "~0").replace("/", "~1") for key in keys)


_BARE_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
"""The keys that a label writes bare; a label writes every other key as a JSON string."""


@dataclass(frozen=True)
class KeyPath:
    """The keys and positions that lead from the root of a document to one of its nodes.

    The path gives a finding its locus, the JSON Pointer of the node, and gives the message its
    label, the name of the node for a reader. The label is presentation only, since the identity
    of a finding uses the locus. ``document`` names the document, and labels its root.
    """

    keys: tuple[str | int, ...] = ()
    document: str = "document"

    def __truediv__(self, step: str | int) -> KeyPath:
        """Return the path extended by the key or the position ``step``."""
        return replace(self, keys=(*self.keys, step))

    @property
    def pointer(self) -> str:
        """Return the JSON Pointer of the node."""
        return pointer(*self.keys)

    @property
    def label(self) -> str:
        """Return the name of the node, such as ``dependencies[0].source`` or ``schemas["a:b@1"]``.

        A position is written between brackets, and a key outside ``[A-Za-z_][A-Za-z0-9_-]*`` as a
        JSON string between brackets, so that two paths below the root never share a label.
        """
        if not self.keys:
            return self.document
        parts: list[str] = []
        for step in self.keys:
            if isinstance(step, int):
                parts.append(f"[{step}]")
            elif _BARE_KEY.fullmatch(step):
                parts.append(f".{step}" if parts else step)
            else:
                parts.append(f"[{json.dumps(step, ensure_ascii=False)}]")
        return "".join(parts)


def link(reference: str) -> str:
    """Return the locus of a ``$ref``, written as in its file."""
    return f"link:{reference}"


_parser_roots: ContextVar[tuple[tuple[Path, PurePosixPath], ...]] = ContextVar(
    "parser_roots", default=()
)


@contextmanager
def reporting_paths(
    roots: Sequence[tuple[Path, PurePosixPath]],
) -> Iterator[tuple[tuple[Path, PurePosixPath], ...]]:
    """Supply the combined roots to the service and to parser marks created during the read."""
    combined = (*roots, *_parser_roots.get())
    token = _parser_roots.set(combined)
    try:
        yield combined
    finally:
        _parser_roots.reset(token)


def repository_path(path: PurePath, roots: Sequence[tuple[Path, PurePosixPath]]) -> PurePath | None:
    """Map an absolute path below one of ``roots`` to the repository path of that root.

    Each root pairs a resolved directory with its repository path; the first root containing
    the path applies, so a nested root must precede its parent. Only the parent of the
    path is resolved, so that a link keeps its own name.
    """
    if not path.is_absolute():
        return path
    resolved = Path(path).parent.resolve() / path.name
    for base, target in roots:
        if resolved.is_relative_to(base):
            relative = PurePosixPath(resolved.relative_to(base).as_posix())
            return target / relative
    return None


def parser_path(path: Path) -> str:
    """Name a file before the parser embeds it in its own diagnostic."""
    return reported_path(path, _parser_roots.get())


def reported_path(path: PurePath, roots: Sequence[tuple[Path, PurePosixPath]]) -> str:
    """Name a file in a diagnostic, distinguishing the repository root from an external file."""
    if not roots:
        return str(path)
    relative = repository_path(path, roots)
    return relative.as_posix() if relative is not None else "a file outside the repository"


def relocate(finding: Finding, roots: Sequence[tuple[Path, PurePosixPath]]) -> Finding:
    """Relocate the subject without changing the locus or discriminator."""
    if finding.subject is None:
        return finding
    path = repository_path(finding.subject, roots)
    return replace(finding, subject=path) if path is not None else finding


def complete(finding: Finding, record_path: PurePosixPath) -> Finding:
    """Give a finding a repository-relative subject.

    A finding without subject concerns the resource record. A subject outside the repository,
    which the profile cannot name, falls back to the repository root.
    """
    subject = record_path if finding.subject is None else finding.subject
    relative = PurePosixPath(subject.as_posix())
    if relative.is_absolute() or ".." in relative.parts:
        return replace(finding, subject=PurePosixPath("."), folder=True)
    return replace(finding, subject=relative)
