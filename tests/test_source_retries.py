"""Tests for the retry of a source acquisition that fails on a transient network error."""

from __future__ import annotations

import email.message
import errno
import hashlib
import http.client
import io
import socket
import ssl
import subprocess
import threading
import urllib.error
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any, cast

import pytest
from conftest import Response, git

from kleisis.application.service import SchemaClosureService
from kleisis.domain.models import (
    ArtifactSource,
    GitSource,
    RetryPolicy,
    Source,
    SourcePolicy,
    TimeoutPolicy,
)
from kleisis.domain.records import RECORD_FORMAT
from kleisis.errors import SourceError
from kleisis.infrastructure.sources import (
    ExactSourceProvider,
    _connect,
    _deadline_opener,
    _git_diagnostic,
    _is_transient_download_failure,
    _is_transient_git_failure,
    _remaining_time,
)

RESET = (
    "fatal: unable to access 'https://github.com/esther-poniatowski/kataskeue.git/': "
    "Recv failure: Connection reset by peer"
)
MISSING_REF = "fatal: couldn't find remote ref 0123456789abcdef0123456789abcdef01234567"
LOCATOR = "https://example.invalid/source.zip"


POLICY = RetryPolicy(attempts=3, first_wait_seconds=0.5, wait_factor=2.0)
"""A policy whose waits, 0.5 and 1.0 seconds, differ from the default ones."""


class Clock:
    """A monotonic clock that advances only when a fixture moves it, never in real time."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def acquire(
    waits: list[float],
    source: Source,
    destination: Path,
    retry: RetryPolicy = POLICY,
    timeout: TimeoutPolicy | None = None,
    clock: Clock | None = None,
) -> None:
    """Acquire ``source`` under ``retry`` and ``timeout``, recording each wait without sleeping."""
    policy = SourcePolicy(retry=retry, timeout=timeout or TimeoutPolicy())
    provider = ExactSourceProvider(sleep=waits.append, monotonic=clock or Clock())
    provider.acquire(source, destination, policy=policy)


def fetch_failure(message: str) -> subprocess.CalledProcessError:
    """Build the exception of a Git fetch that printed ``message``."""
    return subprocess.CalledProcessError(128, ["git", "fetch"], stderr=message)


def http_error(code: int) -> urllib.error.HTTPError:
    """Build the exception of a download answered by the status ``code``."""
    return urllib.error.HTTPError(LOCATOR, code, "status", email.message.Message(), None)


def url_error(reason: str | BaseException) -> urllib.error.URLError:
    """Build the exception of a download whose connection failed for ``reason``."""
    return urllib.error.URLError(reason)


# --- Git fetch ------------------------------------------------------------------------------------


@pytest.fixture
def git_source(tmp_path: Path) -> GitSource:
    """Create a local Git repository holding one schema, as an exact Git source."""
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / "schema.yaml").write_text("value: exact\n", encoding="utf-8")
    git(["init", "--quiet"], repository)
    git(["config", "user.name", "Kleisis Tests"], repository)
    git(["config", "user.email", "tests@example.invalid"], repository)
    git(["add", "."], repository)
    git(["commit", "--quiet", "-m", "fixture"], repository)
    return GitSource(
        kind="git",
        repository=str(repository),
        commit=git(["rev-parse", "HEAD"], repository),
        archive_roots=(PurePosixPath("schema.yaml"),),
    )


class FailingFetches:
    """Fail the first Git fetches with planted messages, and run every other command for real.

    Each failed fetch leaves a planted lock in its repository, so that a later attempt that
    reused that repository would see it.
    """

    def __init__(self, failures: list[str], run: Callable[..., Any]) -> None:
        self.failures = iter(failures)
        self.run = run
        self.fetches = 0
        self.stale_states = 0
        self.limits: list[tuple[str, float]] = []
        """The subcommand and the time limit of each Git command, in order."""

    def __call__(self, command: list[str], **options: Any) -> Any:
        self.limits.append((command[1], options["timeout"]))
        if command[1:2] != ["fetch"]:
            return self.run(command, **options)
        self.fetches += 1
        repository = Path(options["cwd"])
        if (repository / "shallow.lock").exists():
            self.stale_states += 1
        failure = next(self.failures, None)
        if failure is None:
            return self.run(command, **options)
        (repository / "shallow.lock").write_text("", encoding="utf-8")
        raise fetch_failure(failure)


def plant_fetches(monkeypatch: pytest.MonkeyPatch, failures: list[str]) -> FailingFetches:
    """Replace the runner of Git commands by one that fails the first fetches."""
    fetches = FailingFetches(failures, subprocess.run)
    monkeypatch.setattr("kleisis.infrastructure.sources.subprocess.run", fetches)
    return fetches


def test_git_fetch_succeeds_after_one_transient_failure(
    tmp_path: Path, git_source: GitSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetches = plant_fetches(monkeypatch, [RESET])
    waits: list[float] = []
    destination = tmp_path / "destination"

    acquire(waits, git_source, destination)

    assert (destination / "schema.yaml").read_text(encoding="utf-8") == "value: exact\n"
    assert fetches.fetches == 2
    assert waits == [0.5]
    assert fetches.stale_states == 0


def test_git_fetch_fails_after_every_attempt_fails_transiently(
    tmp_path: Path, git_source: GitSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetches = plant_fetches(monkeypatch, [RESET] * 3)
    waits: list[float] = []

    with pytest.raises(SourceError) as raised:
        acquire(waits, git_source, tmp_path / "destination")

    assert str(raised.value) == (
        "Git source acquisition failed: git fetch failed: connection reset (after 3 attempts)"
    )
    assert fetches.fetches == 3
    assert waits == [0.5, 1.0]


def test_git_fetch_fails_at_once_on_an_answer_of_the_remote(
    tmp_path: Path, git_source: GitSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetches = plant_fetches(monkeypatch, [MISSING_REF])
    waits: list[float] = []

    with pytest.raises(SourceError) as raised:
        acquire(waits, git_source, tmp_path / "destination")

    assert str(raised.value) == (
        "Git source acquisition failed: git fetch could not find the requested commit"
    )
    assert fetches.fetches == 1
    assert waits == []


# --- Artifact download ----------------------------------------------------------------------------


def zip_bytes(name: str, content: str) -> bytes:
    """Build one retained ZIP artifact."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle:
        bundle.writestr(name, content)
    return output.getvalue()


