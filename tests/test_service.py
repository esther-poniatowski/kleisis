"""Integration tests for exact materialization and drift detection."""

import json
import shutil
import tempfile
from pathlib import Path, PurePosixPath

import pytest
from conftest import CopySourceProvider, concrete_schema, git

from kleisis.application.materialization import acquire_dependency, materialize_dependencies
from kleisis.application.service import SchemaClosureService
from kleisis.domain.models import (
    DEFAULT_SOURCE_POLICY,
    Dependency,
    GitSource,
    MaterializedDependency,
    Paths,
    ResourceRecord,
    RetryPolicy,
    Source,
    SourcePolicy,
    TimeoutPolicy,
)
from kleisis.domain.records import RECORD_FORMAT
from kleisis.domain.registry import load_registry
from kleisis.errors import DriftError, RecordError, ReferenceError, RegistryError
from kleisis.infrastructure.filesystem import copy_tree
from kleisis.infrastructure.publication import publish_pair
from kleisis.infrastructure.sources import ExactSourceProvider

CONFIG = PurePosixPath("kleisis.yml")
"""The configuration of the consumer in each test tree."""

RECORD_MARKER = (
    "_schema: kleisis:configuration@1\n"
    "paths:\n  owned_schemas: specs/schemas\n  registry: specs/schema-registry.yml\n"
)
REGISTRY_MARKER = "_schema: kleisis:schema-registry@2"
RECEIPT_MARKER = "_schema: kleisis:receipt@1"


def make_consumer(root: Path, commit: str) -> None:
    """Create a consumer that owns one schema and selects one exact dependency."""
    schemas = root / "specs/schemas"
    schemas.mkdir(parents=True)
    (schemas / "owned.schema.yaml").write_text(
        concrete_schema("consumer:owned@1"), encoding="utf-8"
    )
    (root / "kleisis.yml").write_text(
        f"""_schema: kleisis:configuration@1
paths:
  owned_schemas: specs/schemas
  registry: specs/schema-registry.yml
exports:
  - consumer:owned@1
dependencies:
  - id: shared
    source:
      kind: git
      repository: https://example.invalid/source.git
      commit: {commit}
    registry: specs/schema-registry.yml
    contracts:
      - source:main@1
""",
        encoding="utf-8",
    )


def make_linked_git_dependency(root: Path, linked_input: str) -> ResourceRecord:
    """Create one exact dependency whose selected or unrelated input can be a link."""
    source_root = root / "source"
    schemas = source_root / "schemas"
    registry_directory = source_root / "specs"
    schemas.mkdir(parents=True)
    registry_directory.mkdir()
    registry = registry_directory / "schema-registry.yml"
    registry_text = """schema_version: 1
schemas:
  source:main@1: schemas/main.schema.yaml
exports:
  - source:main@1
"""
    if linked_input == "registry":
        (registry_directory / "actual-registry.yml").write_text(registry_text, encoding="utf-8")
        registry.symlink_to("actual-registry.yml")
    else:
        registry.write_text(registry_text, encoding="utf-8")

    main = schemas / "main.schema.yaml"
    if linked_input == "schema":
        (schemas / "actual.schema.yaml").write_text(
            concrete_schema("source:main@1"), encoding="utf-8"
        )
        main.symlink_to("actual.schema.yaml")
    elif linked_input == "reference":
        main.write_text(
            concrete_schema("source:main@1", reference="defs.schema.yaml#/$defs/value"),
            encoding="utf-8",
        )
        (schemas / "actual-defs.schema.yaml").write_text(
            "$defs:\n  value: {type: string}\n", encoding="utf-8"
        )
        (schemas / "defs.schema.yaml").symlink_to("actual-defs.schema.yaml")
    else:
        main.write_text(concrete_schema("source:main@1"), encoding="utf-8")
        (schemas / "unrelated.schema.yaml").symlink_to("main.schema.yaml")

    git(["init", "--quiet"], source_root)
    git(["config", "user.name", "Kleisis Tests"], source_root)
    git(["config", "user.email", "tests@example.invalid"], source_root)
    git(["add", "."], source_root)
    git(["commit", "--quiet", "-m", "linked fixture"], source_root)
    commit = git(["rev-parse", "HEAD"], source_root)
    return ResourceRecord(
        paths=Paths(PurePosixPath("specs/schemas"), PurePosixPath("specs/schema-registry.yml")),
        dependencies=(
            Dependency(
                id="shared",
                source=GitSource(
                    kind="git",
                    repository=str(source_root),
                    commit=commit,
                    archive_roots=(PurePosixPath("schemas"), PurePosixPath("specs")),
                ),
                registry=PurePosixPath("specs/schema-registry.yml"),
                contracts=("source:main@1",),
            ),
        ),
    )


def run_exact_dependency(root: Path, record: ResourceRecord) -> MaterializedDependency:
    """Materialize one fixture through the real Git source provider."""
    resources = root / "resources"
    work = root / "work"
    resources.mkdir()
    work.mkdir()
    acquired = acquire_dependency(ExactSourceProvider(), record, 0, work)
    return materialize_dependencies([acquired], record, resources)[0]


def test_unrelated_git_link_does_not_invalidate_selected_closure(tmp_path: Path) -> None:
    record = make_linked_git_dependency(tmp_path, "unrelated")

    result = run_exact_dependency(tmp_path, record)

    assert (tmp_path / "resources/shared/schemas/main.schema.yaml").is_file()
    assert result.source["archive_roots"] == ["schemas", "specs"]


@pytest.mark.parametrize(
    ("linked_input", "error"),
    [
        ("registry", RegistryError),
        ("schema", RegistryError),
        ("reference", ReferenceError),
    ],
)
def test_selected_git_links_fail_closed(
    tmp_path: Path, linked_input: str, error: type[Exception]
) -> None:
    record = make_linked_git_dependency(tmp_path, linked_input)

    with pytest.raises(error):
        run_exact_dependency(tmp_path, record)


