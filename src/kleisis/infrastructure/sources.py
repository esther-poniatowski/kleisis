"""Acquire exact Git states and retained artifacts."""

from __future__ import annotations

import errno
import hashlib
import http.client
import io
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

from kleisis.domain.models import (
    DEFAULT_SOURCE_POLICY,
    ArtifactSource,
    GitSource,
    RetryPolicy,
    Source,
    SourcePolicy,
)
from kleisis.errors import AcquisitionError, AcquisitionIOError, SourceError
from kleisis.findings import Diagnostic

_MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
_MAX_EXPANDED_BYTES = 256 * 1024 * 1024
_MAX_MEMBER_BYTES = 32 * 1024 * 1024
_MAX_MEMBERS = 10_000
# The largest part of a download that one read requests; each read waits at most once.
_READ_BYTES = 64 * 1024
# The limit of a Git command that reads only local files, whose duration does not depend on the
# network; `TimeoutPolicy.git_seconds` of the configuration bounds the fetch instead.
_GIT_TIMEOUT_SECONDS = 120
_PASSTHROUGH_ENVIRONMENT = {
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "NO_PROXY",
    "PATH",
    "SSL_CERT_DIR",
    "SSL_CERT_FILE",
    "TEMP",
    "TMP",
    "TMPDIR",
}
# The proxy settings that a host may supply through any configuration scope of Git. Every other
# ambient setting, such as `url.<base>.insteadOf` or a filter, could change the fetched content.
_PROXY_VARIABLES = frozenset(
    {
        "proxy",
        "proxyauthmethod",
        "proxysslcert",
        "proxysslkey",
        "proxysslcertpasswordprotected",
        "proxysslcainfo",
    }
)
# The scopes of the repository that Git happens to run in, which must never shape an acquisition.
_REPOSITORY_SCOPES = frozenset({"local", "worktree"})
_PROXY_ENVIRONMENT = (
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
)
_DEFAULT_PORTS = {"http": 80, "https": 443}
# The statuses by which a server or a proxy reports that it could not answer for the remote at
# this moment. Every other status is the answer of the remote, so a retry would repeat it.
_TRANSIENT_HTTP_STATUSES = frozenset({502, 503, 504})
# The HTTP statuses that Git and curl print: "returned error: 404", "CONNECT tunnel failed,
# response 502", "RPC failed; HTTP 503".
_REPORTED_HTTP_STATUS = re.compile(r"(?:returned error:|response|\bhttp)\s*(\d{3})\b", re.I)
# The lowercase fragments of the transport errors of curl that Git prints when the connection to
# the host could not open or broke before the transfer completed. A failure that matches none is
# definitive.
_TRANSIENT_GIT_PATTERNS = (
    "could not resolve host",
    "could not resolve proxy",
    "failed to connect to",
    "couldn't connect to server",
    "connection refused",
    "connection reset",
    "timed out",
    "recv failure",
    "send failure",
    "ssl_error_syscall",
    "gnutls_handshake() failed",
    "empty reply from server",
    "transfer closed with outstanding read data remaining",
    "was not closed cleanly",
    "early eof",
    "rpc failed",
)
# The errors of the network layer that are not a subclass of `ConnectionError`.
_TRANSIENT_ERRNOS = frozenset({errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH})
# The exceptions of a download that the connection, not the server, causes. `SSLEOFError` is
# the counterpart of the `SSL_ERROR_SYSCALL` of a fetch; every other `SSLError` is definitive.
_TRANSIENT_DOWNLOAD_ERRORS = (
    ConnectionError,
    TimeoutError,
    socket.gaierror,
    ssl.SSLEOFError,
    http.client.IncompleteRead,
)


class _TransientFailure(SourceError):
    """A network operation failed on a transient network error, so a later attempt may succeed.

    The error is transient when the connection could not open or broke before the transfer
    completed, when the attempt passed its time limit, or when a server or a proxy returned 502,
    503 or 504.
    """