ARTIFACT = zip_bytes("schemas/item.schema.yaml", "type: string\n")


def artifact_source(data: bytes = ARTIFACT) -> ArtifactSource:
    """Declare the retained artifact ``data``."""
    return ArtifactSource(
        kind="artifact",
        locator=LOCATOR,
        source_commit="a" * 40,
        sha256=hashlib.sha256(data).hexdigest(),
    )


class Downloads:
    """An opener of downloads: raise the planted failures of the first ones, then answer."""

    def __init__(self, failures: list[Exception], data: bytes) -> None:
        self.failures: Iterator[Exception] = iter(failures)
        self.data = data
        self.count = 0
        self.limits: list[float] = []
        """The time left before the deadline when each download starts."""

    def __call__(self, remaining: Callable[[], float]) -> Downloads:
        self.limits.append(remaining())
        return self

    def open(self, locator: str, timeout: float) -> Response:
        del locator, timeout
        self.count += 1
        failure = next(self.failures, None)
        if failure is not None:
            raise failure
        return Response(self.data)


def plant_downloads(
    monkeypatch: pytest.MonkeyPatch, failures: list[Exception], data: bytes = ARTIFACT
) -> Downloads:
    """Replace the opener of downloads by one that fails the first downloads."""
    downloads = Downloads(failures, data)
    monkeypatch.setattr("kleisis.infrastructure.sources._deadline_opener", downloads)
    return downloads


def plant_answers(monkeypatch: pytest.MonkeyPatch, answers: list[Response]) -> None:
    """Replace the opener of downloads by one that returns ``answers`` in order."""
    remaining = iter(answers)
    opener = SimpleNamespace(open=lambda locator, timeout: next(remaining))
    monkeypatch.setattr("kleisis.infrastructure.sources._deadline_opener", lambda remaining: opener)


def test_artifact_download_succeeds_after_one_transient_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = plant_downloads(monkeypatch, [url_error(ConnectionResetError("reset"))])
    waits: list[float] = []
    destination = tmp_path / "destination"

    acquire(waits, artifact_source(), destination)

    assert (destination / "schemas/item.schema.yaml").read_text(encoding="utf-8") == (
        "type: string\n"
    )
    assert downloads.count == 2
    assert waits == [0.5]


