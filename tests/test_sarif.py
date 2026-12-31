"""Tests of the SARIF output of the validation and check commands."""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from conftest import concrete_schema
from elenchos_profile import identities, log_text, violations
from test_service import (
    LABEL,
    NOTE,
    RECORD_MARKER,
    REGISTRY_MARKER,
    ROOTED,
    make_consumer,
    make_resource_only,
    make_rooted_consumer,
    make_two_sources,
    write_tree,
)

import kleisis.application.service as service_module
from kleisis import __version__
from kleisis.application.service import SchemaClosureService
from kleisis.cli import main
from kleisis.domain.models import Source, SourcePolicy
from kleisis.domain.records import RECORD_FORMAT
from kleisis.errors import SourceError
from kleisis.findings import (
    REFERENCE_UNRESOLVED,
    RULES,
    Finding,
    KeyPath,
    Rule,
    complete,
    pointer,
)
from kleisis.sarif import sarif_log

CONFIG = PurePosixPath("kleisis.yml")
"""The configuration of the consumer in each test tree."""

RECORD = "path:kleisis.yml"
OWNED = "path:specs/schemas/owned.schema.yaml"


def run_main(arguments: list[str]) -> int:
    """Run the command line and return its exit status."""
    try:
        main(arguments)
    except SystemExit as exc:
        assert isinstance(exc.code, int)
        return exc.code
    return 0


def run_sarif(
    capsys: pytest.CaptureFixture[str], command: str, root: Path
) -> tuple[int, dict[str, Any]]:
    """Run one command with SARIF output and return its exit status and its log."""
    status = run_main([command, "--root", str(root), "--format", "sarif"])
    log: dict[str, Any] = json.loads(capsys.readouterr().out)
    return status, log


def invocation(log: dict[str, Any]) -> dict[str, Any]:
    """Return the single invocation of the single run of ``log``."""
    [run] = log["runs"]
    [declared] = run["invocations"]
    assert isinstance(declared, dict)
    return declared


def stop_reason(log: dict[str, Any]) -> str:
    """Return the reason stated by the failed invocation of the single run of ``log``."""
    declared = invocation(log)
    assert declared["executionSuccessful"] is False
    [notification] = declared["toolExecutionNotifications"]
    assert notification["level"] == "error"
    text = notification["message"]["text"]
    assert isinstance(text, str)
    return text


def use_provider(monkeypatch: pytest.MonkeyPatch, provider: object) -> None:
    """Make the command acquire every source through ``provider``."""
    monkeypatch.setattr(service_module, "ExactSourceProvider", lambda: provider)


class FailingSourceProvider:
    """Fail to acquire every source."""

    def acquire(self, source: Source, destination: Path, *, policy: SourcePolicy) -> None:
        del source, destination, policy
        raise SourceError("planted acquisition failure")


Scenario = Callable[[Path, pytest.MonkeyPatch], Path]


def record_only(text: str, *, owned: bool = True) -> Scenario:
    """A consumer holding one record and, when ``owned``, an empty owned schema directory."""

    def build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        del monkeypatch
        root = write_tree(tmp_path / "consumer", {"kleisis.yml": text})
        if owned:
            (root / "specs/schemas").mkdir(parents=True)
        return root

    return build


def owned_tree(files: dict[str, str], exports: str = "[consumer:owned@1]") -> Scenario:
    """A consumer without dependency, owning ``files`` below ``specs/schemas``."""

    def build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        del monkeypatch
        return write_tree(
            tmp_path / "consumer",
            {
                "kleisis.yml": f"{RECORD_MARKER}exports: {exports}\n",
                **{f"specs/schemas/{name}": text for name, text in files.items()},
            },
        )

    return build


def owned_reference(reference: str, files: dict[str, str] | None = None) -> Scenario:
    """A consumer whose single export holds one ``$ref``, beside ``files``."""
    return owned_tree(
        {"owned.schema.yaml": concrete_schema("consumer:owned@1", reference=reference)}
        | (files or {})
    )


def two_sources(reference: str, edit: Callable[[Path, Path], None] | None = None) -> Scenario:
    """The consumer of ``make_two_sources``, after ``edit`` of its tree and of the tests tree."""

    def build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        consumer, provider = make_two_sources(tmp_path, reference)
        if edit is not None:
            edit(tmp_path, consumer)
        use_provider(monkeypatch, provider)
        return consumer

    return build


def resource_only(reference: str | None, marker: str = REGISTRY_MARKER) -> Scenario:
    """The consumer of ``make_resource_only``."""

    def build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        consumer, provider = make_resource_only(tmp_path, reference, registry_marker=marker)
        use_provider(monkeypatch, provider)
        return consumer

    return build


def failing_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "consumer"
    make_consumer(root, "a" * 40)
    use_provider(monkeypatch, FailingSourceProvider())
    return root


