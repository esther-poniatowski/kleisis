# Retry of sources

**Status**: Accepted by the researcher on 2026-12-24. It replaces the rule on format messages of [Names of schema files](schema-file-names.md#format-2-of-the-configuration). A point marked *derived* follows from the accepted decisions, and the researcher did not decide it separately.

## Problem

The commit hook of a consumer vault runs `kleisis materialize`. That run acquires fourteen pinned Git sources. On 2026-12-24, repeated commits of that vault failed, each time because one fetch among them failed on a transient network error. The recorded errors were a reset connection and an `SSL_ERROR_SYSCALL` while Git opened a connection of Transport Layer Security (TLS). A probe of the same host also received the status 502 of a proxy tunnel. The same commits passed on a later attempt. Before this decision, Kleisis made one attempt per source, so one such failure failed the whole run.

A retry cannot succeed for every failure. An answer of the remote, such as an absent repository or an unknown commit, recurs on every attempt, so its retry only delays the error. Moreover, a retry must not change the acquired content, whose commit and digest stay exact.

## Decision

The decision has four parts: the failures that Kleisis retries, the policy of the attempts, the time limit of each attempt, and the keys that set both policies.

### Failures retried

Kleisis retries only the two operations that open a connection to acquire a source: the Git fetch and the artifact download. A failure is transient when the connection could not open or broke before the transfer completed, or when a server or a proxy returned the status 502, 503 or 504. The [retry of sources](../../README.md#retry-of-sources) states these classes for the consumer. The lists of `src/kleisis/infrastructure/sources.py` hold their members: the fragments of the messages of Git, the exception types and error numbers of a download, and the three statuses.

Every other failure is definitive, an unknown failure included, and stops the acquisition at the first attempt. When a Git message reports a status of 400 or above other than 502, 503 or 504, the failure is definitive, even if the message also names a transport error.

Each attempt of a fetch starts from a new bare repository, since a failed fetch can leave a lock or a partial pack (*derived*). The checks of the commit and of the digest run after the retried operation, so a retry never admits other content.

### Policy of the attempts

An acquisition makes at most `attempts` attempts. After the failed attempt number `n`, for `n` below `attempts`, Kleisis waits `first_wait_seconds * wait_factor ** (n - 1)` seconds. The defaults are 3 attempts, a first wait of 2 seconds and a factor of 2. Therefore, an acquisition whose every attempt fails transiently waits 6 seconds in all. The time limits bound the attempts themselves. After the last attempt, the error names the number of attempts and the detail of the last failure, and keeps the rule `source/unavailable` (*derived*).

### Time limit of each attempt

Each attempt of a network operation has a time limit, whether or not the retry repeats it. The limit `git_seconds`, 120 seconds by default, bounds each Git fetch, and Kleisis stops the Git process at the limit. The limit `download_seconds`, 30 seconds by default, bounds each artifact download, from the start of the request to the last byte read. Therefore, the network operations of one source last at most `attempts * limit` seconds, besides the waits, with `git_seconds` as `limit` for a Git source and `download_seconds` for an artifact source. No key caps the total duration of a source.

A download opens its connection through connection classes of Kleisis, subclasses of those of `http.client`, and keeps the proxy handling of urllib. Before each blocking step, the connection gives the socket the time left before the deadline as its timeout. The blocking steps are:

- the TCP connection to each address of the host;
- the request `CONNECT` of a proxy tunnel, and its answer;
- the TLS handshake;
- the request;
- each read of the status line, the headers and the body.

A passed deadline is a transient failure, like the timeout of a fetch, so the retry policy applies to it. Only name resolution runs without a timeout: the function `getaddrinfo` has no timeout parameter, so the resolver of the system bounds it.

The local Git commands of an acquisition keep a fixed limit of 120 seconds (*derived*). These commands read only local files, so the network of the consumer cannot lengthen them.

### Keys of the configuration

The section `sources` sets both policies for every source of the consumer: `sources.retry` holds the three values of the attempts, and `sources.timeout` the two limits. The key `timeout` is a sibling of `retry`, not a child of it, since a limit bounds each attempt even when `attempts` is 1. The names of the section and of its keys are *derived*. Every format of the configuration rejects an unknown key, and a published format is never rewritten. Therefore, the key requires the new format `kleisis:configuration@3`, published in `specs/schemas/configuration.v3.schema.json`. Format 3 holds every key of format 2, and Kleisis still reads formats 1 and 2 with the default values. A message that asks for a format names format 3, and names formats 1 and 2 as former formats (*derived*).

The schema and the reader of the configuration apply the bounds of both policies:

- `attempts` is an integer of at least 1, and 1 disables the retry;
- `first_wait_seconds` is a number of at least 0;
- `wait_factor` is a number of at least 1, so that each wait lasts at least as long as the previous wait;
- `git_seconds` and `download_seconds` are numbers of seconds above 0.

In every document, the reader of documents rejects a number that is not finite. For the configuration, the error names the key of the number and the requirement of the key (*derived*).

## Options weighed

The options are compared on four criteria (*derived*):

- robustness: a transient failure does not fail a run;
- exact reporting: a definitive failure reports at once, with its own detail;
- predictability: the duration of a failing run has a known bound;
- configurability: a consumer sets the policy for its network.

### Failures retried

| Option | Benefit | Limitation | Verdict |
| --- | --- | --- | --- |
| no retry | each failure reports at once | one transient failure fails the run, and a consumer with many sources fails often | rejected |
| retry every failure | needs no classification | a definitive failure, such as an unknown commit, reports only after every attempt and every wait | rejected |
| retry the listed transient failures | a run succeeds despite a transient failure, and every other failure reports at once | a transient failure absent from the lists still fails the run, until the lists grow | selected |

The second option would win if Kleisis could not tell a transient failure from an answer of the remote. However, Git and urllib name the transport error or the status of each failure observed, so lists separate the two classes.

An unknown failure is definitive. The reason is *derived*: a definitive failure recurs on every run, so its retry would delay every run of the consumer by the waits and the further attempts. A transient failure absent from the lists is rare, and its message names the fragment to add to the lists.

### Place of the policy

| Option | Benefit | Limitation | Verdict |
| --- | --- | --- | --- |
| a fixed policy in the code | needs no key and no new format | a consumer behind a slow or unstable network cannot change the attempts, the waits or the time limits | rejected |
| one policy under `sources` | a consumer sets the policy once for every source | every source of the consumer follows one policy | selected |
| a policy for each dependency, under its key `source` | each source has its own policy | each dependency repeats the policy, although a consumer reaches all its sources through one network | rejected |

The third option would win if the sources of one consumer lay behind different networks (*derived*).

## Consequences

- To set the section `sources`, a configuration declares `_schema: kleisis:configuration@3`. A configuration of format 1 or 2 needs no edit, and takes the default policy.
- The port `SourceProvider` receives the policy of the configuration with each acquisition. When a provider opens no connection, the provider ignores the policy.
- Each new transient failure enters the lists of transient failures in `src/kleisis/infrastructure/sources.py`, together with its case in `tests/test_source_retries.py` (*derived*).
- When a source stays unreachable, the run fails only after every attempt of its policy and the waits between them. With the defaults, a Git source spends at most 366 seconds in its fetches and waits, 3 × 120 + 2 + 4. An artifact source spends at most 96 seconds in its downloads and waits, 3 × 30 + 2 + 4, besides the name resolution of each attempt.