def test_artifact_download_fails_after_every_attempt_fails_transiently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = plant_downloads(monkeypatch, [http_error(503)] * 3)
    waits: list[float] = []

    with pytest.raises(SourceError) as raised:
        acquire(waits, artifact_source(), tmp_path / "destination")

    assert str(raised.value) == (
        f"cannot read artifact {LOCATOR}: HTTP Error 503: status (after 3 attempts)"
    )
    assert downloads.count == 3
    assert waits == [0.5, 1.0]


def test_artifact_download_fails_at_once_on_an_answer_of_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = plant_downloads(monkeypatch, [http_error(404)])
    waits: list[float] = []

    with pytest.raises(SourceError) as raised:
        acquire(waits, artifact_source(), tmp_path / "destination")

    assert str(raised.value) == f"cannot read artifact {LOCATOR}: HTTP Error 404: status"
    assert downloads.count == 1
    assert waits == []


def test_artifact_digest_mismatch_fails_after_one_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = plant_downloads(monkeypatch, [], data=zip_bytes("other.yaml", "other\n"))
    waits: list[float] = []

    with pytest.raises(SourceError, match="artifact digest is"):
        acquire(waits, artifact_source(), tmp_path / "destination")

    assert downloads.count == 1
    assert waits == []


class CutResponse(Response):
    """A chunked response whose connection closes inside a chunk."""

    def read1(self, size: int = -1) -> bytes:
        del size
        raise http.client.IncompleteRead(b"")


def test_artifact_download_retries_a_response_cut_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plant_answers(monkeypatch, [CutResponse(b""), Response(ARTIFACT)])
    waits: list[float] = []
    destination = tmp_path / "destination"

    acquire(waits, artifact_source(), destination)

    assert (destination / "schemas/item.schema.yaml").exists()
    assert waits == [0.5]


def test_a_malformed_response_is_a_definitive_source_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = plant_downloads(monkeypatch, [http.client.BadStatusLine("garbage")])
    waits: list[float] = []

    with pytest.raises(SourceError, match="cannot read artifact"):
        acquire(waits, artifact_source(), tmp_path / "destination")

    assert downloads.count == 1
    assert waits == []


# --- Classification -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        RESET,
        "fatal: unable to access 'https://github.com/esther-poniatowski/kleisis.git/': LibreSSL "
        "SSL_connect: SSL_ERROR_SYSCALL in connection to github.com:443",
        "fatal: unable to access 'https://github.com/esther-poniatowski/ekthesis.git/': CONNECT "
        "tunnel failed, response 502",
        "fatal: unable to access 'https://github.com/x/y.git/': OpenSSL SSL_connect: "
        "SSL_ERROR_SYSCALL in connection to github.com:443",
        "fatal: unable to access 'https://github.com/x/y.git/': Could not resolve host: github.com",
        "fatal: unable to access 'https://github.com/x/y.git/': Failed to connect to github.com "
        "port 443 after 2 ms: Couldn't connect to server",
        "fatal: unable to access 'https://github.com/x/y.git/': Failed to connect to github.com "
        "port 443: Connection refused",
        "fatal: unable to access 'https://github.com/x/y.git/': Failed to connect to github.com "
        "port 443 after 75003 ms: Operation timed out",
        "fatal: unable to access 'https://github.com/x/y.git/': gnutls_handshake() failed: The TLS "
        "connection was non-properly terminated.",
        "fatal: unable to access 'https://github.com/x/y.git/': The requested URL returned error: "
        "502",
        "fatal: unable to access 'https://github.com/x/y.git/': The requested URL returned error: "
        "503",
        "fatal: unable to access 'https://github.com/x/y.git/': The requested URL returned error: "
        "504",
        "fatal: unable to access 'https://x/y.git/': CONNECT tunnel failed, response 504",
        "error: RPC failed; curl 56 Recv failure: Connection reset by peer",
        "error: RPC failed; curl 92 HTTP/2 stream 5 was not closed cleanly: CANCEL (err 8)",
        "error: RPC failed; HTTP 200 curl 18 transfer closed with outstanding read data remaining",
        "error: RPC failed; HTTP 503 curl 22 The requested URL returned error: 503",
        "fetch-pack: unexpected disconnect while reading sideband packet\nfatal: early EOF",
        "fatal: unable to access 'https://github.com/x/y.git/': Empty reply from server",
    ],
)
def test_transient_git_failures_are_classified_transient(message: str) -> None:
    assert _is_transient_git_failure(fetch_failure(message))