def linked_support(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = owned_tree({"owned.schema.yaml": concrete_schema("consumer:owned@1")})(
        tmp_path, monkeypatch
    )
    (root / "specs/schemas/defs.txt").write_text("type: string\n", encoding="utf-8")
    (root / "specs/schemas/support.schema.yaml").symlink_to("defs.txt")
    return root


def rooted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    del monkeypatch
    return make_rooted_consumer(tmp_path, ROOTED)


def replace_in(path: Path, old: str, new: str) -> None:
    """Replace one text in a fixture file."""
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def primitives_registry_format_3(tests: Path, consumer: Path) -> None:
    del consumer
    replace_in(
        tests / "primitives/specs/schema-registry.yml",
        REGISTRY_MARKER,
        "_schema: kleisis:schema-registry@3",
    )


def primitives_contract_renamed(tests: Path, consumer: Path) -> None:
    del consumer
    replace_in(
        tests / "primitives/schemas/record.schema.yaml",
        "const: primitives:record@1",
        "const: x:y@1",
    )


def keyword_declared_twice(tests: Path, consumer: Path) -> None:
    for path in (tests / "primitives/specs/schema-registry.yml", consumer / "kleisis.yml"):
        with path.open("a", encoding="utf-8") as stream:
            stream.write('keywords:\n  x-shared: "a keyword declared by two sources"\n')


def shared_contract_unprovided(tests: Path, consumer: Path) -> None:
    del tests
    replace_in(
        consumer / "kleisis.yml",
        "contracts: [shared:main@1]",
        "contracts: [shared:main@1, shared:absent@1]",
    )


def shared_resource_unprovided(tests: Path, consumer: Path) -> None:
    del tests
    replace_in(
        consumer / "kleisis.yml",
        "contracts: [shared:main@1]",
        "contracts: [shared:main@1]\n    resources: [https://shared.example/absent]",
    )


def note_mapped_twice(tests: Path, consumer: Path) -> None:
    del consumer
    write_tree(
        tests / "shared",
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


def note_mapped_to_text(tests: Path, consumer: Path) -> None:
    del consumer
    replace_in(
        tests / "primitives/specs/schema-registry.yml",
        f"{NOTE}: schemas/note.schema.yaml",
        f"{NOTE}: schemas/text.schema.yaml",
    )


def owned_label_differs(tests: Path, consumer: Path) -> None:
    del tests
    write_tree(consumer, {"specs/schemas/label.schema.yaml": f"$id: {LABEL}\ntype: integer\n"})


def child_shares_other_bytes(tests: Path, consumer: Path) -> None:
    del tests
    with (consumer / "kleisis.yml").open("a", encoding="utf-8") as record:
        record.write(
            "projects:\n  - path: projects/child\n    registry: specs/schema-registry.yml\n"
        )
    write_tree(
        consumer / "projects/child",
        {
            "specs/schemas/child.schema.yaml": concrete_schema("child:owned@1"),
            ".schema-resources/shared/schemas/main.schema.yaml": concrete_schema("shared:main@1"),
            "specs/schema-registry.yml": """_schema: kleisis:schema-registry@2
schemas:
  child:owned@1: specs/schemas/child.schema.yaml
  shared:main@1: .schema-resources/shared/schemas/main.schema.yaml
exports: [child:owned@1]
resources: {}
""",
        },
    )


def child_with_missing_dependency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    del monkeypatch
    return write_tree(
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
            "projects/child/specs/schemas/child.schema.yaml": concrete_schema("child:owned@1"),
            "projects/child/specs/schema-registry.yml": """_schema: kleisis:schema-registry@2
schemas:
  child:owned@1: specs/schemas/child.schema.yaml
  tool:base@1: specs/schemas/base.schema.yaml
exports: [child:owned@1]
resources: {}
""",
        },
    )


def misnamed_schemas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A consumer that numbers its schema files, and names a contract and a support file amiss."""
    del monkeypatch
    return write_tree(
        tmp_path / "consumer",
        {
            "kleisis.yml": """_schema: kleisis:configuration@2
paths:
  owned_schemas: specs/schemas
  registry: specs/schema-registry.yml
schemas:
  file_name:
    pattern: "{name}.v{version}"
exports: [consumer:configuration@2]
""",
            "specs/schemas/configuration.schema.yaml": concrete_schema("consumer:configuration@2"),
            "specs/schemas/common.schema.yaml": "type: string\n",
        },
    )


CONSUMER_RECORD = RECORD_MARKER + "exports: [consumer:owned@1]\n"
#: Rules of a fault in the resource record, the configuration of the command: status 2.
RECORD_RULES = {"record/unreadable", "record/invalid", "record/path-overlap", "path/escape"}
SCENARIOS: dict[str, tuple[Scenario, list[str]]] = {
    "record/unreadable": (
        record_only("_schema: [\n"),
        [f"kleisis|record/unreadable|{RECORD}"],
    ),
    "record/invalid": (
        record_only(f"{RECORD_MARKER}exports: x\n"),
        [f"kleisis|record/invalid|{RECORD}|/exports"],
    ),
    "record/path-overlap": (
        record_only(RECORD_MARKER + "  resources: specs\n"),
        [f"kleisis|record/path-overlap|{RECORD}|/paths/resources|specs/schemas"],
    ),
    "path/escape": (
        record_only(
            "_schema: kleisis:configuration@1\npaths:\n  owned_schemas: ../outside\n"
            "  registry: specs/schema-registry.yml\n"
        ),
        [f"kleisis|path/escape|{RECORD}|/paths/owned_schemas"],
    ),
    "path/absent": (
        record_only(
            RECORD_MARKER,
            owned=False,
        ),
        [f"kleisis|path/absent|{RECORD}|/paths/owned_schemas"],
    ),
    "source/unavailable": (
        failing_source,
        [f"kleisis|source/unavailable|{RECORD}|/dependencies|shared"],
    ),
    "registry/invalid": (
        two_sources(NOTE, primitives_registry_format_3),
        [
            "kleisis|registry/invalid|path:.kleisis/resources/primitives/specs/schema-registry.yml"
            "|/_schema"
        ],
    ),
    "schema/unreadable": (
        owned_tree(
            {
                "owned.schema.yaml": concrete_schema("consumer:owned@1"),
                "broken.schema.yaml": "type: [\n",
            }
        ),
        ["kleisis|schema/unreadable|path:specs/schemas/broken.schema.yaml"],
    ),
    "schema/link": (
        linked_support,
        ["kleisis|schema/link|path:specs/schemas/support.schema.yaml"],
    ),
    "schema/file-name": (
        misnamed_schemas,
        [
            "kleisis|schema/file-name|path:specs/schemas/common.schema.yaml",
            "kleisis|schema/file-name|path:specs/schemas/configuration.schema.yaml"
            "|/properties/_schema/const",
        ],
    ),
    "contract/binding": (
        owned_tree({"owned.schema.yaml": "type: object\nrequired: [_schema]\n"}, exports="[]"),
        [f"kleisis|contract/binding|{OWNED}|/properties/_schema"],
    ),
    "contract/identifier": (
        owned_tree({"owned.schema.yaml": concrete_schema("Consumer:owned@1")}, exports="[]"),
        [f"kleisis|contract/identifier|{OWNED}|/properties/_schema/const"],
    ),
    "keyword/duplicate": (
        two_sources(NOTE, keyword_declared_twice),
        [f"kleisis|keyword/duplicate|{RECORD}|/dependencies|primitives:x-shared"],
    ),
    "keyword/undeclared": (
        owned_tree(
            {"owned.schema.yaml": concrete_schema("consumer:owned@1") + "x-example: value\n"}
        ),
        [f"kleisis|keyword/undeclared|{OWNED}|/x-example"],
    ),
    "contract/binding-mismatch": (
        two_sources(NOTE, primitives_contract_renamed),
        [
            "kleisis|contract/binding-mismatch"
            "|path:.kleisis/resources/primitives/schemas/record.schema.yaml|/properties/_schema/const"
        ],
    ),
    "contract/duplicate": (
        owned_tree(
            {
                "a.schema.yaml": concrete_schema("consumer:owned@1"),
                "b.schema.yaml": concrete_schema("consumer:owned@1"),
            }
        ),
        ["kleisis|contract/duplicate|path:specs/schemas/b.schema.yaml|/properties/_schema/const"],
    ),
    "contract/unexported": (
        owned_tree(
            {
                "owned.schema.yaml": concrete_schema("consumer:owned@1"),
                "hidden.schema.yaml": concrete_schema("consumer:hidden@1"),
            }
        ),
        [
            "kleisis|contract/unexported|path:specs/schemas/hidden.schema.yaml"
            "|/properties/_schema/const"
        ],
    ),
    "contract/unowned-export": (
        owned_tree(
            {"owned.schema.yaml": concrete_schema("consumer:owned@1")},
            exports="[consumer:owned@1, consumer:ghost@1, consumer:phantom@1]",
        ),
        [
            f"kleisis|contract/unowned-export|{RECORD}|/exports|consumer:ghost@1",
            f"kleisis|contract/unowned-export|{RECORD}|/exports|consumer:phantom@1",
        ],
    ),
    "contract/unprovided": (
        two_sources(NOTE, shared_contract_unprovided),
        [f"kleisis|contract/unprovided|{RECORD}|/dependencies|shared:absent@1"],
    ),
    "resource/unprovided": (
        two_sources(NOTE, shared_resource_unprovided),
        [f"kleisis|resource/unprovided|{RECORD}|/dependencies|https://shared.example/absent"],
    ),
    "dependency/no-resources": (
        resource_only(LABEL, marker="schema_version: 1"),
        [f"kleisis|dependency/no-resources|{RECORD}|/dependencies|primitives"],
    ),
    "dependency/unused": (
        resource_only(None),
        [f"kleisis|dependency/unused|{RECORD}|/dependencies|primitives"],
    ),
    "reference/unmapped": (
        two_sources("https://primitives.example/missing"),
        [f"kleisis|reference/unmapped|{OWNED}|link:https://primitives.example/missing"],
    ),
    "reference/conflicting-bytes": (
        two_sources(NOTE, note_mapped_twice),
        [f"kleisis|reference/conflicting-bytes|{OWNED}|link:{NOTE}"],
    ),
    "reference/identifier-mismatch": (
        two_sources(NOTE, note_mapped_to_text),
        [
            "kleisis|reference/identifier-mismatch"
            f"|path:.kleisis/resources/primitives/schemas/text.schema.yaml|/$id|{NOTE}"
        ],
    ),
    "reference/leaves-source": (
        owned_reference("../../../outside.schema.yaml"),
        [f"kleisis|reference/leaves-source|{OWNED}|link:../../../outside.schema.yaml"],
    ),
    "reference/vault-rooted": (
        rooted,
        [f"kleisis|reference/vault-rooted|{OWNED}|link:{ROOTED}"],
    ),
    "reference/target-absent": (
        owned_reference("missing.schema.yaml"),
        [f"kleisis|reference/target-absent|{OWNED}|link:missing.schema.yaml"],
    ),
    "reference/unresolved": (
        owned_reference(
            "defs.schema.yaml#/$defs/missing",
            {"defs.schema.yaml": "$defs:\n  value: {type: string}\n"},
        ),
        [f"kleisis|reference/unresolved|{OWNED}|link:defs.schema.yaml#/$defs/missing"],
    ),
    "reference/chain-too-long": (
        owned_reference("loop.schema.yaml", {"loop.schema.yaml": '$ref: "#"\n'}),
        [f"kleisis|reference/chain-too-long|{OWNED}|link:loop.schema.yaml"],
    ),
    "resources/conflicting-bytes": (
        two_sources(NOTE, owned_label_differs),
        [
            "kleisis|resources/conflicting-bytes"
            "|path:.kleisis/resources/primitives/schemas/label.schema.yaml|/$id"
        ],
    ),
    "child/missing-dependency": (
        child_with_missing_dependency,
        [
            "kleisis|child/missing-dependency|path:projects/child/specs/schema-registry.yml"
            "|/schemas/tool:base@1"
        ],
    ),
    "child/shared-bytes": (
        two_sources(NOTE, child_shares_other_bytes),
        [
            "kleisis|child/shared-bytes"
            "|path:projects/child/.schema-resources/shared/schemas/main.schema.yaml"
        ],
    ),
}


@pytest.mark.parametrize("command", ["validate", "check"])
@pytest.mark.parametrize("rule", sorted(SCENARIOS))
def test_failure_log_is_repeatable(
    rule: str,
    command: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Two fresh stages must produce the same bytes and name only repository files."""
    scenario, expected = SCENARIOS[rule]
    root = scenario(tmp_path, monkeypatch)
    output = tmp_path / "findings.sarif"
    arguments = [command, "--root", str(root), "--format", "sarif", "--output", str(output)]
    logs = []
    for parent in (tmp_path / "first", tmp_path / "second"):
        parent.mkdir()
        monkeypatch.setattr(
            service_module.tempfile, "gettempdir", lambda parent=parent: str(parent)
        )
        assert run_main(arguments) == (2 if rule in RECORD_RULES else 1)
        captured = capsys.readouterr()
        data = output.read_bytes()
        log = json.loads(data)
        assert violations(log) == []
        assert identities(log) == expected
        assert "kleisis-stage-" not in captured.err
        assert b"kleisis-stage-" not in data
        assert str(parent).encode() not in data
        assert str(root).encode() not in data
        if rule == "reference/leaves-source":
            message = (
                "In specs/schemas/owned.schema.yaml, "
                "$ref '../../../outside.schema.yaml' leaves its source"
            )
            assert log["runs"][0]["results"][0]["message"]["text"] == message
            assert captured.err == f"kleisis: {message}\n"
        logs.append(data)
    assert logs[0] == logs[1]


@pytest.mark.parametrize("contents", ["schemas: [\n", None])
def test_dependency_registry_error_names_its_repository_path(
    contents: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The parser mark or the OS error must use the same path as the registry finding."""
    root = two_sources(NOTE)(tmp_path, monkeypatch)
    registry = tmp_path / "primitives/specs/schema-registry.yml"
    if contents is None:
        registry.unlink()
    else:
        registry.write_text(contents, encoding="utf-8")
    status, log = run_sarif(capsys, "validate", root)

    assert status == 1
    assert violations(log) == []
    path = ".kleisis/resources/primitives/specs/schema-registry.yml"
    assert identities(log) == [f"kleisis|registry/invalid|path:{path}"]
    [result] = log["runs"][0]["results"]
    message = result["message"]["text"]
    assert message.startswith(f"cannot read {path}: ")
    assert message.count(path) >= 2
    assert "kleisis-stage-" not in message


def test_filesystem_failure_names_both_repository_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failed copy names the input and the candidate output in the notification."""
    root = two_sources(NOTE)(tmp_path, monkeypatch)

    def fail(source: Path, target: Path) -> None:
        raise OSError(5, "planted failure", source, None, target)

    monkeypatch.setattr("kleisis.application.materialization.copy_file", fail)
    status, log = run_sarif(capsys, "check", root)

    assert status == 1
    assert violations(log) == []
    assert identities(log) == []
    reason = stop_reason(log)
    assert "kleisis-stage-" not in reason
    assert reason.count(".kleisis/resources/") == 2


@pytest.mark.parametrize("command", ["validate", "check"])
def test_external_file_is_distinct_from_repository_root(
    command: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Keep the original OS filenames and describe the external file in the notification."""
    root = two_sources(NOTE)(tmp_path, monkeypatch)
    original = OSError(13, "Permission denied", root, None, tmp_path / "external")

    def fail(*args: object, **kwargs: object) -> None:
        raise original

    monkeypatch.setattr("kleisis.application.materialization.copy_file", fail)
    status, log = run_sarif(capsys, command, root)
    assert status == 1
    assert violations(log) == []
    assert identities(log) == []
    assert stop_reason(log) == (
        "filesystem operation failed: [Errno 13] Permission denied: "
        ". -> a file outside the repository"
    )
    assert original.filename == root
    assert original.filename2 == tmp_path / "external"


@pytest.mark.parametrize("command", ["validate", "check"])
@pytest.mark.parametrize("operation", ["checkout", "archive"])
def test_temporary_file_failure_names_operation_and_dependency(
    command: str,
    operation: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A failed temporary write ends the invocation without assigning a file identity."""
    root = tmp_path / "consumer"
    make_consumer(root, "a" * 40)
    if operation == "checkout":
        mkdir = Path.mkdir

        def fail_checkout(path: Path, *args: Any, **kwargs: Any) -> None:
            if path.name == "shared.git":
                raise PermissionError(13, "Permission denied", path)
            mkdir(path, *args, **kwargs)

        monkeypatch.setattr(Path, "mkdir", fail_checkout)
        expected = (
            "cannot create the temporary Git checkout for dependency shared: Permission denied"
        )
    else:
        data = b"fixture"
        replace_in(
            root / "kleisis.yml",
            "kind: git\n      repository: https://example.invalid/source.git\n"
            f"      commit: {'a' * 40}",
            "kind: artifact\n      locator: https://example.invalid/source.zip\n"
            f"      source_commit: {'a' * 40}\n      sha256: {hashlib.sha256(data).hexdigest()}",
        )
        monkeypatch.setattr("kleisis.infrastructure.sources._artifact_bytes", lambda *args: data)

        def fail_archive(path: Path, contents: bytes) -> int:
            raise OSError(28, "No space left on device", path)

        monkeypatch.setattr(Path, "write_bytes", fail_archive)
        expected = (
            "cannot write the temporary archive for dependency shared: No space left on device"
        )

    status, log = run_sarif(capsys, command, root)
    assert status == 1
    assert violations(log) == []
    assert identities(log) == []
    assert stop_reason(log) == f"filesystem operation failed: {expected}"


@pytest.mark.parametrize("command", ["validate", "check"])
def test_git_diagnostic_keeps_raw_stderr_only_in_the_cause(
    command: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Git can name both its checkout and an archive outside the checkout."""
    root = tmp_path / "consumer"
    make_consumer(root, "a" * 40)

    def git(arguments: list[str], *, cwd: Path, **options: Any) -> Any:
        if arguments[1] == "config":
            return subprocess.CompletedProcess(arguments, 1, "", "")
        detail = f"fatal: cannot move {cwd}/config to {cwd.parent}/shared.tar"
        raise subprocess.CalledProcessError(128, arguments, stderr=detail)

    monkeypatch.setattr("kleisis.infrastructure.sources.subprocess.run", git)
    logs = []
    for parent in (tmp_path / "first", tmp_path / "second"):
        parent.mkdir()
        monkeypatch.setattr(
            service_module.tempfile, "gettempdir", lambda parent=parent: str(parent)
        )
        with pytest.raises(SystemExit) as stopped:
            main([command, "--root", str(root), "--format", "sarif"])
        assert stopped.value.code == 1
        failure = stopped.value.__cause__
        assert isinstance(failure, SourceError)
        cause = failure.__cause__
        while isinstance(cause, SourceError):
            cause = cause.__cause__
        assert isinstance(cause, subprocess.CalledProcessError)
        assert str(parent) in cause.stderr
        assert "shared.tar" in cause.stderr
        captured = capsys.readouterr()
        log = json.loads(captured.out)
        assert violations(log) == []
        assert identities(log) == SCENARIOS["source/unavailable"][1]
        message = (
            "Git source acquisition failed for dependency shared: git init exited with status 128"
        )
        assert log["runs"][0]["results"][0]["message"]["text"] == message
        assert captured.err == f"kleisis: {message}\n"
        logs.append(captured.out.encode())
    assert logs[0] == logs[1]


@pytest.mark.parametrize("rule", sorted(SCENARIOS))
def test_validation_failure_yields_one_conforming_result_per_failure(
    rule: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scenario, expected = SCENARIOS[rule]
    root = scenario(tmp_path, monkeypatch)

    status, log = run_sarif(capsys, "validate", root)

    assert status == (2 if rule in RECORD_RULES else 1)
    assert violations(log) == []
    assert [result["ruleId"] for result in log["runs"][0]["results"]] == [rule] * len(expected)
    assert identities(log) == expected
    assert stop_reason(log) == (
        f"the build stopped at its first failure ({rule}); later stages were not evaluated"
    )


def test_drift_of_each_output_yields_its_own_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    consumer = two_sources(NOTE)(tmp_path, monkeypatch)
    SchemaClosureService(CONFIG).materialize(consumer)
    (consumer / ".kleisis/resources/shared/schemas/main.schema.yaml").write_text(
        "# drift\n", encoding="utf-8"
    )
    with (consumer / "specs/schema-registry.yml").open("a", encoding="utf-8") as registry:
        registry.write("# drift\n")

    status, log = run_sarif(capsys, "check", consumer)

    assert status == 1
    assert violations(log) == []
    assert identities(log) == [
        "kleisis|drift/resources|path:.kleisis/resources/",
        "kleisis|drift/registry|path:specs/schema-registry.yml",
    ]
    assert invocation(log) == {"executionSuccessful": True}
    uris = [
        result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        for result in log["runs"][0]["results"]
    ]
    assert uris == [".kleisis/resources/", "specs/schema-registry.yml"]


def test_absent_resources_keep_their_path_when_combined_with_registry_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The check collects a directory error before reporting both outputs."""
    root = two_sources(NOTE)(tmp_path, monkeypatch)
    replace_in(root / "kleisis.yml", "paths:\n", "paths:\n  resources: generated/files\n")
    status, log = run_sarif(capsys, "check", root)
    assert status == 1
    assert violations(log) == []
    assert identities(log) == [
        "kleisis|drift/resources|path:generated/files/",
        "kleisis|drift/registry|path:specs/schema-registry.yml",
    ]
    assert invocation(log) == {"executionSuccessful": True}
    assert log["runs"][0]["results"][0]["message"]["text"] == (
        "generated resource directory is absent: generated/files"
    )


def test_absent_registry_is_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    consumer = two_sources(NOTE)(tmp_path, monkeypatch)
    SchemaClosureService(CONFIG).materialize(consumer)
    (consumer / "specs/schema-registry.yml").unlink()

    status, log = run_sarif(capsys, "check", consumer)

    assert status == 1
    assert identities(log) == ["kleisis|drift/registry|path:specs/schema-registry.yml"]
    assert invocation(log) == {"executionSuccessful": True}


def test_filesystem_failure_declares_a_failed_run_without_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(self: SchemaClosureService, project_root: Path) -> None:
        raise OSError("planted failure")

    monkeypatch.setattr(SchemaClosureService, "validate", fail)
    (tmp_path / "kleisis.yml").write_text(RECORD_MARKER, encoding="utf-8")

    status = run_main(["validate", "--root", str(tmp_path), "--format", "sarif"])

    captured = capsys.readouterr()
    log = json.loads(captured.out)
    assert status == 1
    assert captured.err == "kleisis: filesystem operation failed: planted failure\n"
    assert violations(log) == []
    assert log["runs"][0]["results"] == []
    assert stop_reason(log) == "filesystem operation failed: planted failure"


@pytest.mark.parametrize("command", ["validate", "check"])
def test_clean_run_yields_a_log_without_result(
    command: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    consumer = two_sources(NOTE)(tmp_path, monkeypatch)
    SchemaClosureService(CONFIG).materialize(consumer)

    status, log = run_sarif(capsys, command, consumer)

    assert status == 0
    assert violations(log) == []
    assert len(log["runs"]) == 1
    run = log["runs"][0]
    assert run["results"] == []
    assert invocation(log) == {"executionSuccessful": True}
    assert run["tool"]["driver"]["name"] == "kleisis"
    assert run["tool"]["driver"]["version"] == __version__
    assert [rule["id"] for rule in run["tool"]["driver"]["rules"]] == [rule.id for rule in RULES]


def test_text_format_keeps_the_failure_line_and_writes_no_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = owned_reference("missing.schema.yaml")(tmp_path, monkeypatch)

    with pytest.raises(SystemExit) as raised:
        main(["validate", "--root", str(root)])

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("kleisis: schema target is not a regular source file: ")


def test_sarif_format_is_refused_for_materialize(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        main(["materialize", "--format", "sarif"])

    assert raised.value.code == 2
    assert "--format sarif applies to check and validate only" in capsys.readouterr().err


@pytest.mark.parametrize("failing", [False, True])
def test_output_option_writes_the_log_to_its_path(
    failing: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    reference = "missing.schema.yaml" if failing else "defs.schema.yaml"
    root = owned_reference(reference, {"defs.schema.yaml": "type: string\n"})(tmp_path, monkeypatch)
    output = tmp_path / "build/gate/kleisis.sarif"

    status = run_main(
        ["validate", "--root", str(root), "--format", "sarif", "--output", str(output)]
    )

    assert status == (1 if failing else 0)
    assert capsys.readouterr().out == ""
    log = json.loads(output.read_text(encoding="utf-8"))
    assert violations(log) == []
    assert invocation(log)["executionSuccessful"] is not failing


def test_the_log_file_holds_the_canonical_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file of a complete run holds the text that the writer gives its log.

    The expected text comes from the writer: a text read back from the file would keep any order
    of its members.
    """
    root = owned_reference("defs.schema.yaml", {"defs.schema.yaml": "type: string\n"})(
        tmp_path, monkeypatch
    )
    output = tmp_path / "build/gate/kleisis.sarif"

    status = run_main(
        ["validate", "--root", str(root), "--format", "sarif", "--output", str(output)]
    )

    assert status == 0
    assert output.read_bytes() == log_text(sarif_log([], __version__)).encode("utf-8")


def test_output_option_requires_the_sarif_format(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status = run_main(["validate", "--root", str(tmp_path), "--output", str(tmp_path / "a")])

    assert status == 2
    assert "--output requires --format sarif" in capsys.readouterr().err


def test_unwritable_output_exits_with_status_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = owned_reference("missing.schema.yaml")(tmp_path, monkeypatch)
    blocker = tmp_path / "blocker"
    blocker.write_text("", encoding="utf-8")

    status = run_main(
        ["validate", "--root", str(root), "--format", "sarif", "--output", f"{blocker}/a.sarif"]
    )

    assert status == 2
    assert "kleisis: cannot write the SARIF log: " in capsys.readouterr().err


def test_version_option_prints_the_version(capsys: pytest.CaptureFixture[str]) -> None:
    for option in ("-v", "--version"):
        assert run_main([option]) == 0
        assert capsys.readouterr().out.strip() == __version__


def test_short_forms_name_the_root_and_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = owned_reference("missing.schema.yaml")(tmp_path, monkeypatch)
    output = tmp_path / "logs/kleisis.sarif"

    status = run_main(["validate", "-r", str(root), "--format", "sarif", "-o", str(output)])

    assert status == 1
    assert capsys.readouterr().out == ""
    log = json.loads(output.read_text(encoding="utf-8"))
    assert invocation(log)["executionSuccessful"] is False


def test_root_is_read_from_the_environment_then_overridden_by_the_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = owned_reference("missing.schema.yaml")(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("KLEISIS_ROOT", str(root))

    assert run_main(["validate"]) == 1
    assert "schema target is not a regular source file" in capsys.readouterr().err

    # Without a configuration, the command stops with a usage error that names the file.
    assert run_main(["validate", "--root", str(elsewhere)]) == 2
    assert "write kleisis.yml at the root" in capsys.readouterr().err


def test_configuration_is_found_in_the_config_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = owned_tree({"owned.schema.yaml": concrete_schema("consumer:owned@1")})(
        tmp_path, monkeypatch
    )
    (root / "config").mkdir()
    (root / "kleisis.yml").rename(root / "config/kleisis.yml")
    monkeypatch.delenv("KLEISIS_ROOT", raising=False)
    monkeypatch.chdir(root / "specs/schemas")

    # The root is the nearest folder whose subfolder `config/` holds the configuration.
    assert run_main(["validate"]) == 0

    # A folder that no place admits, such as `shared/`, is not searched.
    (root / "shared").mkdir()
    (root / "config/kleisis.yml").rename(root / "shared/kleisis.yml")
    assert run_main(["validate"]) == 2
    assert "no configuration" in capsys.readouterr().err

    # The configuration option names a configuration in such a folder.
    assert run_main(["validate", "--root", str(root), "--config", "../../shared/kleisis.yml"]) == 0


def test_root_that_is_not_a_folder_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("KLEISIS_ROOT", raising=False)

    assert run_main(["validate", "--root", str(tmp_path / "absent")]) == 2
    assert "is not a folder" in capsys.readouterr().err


def test_config_option_is_read_from_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = owned_reference("missing.schema.yaml")(tmp_path, monkeypatch)
    monkeypatch.chdir(root / "specs")

    # The configuration is read, so the run reaches the unresolved reference of the owned schema.
    assert run_main(["validate", "--root", str(root), "--config", "../kleisis.yml"]) == 1
    assert "schema target is not a regular source file" in capsys.readouterr().err

    # A path relative to the root is not read: from `specs/`, it names a missing file.
    status = run_main(["validate", "--root", str(root), "--config", "kleisis.yml"])
    assert status == 2
    assert "specs/kleisis.yml" in capsys.readouterr().err


def test_config_outside_the_root_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = owned_reference("missing.schema.yaml")(tmp_path, monkeypatch)
    outside = tmp_path / "outside.yml"
    outside.write_text("", encoding="utf-8")

    assert run_main(["validate", "--root", str(root), "--config", str(outside)]) == 2
    assert "lies outside the root" in capsys.readouterr().err


@pytest.mark.parametrize(
    "text, locus",
    [
        ("exports: []\n", "/_schema"),
        ("_schema: kleisis:schema-resources@3\n", "/_schema"),
        ("format_version: 1\n", "/format_version"),
    ],
)
def test_record_without_its_format_identifier_stops_with_status_2(
    text: str,
    locus: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = record_only(text)(tmp_path, monkeypatch)

    status, log = run_sarif(capsys, "validate", root)

    assert status == 2
    assert violations(log) == []
    assert identities(log) == [f"kleisis|record/invalid|{RECORD}|{locus}"]
    assert run_main(["validate", "--root", str(root)]) == 2
    assert f"_schema: {RECORD_FORMAT}" in capsys.readouterr().err


def test_every_scenario_rule_and_every_catalogued_rule_agree() -> None:
    covered = set(SCENARIOS) | {"drift/resources", "drift/registry"}
    assert covered == {rule.id for rule in RULES}
    assert len({rule.id for rule in RULES}) == len(RULES)


def test_names_and_uris_escape_reserved_characters() -> None:
    rule = REFERENCE_UNRESOLVED
    findings = [
        Finding(rule, "a", PurePosixPath("docs/notes#old%.md"), locus="link:foo|bar.md"),
        Finding(rule, "b", PurePosixPath("docs/café.md"), discriminator="x"),
        Finding(rule, "c", PurePosixPath("."), folder=True),
    ]

    log = sarif_log(findings, "0.0.0")

    assert violations(log) == []
    results = log["runs"][0]["results"]
    assert [result["locations"][0]["logicalLocations"][0]["name"] for result in results] == [
        "path:docs/notes%23old%25.md#link:foo|bar.md",
        "path:docs/café.md",
        "path:./",
    ]
    assert [
        result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for result in results
    ] == ["docs/notes%23old%25.md", "docs/caf%C3%A9.md", "./"]
    assert identities(log) == [
        "kleisis|reference/unresolved|path:docs/notes#old%25.md|link:foo%7Cbar.md",
        "kleisis|reference/unresolved|path:docs/café.md||x",
        "kleisis|reference/unresolved|path:./",
    ]


def test_key_paths_become_json_pointers() -> None:
    assert KeyPath(("dependencies", 0, "source", "archive_roots", 1)).pointer == (
        "/dependencies/0/source/archive_roots/1"
    )
    assert KeyPath(document="resource record").pointer == ""
    assert pointer("schemas", "a/b~c") == "/schemas/a~1b~0c"


@pytest.mark.parametrize(
    ("path", "locus", "label"),
    [
        (
            KeyPath() / "keywords" / "x-sample",
            "/keywords/x-sample",
            "keywords.x-sample",
        ),
        (KeyPath() / "schemas" / "a/b", "/schemas/a~1b", 'schemas["a/b"]'),
        (KeyPath() / "schemas" / "c~d", "/schemas/c~0d", 'schemas["c~d"]'),
        (KeyPath() / "schemas" / "~1", "/schemas/~01", 'schemas["~1"]'),
        (KeyPath() / "exports" / 3, "/exports/3", "exports[3]"),
        (KeyPath() / "resources" / "0", "/resources/0", 'resources["0"]'),
        (KeyPath() / "a b" / 0 / "c", "/a b/0/c", '["a b"][0].c'),
        (KeyPath() / "", "/", '[""]'),
        (KeyPath(document="configuration"), "", "configuration"),
    ],
)
def test_a_key_path_gives_the_locus_and_the_label(path: KeyPath, locus: str, label: str) -> None:
    assert (path.pointer, path.label) == (locus, label)


def test_segments_convert_as_the_examples_of_the_profile() -> None:
    assert KeyPath(("entries", 2, "value")).pointer == "/entries/2/value"
    assert pointer("entries", 2, "value") == "/entries/2/value"
    assert pointer("a/b") == "/a~1b"
    assert pointer("c~1d") == "/c~01d"
    assert pointer("") == "/"
    assert pointer() == ""


def test_subject_outside_the_repository_falls_back_to_the_root() -> None:
    rule = Rule("example/key", "An example.")
    record = PurePosixPath("kleisis.yml")

    assert complete(Finding(rule, "a"), record).subject == record
    escaped = complete(Finding(rule, "b", PurePosixPath("../elsewhere.yml")), record)
    assert (escaped.subject, escaped.folder) == (PurePosixPath("."), True)
