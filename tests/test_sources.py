"""Tests for exact source adapters."""

from __future__ import annotations

import hashlib
import io
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

import pytest
from conftest import git

from kleisis.domain.models import ArtifactSource, GitSource
from kleisis.errors import SourceError
from kleisis.infrastructure.sources import (
    ExactSourceProvider,
    _extract_tar,
    _git_environment,
    _proxy_settings,
)


class Response:
    """A bounded in-memory HTTP response fixture."""

    def __init__(self, data: bytes):
        self.data = data

    def __enter__(self) -> Response:
        return self

    def __exit__(self, *arguments: object) -> None:
        del arguments

    def read(self, size: int = -1) -> bytes:
        return self.data if size < 0 else self.data[:size]


def zip_bytes(name: str, content: str) -> bytes:
    """Build one retained ZIP artifact."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle:
        bundle.writestr(name, content)
    return output.getvalue()


def test_artifact_provider_verifies_digest_and_extracts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = zip_bytes("schemas/item.schema.yaml", "type: string\n")
    monkeypatch.setattr(
        "kleisis.infrastructure.sources.urllib.request.urlopen",
        lambda locator, timeout: Response(data),
    )
    source = ArtifactSource(
        kind="artifact",
        locator="https://example.invalid/source.zip",
        source_commit="a" * 40,
        sha256=hashlib.sha256(data).hexdigest(),
    )
    destination = tmp_path / "destination"

    ExactSourceProvider().acquire(source, destination)

    assert (destination / "schemas/item.schema.yaml").read_text(encoding="utf-8") == (
        "type: string\n"
    )


def test_artifact_provider_rejects_path_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = zip_bytes("../escape", "invalid")
    monkeypatch.setattr(
        "kleisis.infrastructure.sources.urllib.request.urlopen",
        lambda locator, timeout: Response(data),
    )
    source = ArtifactSource(
        kind="artifact",
        locator="https://example.invalid/source.zip",
        source_commit="a" * 40,
        sha256=hashlib.sha256(data).hexdigest(),
    )

    with pytest.raises(SourceError, match="leaves the destination"):
        ExactSourceProvider().acquire(source, tmp_path / "destination")


def test_git_provider_archives_exact_commit_without_worktree_filters(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / "schema.yaml").write_text("value: exact\n", encoding="utf-8")
    (repository / ".gitattributes").write_text("schema.yaml filter=missing\n", encoding="utf-8")
    (repository / "unselected.txt").write_text("outside archive roots\n", encoding="utf-8")
    git(["init", "--quiet"], repository)
    git(["config", "user.name", "Kleisis Tests"], repository)
    git(["config", "user.email", "tests@example.invalid"], repository)
    git(["add", "."], repository)
    git(["commit", "--quiet", "-m", "fixture"], repository)
    commit = git(["rev-parse", "HEAD"], repository)
    source = GitSource(
        kind="git",
        repository=str(repository),
        commit=commit,
        archive_roots=(PurePosixPath("schema.yaml"),),
    )
    destination = tmp_path / "destination"

    ExactSourceProvider().acquire(source, destination)

    assert (destination / "schema.yaml").read_text(encoding="utf-8") == "value: exact\n"
    assert not (destination / "unselected.txt").exists()


def test_tar_extraction_omits_symbolic_and_hard_links(tmp_path: Path) -> None:
    archive = tmp_path / "source.tar"
    content = b"type: string\n"
    with tarfile.open(archive, "w") as bundle:
        regular = tarfile.TarInfo("schemas/item.schema.yaml")
        regular.size = len(content)
        bundle.addfile(regular, io.BytesIO(content))
        symbolic = tarfile.TarInfo("schemas/symbolic.schema.yaml")
        symbolic.type = tarfile.SYMTYPE
        symbolic.linkname = "item.schema.yaml"
        bundle.addfile(symbolic)
        hard = tarfile.TarInfo("schemas/hard.schema.yaml")
        hard.type = tarfile.LNKTYPE
        hard.linkname = "schemas/item.schema.yaml"
        bundle.addfile(hard)
    destination = tmp_path / "destination"
    destination.mkdir()

    _extract_tar(archive, destination)

    assert (destination / "schemas/item.schema.yaml").read_bytes() == content
    assert not (destination / "schemas/symbolic.schema.yaml").exists()
    assert not (destination / "schemas/hard.schema.yaml").exists()


def test_git_environment_rejects_ambient_git_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GIT_DIR", "/tmp/ambient")
    monkeypatch.setenv("GIT_CONFIG_KEY_9", "filter.unsafe.clean")
    monkeypatch.setenv("KLEISIS_GIT_AUTHORIZATION", "Authorization: Bearer secret")

    environment = _git_environment("KLEISIS_GIT_AUTHORIZATION", proxy_settings=())

    assert "GIT_DIR" not in environment
    assert "GIT_CONFIG_KEY_9" not in environment
    assert environment["GIT_CONFIG_KEY_0"] == "http.extraHeader"
    assert environment["GIT_CONFIG_VALUE_0"] == "Authorization: Bearer secret"


def test_proxy_settings_keep_only_the_proxy_and_its_credentials() -> None:
    entries = [
        ("command", "http.proxyauthmethod", "basic"),
        ("global", "http.proxy", "http://proxy.example:8080"),
        ("global", "http.https://github.com.proxy", "http://proxy.example:8080"),
        ("command", "credential.http://Proxy.Example:8080.helper", "!proxy-helper"),
        ("unknown", "credential.helper", "osxkeychain"),
        ("global", "credential.https://github.com.helper", "store"),
        ("command", "http.sslcainfo", "/ca.pem"),
        ("global", "url.https://mirror.example/.insteadof", "https://github.com/"),
        ("local", "http.proxy", "http://local.example:3128"),
        ("worktree", "credential.http://local.example:3128.helper", "!local-helper"),
    ]

    settings = _proxy_settings(entries, {})

    assert settings == [
        ("http.proxyauthmethod", "basic"),
        ("http.proxy", "http://proxy.example:8080"),
        ("http.https://github.com.proxy", "http://proxy.example:8080"),
        ("credential.http://Proxy.Example:8080.helper", "!proxy-helper"),
    ]


def test_proxy_settings_take_the_proxy_address_from_the_environment() -> None:
    entries = [
        ("command", "credential.http://proxy.example:8080.helper", "!proxy-helper"),
        ("command", "credential.http://proxy.example:9090.helper", "!other-port"),
        ("command", "credential.https://proxy.example.helper", "!default-port"),
    ]

    settings = _proxy_settings(entries, {"https_proxy": "proxy.example:8080"})

    assert settings == [("credential.http://proxy.example:8080.helper", "!proxy-helper")]


def test_git_environment_numbers_proxy_settings_before_the_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KLEISIS_GIT_AUTHORIZATION", "Authorization: Bearer secret")

    environment = _git_environment(
        "KLEISIS_GIT_AUTHORIZATION", proxy_settings=[("http.proxyauthmethod", "basic")]
    )

    assert environment["GIT_CONFIG_COUNT"] == "2"
    assert environment["GIT_CONFIG_KEY_0"] == "http.proxyauthmethod"
    assert environment["GIT_CONFIG_VALUE_0"] == "basic"
    assert environment["GIT_CONFIG_KEY_1"] == "http.extraHeader"
    assert environment["GIT_CONFIG_VALUE_1"] == "Authorization: Bearer secret"


def test_git_environment_reads_the_ambient_proxy_settings_through_git(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GIT_CONFIG_PARAMETERS", raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "3")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "http.proxyAuthMethod")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "basic")
    monkeypatch.setenv("GIT_CONFIG_KEY_1", "credential.http://proxy.example:8080.helper")
    monkeypatch.setenv("GIT_CONFIG_VALUE_1", "!proxy-helper")
    monkeypatch.setenv("GIT_CONFIG_KEY_2", "url.https://mirror.example/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_2", "https://github.com/")

    environment = _git_environment(None)

    assert environment["GIT_CONFIG_COUNT"] == "2"
    assert environment["GIT_CONFIG_KEY_0"] == "http.proxyauthmethod"
    assert environment["GIT_CONFIG_KEY_1"] == "credential.http://proxy.example:8080.helper"
    assert "insteadof" not in " ".join(environment.values()).lower()