def test_a_timeout_of_the_fetch_is_transient() -> None:
    assert _is_transient_git_failure(subprocess.TimeoutExpired(["git", "fetch"], 120))


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (subprocess.TimeoutExpired(["git", "fetch"], 120), "git fetch timed out"),
        (fetch_failure("HTTP 200: connection reset"), "git fetch failed: connection reset"),
        (fetch_failure("HTTP 403: connection reset"), "git fetch reported HTTP 403"),
        (
            fetch_failure("fatal: Authentication failed for 'repo'"),
            "git fetch authentication failed",
        ),
    ],
)
def test_git_diagnostic_reports_the_failure_without_the_raw_text(
    failure: subprocess.TimeoutExpired | subprocess.CalledProcessError, message: str
) -> None:
    assert str(_git_diagnostic("fetch", failure)) == message


@pytest.mark.parametrize(
    "error",
    [
        fetch_failure(MISSING_REF),
        fetch_failure("fatal: remote error: upload-pack: not our ref 0123"),
        fetch_failure(
            "remote: Repository not found.\nfatal: repository 'https://x/y.git/' not found"
        ),
        fetch_failure("fatal: Authentication failed for 'https://github.com/x/y.git/'"),
        fetch_failure(
            "fatal: could not read Username for 'https://github.com': terminal prompts disabled"
        ),
        fetch_failure(
            "fatal: unable to access 'https://x/y.git/': The requested URL returned error: 401"
        ),
        fetch_failure(
            "fatal: unable to access 'https://x/y.git/': The requested URL returned error: 403"
        ),
        fetch_failure(
            "fatal: unable to access 'https://x/y.git/': The requested URL returned error: 404"
        ),
        fetch_failure(
            "fatal: unable to access 'https://x/y.git/': CONNECT tunnel failed, response 407"
        ),
        fetch_failure("error: RPC failed; HTTP 403 curl 22 The requested URL returned error: 403"),
        fetch_failure(
            "fatal: unable to access 'https://x/y.git/': SSL certificate problem: "
            "unable to get local issuer certificate"
        ),
        fetch_failure("fatal: an unknown failure"),
        fetch_failure(""),
        FileNotFoundError(errno.ENOENT, "No such file or directory: 'git'"),
    ],
)
def test_definitive_git_failures_are_classified_definitive(error: Exception) -> None:
    assert not _is_transient_git_failure(error)