def test_materialize_publishes_closure_and_registry(
    tmp_path: Path, exact_source: tuple[Path, str]
) -> None:
    source, commit = exact_source
    consumer = tmp_path / "consumer"
    make_consumer(consumer, commit)
    service = SchemaClosureService(CONFIG, source_provider=CopySourceProvider(source))

    service.materialize(consumer)

    assert (consumer / ".kleisis/resources/shared/schemas/main.schema.yaml").is_file()
    assert (consumer / ".kleisis/resources/shared/schemas/defs.schema.yaml").is_file()
    registry = load_registry(consumer / "specs/schema-registry.yml")
    assert registry.exports == ("consumer:owned@1",)
    assert registry.schemas["source:main@1"].as_posix() == (
        ".kleisis/resources/shared/schemas/main.schema.yaml"
    )
    service.check(consumer)


def test_check_detects_resource_drift(tmp_path: Path, exact_source: tuple[Path, str]) -> None:
    source, commit = exact_source
    consumer = tmp_path / "consumer"
    make_consumer(consumer, commit)
    service = SchemaClosureService(CONFIG, source_provider=CopySourceProvider(source))
    service.materialize(consumer)
    target = consumer / ".kleisis/resources/shared/schemas/main.schema.yaml"
    target.write_text(target.read_text(encoding="utf-8") + "# drift\n", encoding="utf-8")

    with pytest.raises(DriftError, match="resources differ"):
        service.check(consumer)


def test_resource_path_cannot_overlap_sources(tmp_path: Path) -> None:
    root = tmp_path / "consumer"
    (root / "specs/schemas").mkdir(parents=True)
    (root / "kleisis.yml").write_text(
        """_schema: kleisis:configuration@1
paths:
  owned_schemas: specs/schemas
  registry: specs/schema-registry.yml
  resources: specs
""",
        encoding="utf-8",
    )

    with pytest.raises(RecordError, match="overlaps"):
        SchemaClosureService(CONFIG).load(root)


def test_materialize_publishes_in_a_configured_state_folder(
    tmp_path: Path, exact_source: tuple[Path, str]
) -> None:
    source, commit = exact_source
    consumer = tmp_path / "consumer"
    make_consumer(consumer, commit)
    record = consumer / "kleisis.yml"
    record.write_text(
        record.read_text(encoding="utf-8").replace(
            "  registry: specs/schema-registry.yml\n",
            "  registry: specs/schema-registry.yml\n  state: var/kleisis\n",
            1,
        ),
        encoding="utf-8",
    )
    service = SchemaClosureService(CONFIG, source_provider=CopySourceProvider(source))

    service.materialize(consumer)

    assert (consumer / "var/kleisis/resources/shared/schemas/main.schema.yaml").is_file()
    assert not (consumer / ".kleisis").exists()
    registry = load_registry(consumer / "specs/schema-registry.yml")
    assert registry.schemas["source:main@1"].as_posix() == (
        "var/kleisis/resources/shared/schemas/main.schema.yaml"
    )
    service.check(consumer)


def test_materialize_recovers_a_journal_left_at_the_former_place(
    tmp_path: Path, exact_source: tuple[Path, str]
) -> None:
    """A journal of an earlier release is recovered, at the former resources, before publishing."""
    source, commit = exact_source
    consumer = tmp_path / "consumer"
    make_consumer(consumer, commit)
    former = consumer / ".schema-resources"
    former.mkdir()
    (former / "old").write_text("old resources", encoding="utf-8")
    registry = consumer / "specs/schema-registry.yml"
    transaction = "a" * 32
    former_backup = former.with_name(f".{former.name}.kleisis-{transaction}.backup")
    registry_backup = registry.with_name(f".{registry.name}.kleisis-{transaction}.backup")
    former.rename(former_backup)
    registry_backup.write_text("old registry", encoding="utf-8")
    journal = consumer / ".kleisis-transaction.json"
    journal.write_text(
        json.dumps(
            {
                "entries": [
                    {"target": str(former), "backup": str(former_backup), "had_target": True},
                    {"target": str(registry), "backup": str(registry_backup), "had_target": True},
                ]
            }
        ),
        encoding="utf-8",
    )
    service = SchemaClosureService(CONFIG, source_provider=CopySourceProvider(source))

    service.materialize(consumer)

    assert not journal.exists()
    assert (former / "old").read_text(encoding="utf-8") == "old resources"
    assert not former_backup.exists()
    assert not registry_backup.exists()
    assert (consumer / ".kleisis/resources/shared/schemas/main.schema.yaml").is_file()
    service.check(consumer)


@pytest.mark.parametrize(
    "paths, field",
    [
        ("  state: specs\n", "paths.state overlaps paths.owned_schemas"),
        ("  state: specs/schema-registry.yml\n", "paths.state overlaps paths.registry"),
        ("  state: kleisis.yml\n", "paths.state overlaps record path"),
        ("  state: var\n  resources: var\n", "paths.resources must not contain paths.state"),
        (
            "  state: var/kleisis\n  resources: var\n",
            "paths.resources must not contain paths.state",
        ),
    ],
)
def test_state_folder_cannot_overlap_sources_or_resources(
    tmp_path: Path, paths: str, field: str
) -> None:
    root = tmp_path / "consumer"
    (root / "specs/schemas").mkdir(parents=True)
    (root / "kleisis.yml").write_text(f"{RECORD_MARKER}{paths}", encoding="utf-8")

    with pytest.raises(RecordError, match=field):
        SchemaClosureService(CONFIG).load(root)


def test_state_folder_cannot_overlap_a_child_checkout(tmp_path: Path) -> None:
    root = tmp_path / "consumer"
    (root / "specs/schemas").mkdir(parents=True)
    (root / "kleisis.yml").write_text(
        f"{RECORD_MARKER}  state: projects\n  resources: resources\n"
        "projects:\n  - path: projects/child\n    registry: specs/schema-registry.yml\n",
        encoding="utf-8",
    )

    with pytest.raises(RecordError, match="paths.state overlaps project checkout"):
        SchemaClosureService(CONFIG).load(root)


def test_selected_registry_key_must_match_schema_binding(
    tmp_path: Path, exact_source: tuple[Path, str]
) -> None:
    source, commit = exact_source
    schema = source / "schemas/main.schema.yaml"
    schema.write_text(
        schema.read_text(encoding="utf-8").replace("source:main@1", "source:other@1"),
        encoding="utf-8",
    )
    consumer = tmp_path / "consumer"
    make_consumer(consumer, commit)
    service = SchemaClosureService(CONFIG, source_provider=CopySourceProvider(source))

    with pytest.raises(RegistryError, match="declaring 'source:other@1'"):
        service.validate(consumer)