def _run_attempts[T](
    operation: Callable[[], T], retry: RetryPolicy, sleep: Callable[[float], None]
) -> T:
    """Run ``operation`` until it succeeds, fails definitively or exhausts the attempts.

    Parameters
    ----------
    operation : Callable[[], T]
        A network operation that raises :class:`_TransientFailure` on a transient error and
        any other :class:`SourceError` on a definitive one. Each call must start from a fresh
        state, since a failed attempt may leave partial state.
    retry : RetryPolicy
        The number of attempts and the waits between them.
    sleep : Callable[[float], None]
        The function that waits.

    Returns
    -------
    T
        The result of the first successful attempt.

    Raises
    ------
    SourceError
        The definitive failure of an attempt, unchanged, or, after the last attempt failed
        transiently, a failure that names the number of attempts and the last detail.

    Examples
    --------
    >>> waits = []
    >>> outcomes = iter([_TransientFailure("reset"), "fetched"])
    >>> def operation() -> str:
    ...     outcome = next(outcomes)
    ...     if isinstance(outcome, Exception):
    ...         raise outcome
    ...     return outcome
    >>> _run_attempts(operation, RetryPolicy(first_wait_seconds=1.0), waits.append), waits
    ('fetched', [1.0])
    """
    for attempt in range(1, retry.attempts + 1):
        try:
            return operation()
        except _TransientFailure as exc:
            if attempt == retry.attempts:
                plural = "s" if retry.attempts != 1 else ""
                raise SourceError(
                    Diagnostic("{} (after {} attempt{})", (exc.diagnostic, retry.attempts, plural))
                ) from exc
            sleep(retry.wait(attempt))
    raise AssertionError("unreachable: the last attempt returns or raises")  # pragma: no cover