@pytest.mark.parametrize(
    "error",
    [
        http_error(502),
        http_error(503),
        http_error(504),
        url_error(ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")),
        url_error(ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")),
        url_error(TimeoutError("timed out")),
        url_error(socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided")),
        url_error(OSError(errno.ENETUNREACH, "Network is unreachable")),
        ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"),
        TimeoutError("The read operation timed out"),
        ssl.SSLEOFError(8, "EOF occurred in violation of protocol"),
        url_error(ssl.SSLEOFError(8, "EOF occurred in violation of protocol")),
        http.client.IncompleteRead(b"PK", 30),
    ],
)
def test_transient_download_failures_are_classified_transient(error: Exception) -> None:
    assert _is_transient_download_failure(error)


@pytest.mark.parametrize(
    "error",
    [
        http_error(401),
        http_error(403),
        http_error(404),
        http_error(500),
        url_error("unknown url type: ftp"),
        url_error(ssl.SSLCertVerificationError("certificate verify failed")),
        url_error(ssl.SSLError(1, "wrong version number")),
        http.client.BadStatusLine("garbage"),
        PermissionError(errno.EACCES, "Permission denied"),
    ],
)
def test_definitive_download_failures_are_classified_definitive(error: Exception) -> None:
    assert not _is_transient_download_failure(error)


# --- Policy ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("attempts", "first_wait_seconds", "wait_factor"),
    [(0, 1.0, 2.0), (-1, 1.0, 2.0), (1, -0.5, 2.0), (1, 1.0, 0.5)],
)
def test_retry_policy_rejects_an_invalid_bound(
    attempts: int, first_wait_seconds: float, wait_factor: float
) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(
            attempts=attempts, first_wait_seconds=first_wait_seconds, wait_factor=wait_factor
        )


def test_the_wait_factor_sets_the_growth_of_the_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = plant_downloads(monkeypatch, [http_error(504)] * 3)
    waits: list[float] = []
    retry = RetryPolicy(attempts=3, first_wait_seconds=0.5, wait_factor=3.0)

    with pytest.raises(SourceError, match=r"\(after 3 attempts\)$"):
        acquire(waits, artifact_source(), tmp_path / "destination", retry)

    assert downloads.count == 3
    assert waits == [0.5, 1.5]


def test_one_attempt_disables_the_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    downloads = plant_downloads(monkeypatch, [http_error(502)])
    waits: list[float] = []

    with pytest.raises(SourceError, match=r"\(after 1 attempt\)$"):
        acquire(waits, artifact_source(), tmp_path / "destination", RetryPolicy(attempts=1))

    assert downloads.count == 1
    assert waits == []


# --- Policy of the configuration ------------------------------------------------------------------


def unreachable_consumer(root: Path, sources: str = "") -> Path:
    """Write a consumer of format 3 whose one Git dependency is never reached."""
    schemas = root / "specs/schemas"
    schemas.mkdir(parents=True)
    (root / "kleisis.yml").write_text(
        f"""_schema: {RECORD_FORMAT}
paths:
  owned_schemas: specs/schemas
  registry: specs/schema-registry.yml
dependencies:
  - id: shared
    source:
      kind: git
      repository: https://example.invalid/source.git
      commit: {"a" * 40}
    registry: specs/schema-registry.yml
    contracts:
      - source:main@1
{sources}""",
        encoding="utf-8",
    )
    return root


@pytest.mark.parametrize(
    ("sources", "fetches", "waits", "suffix"),
    [
        ("sources:\n  retry:\n    attempts: 1\n", 1, [], "(after 1 attempt)"),
        ("", 3, [2.0, 4.0], "(after 3 attempts)"),
    ],
)
def test_the_configured_attempts_bound_the_fetches_of_a_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sources: str,
    fetches: int,
    waits: list[float],
    suffix: str,
) -> None:
    planted = plant_fetches(monkeypatch, [RESET] * 3)
    recorded: list[float] = []
    root = unreachable_consumer(tmp_path / "consumer", sources)
    service = SchemaClosureService(
        PurePosixPath("kleisis.yml"), source_provider=ExactSourceProvider(sleep=recorded.append)
    )

    with pytest.raises(SourceError) as raised:
        service.validate(root)

    assert str(raised.value).endswith(suffix)
    assert planted.fetches == fetches
    assert recorded == waits


# --- Time limits ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("timeout", "fetch_limit"), [(None, 120.0), (TimeoutPolicy(git_seconds=7.5), 7.5)]
)
def test_the_git_limit_bounds_each_fetch_and_no_local_command(
    tmp_path: Path,
    git_source: GitSource,
    monkeypatch: pytest.MonkeyPatch,
    timeout: TimeoutPolicy | None,
    fetch_limit: float,
) -> None:
    fetches = plant_fetches(monkeypatch, [RESET])
    waits: list[float] = []

    acquire(waits, git_source, tmp_path / "destination", timeout=timeout)

    assert [limit for command, limit in fetches.limits if command == "fetch"] == [fetch_limit] * 2
    assert {limit for command, limit in fetches.limits if command != "fetch"} == {120}


@pytest.mark.parametrize(
    ("timeout", "download_limit"), [(None, 30.0), (TimeoutPolicy(download_seconds=4.0), 4.0)]
)
def test_the_download_limit_bounds_each_download(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    timeout: TimeoutPolicy | None,
    download_limit: float,
) -> None:
    downloads = plant_downloads(monkeypatch, [http_error(503)])
    waits: list[float] = []

    acquire(waits, artifact_source(), tmp_path / "destination", timeout=timeout)

    assert downloads.limits == [download_limit] * 2


# --- Deadline of a download ------------------------------------------------------------------


class ScriptedSocket:
    """A socket double that answers with scripted parts, each after its delay on ``clock``.

    A part whose delay exceeds the timeout of the socket advances the clock by the timeout and
    raises :class:`TimeoutError`, as a real socket does. The stream ends after the last part.
    """

    def __init__(self, clock: Clock, answers: list[tuple[float, bytes]]) -> None:
        self.clock = clock
        self.answers = list(answers)
        self.timeout: float | None = None
        self.timeouts: list[float | None] = []
        """Each timeout that the socket receives, in order."""
        self.sent = bytearray()

    def settimeout(self, value: float | None) -> None:
        self.timeout = value
        self.timeouts.append(value)

    def gettimeout(self) -> float | None:
        return self.timeout

    def setsockopt(self, *arguments: object) -> None:
        del arguments

    def send(self, data: bytes | memoryview) -> int:
        self.sent += data
        return len(data)

    def recv_into(self, buffer: Any, size: int = 0) -> int:
        del size
        if not self.answers:
            return 0
        delay, data = self.answers[0]
        if self.timeout is not None and delay > self.timeout:
            self.clock.now += self.timeout
            raise TimeoutError("timed out")
        self.answers.pop(0)
        self.clock.now += delay
        buffer[: len(data)] = data
        return len(data)

    def makefile(self, mode: str = "r", buffering: int | None = None) -> io.BufferedReader:
        del mode, buffering
        return io.BufferedReader(socket.SocketIO(cast(socket.socket, self), "rb"))

    def _decref_socketios(self) -> None:
        pass

    def close(self) -> None:
        pass