def test_exported_schema_closure_must_be_present(tmp_path: Path) -> None:
    root = tmp_path / "consumer"
    schemas = root / "specs/schemas"
    schemas.mkdir(parents=True)
    (schemas / "owned.schema.yaml").write_text(
        concrete_schema("consumer:owned@1", reference="missing.schema.yaml"),
        encoding="utf-8",
    )
    (root / "kleisis.yml").write_text(
        RECORD_MARKER + "exports: [consumer:owned@1]\n",
        encoding="utf-8",
    )

    with pytest.raises(ReferenceError, match="not a regular source file"):
        SchemaClosureService(CONFIG).validate(root)


def test_every_owned_contract_must_be_exported(tmp_path: Path) -> None:
    root = tmp_path / "consumer"
    schemas = root / "specs/schemas"
    schemas.mkdir(parents=True)
    (schemas / "exported.schema.yaml").write_text(
        concrete_schema("consumer:exported@1"), encoding="utf-8"
    )
    (schemas / "hidden.schema.yaml").write_text(
        concrete_schema("consumer:hidden@1"), encoding="utf-8"
    )
    (root / "kleisis.yml").write_text(
        RECORD_MARKER + "exports: [consumer:exported@1]\n",
        encoding="utf-8",
    )

    with pytest.raises(RegistryError, match="owned contracts are absent from exports"):
        SchemaClosureService(CONFIG).validate(root)


def test_the_record_convention_selects_the_owned_contracts(tmp_path: Path) -> None:
    root = tmp_path / "consumer"
    schemas = root / "specs/schemas"
    schemas.mkdir(parents=True)
    (schemas / "record.contract.yml").write_text(
        "required: [kind]\nproperties:\n  kind: {const: consumer:record@1}\n", encoding="utf-8"
    )
    (root / "kleisis.yml").write_text(
        RECORD_MARKER + "schemas: {suffixes: [.contract.yml], binding: kind}\n"
        "exports: [consumer:record@1]\n",
        encoding="utf-8",
    )

    SchemaClosureService(CONFIG).materialize(root)

    registry = load_registry(root / "specs/schema-registry.yml")
    assert registry.schemas == {
        "consumer:record@1": PurePosixPath("specs/schemas/record.contract.yml")
    }


class FailingProvider:
    """Fail after staging begins."""

    def acquire(self, source: Source, destination: Path, *, policy: SourcePolicy) -> None:
        del source, destination, policy
        raise RegistryError("planted acquisition failure")


def test_failed_build_removes_staging_directory(tmp_path: Path) -> None:
    root = tmp_path / "consumer"
    commit = "a" * 40
    make_consumer(root, commit)
    service = SchemaClosureService(CONFIG, source_provider=FailingProvider())

    with pytest.raises(RegistryError, match="planted acquisition failure"):
        service.validate(root)

    assert not list(tmp_path.glob("kleisis-stage-*"))


