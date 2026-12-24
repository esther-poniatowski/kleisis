# Kleisis

Kleisis is a deterministic schema-closure materializer. It lets a consumer repository reproduce a local set of schema contracts. That local set contains owned files and exact external files. A relative `$ref` connects files from the directory of its containing schema. An absolute `$ref` connects files by the `$id` that they declare, including files of another declared dependency. Finally, the generated registry maps each contract identifier and each absolute `$id` to one file.

Runtime consumers need only these local files. To reproduce the same state, the configuration `kleisis.yml` fixes each external source by a full Git commit or an artifact digest.

## Prerequisites

Running Kleisis requires Git and Conda. Before the first command, the consumer repository must also contain:

- owned concrete schemas under the configured schema directory;
- the configuration `kleisis.yml`, in one of the places described in [Configuration](#configuration);
- required child repositories at their declared paths;
- generated registries and materialized dependency closures for those child repositories.

Materialize each required child before running a command in its parent repository. The parent reads the child outputs as immutable inputs.

## Installation

Conda reads the file `environment.yml` to install the command and its development tools:

```console
conda env create --solver libmamba -f environment.yml
```

## Configuration

The configuration `kleisis.yml` records the resources of the consumer, and governs four inputs:

- repository paths;
- owned exports;
- exact external dependencies;
- declared child projects.

This template declares the two required paths and selects one contract from an exact Git state. Replace the example paths with those of the consumer, and the example commit with the required source commit:

```yaml
_schema: kleisis:configuration@3

paths:
  owned_schemas: specs/schemas
  registry: specs/schema-registry.yml

exports:
  - mixture:question@1

dependencies:
  - id: geonexus
    source:
      kind: git
      repository: https://github.com/esther-poniatowski/geonexus.git
      commit: 0123456789abcdef0123456789abcdef01234567
      archive_roots:
        - specs/schema-registry.yml
        - utils/schemas
    registry: specs/schema-registry.yml
    contracts:
      - geonexus:project@1
```

The configuration declares its format in its key `_schema: kleisis:configuration@3`. Kleisis still reads a configuration of the former formats `kleisis:configuration@2` and `kleisis:configuration@1` unchanged. Format 2 lacks the key `sources.retry`, and format 1 also lacks the key `schemas.file_name`. A configuration without the key `_schema`, with another value, or with the retired key `format_version` stops each command with status 2, and the message names the value to write. The schemas of [format 3](specs/schemas/configuration.v3.schema.json), [format 2](specs/schemas/configuration.v2.schema.json) and [format 1](specs/schemas/configuration.v1.schema.json) publish the three formats under absolute `$id` values.

Kleisis finds the configuration through [Hodegos](https://github.com/esther-poniatowski/hodegos), in one of three places below the root: `kleisis.yml`, `.config/kleisis.yml` or `config/kleisis.yml`. The [specification of Hodegos](https://github.com/esther-poniatowski/hodegos/blob/main/docs/specification.md#the-places-of-a-folder) states these places. Two places holding a configuration stop the command with status 2. Kleisis does not read the table `[tool.kleisis]` of `pyproject.toml`. A configuration kept in another folder, such as `shared/`, is named by the option `--config`, described in [Commands](#commands).

The configuration replaces the former resource record `specs/schema-resources.yml`, of format `kleisis:schema-resources@2`. Kleisis now assumes no folder of the consumer, so an upgraded record declares its two paths. The upgrade takes three edits:

- move the file to one of the three places;
- write `_schema: kleisis:configuration@3`;
- write `paths.owned_schemas` and `paths.registry`, whose former defaults were `specs/schemas` and `specs/schema-registry.yml`.

A record of format 1 kept its resources in `.schema-resources`. To keep that folder, the upgraded record also writes `paths.resources: .schema-resources`.

Each dependency identifier uses lower kebab-case. Each Git source uses a web address that starts with `https://`, contains no authentication data and names a full lowercase commit. Instead, an artifact source declares a web address that starts with `https://` and contains no authentication data. The artifact source also declares its source commit and a 256-bit digest.

A private Git source can also name one variable through the optional field `credential_env`. The variable must contain the complete `Authorization` header. The configuration and the receipt store only the variable name.

Git sends the value with each request. For a GitHub repository, the header names the `Basic` scheme and encodes a token as password:

```bash
export GITHUB_AUTHORIZATION="Authorization: Basic $(printf 'x-access-token:%s' "$TOKEN" | base64 | tr -d '\n')"
```

GitHub rejects a `Bearer` header over Git. Then, Git prompts for a user name.

Kleisis runs Git without the configuration of the machine, so that no setting such as `url.<base>.insteadOf` changes the fetched state. Git keeps only the proxy settings: `http.proxy` and the other `http.proxy*` keys, with their forms for one address, and the `credential.<address>.*` keys whose address names the host and the port of a proxy. Kleisis reads these settings from every scope outside the repository, so a host that authenticates to its proxy through the configuration of Git still reaches the source.

The optional `archive_roots` list restricts a Git archive to the repository-relative files and directories that can contain the registry and its schema closure. Git interprets every entry as a literal path. The list must be non-empty, unique and in path order. Closure validation fails when the list omits a selected schema or one of its references. An absent list archives the complete source state.

A dependency also supplies the files that absolute references name. Kleisis compares an absolute `$ref` with each `$id` as an exact string, and accepts any URI scheme. When no file of the referring source declares that `$id`, Kleisis looks it up in the `resources` maps of the declared dependency registries, in declaration order. Kleisis then materializes the mapped file and its closure like a selected contract.

A dependency may select no contract, by an empty or absent `contracts` list. Such a dependency supplies only the `resources` map of its registry, such as the source of the addressing primitives, cited by absolute `$id`:

```yaml
  - id: anagraphe
    source:
      kind: git
      repository: https://github.com/esther-poniatowski/anagraphe.git
      commit: 0123456789abcdef0123456789abcdef01234567
    registry: specs/schema-registry.yml
```

A dependency also selects resources by their absolute `$id`, under its optional list `resources`. Kleisis materializes each selected resource with its closure, as it materializes a selected contract, although no owned schema references it. Each selected `$id` must be a key of the `resources` map of the registry of the dependency, and its file must declare that `$id`. A consumer selects resources this way when it loads schemas from a folder without referencing them, as Anagraphe loads index types. The dependency below selects one such schema:

```yaml
  - id: anagraphe
    source:
      kind: git
      repository: https://github.com/esther-poniatowski/anagraphe.git
      commit: 0123456789abcdef0123456789abcdef01234567
    registry: specs/schema-registry.yml
    resources:
      - https://github.com/esther-poniatowski/anagraphe/schemas/index-types/base.schema.yaml
```

A vault-rooted `$ref`, which starts with `/`, is resolved by Ekphrasis from the root of the consumer vault, not from the root of the source of its file. Therefore, no file of an export closure and no materialized file may hold a vault-rooted `$ref`. An export closure holds the files reached from the exports and from the owned files mapped by `resources`. A reference across sources uses an absolute `$id` instead. A vault-rooted `$ref` stays admitted in an owned file outside every export closure.

Tar archives contribute regular files and directories only. A link with a valid member path is omitted, while an invalid member path still invalidates the archive. Retained ZIP artifacts reject symbolic links. Therefore, a selected registry or schema supplied only through a link remains absent and fails validation.

The key `paths` names four repository-relative paths. The folder of the owned schemas and the registry are content of the consumer, so the configuration must declare them. The two others hold the state of Kleisis, and take the defaults below:

```yaml
paths:
  owned_schemas: specs/schemas          # required
  registry: specs/schema-registry.yml   # required
  state: .kleisis
  resources: .kleisis/resources
```

The state folder `state` holds what Kleisis alone reads: the resource directory by default, the stage of a materialization run, and the journal and backups of a publication while it runs. When the record sets `state` and omits `resources`, the resource directory is `<state>/resources`. A record that sets `resources` keeps that directory wherever the state folder lies.

Keep the state folder and the resource directory disjoint from these source and control paths:

- the owned schema directory;
- the generated registry;
- the configuration;
- each declared child checkout.

The resource directory may lie inside the state folder, but must not contain it or equal it: a publication replaces the resource directory, and the journal of that publication lies in the state folder.

The optional key `schemas` overrides the two names by which Kleisis recognizes the owned schemas. The key `suffixes` lists the name endings of the schema files, and the key `binding` names the root property that carries the identifier of a contract. Each key keeps its default value when the record omits it:

```yaml
schemas:
  suffixes: [.schema.yaml, .schema.yml, .schema.json]
  binding: _schema
```

A suffix opens with a dot and holds no path separator. A binding is a property name of letters, digits, `_` and `-`. The convention of a dependency may differ from that of the consumer, so a dependency entry may name the binding of its own contracts under the key `binding`, which defaults to `_schema`.

### Names of schema files

The optional key `schemas.file_name`, of formats 2 and 3, fixes the name of each owned schema file before its suffix. Without the key, every name is free. The [conventions of Keystone](https://github.com/esther-poniatowski/keystone/blob/main/docs/internals/cli-conventions.md) state the rule that the key checks, `<unit>.v<N>[.<role>].schema.<ext>`:

```yaml
schemas:
  file_name:
    pattern: "{name}.v{version}"
    exclude:
      - index-types/*
```

- **Contract file.** The key `pattern` renders the name of a contract file from the identifier that the file binds. The placeholder `{name}` renders the whole name of the contract, its dots included, `{version}` its major, and `{namespace}` its namespace. The file whose binding is `ktisma:configuration@2` must therefore be named `configuration.v2.schema.yaml`, and the file of `lab:view.next-act@8` `view.next-act.v8.schema.yaml`, in any folder below the owned schemas.
- **Support file.** A file that binds no contract carries a version counter of its own, so its name follows the pattern with each placeholder read as its grammar, such as `common.v1.schema.yaml`.
- **Role.** Either name may end with one role, a word in lower kebab case after a dot, such as `declaration.v1.base.schema.yaml`. A role of the form `v<N>` would read as a second version, so the check rejects it.
- **Exclusions.** The list `exclude` holds shell-style patterns, matched against the path of a file below the owned schemas, where `*` also matches `/`. An excluded file keeps any name, such as the schema of an index type, which Anagraphe names after the last segment of its `$id`, or a retained compatibility file.

A pattern holds `{name}` and `{version}` once each, `{namespace}` at most once, and beside them only letters, digits, `_`, `.` and `-`. Each misnamed file yields one finding `schema/file-name`, and the build stops with status 1. Kleisis sets the key on its own schemas in [its configuration](kleisis.yml).

### Keywords of schemas

A keyword of the form `x-<words>` extends JSON Schema with a meaning that a tool gives it, such as a widget of a form. Each such keyword has one owner, the tool that reads it. The owner declares the keyword once, with its description, in the key `keywords` of its configuration:

```yaml
keywords:
  x-kind: renders a field with a widget kind
```

Kleisis writes these declarations into the generated registry of the owner. A consumer reads the keywords of its dependencies from their registries, and Kleisis checks two rules on each build:

- one keyword has one declaring source among the configuration and the registries of the dependencies;
- each `x-` keyword that an owned schema uses at a position of a schema is declared by one of these sources.

A key of `properties`, or of another map of schemas, names a property and not a keyword. The value of a keyword outside JSON Schema, such as `const` or an `x-` keyword, is data, and Kleisis does not search it. A materialized schema is checked in the repository that owns it.

### Retry of sources

Kleisis retries a Git fetch or an artifact download that fails on a transient network error. A failure is transient in three cases:

- the connection to the host or to a proxy cannot open, for example when the name of the host does not resolve or the host refuses the connection;
- the connection breaks before the transfer completes, for example by a reset, a timeout or an unexpected end of a stream of Transport Layer Security (TLS);
- a server or a proxy returns the status 502, 503 or 504.

Every other failure is definitive and stops the acquisition at the first attempt, such as the status 404, an absent commit or a digest mismatch. After the last attempt, the final error names the number of attempts and the detail of the last failure.

The section `sources` sets the policy of the network operations for every source of the consumer. To set the section, a configuration declares `_schema: kleisis:configuration@3`. In format 1 or 2, the key `sources` is an unknown field and stops each command with status 2. Each key of the section is optional, and an absent key takes its default value in this block:

```yaml
sources:
  retry:
    attempts: 3
    first_wait_seconds: 2
    wait_factor: 2
  timeout:
    git_seconds: 120
    download_seconds: 30
```

A configuration of format 1 or 2 takes all these defaults.

The key `retry` bounds the attempts. Kleisis waits `first_wait_seconds` after the first failed attempt. Each later wait multiplies the previous wait by `wait_factor`, so the defaults wait 2 and then 4 seconds. The key `attempts` takes an integer of at least 1, and the value 1 disables the retry. The key `first_wait_seconds` takes a number of at least 0, and `wait_factor` a number of at least 1.

The key `timeout` bounds each attempt, whether or not the retry repeats it. The key `git_seconds` bounds each Git fetch, and the key `download_seconds` each artifact download, from the start of the request to the last byte read. Therefore, the network operations of one source last at most `attempts * limit` seconds, besides the waits between them, with `git_seconds` as `limit` for a Git source and `download_seconds` for an artifact source. Each blocking step of a download receives the time left before the deadline:

- the connection to the host, or to the proxy that a proxy variable selects, and its tunnel;
- the TLS handshake;
- the request;
- each read of the status line, the headers and the body.

Name resolution alone takes no timeout in the process of Kleisis. The resolver of the system bounds it instead. Both keys take a number of seconds above 0. The local Git commands of an acquisition open no network connection, so they keep a fixed limit of 120 seconds.

Each command stops with status 2 when a key under `sources` is unknown, or holds a value of another type, outside its bounds or not finite, such as `.inf`. The message names the key. The [retry of sources](docs/adr/source-retries.md) records why Kleisis retries only these failures.

## Commands

The three commands keep writes separate from checks:

- The validation command `kleisis validate --root .` builds the complete candidate state without changing the repository.
- The materialization command `kleisis materialize --root .` replaces both generated outputs. If either write fails, the command attempts to restore both outputs immediately. If the command cannot restore them, it retains its journal in the state folder so a later run can recover them.
- The check command `kleisis check --root .` rematerializes in an isolated directory and fails when either generated output differs.

Each command works on one root, the consumer repository. The root is named by the option `-r`, `--root`, or else by the environment variable `KLEISIS_ROOT`. Otherwise, the root is the nearest folder, from the current folder upward, that holds the configuration in one of its places, or else the current folder. Therefore, a command runs from any subfolder of the consumer. A root that is not a folder is a usage error.

The option `-c`, `--config PATH` names a configuration that lies outside its three places. Kleisis reads the path from the current folder. The path must lie below the root, since the configuration names the outputs of the root.

The exit status is 0 on success, and 1 when the build, the validation or the check fails. The status is 2 on a usage error, on an absent, unreadable or invalid configuration, and on a SARIF log that cannot be written. Each fault of the configuration, its format included, gives status 2. The option `-v`, `--version` prints the version.

The commands `validate` and `check` also accept the option `--format sarif`. The command then writes a SARIF 2.1.0 log on standard output, in the findings profile of the gate Elenchos. The build stops at its first failure, so the log holds one result for that failure, or one per item when the failure lists several; `check` adds one result per generated output that differs. A successful run yields a log without result. The line on standard error and the exit status stay unchanged.

The log also states whether the run is complete. A run stopped at its first failure, or by an operating-system error, declares a failed invocation whose notification states why it stopped. An operating-system error yields no result.

The option `-o`, `--output PATH` writes the log to a file instead of standard output, for a caller that runs the command without a shell, such as the gate. The command creates the missing parent directories, and exits with status 2 when it cannot write the log. The [findings output](docs/adr/findings-output.md) lists the rules and records the choices:

```console
kleisis check --root . --format sarif --output build/elenchos/kleisis.sarif
```

No command fetches a URI. Each command fails, naming the URI and the referring file, in two cases:

- no file of the referring source and no declared dependency maps an absolute `$ref`;
- two dependencies map one absolute `$ref` to different bytes.

Each command also fails, naming the dependency or the URI, in these cases:

- the registry of a dependency maps no file to a selected resource, or maps a file that declares another `$id`;
- a dependency selects no contract, and its registry is a legacy registry of `schema_version: 1`;
- a dependency selects no contract and no resource, and no reference of the closure reaches any of its resources.

Finally, each command fails, naming the file and the reference, when a file of an export closure or a materialized file holds a vault-rooted `$ref`.

These commands validate the closure through Kleisis's resolver. The separate consumer qualification gate must still prove that the released Ekphrasis bundle loads every exported schema.

## Generated state

The materialization command writes two consumer outputs and one receipt, shown at their default paths:

| Output | Version-control status | Function |
| --- | --- | --- |
| `.kleisis/resources/` | ignored | stores exact external schemas and their reference closure across declared dependencies |
| `.kleisis/resources/receipt.yml` | ignored | records each exact source and copied-file digest |
| `specs/schema-registry.yml` | tracked | maps owned, selected external and imported child identifiers, and each absolute `$id`, to local paths |

A consumer excludes the state folder `.kleisis/` from version control. While the materialization command runs, the state folder also holds its stage `stage-<random>/`, and during the publication the journal `transaction.json` and one backup of each output. The command deletes all three when it ends, except after a failed rollback, which keeps the journal and the backups for a later run to recover. A stage left by a crash is deleted by the next materialization, after the recovery of any journal. The check and validation commands stage in the system temporary folder, and write nothing in the repository.

The registry names each materialized file by its repository path. Therefore, a consumer whose record omits `paths.resources` obtains a different registry when it first materializes with format 2, since its files move from `.schema-resources/` to `.kleisis/resources/`. The former directory `.schema-resources/` is then no longer read or written, and can be deleted.

An earlier release left its journal at the root, as `.kleisis-transaction.json` or `.schema-closure-transaction.json`, with each backup beside its output. The materialization command still recovers such a journal before it builds, including a journal that names the resources at `.schema-resources/`. Publication refuses to start while any journal exists, at the current place or a former one.

The receipt declares `_schema: kleisis:receipt@1` as its first key. No command reads a receipt back: `check` compares it by bytes with a fresh build, so a receipt in another format reports drift until `materialize` rewrites it.

The generated registry declares `_schema: kleisis:schema-registry@2` as its first key, and holds three further keys, and a fourth when the configuration declares keywords:

- `schemas` maps each contract identifier to its file, including a dependency identifier outside the export set;
- `exports` lists only project-owned identifiers;
- `resources` maps each absolute `$id` string, exactly as written in a schema file, to the repository-relative path of that file;
- `keywords` maps each `x-` keyword that the configuration declares to its description. Kleisis writes this key only when the configuration declares a keyword, so a registry without keywords keeps its bytes.

The key `resources` covers every owned or materialized schema file whose root declares an absolute `$id`, which starts with a URI scheme. Two files may declare one `$id` only with identical bytes. A consumer cannot regenerate the registry of a dependency or a child repository, so Kleisis also reads two legacy forms there: `schema_version: 1`, without the key `resources`, and `schema_version: 2`, with it. An absent `resources` reads as an empty map. Any other value, both keys together, or neither key fails the command. A legacy registry of the consumer itself differs from a fresh build, so `check` reports it as drift and `materialize` rewrites it. The [closure across sources](docs/adr/closure-across-sources.md) records this format. The [schema of the registry](specs/schemas/schema-registry.v2.schema.json) publishes it under an absolute `$id`, and [its cases](specs/cases/registries.yml) fix the verdict of a reader on each form.

An owned contract uses the root path `properties.<binding>.const` to state its identifier, where `<binding>` is the binding of the configuration, `_schema` by default. Its root `required` list must also name the binding. The configuration must export every contract with both entries. A file with neither entry remains an owned support schema. The support schema can still serve a `$ref`. A file with only one entry or an invalid value fails the command.

## Child projects

A parent imports child exports from explicitly declared repositories:

```yaml
projects:
  - path: projects/mixture-input-encoding
    registry: specs/schema-registry.yml
    required: true
```

The key `registry` names the generated registry of the child, relative to the child, as the configuration of the child declares it.

The materialization command treats each child registry and dependency closure as immutable input. The parent rejects these invalid states:

- an absent required child checkout or registry;
- an export absent from the child `schemas` entries;
- an export target outside its child repository;
- an invalid or incomplete child reference closure;
- duplicate exports across repositories;
- a child dependency absent from the parent registry;
- different bytes for one shared contract;
- different bytes for one absolute `$id` in the parent and a child `resources` map.

The parent imports each child `resources` entry under the child path, unless the parent already maps that `$id`.

## Public interface

Two Python modules and one TypeScript package form the public interface of Kleisis, and the other modules may change in any release:

- `kleisis.registry` reads a generated registry: `read_registry(path)` returns its `schemas`, `exports` and `resources`, or raises `RegistryError`, whose findings name the rule broken.
- `kleisis.contracts` checks and parses a contract identifier, `<namespace>:<name>@<version>`.
- [`@kleisis/registry`](packages/registry/README.md) reads a generated registry in TypeScript, with the verdicts of `kleisis.registry`, and checks a contract identifier.

Both Python modules import PyYAML and the standard library only. Another tool reads a registry through `kleisis.registry`, or runs the [cases of the registry](specs/cases/registries.yml). It checks a contract identifier through `kleisis.contracts`, through the [schema of the grammar](specs/schemas/contract-identifier.v1.schema.json) by its `$id`, or through the [cases of the grammar](specs/cases/contract-identifiers.yml).

## Design

The [architecture and invariants](docs/architecture.md) specify three properties:

- permitted dependencies between modules;
- how Kleisis follows the keyword `$ref`;
- how Kleisis replaces both outputs safely.

The [decision records](docs/adr/_index.md) fix the formats and the rules that bind later changes.

## Development

The following commands run the targeted project gates through the dedicated Conda name:

```console
conda run -n kleisis python -m pytest
conda run -n kleisis ruff check --no-cache .
conda run -n kleisis mypy src tests
```

The tests check the SARIF logs of `check` and `validate` with the profile interface `elenchos.profile` of Elenchos. The file `environment.yml` and the extra `test` of `pyproject.toml` install Elenchos at a pinned commit, and a test fails when Elenchos is missing.

## License

The [license terms](LICENSE) apply under the General Public License, release 3 or any subsequent release.