class Connections:
    """Replace the TCP connection: each one takes ``delay`` seconds and yields the next socket."""

    def __init__(self, clock: Clock, sockets: list[ScriptedSocket], delay: float = 0.0) -> None:
        self.clock = clock
        self.sockets = iter(sockets)
        self.delay = delay
        self.addresses: list[tuple[str, int]] = []

    def __call__(self, address: tuple[str, int], remaining: Callable[[], float]) -> ScriptedSocket:
        self.addresses.append(address)
        remaining()
        self.clock.now += self.delay
        return next(self.sockets)


class Handshakes:
    """A TLS context double: each handshake takes its delay and keeps the socket in clear."""

    def __init__(self, clock: Clock, delays: list[float] | None = None) -> None:
        self.clock = clock
        self.delays = list(delays or [])
        self.hosts: list[str | None] = []
        self.timeouts: list[float | None] = []

    def wrap_socket(self, sock: ScriptedSocket, server_hostname: str | None = None) -> Any:
        self.hosts.append(server_hostname)
        timeout = sock.gettimeout()
        self.timeouts.append(timeout)
        delay = self.delays.pop(0) if self.delays else 0.0
        if timeout is not None and delay > timeout:
            self.clock.now += timeout
            raise TimeoutError("_ssl.c:1011: The handshake operation timed out")
        self.clock.now += delay
        return sock


def answer(body: bytes = ARTIFACT) -> bytes:
    """Return a complete HTTP answer that carries ``body``."""
    return b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body