def _recording_mkdtemp(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Record the parent folder of each stage that a build creates."""
    parents: list[Path] = []
    original = tempfile.mkdtemp

    def recording(*args: object, **kwargs: object) -> str:
        parents.append(Path(str(kwargs["dir"])))
        return original(*args, **kwargs)  # type: ignore[call-overload, no-any-return]

    monkeypatch.setattr(tempfile, "mkdtemp", recording)
    return parents


def test_materialize_stages_in_the_state_folder(
    tmp_path: Path, exact_source: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, commit = exact_source
    consumer = tmp_path / "consumer"
    make_consumer(consumer, commit)
    parents = _recording_mkdtemp(monkeypatch)
    service = SchemaClosureService(CONFIG, source_provider=CopySourceProvider(source))

    service.materialize(consumer)

    assert parents == [(consumer / ".kleisis").resolve()]
    assert not list(tmp_path.glob("kleisis-stage-*"))
    assert sorted(path.name for path in (consumer / ".kleisis").iterdir()) == ["resources"]
    service.check(consumer)


def test_a_failed_materialize_deletes_its_stage(tmp_path: Path) -> None:
    root = tmp_path / "consumer"
    make_consumer(root, "a" * 40)
    service = SchemaClosureService(CONFIG, source_provider=FailingProvider())

    with pytest.raises(RegistryError, match="planted acquisition failure"):
        service.materialize(root)

    assert not list(tmp_path.glob("kleisis-stage-*"))
    assert not list((root / ".kleisis").glob("stage-*"))


def test_a_stage_left_by_a_crash_neither_blocks_nor_enters_the_next_run(
    tmp_path: Path, exact_source: tuple[Path, str]
) -> None:
    source, commit = exact_source
    consumer = tmp_path / "consumer"
    make_consumer(consumer, commit)
    leftover = consumer / ".kleisis/stage-crashed1"
    (leftover / "resources/shared/schemas").mkdir(parents=True)
    (leftover / "resources/shared/schemas/stale.schema.yaml").write_text(
        "stale: true\n", encoding="utf-8"
    )
    (leftover / "transaction.json").write_text('{"entries": []}\n', encoding="utf-8")
    unrelated = consumer / ".kleisis/stage-crashed1.0.backup"
    unrelated.mkdir()
    service = SchemaClosureService(CONFIG, source_provider=CopySourceProvider(source))

    service.materialize(consumer)

    assert not leftover.exists()
    assert unrelated.is_dir()
    assert not (consumer / ".kleisis/resources/shared/schemas/stale.schema.yaml").exists()
    service.check(consumer)


def test_the_validation_copy_never_holds_the_state_folder(
    tmp_path: Path, exact_source: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The candidate copy holds the owned schemas and the fresh resources, nothing else."""
    source, commit = exact_source
    consumer = tmp_path / "consumer"
    make_consumer(consumer, commit)
    (consumer / ".kleisis/resources/shared").mkdir(parents=True)
    (consumer / ".kleisis/resources/shared/stale.schema.yaml").write_text(
        "stale: true\n", encoding="utf-8"
    )
    copied: list[tuple[Path, Path]] = []
    original = copy_tree

    def recording(source_tree: Path, target: Path) -> None:
        copied.append((source_tree, target))
        original(source_tree, target)

    monkeypatch.setattr("kleisis.application.service.copy_tree", recording)
    service = SchemaClosureService(CONFIG, source_provider=CopySourceProvider(source))

    service.materialize(consumer)

    state = (consumer / ".kleisis").resolve()
    for source_tree, target in copied:
        stage = target.relative_to(state).parts[0]
        assert stage.startswith("stage-")
        assert source_tree == (consumer / "specs/schemas").resolve() or source_tree.is_relative_to(
            state / stage
        )
    assert not (consumer / ".kleisis/resources/shared/stale.schema.yaml").exists()


def test_check_does_not_stage_beside_consumer(
    tmp_path: Path,
    exact_source: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, commit = exact_source
    consumer = tmp_path / "consumer"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    make_consumer(consumer, commit)
    service = SchemaClosureService(CONFIG, source_provider=CopySourceProvider(source))
    service.materialize(consumer)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(scratch))

    service.check(consumer)

    assert not list(tmp_path.glob("kleisis-stage-*"))
    assert not list(scratch.glob("kleisis-stage-*"))


def test_publication_rolls_back_both_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "consumer"
    root.mkdir()
    resources_target = root / ".kleisis/resources"
    resources_target.mkdir(parents=True)
    (resources_target / "old").write_text("old resources", encoding="utf-8")
    registry_target = root / "specs/schema-registry.yml"
    registry_target.parent.mkdir()
    registry_target.write_text("old registry", encoding="utf-8")
    resources_candidate = tmp_path / "new-resources"
    resources_candidate.mkdir()
    (resources_candidate / "new").write_text("new resources", encoding="utf-8")
    registry_candidate = tmp_path / "new-registry.yml"
    registry_candidate.write_text("new registry", encoding="utf-8")
    original_rename = Path.rename

    def failing_rename(path: Path, target: Path) -> Path:
        if path == registry_candidate:
            raise OSError("planted registry replacement failure")
        return original_rename(path, target)

    monkeypatch.setattr(Path, "rename", failing_rename)

    with pytest.raises(OSError, match="planted registry replacement failure"):
        publish_pair(
            root,
            root / ".kleisis",
            [(resources_candidate, resources_target), (registry_candidate, registry_target)],
        )

    assert (resources_target / "old").read_text(encoding="utf-8") == "old resources"
    assert registry_target.read_text(encoding="utf-8") == "old registry"
    assert sorted(path.name for path in (root / ".kleisis").iterdir()) == ["resources"]


def test_composite_registry_imports_child_exports_and_checks_shared_bytes(
    tmp_path: Path,
) -> None:
    root = tmp_path / "parent"
    schemas = root / "specs/schemas"
    schemas.mkdir(parents=True)
    (schemas / "parent.schema.yaml").write_text(concrete_schema("parent:owned@1"), encoding="utf-8")
    shared = concrete_schema("shared:contract@1")
    (schemas / "shared.schema.yaml").write_text(shared, encoding="utf-8")
    (root / "kleisis.yml").write_text(
        """_schema: kleisis:configuration@1
paths:
  owned_schemas: specs/schemas
  registry: specs/schema-registry.yml
exports: [parent:owned@1, shared:contract@1]
projects:
  - path: projects/child
    registry: specs/schema-registry.yml
""",
        encoding="utf-8",
    )
    child = root / "projects/child"
    (child / "specs/schemas").mkdir(parents=True)
    (child / "specs/schemas/child.schema.yaml").write_text(
        concrete_schema("child:owned@1"), encoding="utf-8"
    )
    (child / ".schema-resources").mkdir()
    (child / ".schema-resources/shared.schema.yaml").write_text(shared, encoding="utf-8")
    (child / "specs/schema-registry.yml").write_text(
        """schema_version: 1
schemas:
  child:owned@1: specs/schemas/child.schema.yaml
  shared:contract@1: .schema-resources/shared.schema.yaml
exports:
  - child:owned@1
""",
        encoding="utf-8",
    )

    candidate = SchemaClosureService(CONFIG).build(root)
    try:
        assert candidate.registry.schemas["child:owned@1"].as_posix() == (
            "projects/child/specs/schemas/child.schema.yaml"
        )
    finally:
        shutil.rmtree(candidate.resources.parent)


def test_composite_registry_rejects_missing_child_export_closure(tmp_path: Path) -> None:
    root = tmp_path / "parent"
    schemas = root / "specs/schemas"
    schemas.mkdir(parents=True)
    (schemas / "parent.schema.yaml").write_text(concrete_schema("parent:owned@1"), encoding="utf-8")
    (root / "kleisis.yml").write_text(
        """_schema: kleisis:configuration@1
paths:
  owned_schemas: specs/schemas
  registry: specs/schema-registry.yml
exports: [parent:owned@1]
projects:
  - path: projects/child
    registry: specs/schema-registry.yml
""",
        encoding="utf-8",
    )
    child = root / "projects/child"
    (child / "specs/schemas").mkdir(parents=True)
    (child / "specs/schemas/child.schema.yaml").write_text(
        concrete_schema("child:owned@1", reference="missing.schema.yaml"),
        encoding="utf-8",
    )
    (child / "specs/schema-registry.yml").write_text(
        """schema_version: 1
schemas:
  child:owned@1: specs/schemas/child.schema.yaml
exports:
  - child:owned@1
""",
        encoding="utf-8",
    )

    with pytest.raises(ReferenceError, match="not a regular source file"):
        SchemaClosureService(CONFIG).validate(root)


class MappedSourceProvider:
    """Supply one fixture tree per declared commit."""

    def __init__(self, roots: dict[str, Path]):
        self.roots = roots

    def acquire(self, source: Source, destination: Path, *, policy: SourcePolicy) -> None:
        del policy
        assert isinstance(source, GitSource)
        shutil.copytree(self.roots[source.commit], destination)


LABEL = "https://primitives.example/label"
NOTE = "https://primitives.example/note"


def write_tree(root: Path, files: dict[str, str]) -> Path:
    """Write one fixture tree."""
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def make_two_sources(tmp_path: Path, owned_reference: str) -> tuple[Path, MappedSourceProvider]:
    """Create a consumer whose closure spans two dependencies by absolute identifiers.

    The dependency ``primitives`` publishes a version 2 registry mapping two base resources.
    The dependency ``shared`` publishes a version 1 registry; its selected contract refers to
    one resource of ``primitives``. The consumer refers to ``owned_reference``.
    """
    primitives = write_tree(
        tmp_path / "primitives",
        {
            "schemas/label.schema.yaml": (
                f"$id: {LABEL}\n$defs:\n  text: {{$ref: text.schema.yaml}}\n"
            ),
            "schemas/text.schema.yaml": "type: string\n",
            "schemas/note.schema.yaml": f"$id: {NOTE}\ntype: string\n",
            "schemas/record.schema.yaml": concrete_schema("primitives:record@1", reference=LABEL),
            "specs/schema-registry.yml": f"""_schema: kleisis:schema-registry@2
schemas:
  primitives:record@1: schemas/record.schema.yaml
exports: [primitives:record@1]
resources:
  {LABEL}: schemas/label.schema.yaml
  {NOTE}: schemas/note.schema.yaml
  https://other.example/materialized: .schema-resources/other/absent.schema.yaml
""",
        },
    )
    shared = write_tree(
        tmp_path / "shared",
        {
            "schemas/main.schema.yaml": concrete_schema(
                "shared:main@1", reference=f"{LABEL}#/$defs/text"
            ),
            "specs/schema-registry.yml": """schema_version: 1
schemas:
  shared:main@1: schemas/main.schema.yaml
exports: [shared:main@1]
""",
        },
    )
    consumer = write_tree(
        tmp_path / "consumer",
        {
            "specs/schemas/owned.schema.yaml": concrete_schema(
                "consumer:owned@1", reference=owned_reference
            ),
            "kleisis.yml": f"""_schema: kleisis:configuration@1
paths:
  owned_schemas: specs/schemas
  registry: specs/schema-registry.yml
exports: [consumer:owned@1]
dependencies:
  - id: shared
    source: {{kind: git, repository: https://example.invalid/shared.git, commit: {"a" * 40}}}
    registry: specs/schema-registry.yml
    contracts: [shared:main@1]
  - id: primitives
    source: {{kind: git, repository: https://example.invalid/primitives.git, commit: {"b" * 40}}}
    registry: specs/schema-registry.yml
    contracts: [primitives:record@1]
""",
        },
    )
    return consumer, MappedSourceProvider({"a" * 40: shared, "b" * 40: primitives})


def test_closure_spans_two_sources_through_absolute_identifiers(tmp_path: Path) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)
    service = SchemaClosureService(CONFIG, source_provider=provider)

    service.materialize(consumer)

    resources = consumer / ".kleisis/resources"
    assert sorted(
        path.relative_to(resources).as_posix() for path in resources.rglob("*.schema.yaml")
    ) == [
        "primitives/schemas/label.schema.yaml",
        "primitives/schemas/note.schema.yaml",
        "primitives/schemas/record.schema.yaml",
        "primitives/schemas/text.schema.yaml",
        "shared/schemas/main.schema.yaml",
    ]
    registry = load_registry(consumer / "specs/schema-registry.yml")
    assert {uri: path.as_posix() for uri, path in registry.resources.items()} == {
        LABEL: ".kleisis/resources/primitives/schemas/label.schema.yaml",
        NOTE: ".kleisis/resources/primitives/schemas/note.schema.yaml",
    }
    assert (consumer / "specs/schema-registry.yml").read_text(encoding="utf-8").splitlines()[
        1
    ] == REGISTRY_MARKER
    service.check(consumer)


