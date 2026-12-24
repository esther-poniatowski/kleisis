"""Tests of the names of the owned schema files, under the key `schemas.file_name`."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

import pytest
import yaml
from conftest import concrete_schema

from kleisis.application.service import SchemaClosureService
from kleisis.domain.file_names import file_name_findings, pattern_defect, render
from kleisis.domain.models import FileNameRule, SchemaConvention
from kleisis.domain.records import load_resource_record
from kleisis.errors import RecordError, RegistryError
from kleisis.findings import Finding

PATTERN = "{name}.v{version}"
CONVENTION = SchemaConvention(file_name=FileNameRule(PATTERN))
SUPPORT = "type: string\n"
"""A support schema, which binds no contract."""


def findings_of(
    tmp_path: Path, files: dict[str, str], convention: SchemaConvention = CONVENTION
) -> dict[str, Finding]:
    """Write ``files`` below an owned schema folder and return its findings by file path."""
    root = tmp_path / "schemas"
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(yaml.safe_load(text)) if name.endswith(".json") else text, encoding="utf-8"
        )
    found: dict[str, Finding] = {}
    for finding in file_name_findings(root, convention):
        assert finding.subject is not None
        found[PurePosixPath(finding.subject).relative_to(root).as_posix()] = finding
    return found


@pytest.mark.parametrize(
    ("name", "identifier"),
    [
        ("configuration.v2.schema.yaml", "ktisma:configuration@2"),
        ("schema-registry.v2.schema.json", "kleisis:schema-registry@2"),
        ("declaration.v1.base.schema.yaml", "lab:declaration@1"),
        ("records/talk.v3.schema.yml", "lab:talk@3"),
        ("view.next-act.v8.schema.yaml", "lab:view.next-act@8"),
    ],
)
def test_a_contract_named_after_its_identifier_passes(
    tmp_path: Path, name: str, identifier: str
) -> None:
    assert findings_of(tmp_path, {name: concrete_schema(identifier)}) == {}


@pytest.mark.parametrize(
    "name",
    ["common.v1.schema.yaml", "contract-identifier.v1.schema.json", "addressing.v4.x.schema.yaml"],
)
def test_a_support_file_with_a_counter_of_its_own_passes(tmp_path: Path, name: str) -> None:
    assert findings_of(tmp_path, {name: SUPPORT}) == {}


def test_the_known_bad_contract_without_its_major_fails(tmp_path: Path) -> None:
    found = findings_of(
        tmp_path, {"configuration.schema.yaml": concrete_schema("ktisma:configuration@2")}
    )

    finding = found["configuration.schema.yaml"]
    assert finding.rule.id == "schema/file-name"
    assert finding.locus == "/properties/_schema/const"
    assert "configuration.v2.schema.yaml" in finding.message


@pytest.mark.parametrize(
    ("name", "identifier"),
    [
        ("configuration.v1.schema.yaml", "ktisma:configuration@2"),
        ("configuration-v2.schema.yaml", "ktisma:configuration@2"),
        ("configuration.v2.v3.schema.yaml", "ktisma:configuration@2"),
        ("configuration.v2.Base.schema.yaml", "ktisma:configuration@2"),
        ("next-act.v8.schema.yaml", "lab:view.next-act@8"),
        ("settings.v2.schema.yaml", "ktisma:configuration@2"),
    ],
)
def test_a_contract_named_otherwise_fails(tmp_path: Path, name: str, identifier: str) -> None:
    assert set(findings_of(tmp_path, {name: concrete_schema(identifier)})) == {name}


@pytest.mark.parametrize(
    "name",
    [
        "common.schema.yaml",
        "common-v1.schema.yaml",
        "common.v0.schema.yaml",
        "Common.v1.schema.yaml",
    ],
)
def test_a_support_file_without_a_counter_fails(tmp_path: Path, name: str) -> None:
    finding = findings_of(tmp_path, {name: SUPPORT})[name]
    assert finding.locus == ""


def test_an_excluded_file_keeps_any_name(tmp_path: Path) -> None:
    convention = SchemaConvention(
        file_name=FileNameRule(PATTERN, exclude=("index-types/*", "compatibility/old.schema.yaml"))
    )
    files = {
        "index-types/nested/artifact.schema.yaml": SUPPORT,
        "compatibility/old.schema.yaml": concrete_schema("lab:old@1"),
        "compatibility/other.schema.yaml": SUPPORT,
    }

    assert set(findings_of(tmp_path, files, convention)) == {"compatibility/other.schema.yaml"}


def test_a_convention_without_a_pattern_leaves_every_name_free(tmp_path: Path) -> None:
    files = {"configuration.schema.yaml": concrete_schema("ktisma:configuration@2")}

    assert findings_of(tmp_path, files, SchemaConvention()) == {}


def test_a_pattern_may_name_the_namespace(tmp_path: Path) -> None:
    convention = SchemaConvention(file_name=FileNameRule("{namespace}-{name}.v{version}"))
    files = {
        "lab-record.v1.schema.yaml": concrete_schema("lab:record@1"),
        "record.v1.schema.yaml": concrete_schema("lab:record@1"),
        "lib-common.v1.schema.yaml": SUPPORT,
    }

    assert set(findings_of(tmp_path, files, convention)) == {"record.v1.schema.yaml"}


def test_the_longest_suffix_separates_the_stem(tmp_path: Path) -> None:
    convention = SchemaConvention(
        suffixes=(".json", ".schema.json"), file_name=FileNameRule(PATTERN)
    )
    files = {"record.v1.schema.json": concrete_schema("lab:record@1")}

    assert findings_of(tmp_path, files, convention) == {}


def test_render_keeps_the_dots_of_a_name() -> None:
    assert render(PATTERN, "lab:view.next-act@8") == "view.next-act.v8"
    assert render("{namespace}.{name}.v{version}", "lab:record@3") == "lab.record.v3"


@pytest.mark.parametrize(
    ("pattern", "defect"),
    [
        ("{name}", "must hold {version} once"),
        ("v{version}", "must hold {name} once"),
        ("{name}.v{version}.{name}", "must hold {name} once"),
        ("{name}.v{version}.{namespace}.{namespace}", "must hold {namespace} once"),
        ("{name}.v{major}", "holds unknown placeholders: major"),
        ("schemas/{name}.v{version}", "may hold only"),
        ("{name} v{version}", "may hold only"),
    ],
)
def test_an_invalid_pattern_names_its_defect(pattern: str, defect: str) -> None:
    assert defect in (pattern_defect(pattern) or "")


def test_a_valid_pattern_has_no_defect() -> None:
    assert pattern_defect(PATTERN) is None


HEADER_2 = (
    "_schema: kleisis:configuration@2\n"
    "paths:\n  owned_schemas: specs/schemas\n  registry: specs/schema-registry.yml\n"
)


def write_record(tmp_path: Path, body: str) -> Path:
    """Write one configuration and return its path."""
    path = tmp_path / "kleisis.yml"
    path.write_text(body, encoding="utf-8")
    return path


def test_format_2_reads_the_pattern_and_its_exclusions(tmp_path: Path) -> None:
    record = load_resource_record(
        write_record(
            tmp_path,
            HEADER_2
            + 'schemas:\n  file_name:\n    pattern: "{name}.v{version}"\n'
            + "    exclude: [index-types/*]\n",
        )
    )

    assert record.schemas.file_name == FileNameRule(PATTERN, exclude=("index-types/*",))


def test_format_2_without_the_key_leaves_the_names_free(tmp_path: Path) -> None:
    assert load_resource_record(write_record(tmp_path, HEADER_2)).schemas.file_name is None


def test_format_1_is_read_unchanged_and_rejects_the_key(tmp_path: Path) -> None:
    header_1 = HEADER_2.replace("@2", "@1")
    assert load_resource_record(write_record(tmp_path, header_1)).schemas.file_name is None

    with pytest.raises(RecordError, match="unknown fields: file_name") as caught:
        load_resource_record(
            write_record(tmp_path, header_1 + 'schemas:\n  file_name: {pattern: "{name}"}\n')
        )
    assert caught.value.exit_status == 2
    assert caught.value.findings[0].locus == "/schemas"


@pytest.mark.parametrize(
    ("body", "locus"),
    [
        ('schemas:\n  file_name: "{name}.v{version}"\n', "/schemas/file_name"),
        ("schemas:\n  file_name: {exclude: [a]}\n", "/schemas/file_name/pattern"),
        ('schemas:\n  file_name: {pattern: "{name}"}\n', "/schemas/file_name/pattern"),
        (
            'schemas:\n  file_name: {pattern: "{name}.v{version}", exclude: [../x]}\n',
            "/schemas/file_name/exclude/0",
        ),
        (
            'schemas:\n  file_name: {pattern: "{name}.v{version}", exclude: [a, a]}\n',
            "/schemas/file_name/exclude",
        ),
        (
            'schemas:\n  file_name: {pattern: "{name}.v{version}", role: x}\n',
            "/schemas/file_name",
        ),
    ],
)
def test_an_invalid_key_stops_with_its_locus(tmp_path: Path, body: str, locus: str) -> None:
    with pytest.raises(RecordError) as caught:
        load_resource_record(write_record(tmp_path, HEADER_2 + body))
    assert caught.value.exit_status == 2
    assert caught.value.findings[0].locus == locus


def test_a_build_reports_each_misnamed_file(tmp_path: Path) -> None:
    root = tmp_path / "consumer"
    schemas = root / "specs/schemas"
    schemas.mkdir(parents=True)
    (schemas / "configuration.schema.yaml").write_text(
        concrete_schema("ktisma:configuration@2"), encoding="utf-8"
    )
    (schemas / "common.v1.schema.yaml").write_text(SUPPORT, encoding="utf-8")
    write_record(
        root,
        HEADER_2
        + 'schemas:\n  file_name:\n    pattern: "{name}.v{version}"\n'
        + "exports: [ktisma:configuration@2]\n",
    )

    with pytest.raises(RegistryError, match="configuration.v2.schema.yaml") as caught:
        SchemaClosureService(PurePosixPath("kleisis.yml")).validate(root)
    assert [finding.rule.id for finding in caught.value.findings] == ["schema/file-name"]
    assert caught.value.exit_status == 1

    (schemas / "configuration.schema.yaml").rename(schemas / "configuration.v2.schema.yaml")
    SchemaClosureService(PurePosixPath("kleisis.yml")).validate(root)