def parts(data: bytes, count: int) -> list[bytes]:
    """Split ``data`` into ``count`` consecutive parts."""
    size = -(-len(data) // count)
    return [data[start : start + size] for start in range(0, len(data), size)]


def plant_network(
    monkeypatch: pytest.MonkeyPatch,
    clock: Clock,
    sockets: list[ScriptedSocket],
    connect_delay: float = 0.0,
    handshake_delays: list[float] | None = None,
) -> tuple[Connections, Handshakes]:
    """Route the connections of the opener of Kleisis to ``sockets``, without the network."""
    connections = Connections(clock, sockets, connect_delay)
    handshakes = Handshakes(clock, handshake_delays)
    monkeypatch.setattr("kleisis.infrastructure.sources._connect", connections)
    monkeypatch.setattr(
        "kleisis.infrastructure.sources._deadline_opener",
        lambda remaining: _deadline_opener(remaining, cast(ssl.SSLContext, handshakes)),
    )
    return connections, handshakes


@pytest.fixture
def direct(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every proxy variable, and bypass the proxies of the system for every host."""
    clear_proxies(monkeypatch)
    monkeypatch.setenv("NO_PROXY", "*")


DEADLINE = TimeoutPolicy(download_seconds=10.0)
EXCEEDED = (
    f"cannot read artifact {LOCATOR}: the download exceeded sources.timeout.download_seconds (10 s)"
)


def test_each_address_of_a_connection_receives_the_time_left() -> None:
    clock = Clock()
    timeouts: list[float] = []
    outcomes = iter([4.0, None])

    class Candidate:
        def __init__(self, *arguments: object) -> None:
            self.timeout = 0.0

        def settimeout(self, value: float) -> None:
            self.timeout = value
            timeouts.append(value)

        def connect(self, target: object) -> None:
            delay = next(outcomes)
            if delay is None:
                clock.now += self.timeout
                raise TimeoutError("timed out")
            clock.now += delay
            raise ConnectionRefusedError("refused")

        def close(self) -> None:
            pass

    addresses = [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 443, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
    ]

    with pytest.raises(TimeoutError):
        _connect(
            ("example.invalid", 443),
            _remaining_time(10.0, clock),
            resolve=lambda *arguments: addresses,
            new_socket=cast(Any, Candidate),
        )

    assert timeouts == [10.0, 6.0]
    assert clock.now == 10.0


@pytest.mark.usefixtures("direct")
def test_a_handshake_past_the_deadline_receives_the_time_left_and_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    sockets = [ScriptedSocket(clock, []), ScriptedSocket(clock, [(0.0, answer())])]
    _, handshakes = plant_network(
        monkeypatch, clock, sockets, connect_delay=3.0, handshake_delays=[20.0, 0.0]
    )
    waits: list[float] = []

    acquire(waits, artifact_source(), tmp_path / "destination", timeout=DEADLINE, clock=clock)

    assert handshakes.timeouts == [7.0, 7.0]
    assert handshakes.hosts == ["example.invalid"] * 2
    assert waits == [0.5]


@pytest.mark.usefixtures("direct")
def test_slow_headers_past_the_deadline_are_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    status, rest = answer().split(b"\r\n", 1)
    length, end = rest.split(b"\r\n", 1)
    slow = ScriptedSocket(clock, [(4.0, status + b"\r\n"), (4.0, length + b"\r\n"), (4.0, end)])
    plant_network(monkeypatch, clock, [slow, ScriptedSocket(clock, [(0.0, answer())])])
    waits: list[float] = []
    destination = tmp_path / "destination"

    acquire(waits, artifact_source(), destination, timeout=DEADLINE, clock=clock)

    assert slow.timeouts == [10.0, 10.0, 10.0, 6.0, 2.0]
    assert (destination / "schemas/item.schema.yaml").exists()
    assert waits == [0.5]


@pytest.mark.usefixtures("direct")
def test_the_time_left_shrinks_across_the_opening_and_the_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    headers = answer().removesuffix(ARTIFACT)
    server = ScriptedSocket(clock, [(2.0, headers), (2.0, ARTIFACT)])
    _, handshakes = plant_network(
        monkeypatch, clock, [server], connect_delay=1.0, handshake_delays=[1.0]
    )
    waits: list[float] = []
    destination = tmp_path / "destination"

    acquire(waits, artifact_source(), destination, timeout=DEADLINE, clock=clock)

    assert handshakes.timeouts == [9.0]
    assert server.timeouts == [9.0, 8.0, 8.0, 6.0]
    assert (destination / "schemas/item.schema.yaml").exists()
    assert waits == []


@pytest.mark.usefixtures("direct")
def test_a_slow_body_on_the_last_attempt_names_the_deadline_and_the_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    headers = answer().removesuffix(ARTIFACT)

    def slow() -> ScriptedSocket:
        return ScriptedSocket(
            clock, [(0.0, headers), *((4.0, part) for part in parts(ARTIFACT, 4))]
        )

    plant_network(monkeypatch, clock, [slow(), slow()])
    waits: list[float] = []
    retry = RetryPolicy(attempts=2, first_wait_seconds=0.5, wait_factor=2.0)

    with pytest.raises(SourceError) as raised:
        acquire(waits, artifact_source(), tmp_path / "destination", retry, DEADLINE, clock)

    assert str(raised.value) == f"{EXCEEDED} (after 2 attempts)"
    assert waits == [0.5]


@pytest.mark.usefixtures("direct")
def test_a_body_cut_before_its_declared_length_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    cut = ScriptedSocket(clock, [(0.0, b"HTTP/1.1 200 OK\r\nContent-Length: 30\r\n\r\nPK")])
    plant_network(monkeypatch, clock, [cut, ScriptedSocket(clock, [(0.0, answer())])])
    waits: list[float] = []

    acquire(waits, artifact_source(), tmp_path / "destination", clock=clock)

    assert waits == [0.5]


class SlowWrites(ScriptedSocket):
    """A socket that accepts 32 bytes of the request per write, each write in one second."""

    def __init__(self, clock: Clock, answers: list[tuple[float, bytes]]) -> None:
        super().__init__(clock, answers)
        self.write_timeouts: list[float | None] = []

    def send(self, data: bytes | memoryview) -> int:
        self.write_timeouts.append(self.timeout)
        self.clock.now += 1.0
        return super().send(data[:32])


@pytest.mark.usefixtures("direct")
def test_each_write_of_the_request_receives_the_time_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    server = SlowWrites(clock, [(0.0, answer())])
    plant_network(monkeypatch, clock, [server])

    acquire([], artifact_source(), tmp_path / "destination", timeout=DEADLINE, clock=clock)

    writes = len(server.write_timeouts)
    assert writes > 1
    assert server.write_timeouts == [10.0 - index for index in range(writes)]
    assert server.sent.startswith(b"GET /source.zip HTTP/1.1\r\n")


class LocalSocket(socket.socket):
    """One end of a local socket pair, which ignores the TCP options that `http.client` sets."""

    def setsockopt(self, *arguments: Any) -> None:
        del arguments


@pytest.mark.usefixtures("direct")
def test_a_real_socket_serves_the_body_after_urllib_closes_its_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    large = zip_bytes("schemas/item.schema.yaml", "type: string\n" + "#" * 50_000 + "\n")
    server, pair = socket.socketpair()
    client = LocalSocket(fileno=pair.detach())
    sender = threading.Thread(target=server.sendall, args=(answer(large),))
    monkeypatch.setattr(
        "kleisis.infrastructure.sources._connect", lambda address, remaining: client
    )
    source = ArtifactSource(
        kind="artifact",
        locator="http://example.invalid/source.zip",
        source_commit="a" * 40,
        sha256=hashlib.sha256(large).hexdigest(),
    )
    destination = tmp_path / "destination"
    with server:
        sender.start()
        acquire([], source, destination)
        sender.join()

    assert len(large) > 8192
    assert (destination / "schemas/item.schema.yaml").stat().st_size > 50_000
    assert client.fileno() == -1


def clear_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every proxy variable of the environment."""
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)


def test_an_https_download_through_a_proxy_opens_a_tunnel_within_the_time_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_proxies(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    clock = Clock()
    tunnel = b"HTTP/1.1 200 Connection established\r\n\r\n"
    proxy = ScriptedSocket(clock, [(1.0, tunnel), (1.0, answer())])
    connections, handshakes = plant_network(
        monkeypatch, clock, [proxy], connect_delay=1.0, handshake_delays=[1.0]
    )

    acquire([], artifact_source(), tmp_path / "destination", timeout=DEADLINE, clock=clock)

    assert connections.addresses == [("proxy.invalid", 3128)]
    assert proxy.sent.startswith(b"CONNECT example.invalid:443 HTTP/1.1\r\n")
    request = proxy.sent.split(b"\r\n\r\n", 1)[1]
    assert request.startswith(b"GET /source.zip HTTP/1.1\r\n")
    assert handshakes.hosts == ["example.invalid"]
    assert proxy.timeouts == [9.0, 9.0, 8.0, 7.0, 7.0]


def test_an_http_download_goes_through_its_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_proxies(monkeypatch)
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    clock = Clock()
    proxy = ScriptedSocket(clock, [(0.0, answer())])
    connections, _ = plant_network(monkeypatch, clock, [proxy])
    locator = "http://example.invalid/source.zip"
    source = ArtifactSource(
        kind="artifact",
        locator=locator,
        source_commit="a" * 40,
        sha256=hashlib.sha256(ARTIFACT).hexdigest(),
    )

    acquire([], source, tmp_path / "destination", clock=clock)

    assert connections.addresses == [("proxy.invalid", 3128)]
    assert proxy.sent.startswith(b"GET http://example.invalid/source.zip HTTP/1.1\r\n")


def test_no_proxy_connects_to_the_host_directly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_proxies(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("NO_PROXY", "example.invalid")
    clock = Clock()
    server = ScriptedSocket(clock, [(0.0, answer())])
    connections, _ = plant_network(monkeypatch, clock, [server])

    acquire([], artifact_source(), tmp_path / "destination", clock=clock)

    assert connections.addresses == [("example.invalid", 443)]
    assert server.sent.startswith(b"GET /source.zip HTTP/1.1\r\n")


def test_the_configured_git_limit_reaches_the_fetch_of_a_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = plant_fetches(monkeypatch, [RESET])
    sources = "sources:\n  retry:\n    attempts: 1\n  timeout:\n    git_seconds: 9\n"
    root = unreachable_consumer(tmp_path / "consumer", sources)
    service = SchemaClosureService(
        PurePosixPath("kleisis.yml"), source_provider=ExactSourceProvider(sleep=lambda _: None)
    )

    with pytest.raises(SourceError, match=r"\(after 1 attempt\)$"):
        service.validate(root)

    assert [limit for command, limit in planted.limits if command == "fetch"] == [9.0]