def test_receipt_declares_its_format_first(tmp_path: Path) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)

    SchemaClosureService(CONFIG, source_provider=provider).materialize(consumer)

    lines = (consumer / ".kleisis/resources/receipt.yml").read_text(encoding="utf-8").splitlines()
    assert lines[0] == RECEIPT_MARKER
    assert not any(line.startswith("format_version") for line in lines)


@pytest.mark.parametrize(
    "header",
    ["format_version: 1", "_schema: kleisis:receipt@2", ""],
    ids=["old-key", "other-identifier", "absent"],
)
def test_receipt_in_another_format_is_stale(tmp_path: Path, header: str) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)
    service = SchemaClosureService(CONFIG, source_provider=provider)
    service.materialize(consumer)
    receipt = consumer / ".kleisis/resources/receipt.yml"
    lines = receipt.read_text(encoding="utf-8").splitlines(keepends=True)
    receipt.write_text("".join([f"{header}\n" if header else "", *lines[1:]]), encoding="utf-8")

    with pytest.raises(DriftError, match="resources differ") as caught:
        service.check(consumer)
    assert [finding.rule.id for finding in caught.value.findings] == ["drift/resources"]
    service.materialize(consumer)
    assert receipt.read_text(encoding="utf-8").splitlines()[0] == RECEIPT_MARKER
    service.check(consumer)


def test_legacy_own_registry_is_drift_and_is_rewritten(tmp_path: Path) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)
    service = SchemaClosureService(CONFIG, source_provider=provider)
    service.materialize(consumer)
    registry = consumer / "specs/schema-registry.yml"
    current = registry.read_text(encoding="utf-8")
    registry.write_text(current.replace(REGISTRY_MARKER, "schema_version: 2"), encoding="utf-8")

    with pytest.raises(DriftError, match="registry differs") as caught:
        service.check(consumer)
    assert [finding.rule.id for finding in caught.value.findings] == ["drift/registry"]
    service.materialize(consumer)
    assert registry.read_text(encoding="utf-8") == current
    service.check(consumer)


@pytest.mark.parametrize(
    "header",
    [
        f"{REGISTRY_MARKER}\nresources: {{}}\n",
        "schema_version: 2\nresources: {}\n",
        "schema_version: 1\n",
    ],
    ids=["current", "legacy-2", "legacy-1"],
)
def test_dependency_registry_is_read_in_each_accepted_form(tmp_path: Path, header: str) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)
    write_tree(
        tmp_path / "shared",
        {
            "specs/schema-registry.yml": (
                f"{header}schemas:\n  shared:main@1: schemas/main.schema.yaml\n"
                "exports: [shared:main@1]\n"
            )
        },
    )
    service = SchemaClosureService(CONFIG, source_provider=provider)

    service.materialize(consumer)

    assert "shared:main@1" in load_registry(consumer / "specs/schema-registry.yml").schemas
    service.check(consumer)