class ExactSourceProvider:
    """Acquire portable exact sources without consulting ambient checkouts.

    Parameters
    ----------
    sleep : Callable[[float], None]
        The function that waits between two attempts of a network operation, :func:`time.sleep`
        by default. Tests inject a recorder.
    monotonic : Callable[[], float]
        The clock, in seconds, that measures the deadline of a download, :func:`time.monotonic`
        by default. Tests inject a clock that advances without waiting.
    """

    def __init__(
        self,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.sleep = sleep
        self.monotonic = monotonic

    def acquire(
        self, source: Source, destination: Path, *, policy: SourcePolicy = DEFAULT_SOURCE_POLICY
    ) -> None:
        """Materialize one exact source into an empty destination.

        ``policy`` bounds each attempt of the Git fetch or the artifact download, the network
        operations of the acquisition, and the attempts that follow a transient failure.
        """
        if isinstance(source, GitSource):
            try:
                _acquire_git(source, destination, policy, self.sleep)
            except AcquisitionError:
                raise
            except SourceError as exc:
                raise AcquisitionError("Git source acquisition failed", exc.diagnostic) from exc
        elif isinstance(source, ArtifactSource):
            _acquire_artifact(source, destination, policy, self.sleep, self.monotonic)
        else:  # pragma: no cover - closed by the Source union
            raise SourceError(f"unsupported source: {source}")


def _transient_status(statuses: Iterable[int]) -> bool | None:
    """Classify the HTTP error statuses of one failure, or return ``None`` when it reports none.

    A status below 400, such as the 200 that Git prints before a transfer that broke, reports no
    refusal, so only the statuses from 400 classify the failure.

    Examples
    --------
    >>> _transient_status([502]), _transient_status([503, 404]), _transient_status([200])
    (True, False, None)
    """
    reported = {status for status in statuses if status >= 400}
    if not reported:
        return None
    return reported <= _TRANSIENT_HTTP_STATUSES


def _is_transient_git_failure(error: BaseException) -> bool:
    """Tell whether a failed Git fetch failed on a transient network error.

    Parameters
    ----------
    error : BaseException
        The exception of the fetch: a :class:`subprocess.CalledProcessError` whose ``stderr``
        holds the message of Git, a :class:`subprocess.TimeoutExpired` or an :class:`OSError`.

    Returns
    -------
    bool
        ``True`` for a timeout of the fetch, for a message whose statuses of 400 or above are
        all 502, 503 or 504, and for a message that reports no such status and holds a fragment
        of ``_TRANSIENT_GIT_PATTERNS``. Every other failure, an answer of the remote such as
        ``Repository not found`` or a status 404 included, is definitive.

    Examples
    --------
    >>> def failure(message: str) -> subprocess.CalledProcessError:
    ...     return subprocess.CalledProcessError(128, ["git", "fetch"], stderr=message)
    >>> _is_transient_git_failure(failure("fatal: unable to access 'x': Recv failure: "
    ...     "Connection reset by peer"))
    True
    >>> _is_transient_git_failure(failure("fatal: couldn't find remote ref 0123"))
    False
    >>> _is_transient_git_failure(failure("error: RPC failed; HTTP 403 curl 22"))
    False
    """
    if isinstance(error, subprocess.TimeoutExpired):
        return True
    if not isinstance(error, subprocess.CalledProcessError) or not error.stderr:
        return False
    message = str(error.stderr).lower()
    by_status = _transient_status(int(code) for code in _REPORTED_HTTP_STATUS.findall(message))
    if by_status is not None:
        return by_status
    return any(pattern in message for pattern in _TRANSIENT_GIT_PATTERNS)


def _is_transient_download_failure(error: BaseException) -> bool:
    """Tell whether a failed artifact download failed on a transient network error.

    Parameters
    ----------
    error : BaseException
        The exception that :func:`urllib.request.urlopen` or the read of its response raised.

    Returns
    -------
    bool
        ``True`` for a status 502, 503 or 504, for a body cut before its declared length
        (:class:`http.client.IncompleteRead`), and for a :class:`ConnectionError`, a
        :class:`TimeoutError`, a failed name resolution, an unreachable network or a TLS session
        closed during its handshake (:class:`ssl.SSLEOFError`), raised directly or as the reason
        of a :class:`urllib.error.URLError`. Every other failure, a status 404 or a certificate
        rejected by verification included, is definitive.

    Examples
    --------
    >>> _is_transient_download_failure(urllib.error.URLError(ConnectionResetError()))
    True
    >>> _is_transient_download_failure(urllib.error.URLError("unknown url type: ftp"))
    False
    """
    if isinstance(error, urllib.error.HTTPError):
        return error.code in _TRANSIENT_HTTP_STATUSES
    if isinstance(error, urllib.error.URLError):
        reason = error.reason
        return isinstance(reason, BaseException) and _is_transient_download_failure(reason)
    if isinstance(error, _TRANSIENT_DOWNLOAD_ERRORS):
        return True
    return isinstance(error, OSError) and error.errno in _TRANSIENT_ERRNOS


def _endpoint(address: str) -> tuple[str, int] | None:
    """Return the lowercase host and the port of a proxy or credential address."""
    parsed = urlparse(address if "://" in address else f"http://{address}")
    if not parsed.hostname:
        return None
    try:
        port = parsed.port or _DEFAULT_PORTS.get(parsed.scheme)
    except ValueError:
        return None
    return (parsed.hostname.lower(), port) if port is not None else None


def _split_key(key: str) -> tuple[str, str | None, str]:
    """Split a key of Git into its section, its optional subsection and its variable."""
    section, _, rest = key.partition(".")
    subsection, dot, variable = rest.rpartition(".")
    return section, (subsection if dot and subsection else None), variable


def _proxy_settings(
    entries: Iterable[tuple[str, str, str]], environ: Mapping[str, str]
) -> list[tuple[str, str]]:
    """Keep the proxy settings of the ambient configuration of Git, in their order.

    Parameters
    ----------
    entries : Iterable[tuple[str, str, str]]
        The scope, the key and the value of each setting, as ``git config --show-scope`` lists
        them.
    environ : Mapping[str, str]
        The environment, whose proxy variables name proxies besides the setting ``http.proxy``.

    Returns
    -------
    list[tuple[str, str]]
        The settings ``http.proxy*``, with their forms for one address, and the settings
        ``credential.<address>.*`` whose address names the host and the port of a proxy. Settings
        of the repository scopes are left out.

    Examples
    --------
    >>> _proxy_settings(
    ...     [
    ...         ("command", "http.proxyauthmethod", "basic"),
    ...         ("command", "credential.http://proxy:3128.helper", "!helper"),
    ...         ("system", "credential.helper", "osxkeychain"),
    ...     ],
    ...     {"HTTPS_PROXY": "http://proxy:3128"},
    ... )
    [('http.proxyauthmethod', 'basic'), ('credential.http://proxy:3128.helper', '!helper')]
    """
    admitted = [entry for entry in entries if entry[0] not in _REPOSITORY_SCOPES]
    proxy_entries = [
        (key, value)
        for _scope, key, value in admitted
        if _split_key(key)[0] == "http" and _split_key(key)[2] in _PROXY_VARIABLES
    ]
    addresses = [environ[name] for name in _PROXY_ENVIRONMENT if environ.get(name)]
    addresses += [value for key, value in proxy_entries if _split_key(key)[2] == "proxy"]
    proxies = {endpoint for endpoint in map(_endpoint, addresses) if endpoint is not None}
    settings: list[tuple[str, str]] = []
    for _scope, key, value in admitted:
        section, subsection, variable = _split_key(key)
        if section == "http" and variable in _PROXY_VARIABLES:
            settings.append((key, value))
        elif (
            section == "credential" and subsection is not None and _endpoint(subsection) in proxies
        ):
            settings.append((key, value))
    return settings


def _ambient_git_configuration() -> list[tuple[str, str, str]]:
    """Read the settings ``http.*`` and ``credential.*`` that Git sees in the environment."""
    try:
        completed = subprocess.run(
            ["git", "config", "--show-scope", "--null", "--get-regexp", r"^(http|credential)\."],
            cwd=Path(os.devnull).parent,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceError(_git_diagnostic("config", exc)) from exc
    if completed.returncode == 1:
        return []
    if completed.returncode != 0:
        try:
            completed.check_returncode()
        except subprocess.CalledProcessError as exc:
            raise SourceError(_git_diagnostic("config", exc)) from exc
    fields = completed.stdout.removesuffix("\0").split("\0") if completed.stdout else []
    try:
        pairs = list(zip(fields[0::2], fields[1::2], strict=True))
    except ValueError as exc:
        raise SourceError("Git configuration could not be read: unpaired scope") from exc
    entries = []
    for scope, item in pairs:
        key, _, value = item.partition("\n")
        entries.append((scope, key, value))
    return entries


def _git_environment(
    credential_env: str | None, proxy_settings: Sequence[tuple[str, str]] | None = None
) -> dict[str, str]:
    """Build the environment of Git for one acquisition.

    Git sees only the variables of ``_PASSTHROUGH_ENVIRONMENT``, the proxy settings and the header
    that ``credential_env`` names. ``proxy_settings`` defaults to the proxy settings of the ambient
    configuration of Git.
    """
    environment = {
        key: value for key, value in os.environ.items() if key in _PASSTHROUGH_ENVIRONMENT
    }
    environment.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    if proxy_settings is None:
        proxy_settings = _proxy_settings(_ambient_git_configuration(), os.environ)
    settings = list(proxy_settings)
    if credential_env is not None:
        authorization = os.environ.get(credential_env)
        if not authorization:
            raise SourceError(f"Git credential environment variable is absent: {credential_env}")
        settings.append(("http.extraHeader", authorization))
    environment["GIT_CONFIG_COUNT"] = str(len(settings))
    for index, (key, value) in enumerate(settings):
        environment[f"GIT_CONFIG_KEY_{index}"] = key
        environment[f"GIT_CONFIG_VALUE_{index}"] = value
    return environment


def _git_diagnostic(
    command: str, error: OSError | subprocess.CalledProcessError | subprocess.TimeoutExpired
) -> Diagnostic:
    """Report stable facts from Git, leaving free-form stderr on the original exception."""
    if isinstance(error, subprocess.TimeoutExpired):
        return Diagnostic("git {} timed out", (command,))
    if isinstance(error, OSError):
        return Diagnostic("cannot run git {}: {}", (command, error.strerror or "OS error"))
    stderr = (error.stderr or "").lower()
    statuses = [code for code in _REPORTED_HTTP_STATUS.findall(stderr) if int(code) >= 400]
    if statuses:
        return Diagnostic("git {} reported HTTP {}", (command, ", ".join(statuses)))
    if "couldn't find remote ref" in stderr or "not our ref" in stderr:
        return Diagnostic("git {} could not find the requested commit", (command,))
    if "authentication failed" in stderr:
        return Diagnostic("git {} authentication failed", (command,))
    for pattern in _TRANSIENT_GIT_PATTERNS:
        if pattern in stderr:
            return Diagnostic("git {} failed: {}", (command, pattern))
    return Diagnostic("git {} exited with status {}", (command, error.returncode))


def _run_git(
    arguments: list[str],
    cwd: Path,
    environment: Mapping[str, str],
    *,
    network: bool = False,
    timeout: float = _GIT_TIMEOUT_SECONDS,
) -> str:
    """Run one Git command and return its standard output.

    Parameters
    ----------
    arguments : list[str]
        The arguments after ``git``.
    cwd : Path
        The folder in which Git runs.
    environment : Mapping[str, str]
        The complete environment of Git, built by :func:`_git_environment`.
    network : bool
        Whether the command opens a connection to the remote, so that a failure is classified by
        :func:`_is_transient_git_failure`. A local command always fails definitively.
    timeout : float
        The longest run of the command, in seconds; a network command takes the limit of the
        configuration.

    Returns
    -------
    str
        The standard output, stripped.

    Raises
    ------
    _TransientFailure
        If a network command failed on a transient network error.
    SourceError
        If the command failed otherwise.
    """
    try:
        completed = subprocess.run(
            ["git", *arguments],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
            env=dict(environment),
            timeout=timeout,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        command = "archive" if arguments[0] == "--literal-pathspecs" else arguments[0]
        message = _git_diagnostic(command, exc)
        if network and _is_transient_git_failure(exc):
            raise _TransientFailure(message) from exc
        raise SourceError(message) from exc
    return completed.stdout.strip()


def _fetch_commit(
    source: GitSource, repository: Path, environment: Mapping[str, str], timeout: float
) -> None:
    """Fetch the commit of ``source`` into a new bare repository at ``repository``.

    ``timeout`` bounds the fetch, the one command of the attempt that reaches the network.

    A fetch that fails can leave a lock, a partial pack or a shallow file, so each call deletes
    the repository of an earlier attempt and starts again from ``git init``.
    """
    shutil.rmtree(repository, ignore_errors=True)
    try:
        repository.mkdir(parents=True)
    except OSError as exc:
        raise AcquisitionIOError("cannot create the temporary Git checkout", exc) from exc
    _run_git(["init", "--bare", "--quiet"], repository, environment)
    _run_git(["remote", "add", "origin", source.repository], repository, environment)
    _run_git(
        ["fetch", "--quiet", "--depth", "1", "origin", source.commit],
        repository,
        environment,
        network=True,
        timeout=timeout,
    )


def _acquire_git(
    source: GitSource, destination: Path, policy: SourcePolicy, sleep: Callable[[float], None]
) -> None:
    repository = destination.parent / f"{destination.name}.git"
    environment = _git_environment(source.credential_env)
    _run_attempts(
        lambda: _fetch_commit(source, repository, environment, policy.timeout.git_seconds),
        policy.retry,
        sleep,
    )
    actual = _run_git(["rev-parse", "FETCH_HEAD"], repository, environment)
    if actual != source.commit:
        raise SourceError(f"Git source resolved to {actual}, expected {source.commit}")
    archive = destination.parent / f"{destination.name}.tar"
    _run_git(
        [
            "--literal-pathspecs",
            "archive",
            "--format=tar",
            f"--output=../{archive.name}",
            "FETCH_HEAD",
            *(root.as_posix() for root in source.archive_roots),
        ],
        repository,
        environment,
    )
    destination.mkdir(parents=True)
    try:
        _extract_tar(archive, destination)
    finally:
        archive.unlink(missing_ok=True)
        shutil.rmtree(repository, ignore_errors=True)


def _remaining_time(deadline: float, monotonic: Callable[[], float]) -> Callable[[], float]:
    """Return the function that gives the seconds left before ``deadline`` on ``monotonic``.

    The function raises :class:`TimeoutError` once the deadline has passed, so that no blocking
    step of a download starts after it.

    Examples
    --------
    >>> remaining = _remaining_time(10.0, lambda: 4.0)
    >>> remaining()
    6.0
    """

    def remaining() -> float:
        left = deadline - monotonic()
        if left <= 0:
            raise TimeoutError("the deadline of the download passed")
        return left

    return remaining


def _connect(
    address: tuple[str, int],
    remaining: Callable[[], float],
    resolve: Callable[..., list[Any]] = socket.getaddrinfo,
    new_socket: Callable[[int, int, int], socket.socket] = socket.socket,
) -> socket.socket:
    """Open a TCP connection to ``address``, each try of an address within the time left.

    Name resolution takes no timeout: the resolver of the system bounds it. Each resolved
    address then receives the time left before the deadline, so that the tries of several
    addresses share one deadline, unlike :func:`socket.create_connection`.

    Raises
    ------
    OSError
        The failure of the last address tried, a :class:`TimeoutError` once the deadline passed.
    """
    host, port = address
    failure: OSError = OSError(f"getaddrinfo returned no address for {host}")
    for family, kind, protocol, _, target in resolve(host, port, 0, socket.SOCK_STREAM):
        left = remaining()
        connection = new_socket(family, kind, protocol)
        try:
            connection.settimeout(left)
            connection.connect(target)
        except OSError as exc:
            connection.close()
            failure = exc
            continue
        return connection
    raise failure


class _DeadlineStream(io.RawIOBase):
    """Read a socket, giving each wait for the server the time left before the deadline.

    The stream wraps the unbuffered file of the socket, which keeps the socket open after
    urllib closes the connection, until the response closes its file.
    """

    def __init__(self, raw: Any, connection: Any, remaining: Callable[[], float]) -> None:
        super().__init__()
        self._raw = raw
        self._connection = connection
        self._remaining = remaining

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int | None:
        self._connection.settimeout(self._remaining())
        result: int | None = self._raw.readinto(buffer)
        return result

    def close(self) -> None:
        if not self.closed:
            self._raw.close()
        super().close()


class _DeadlineResponse(http.client.HTTPResponse):
    """An HTTP response whose every read of the status line, the headers or the body waits at
    most the time left before the deadline of its download."""

    def __init__(
        self,
        sock: Any,
        debuglevel: int = 0,
        method: str | None = None,
        url: str | None = None,
        *,
        remaining: Callable[[], float],
    ) -> None:
        super().__init__(sock, debuglevel, method, url)
        raw = self.fp.detach()
        self.fp = io.BufferedReader(_DeadlineStream(raw, sock, remaining))


class _DeadlineConnection(http.client.HTTPConnection):
    """An HTTP connection whose every blocking step waits at most the time left.

    The steps are the TCP connection, the ``CONNECT`` request of a proxy tunnel and its answer,
    the request, and each read of the response. :attr:`timeout`, the limit that urllib passes,
    is unused: the deadline replaces it.
    """

    def __init__(self, host: str, port: int | None = None, **options: Any) -> None:
        remaining: Callable[[], float] = options.pop("remaining")
        super().__init__(host, port, **options)
        self._remaining = remaining
        self._create_connection = self._open_socket
        # `http.client` calls `response_class` as a factory of responses.
        self.response_class = cast(type[http.client.HTTPResponse], _response_class(remaining))

    def _open_socket(
        self, address: tuple[str, int], timeout: object = None, source_address: object = None
    ) -> socket.socket:
        del timeout, source_address
        return _connect(address, self._remaining)

    def send(self, data: Any) -> None:
        # urllib sends bytes only. Each call of `send` on the socket receives the time left:
        # `SSLSocket.sendall` would give each of its writes the whole timeout.
        if self.sock is None and self.auto_open:
            self.connect()
        if self.sock is None or not isinstance(data, bytes | bytearray | memoryview):
            if self.sock is not None:
                self.sock.settimeout(self._remaining())
            super().send(data)
            return
        sys.audit("http.client.send", self, data)
        view = memoryview(data)
        while view:
            self.sock.settimeout(self._remaining())
            view = view[self.sock.send(view) :]


class _DeadlineHTTPSConnection(_DeadlineConnection, http.client.HTTPSConnection):
    """An HTTPS connection whose TLS handshake also waits at most the time left."""

    def connect(self) -> None:
        # The connection of `http.client.HTTPSConnection`, with the time left before the
        # handshake: the TCP connection and the proxy tunnel, then the TLS session.
        # `_tunnel_host` and `_context` are attributes of `http.client` that typeshed omits.
        http.client.HTTPConnection.connect(self)
        self.sock.settimeout(self._remaining())
        server_hostname = self._tunnel_host or self.host  # type: ignore[attr-defined]
        context: ssl.SSLContext = self._context  # type: ignore[attr-defined]
        self.sock = context.wrap_socket(self.sock, server_hostname=server_hostname)


def _response_class(remaining: Callable[[], float]) -> Callable[..., _DeadlineResponse]:
    def response(sock: Any, *arguments: Any, **options: Any) -> _DeadlineResponse:
        return _DeadlineResponse(sock, *arguments, remaining=remaining, **options)

    return response


class _DeadlineHTTPHandler(urllib.request.HTTPHandler):
    """Open ``http`` addresses through :class:`_DeadlineConnection`."""

    def __init__(self, remaining: Callable[[], float]) -> None:
        super().__init__()
        self._remaining = remaining

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_connection_class(_DeadlineConnection, self._remaining), req)


class _DeadlineHTTPSHandler(urllib.request.HTTPSHandler):
    """Open ``https`` addresses through :class:`_DeadlineHTTPSConnection`."""

    def __init__(
        self, remaining: Callable[[], float], context: ssl.SSLContext | None = None
    ) -> None:
        super().__init__(context=context)
        self._remaining = remaining

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(
            _connection_class(_DeadlineHTTPSConnection, self._remaining),
            req,
            context=self._context,  # type: ignore[attr-defined]
        )


def _connection_class(kind: type[_DeadlineConnection], remaining: Callable[[], float]) -> Any:
    def connection(host: str, **options: Any) -> _DeadlineConnection:
        return kind(host, remaining=remaining, **options)

    return connection


def _deadline_opener(
    remaining: Callable[[], float], context: ssl.SSLContext | None = None
) -> urllib.request.OpenerDirector:
    """Build the opener of one download, whose connections share the deadline of ``remaining``.

    :func:`urllib.request.build_opener` keeps its other default handlers, among them the
    :class:`urllib.request.ProxyHandler` that reads ``HTTPS_PROXY``, ``HTTP_PROXY`` and
    ``NO_PROXY``, as :func:`urllib.request.urlopen` does. ``context`` replaces the default TLS
    context of urllib; tests inject one.
    """
    return urllib.request.build_opener(
        _DeadlineHTTPHandler(remaining), _DeadlineHTTPSHandler(remaining, context)
    )


def _artifact_bytes(locator: str, limit: float, monotonic: Callable[[], float]) -> bytes:
    """Download the artifact at ``locator`` within ``limit`` seconds and ``_MAX_DOWNLOAD_BYTES``.

    The deadline of the attempt falls ``limit`` seconds after the request starts, by the clock
    ``monotonic``. Each blocking step of the download receives the time left before the
    deadline: the TCP connection, the proxy tunnel, the TLS handshake, the request, and each
    read of the status line, the headers and the body. Name resolution alone takes no timeout.

    Raises
    ------
    _TransientFailure
        If the download passed its deadline, or failed on a transient network error, as
        :func:`_is_transient_download_failure` decides.
    SourceError
        If the download failed otherwise, exceeds the bound or uses another scheme.
    """
    if urlparse(locator).scheme not in {"http", "https"}:
        raise SourceError(f"unsupported artifact locator scheme: {locator}")
    deadline = monotonic() + limit
    exceeded = (
        f"cannot read artifact {locator}: the download exceeded "
        f"sources.timeout.download_seconds ({limit:g} s)"
    )
    parts: list[bytes] = []
    size = 0
    try:
        opener = _deadline_opener(_remaining_time(deadline, monotonic))
        with opener.open(locator, timeout=limit) as response:
            while part := response.read1(_READ_BYTES):
                if not isinstance(part, bytes):  # pragma: no cover - urllib contract
                    raise SourceError(f"artifact response is not bytes: {locator}")
                size += len(part)
                if size > _MAX_DOWNLOAD_BYTES:
                    raise SourceError(f"artifact exceeds {_MAX_DOWNLOAD_BYTES} bytes: {locator}")
                parts.append(part)
            # `read1` returns no data, instead of raising, when the connection closes before the
            # body reaches the length that the server declared.
            missing = getattr(response, "length", None)
            if isinstance(missing, int) and missing > 0:
                raise http.client.IncompleteRead(b"".join(parts), missing)
            return b"".join(parts)
    except (OSError, http.client.HTTPException) as exc:
        # A response cut short raises an `HTTPException`, which is no `OSError`.
        if not _is_transient_download_failure(exc):
            raise SourceError(f"cannot read artifact {locator}: {exc}") from exc
        if monotonic() >= deadline:
            raise _TransientFailure(exceeded) from exc
        raise _TransientFailure(f"cannot read artifact {locator}: {exc}") from exc


def _safe_archive_target(destination: Path, name: str) -> Path:
    target = (destination / name).resolve()
    if not target.is_relative_to(destination.resolve()):
        raise SourceError(f"archive member leaves the destination: {name}")
    return target


def _extract_zip(archive: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive) as bundle:
        members = bundle.infolist()
        if len(members) > _MAX_MEMBERS:
            raise SourceError(f"artifact contains more than {_MAX_MEMBERS} members")
        expanded = 0
        for member in members:
            target = _safe_archive_target(destination, member.filename)
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            mode = member.external_attr >> 16
            if mode & 0o170000 == 0o120000:
                raise SourceError(f"artifact contains a symbolic link: {member.filename}")
            if member.file_size > _MAX_MEMBER_BYTES:
                raise SourceError(f"artifact member is too large: {member.filename}")
            expanded += member.file_size
            if expanded > _MAX_EXPANDED_BYTES:
                raise SourceError(f"artifact expands beyond {_MAX_EXPANDED_BYTES} bytes")
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(member) as source_file, target.open("wb") as target_file:
                shutil.copyfileobj(source_file, target_file)


def _extract_tar(archive: Path, destination: Path) -> None:
    with tarfile.open(archive) as bundle:
        members = bundle.getmembers()
        if len(members) > _MAX_MEMBERS:
            raise SourceError(f"archive contains more than {_MAX_MEMBERS} members")
        expanded = 0
        for member in members:
            target = _safe_archive_target(destination, member.name)
            if member.issym() or member.islnk():
                continue
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                raise SourceError(f"artifact contains an unsupported member: {member.name}")
            if member.size > _MAX_MEMBER_BYTES:
                raise SourceError(f"archive member is too large: {member.name}")
            expanded += member.size
            if expanded > _MAX_EXPANDED_BYTES:
                raise SourceError(f"archive expands beyond {_MAX_EXPANDED_BYTES} bytes")
            target.parent.mkdir(parents=True, exist_ok=True)
            source_file = bundle.extractfile(member)
            if source_file is None:
                raise SourceError(f"cannot read archive member: {member.name}")
            with source_file, target.open("wb") as target_file:
                shutil.copyfileobj(source_file, target_file)


def _acquire_artifact(
    source: ArtifactSource,
    destination: Path,
    policy: SourcePolicy,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
) -> None:
    data = _run_attempts(
        lambda: _artifact_bytes(source.locator, policy.timeout.download_seconds, monotonic),
        policy.retry,
        sleep,
    )
    actual = hashlib.sha256(data).hexdigest()
    if actual != source.sha256:
        raise SourceError(f"artifact digest is {actual}, expected {source.sha256}")
    destination.mkdir(parents=True)
    archive = destination.parent / "source-archive"
    try:
        archive.write_bytes(data)
    except OSError as exc:
        raise AcquisitionIOError("cannot write the temporary archive", exc) from exc
    try:
        if zipfile.is_zipfile(archive):
            _extract_zip(archive, destination)
        elif tarfile.is_tarfile(archive):
            _extract_tar(archive, destination)
        else:
            raise SourceError("retained artifact must be a ZIP or tar archive")
    finally:
        archive.unlink(missing_ok=True)