@pytest.mark.parametrize(
    "header",
    ["_schema: kleisis:schema-registry@3\n", "", f"{REGISTRY_MARKER}\nschema_version: 2\n"],
    ids=["other-identifier", "absent", "both-keys"],
)
def test_dependency_registry_without_its_format_identifier_fails(
    tmp_path: Path, header: str
) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)
    write_tree(
        tmp_path / "shared",
        {
            "specs/schema-registry.yml": (
                f"{header}schemas:\n  shared:main@1: schemas/main.schema.yaml\n"
                "exports: [shared:main@1]\nresources: {}\n"
            )
        },
    )

    with pytest.raises(RegistryError, match="write _schema: kleisis:schema-registry@2"):
        SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)


def test_unknown_absolute_identifier_names_uri_and_referring_file(tmp_path: Path) -> None:
    consumer, provider = make_two_sources(tmp_path, "https://primitives.example/missing")

    with pytest.raises(
        ReferenceError,
        match="'https://primitives.example/missing' in specs/schemas/owned.schema.yaml",
    ):
        SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)


def test_dependencies_mapping_one_identifier_to_different_bytes_fail(tmp_path: Path) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)
    write_tree(
        tmp_path / "shared",
        {
            "schemas/note.schema.yaml": f"$id: {NOTE}\ntype: integer\n",
            "specs/schema-registry.yml": f"""_schema: kleisis:schema-registry@2
schemas:
  shared:main@1: schemas/main.schema.yaml
exports: [shared:main@1]
resources:
  {NOTE}: schemas/note.schema.yaml
""",
        },
    )

    with pytest.raises(ReferenceError, match="shared and primitives map .* to different bytes"):
        SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)


def test_owned_and_materialized_identifier_with_different_bytes_fails(tmp_path: Path) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)
    write_tree(consumer, {"specs/schemas/label.schema.yaml": f"$id: {LABEL}\ntype: integer\n"})

    with pytest.raises(RegistryError, match="duplicate \\$id 'https://primitives.example/label'"):
        SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)


def make_parent_with_resource_child(tmp_path: Path, child_label: str) -> Path:
    """Create a parent owning one resource and a child whose version 2 registry maps one."""
    root = write_tree(
        tmp_path / "parent",
        {
            "specs/schemas/parent.schema.yaml": concrete_schema("parent:owned@1"),
            "specs/schemas/label.schema.yaml": f"$id: {LABEL}\ntype: string\n",
            "kleisis.yml": """_schema: kleisis:configuration@1
paths:
  owned_schemas: specs/schemas
  registry: specs/schema-registry.yml
exports: [parent:owned@1]
projects:
  - path: projects/child
    registry: specs/schema-registry.yml
""",
        },
    )
    write_tree(
        root / "projects/child",
        {
            "specs/schemas/child.schema.yaml": concrete_schema("child:owned@1", reference=NOTE),
            ".schema-resources/tool/note.schema.yaml": f"$id: {NOTE}\ntype: string\n",
            ".schema-resources/tool/label.schema.yaml": child_label,
            "specs/schema-registry.yml": f"""_schema: kleisis:schema-registry@2
schemas:
  child:owned@1: specs/schemas/child.schema.yaml
exports: [child:owned@1]
resources:
  {LABEL}: .schema-resources/tool/label.schema.yaml
  {NOTE}: .schema-resources/tool/note.schema.yaml
""",
        },
    )
    return root


def test_composite_registry_imports_child_resources(tmp_path: Path) -> None:
    root = make_parent_with_resource_child(tmp_path, f"$id: {LABEL}\ntype: string\n")

    candidate = SchemaClosureService(CONFIG).build(root)
    try:
        assert {uri: path.as_posix() for uri, path in candidate.registry.resources.items()} == {
            LABEL: "specs/schemas/label.schema.yaml",
            NOTE: "projects/child/.schema-resources/tool/note.schema.yaml",
        }
    finally:
        shutil.rmtree(candidate.resources.parent)


def test_composite_registry_rejects_child_resource_with_different_bytes(tmp_path: Path) -> None:
    root = make_parent_with_resource_child(tmp_path, f"$id: {LABEL}\ntype: integer\n")

    with pytest.raises(RegistryError, match="duplicate \\$id 'https://primitives.example/label'"):
        SchemaClosureService(CONFIG).validate(root)


def make_resource_only(
    tmp_path: Path, owned_reference: str | None, registry_marker: str = REGISTRY_MARKER
) -> tuple[Path, MappedSourceProvider]:
    """Create a consumer whose dependency ``primitives`` selects no contract.

    The registry of ``primitives`` declares its format by ``registry_marker``, and maps one base
    resource unless that marker is the legacy ``schema_version: 1``. The consumer refers to
    ``owned_reference``, or to nothing.
    """
    resources = (
        ""
        if registry_marker == "schema_version: 1"
        else f"resources:\n  {LABEL}: schemas/label.schema.yaml\n"
    )
    primitives = write_tree(
        tmp_path / "primitives",
        {
            "schemas/label.schema.yaml": (
                f"$id: {LABEL}\n$defs:\n  text: {{$ref: text.schema.yaml}}\n"
            ),
            "schemas/text.schema.yaml": "type: string\n",
            "specs/schema-registry.yml": (
                f"{registry_marker}\nschemas: {{}}\nexports: []\n{resources}"
            ),
        },
    )
    consumer = write_tree(
        tmp_path / "consumer",
        {
            "specs/schemas/owned.schema.yaml": concrete_schema(
                "consumer:owned@1", reference=owned_reference
            ),
            "kleisis.yml": f"""_schema: kleisis:configuration@1
paths:
  owned_schemas: specs/schemas
  registry: specs/schema-registry.yml
exports: [consumer:owned@1]
dependencies:
  - id: primitives
    source: {{kind: git, repository: https://example.invalid/primitives.git, commit: {"b" * 40}}}
    registry: specs/schema-registry.yml
""",
        },
    )
    return consumer, MappedSourceProvider({"b" * 40: primitives})


def test_resource_only_dependency_serves_an_absolute_reference(tmp_path: Path) -> None:
    consumer, provider = make_resource_only(tmp_path, f"{LABEL}#/$defs/text")
    service = SchemaClosureService(CONFIG, source_provider=provider)

    service.materialize(consumer)

    resources = consumer / ".kleisis/resources"
    assert sorted(
        path.relative_to(resources).as_posix() for path in resources.rglob("*.schema.yaml")
    ) == ["primitives/schemas/label.schema.yaml", "primitives/schemas/text.schema.yaml"]
    registry = load_registry(consumer / "specs/schema-registry.yml")
    assert set(registry.schemas) == {"consumer:owned@1"}
    assert {uri: path.as_posix() for uri, path in registry.resources.items()} == {
        LABEL: ".kleisis/resources/primitives/schemas/label.schema.yaml"
    }
    service.check(consumer)


def test_resource_only_dependency_with_version_1_registry_fails(tmp_path: Path) -> None:
    consumer, provider = make_resource_only(tmp_path, LABEL, registry_marker="schema_version: 1")

    with pytest.raises(
        RegistryError, match="dependency primitives selects no contract, and its registry of"
    ):
        SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)


def test_unused_resource_only_dependency_fails(tmp_path: Path) -> None:
    consumer, provider = make_resource_only(tmp_path, None)

    with pytest.raises(
        RegistryError, match="dependency primitives selects no contract and no resource"
    ):
        SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)


def _select_resources(consumer: Path, uris: str) -> None:
    """Make the dependency ``primitives`` of a consumer select the given resources."""
    _append(consumer / "kleisis.yml", f"    resources: {uris}\n")


def test_a_selected_resource_is_materialized_without_a_reference(tmp_path: Path) -> None:
    """A resource selected by its $id is materialized with its closure, and the registry maps it,
    although no owned schema references it."""
    consumer, provider = make_resource_only(tmp_path, None)
    _select_resources(consumer, f"[{LABEL}]")
    service = SchemaClosureService(CONFIG, source_provider=provider)

    service.materialize(consumer)

    resources = consumer / ".kleisis/resources"
    assert sorted(
        path.relative_to(resources).as_posix() for path in resources.rglob("*.schema.yaml")
    ) == ["primitives/schemas/label.schema.yaml", "primitives/schemas/text.schema.yaml"]
    registry = load_registry(consumer / "specs/schema-registry.yml")
    assert {uri: path.as_posix() for uri, path in registry.resources.items()} == {
        LABEL: ".kleisis/resources/primitives/schemas/label.schema.yaml"
    }
    service.check(consumer)


def test_a_selected_resource_absent_from_the_registry_fails(tmp_path: Path) -> None:
    """A selected $id that the registry of the source does not map is reported by its URI."""
    consumer, provider = make_resource_only(tmp_path, None)
    _select_resources(consumer, "[https://primitives.example/absent]")

    with pytest.raises(RegistryError) as raised:
        SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)
    assert "does not provide selected resources: https://primitives.example/absent" in str(
        raised.value
    )
    assert [finding.rule.id for finding in raised.value.findings] == ["resource/unprovided"]


def test_a_selected_resource_must_be_an_absolute_identifier(tmp_path: Path) -> None:
    """A selected resource is named by an absolute $id, never by a path."""
    consumer, provider = make_resource_only(tmp_path, None)
    _select_resources(consumer, "[schemas/label.schema.yaml]")

    with pytest.raises(RecordError, match="is no absolute \\$id"):
        SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)


def test_a_dependency_serving_a_used_keyword_is_used(tmp_path: Path) -> None:
    """A dependency that selects no contract and serves no reference is used when an owned schema
    uses a keyword that its registry declares."""
    consumer, provider = make_resource_only(tmp_path, None)
    _append(consumer / "specs/schemas/owned.schema.yaml", "x-example: value\n")
    _append(
        tmp_path / "primitives/specs/schema-registry.yml",
        'keywords:\n  x-example: "marks an example field"\n',
    )

    SchemaClosureService(CONFIG, source_provider=provider).materialize(consumer)


def test_a_dependency_declaring_only_unused_keywords_fails(tmp_path: Path) -> None:
    consumer, provider = make_resource_only(tmp_path, None)
    _append(
        tmp_path / "primitives/specs/schema-registry.yml",
        'keywords:\n  x-example: "marks an example field"\n',
    )

    with pytest.raises(RegistryError, match="no owned schema uses its keywords"):
        SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)


ROOTED = "/specs/schemas/defs.schema.yaml"


def make_rooted_consumer(tmp_path: Path, export_reference: str | None) -> Path:
    """Create a consumer with no dependency, whose support schema holds a vault-rooted ``$ref``.

    The support schema lies outside the export closure; the export refers to
    ``export_reference``, or to nothing.
    """
    return write_tree(
        tmp_path / "consumer",
        {
            "specs/schemas/owned.schema.yaml": concrete_schema(
                "consumer:owned@1", reference=export_reference
            ),
            "specs/schemas/defs.schema.yaml": "type: string\n",
            "specs/schemas/support.schema.yaml": f"$ref: {ROOTED}\n",
            "kleisis.yml": f"{RECORD_MARKER}exports: [consumer:owned@1]\n",
        },
    )


def test_vault_rooted_reference_outside_every_export_closure_is_admitted(
    tmp_path: Path,
) -> None:
    SchemaClosureService(CONFIG).validate(make_rooted_consumer(tmp_path, None))


def test_vault_rooted_reference_in_an_export_closure_fails(tmp_path: Path) -> None:
    consumer = make_rooted_consumer(tmp_path, ROOTED)

    with pytest.raises(
        ReferenceError,
        match=f"'{ROOTED}' in specs/schemas/owned.schema.yaml .* absolute \\$id",
    ):
        SchemaClosureService(CONFIG).validate(consumer)


def test_vault_rooted_reference_in_a_materialized_file_fails(tmp_path: Path) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)
    write_tree(
        tmp_path / "primitives",
        {"schemas/note.schema.yaml": f"$id: {NOTE}\n$ref: /schemas/text.schema.yaml\n"},
    )

    with pytest.raises(
        ReferenceError,
        match="'/schemas/text.schema.yaml' in .kleisis/resources/primitives/"
        "schemas/note.schema.yaml .* absolute \\$id",
    ):
        SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)


def test_vault_rooted_reference_in_a_child_export_closure_fails(tmp_path: Path) -> None:
    root = write_tree(
        tmp_path / "parent",
        {
            "specs/schemas/parent.schema.yaml": concrete_schema("parent:owned@1"),
            "kleisis.yml": """_schema: kleisis:configuration@1
paths:
  owned_schemas: specs/schemas
  registry: specs/schema-registry.yml
exports: [parent:owned@1]
projects:
  - path: projects/child
    registry: specs/schema-registry.yml
""",
        },
    )
    write_tree(
        root / "projects/child",
        {
            "specs/schemas/child.schema.yaml": concrete_schema("child:owned@1", reference=ROOTED),
            "specs/schemas/defs.schema.yaml": "type: string\n",
            "specs/schema-registry.yml": """_schema: kleisis:schema-registry@2
schemas:
  child:owned@1: specs/schemas/child.schema.yaml
exports: [child:owned@1]
resources: {}
""",
        },
    )

    with pytest.raises(
        ReferenceError,
        match=f"'{ROOTED}' in projects/child/specs/schemas/child.schema.yaml .* absolute \\$id",
    ):
        SchemaClosureService(CONFIG).validate(root)


def test_a_child_registry_is_read_at_the_path_that_the_parent_declares(tmp_path: Path) -> None:
    root = tmp_path / "parent"
    (root / "schemas").mkdir(parents=True)
    (root / "schemas/parent.schema.yaml").write_text(
        concrete_schema("parent:owned@1"), encoding="utf-8"
    )
    (root / "kleisis.yml").write_text(
        "_schema: kleisis:configuration@1\n"
        "paths: {owned_schemas: schemas, registry: registry.yml}\n"
        "exports: [parent:owned@1]\n"
        "projects:\n  - path: child\n    registry: contracts/registry.yml\n",
        encoding="utf-8",
    )
    child = root / "child"
    (child / "contracts").mkdir(parents=True)
    (child / "contracts/child.schema.yaml").write_text(
        concrete_schema("child:owned@1"), encoding="utf-8"
    )
    (child / "contracts/registry.yml").write_text(
        f"{REGISTRY_MARKER}\nschemas:\n  child:owned@1: contracts/child.schema.yaml\n"
        "exports: [child:owned@1]\n",
        encoding="utf-8",
    )

    SchemaClosureService(CONFIG).materialize(root)

    registry = load_registry(root / "registry.yml")
    assert registry.schemas["child:owned@1"].as_posix() == "child/contracts/child.schema.yaml"


def _append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(text)


def test_a_keyword_declared_by_the_configuration_enters_the_registry(tmp_path: Path) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)
    owned = consumer / "specs/schemas/owned.schema.yaml"
    _append(owned, "x-example: value\n")
    _append(consumer / "kleisis.yml", 'keywords:\n  x-example: "marks an example field"\n')

    SchemaClosureService(CONFIG, source_provider=provider).materialize(consumer)

    text = (consumer / "specs/schema-registry.yml").read_text(encoding="utf-8")
    assert text.endswith('keywords:\n  "x-example": "marks an example field"\n')
    assert load_registry(consumer / "specs/schema-registry.yml").keywords == {
        "x-example": "marks an example field"
    }


def test_a_keyword_declared_by_a_dependency_admits_its_use(tmp_path: Path) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)
    _append(consumer / "specs/schemas/owned.schema.yaml", "x-example: value\n")
    _append(
        tmp_path / "primitives/specs/schema-registry.yml",
        'keywords:\n  x-example: "marks an example field"\n',
    )

    SchemaClosureService(CONFIG, source_provider=provider).materialize(consumer)

    # The registry of the consumer lists only its own keywords, and here declares none.
    assert "keywords" not in (consumer / "specs/schema-registry.yml").read_text(encoding="utf-8")


def test_an_undeclared_keyword_is_reported_and_a_property_name_is_not(tmp_path: Path) -> None:
    consumer, provider = make_two_sources(tmp_path, NOTE)
    _append(
        consumer / "specs/schemas/owned.schema.yaml",
        "x-example: value\n$defs:\n  label:\n    properties:\n      x-name: {x-widget: text}\n",
    )

    with pytest.raises(RegistryError, match="x-example, x-widget") as caught:
        SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)
    assert [finding.locus for finding in caught.value.findings] == [
        "/x-example",
        "/$defs/label/properties/x-name/x-widget",
    ]


def write_source_policy(consumer: Path, sources: str) -> None:
    """Move the configuration of ``consumer`` to the current format and append ``sources``."""
    configuration = consumer / "kleisis.yml"
    text = configuration.read_text(encoding="utf-8").replace(
        "kleisis:configuration@1", RECORD_FORMAT
    )
    configuration.write_text(text + f"sources:\n{sources}", encoding="utf-8")


def test_the_configured_retry_policy_reaches_the_source_provider(
    tmp_path: Path, exact_source: tuple[Path, str]
) -> None:
    source, commit = exact_source
    consumer = tmp_path / "consumer"
    make_consumer(consumer, commit)
    write_source_policy(
        consumer,
        "  retry:\n    attempts: 1\n    first_wait_seconds: 0\n    wait_factor: 1\n"
        "  timeout:\n    git_seconds: 5\n    download_seconds: 7.5\n",
    )
    provider = CopySourceProvider(source)

    SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)

    assert provider.policies == [
        SourcePolicy(
            retry=RetryPolicy(attempts=1, first_wait_seconds=0.0, wait_factor=1.0),
            timeout=TimeoutPolicy(git_seconds=5.0, download_seconds=7.5),
        )
    ]


def test_a_former_format_gives_the_source_provider_the_default_policy(
    tmp_path: Path, exact_source: tuple[Path, str]
) -> None:
    source, commit = exact_source
    consumer = tmp_path / "consumer"
    make_consumer(consumer, commit)
    provider = CopySourceProvider(source)

    SchemaClosureService(CONFIG, source_provider=provider).validate(consumer)

    assert provider.policies == [DEFAULT_SOURCE_POLICY]
