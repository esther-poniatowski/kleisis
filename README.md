# Kleisis

Kleisis is a deterministic schema-closure materializer. With Kleisis, a local set of schema contracts can be reproduced in a consumer repository. That local set contains owned files and exact external files. These files are connected by two forms of reference. A relative `$ref` is resolved from the directory of its containing schema. An absolute `$ref` is resolved through the `$id` declared in the target file, which may belong to another declared dependency. Finally, in the generated registry, each contract identifier and each absolute `$id` is mapped to one file.

Runtime consumers need only these local files. To reproduce the same state, the configuration `kleisis.yml` fixes each external source by a full Git commit or an artifact digest.

## Prerequisites

To run Kleisis, Git and Conda are required. Before the first command, the consumer repository must also contain:

- owned concrete schemas under the configured schema directory;
- the configuration `kleisis.yml`, in one of the places described in [Configuration](#configuration);
- required child repositories at their declared paths;
- generated registries and materialized dependency closures for those child repositories.

Materialize each required child before running a command in its parent repository. The child outputs are read by the parent as immutable inputs.

## Installation

To install the command and its development tools, create the Conda environment described in the file `environment.yml`:

```console
conda env create --solver libmamba -f environment.yml
```

## Configuration

The resources of the consumer are recorded in the configuration `kleisis.yml`, which governs these inputs:

- repository paths;
- names of the schema files and of their binding;
- owned exports;
- exact external dependencies;
- declared child projects;
- declared keywords;
- policy of the network operations.

In the template below, the two required paths are declared, and one contract is selected from an exact Git state. Replace the example paths and the example export with those of the consumer, and the example dependency with the required source, commit and contracts:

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

The format of the configuration must be declared in the key `_schema` of the file. The current format is declared as `_schema: kleisis:configuration@3`. A configuration of the former formats `kleisis:configuration@2` and `kleisis:configuration@1` can still be read unchanged. Format 2 lacks the section `sources`, and format 1 also lacks the key `schemas.file_name`. When the key `_schema` is absent or holds another value, or when the retired key `format_version` is present, each command stops with status 2, and the value to write is named in the message. The three formats are published under absolute `$id` values, in the schemas of [format 3](specs/schemas/configuration.v3.schema.json), [format 2](specs/schemas/configuration.v2.schema.json) and [format 1](specs/schemas/configuration.v1.schema.json).

Unless it is named by the option `--config`, the configuration must be in one of three places below the root: `kleisis.yml`, `.config/kleisis.yml` or `config/kleisis.yml`. It is found there through [Hodegos](https://github.com/esther-poniatowski/hodegos), and these places are stated in the [specification of Hodegos](https://github.com/esther-poniatowski/hodegos/blob/main/docs/specification.md#the-places-of-a-folder). When two of these places hold a configuration and the option `--config` names none, the command stops with status 2. The table `[tool.kleisis]` of `pyproject.toml` is not read. A configuration kept in another folder, such as `shared/`, must be named by the option `--config`, described in [Commands](#commands).

The configuration replaces the former resource record `specs/schema-resources.yml`, of format `kleisis:schema-resources@2`. No folder of the consumer is assumed any longer, so an upgraded record must declare its two paths. The upgrade takes three edits:

- move the file to one of the three places;
- write `_schema: kleisis:configuration@3`, and delete the key `format_version` if present;
- write `paths.owned_schemas` and `paths.registry`, whose former defaults were `specs/schemas` and `specs/schema-registry.yml`.

In a record of the earlier format `kleisis:schema-resources@1`, the resources were kept in `.schema-resources` by default. To keep that folder, also write `paths.resources: .schema-resources` in the upgraded record.

Each dependency identifier must be in lower kebab-case. The web address of each source must start with `https://` and contain no authentication data. A Git source must also name a full lowercase commit, whereas an artifact source must declare its source commit and a 256-bit digest.

For a private Git source, one variable can also be named in the optional field `credential_env`. The variable must contain the complete `Authorization` header. Only the name of this variable is stored in the configuration and in the receipt.

The value is sent by Git with each request. For a GitHub repository, the header must name the `Basic` scheme and encode a token as password:

```bash
export GITHUB_AUTHORIZATION="Authorization: Basic $(printf 'x-access-token:%s' "$TOKEN" | base64 | tr -d '\n')"
```

A `Bearer` header is rejected by GitHub over Git. The fetch then fails, since the prompt of Git for a user name is disabled by Kleisis.

Git is run without the configuration of the machine, so that the fetched state cannot be changed by a setting such as `url.<base>.insteadOf`. Only the proxy settings are kept: `http.proxy` and the other `http.proxy*` keys, with their forms for one address, and the `credential.<address>.*` keys whose address names the host and the port of a proxy. These settings are read from every scope outside the repository, so the source can still be reached from a host that authenticates to its proxy through the configuration of Git.

A Git archive can be restricted by the optional list `archive_roots` to the repository-relative files and directories that can contain the registry and its schema closure. Every entry is interpreted by Git as a literal path. The list must be non-empty, unique and in path order. Closure validation fails when a selected schema or one of its references is omitted from the list. Without this list, the complete source state is archived.

A file named by an absolute reference can also be supplied by a dependency. An absolute `$ref` is compared with each `$id` as an exact string, and any URI scheme is accepted. When that `$id` is declared by no file of the referring source, it is looked up in the `resources` maps of the declared dependency registries, in declaration order. The mapped file and its closure are then materialized like a selected contract.

A dependency may select no contract, by an empty or absent `contracts` list. From such a dependency, only the `resources` map and the declared keywords of its registry are used. For example, the addressing primitives, cited by absolute `$id`, are supplied by such a dependency:

```yaml
  - id: anagraphe
    source:
      kind: git
      repository: https://github.com/esther-poniatowski/anagraphe.git
      commit: 0123456789abcdef0123456789abcdef01234567
    registry: specs/schema-registry.yml
```

Resources can also be selected from a dependency by their absolute `$id`, in its optional list `resources`. Each selected resource is materialized with its closure, like a selected contract, even when no owned schema references it. Each selected `$id` must be a key of the `resources` map of the registry of the dependency, and its file must declare that `$id`. This selection serves schemas that are loaded by the consumer from a folder without being referenced, such as the index types loaded by Anagraphe. In the entry below, one such schema is selected:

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

A vault-rooted `$ref`, which starts with `/`, is resolved by Ekphrasis from the root of the consumer vault, not from the root of the source of its file. Therefore, a vault-rooted `$ref` must not appear in a file of an export closure or in a materialized file. An export closure holds the files reached from the exports and from the owned files mapped by `resources`. For a reference across sources, an absolute `$id` must be used instead. A vault-rooted `$ref` is still admitted in an owned file outside every export closure.

Only regular files and directories are taken from tar archives. A link with a valid member path is omitted, while an invalid member path or a member of another kind still invalidates the archive. Therefore, a selected registry or schema supplied only through a link remains absent and fails validation. A retained ZIP artifact that contains a symbolic link is rejected.

Four repository-relative paths are named in the key `paths`. The folder of the owned schemas and the registry are content of the consumer, so they must be declared in the configuration. The two others hold the state of Kleisis, and are optional, with the defaults below:

```yaml
paths:
  owned_schemas: specs/schemas          # required
  registry: specs/schema-registry.yml   # required
  state: .kleisis
  resources: .kleisis/resources
```

The state folder, set by the key `state`, holds the resource directory by default, the stage of a materialization run, and the journal and backups of a publication while it runs. These contents are written by Kleisis alone. When the key `state` is set without the key `resources`, the resource directory is `<state>/resources`. When the key `resources` is set, the resource directory is the folder named by this key, wherever the state folder lies.

Keep the state folder and the resource directory disjoint from these source and control paths:

- the owned schema directory;
- the generated registry;
- the configuration;
- each declared child checkout.

The resource directory may lie inside the state folder, but must not contain it or equal it: the resource directory is replaced by each publication, and the journal of that publication lies in the state folder.

The owned schema files are recognized by the endings of their names, and their contracts by a root property, the binding. Both can be overridden in the optional key `schemas`. The name endings of the schema files are listed in the key `suffixes`, and the root property that carries the identifier of a contract is named in the key `binding`. A key omitted from the configuration keeps its default value:

```yaml
schemas:
  suffixes: [.schema.yaml, .schema.yml, .schema.json]
  binding: _schema
```

A suffix must open with a dot and hold no path separator. A binding must be a property name of letters, digits, `_` and `-` that starts with a letter or `_`. The convention of a dependency may differ from that of the consumer, so the binding of its contracts can be named in the dependency entry, in the key `binding`. This key defaults to `_schema`.

### Names of schema files

To fix the name of each owned schema file before its suffix, set the optional key `schemas.file_name`, available in formats 2 and 3. Without the key, every name is free. The rule checked by this key, `<unit>.v<N>[.<role>].schema.<ext>`, is stated in the [conventions of Keystone](https://github.com/esther-poniatowski/keystone/blob/main/docs/internals/cli-conventions.md). In this example, the key is set with one exclusion:

```yaml
schemas:
  file_name:
    pattern: "{name}.v{version}"
    exclude:
      - index-types/*
```

- **Contract file.** The name of a contract file is rendered with the key `pattern` from the identifier bound by the file. The placeholder `{name}` stands for the whole name of the contract, its dots included, `{version}` for its major, and `{namespace}` for its namespace. The file whose binding is `ktisma:configuration@2` must therefore be named `configuration.v2.schema.yaml`, and the file of `lab:view.next-act@8` `view.next-act.v8.schema.yaml`, in any folder below the owned schemas.
- **Support file.** A file that binds no contract has a version counter of its own, so its name must follow the pattern with each placeholder read as its grammar, such as `common.v1.schema.yaml`.
- **Role.** Either name may end with one role, a word in lower kebab case after a dot, such as `declaration.v1.base.schema.yaml`. A role of the form `v<N>` would be read as a second version, so it is rejected.
- **Exclusions.** The list `exclude` holds shell-style patterns, matched against the path of a file below the owned schemas, where `*` also matches `/`. An excluded file can have any name. Examples are a retained compatibility file and the schema of an index type, whose file is named by Anagraphe after the last segment of its `$id`.

A pattern must hold `{name}` and `{version}` once each, `{namespace}` at most once, and beside them only letters, digits, `_`, `.` and `-`. Each misnamed file yields one finding `schema/file-name`, and the build stops with status 1. For the schemas of Kleisis itself, the key is set in [its configuration](kleisis.yml).

### Keywords of schemas

A keyword of the form `x-<words>` extends JSON Schema with a meaning given by a tool, such as a widget of a form. Each such keyword has one owner, the tool that reads it. The keyword must be declared once by its owner, with its description, in the key `keywords` of its own configuration:

```yaml
keywords:
  x-kind: renders a field with a widget kind
```

These declarations are written into the generated registry of the owner. The keywords of the dependencies of a consumer are read from their registries, and two rules are checked on each build:

- each keyword must have one declaring source among the configuration and the registries of the dependencies;
- each `x-` keyword used by an owned schema at a position of a schema must be declared by one of these sources.

A key of `properties`, or of another map of schemas, names a property and not a keyword. The value of a keyword that holds no schema, such as `const` or an `x-` keyword, is data, and is not searched. A materialized schema is checked in the repository that owns it.

### Retry of sources

A Git fetch or an artifact download that fails on a transient network error is retried. A failure is transient in three cases:

- the connection to the host or to a proxy cannot open, for example when the name of the host does not resolve or the host refuses the connection;
- the connection breaks before the transfer completes, for example by a reset, a timeout or an unexpected end of a stream of Transport Layer Security (TLS);
- the status 502, 503 or 504 is returned by a server or a proxy.

Every other failure, such as the status 404, an absent commit or a digest mismatch, is definitive and stops the acquisition at the first attempt. After the last attempt, the number of attempts and the detail of the last failure are named in the final error.

The policy of the network operations is set in the section `sources`, for every source of the consumer. To set the section, a configuration must declare `_schema: kleisis:configuration@3`. In format 1 or 2, the key `sources` is an unknown field and stops each command with status 2. Each key of the section is optional, and an absent key takes its default value, shown in this block:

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

All these defaults apply to a configuration of format 1 or 2.

The number of attempts and the waits between them are set in the key `retry`. The wait after the first failed attempt lasts `first_wait_seconds`. Each later wait is the previous wait multiplied by `wait_factor`, so the waits last 2 and then 4 seconds by default. The value of the key `attempts` must be an integer of at least 1, and the value 1 disables the retry. The value of `first_wait_seconds` must be a number of at least 0, and that of `wait_factor` a number of at least 1.

The duration of each attempt is bounded by the key `timeout`, whether or not the attempt is repeated. Each Git fetch is bounded by the key `git_seconds`, and each artifact download by the key `download_seconds`, from the start of the request to the last byte read. Therefore, the network operations of one source last at most `attempts * limit` seconds, besides the waits between them and the name resolution of a download, with `git_seconds` as `limit` for a Git source and `download_seconds` for an artifact source. Each blocking step of a download receives the time left before the deadline:

- the connection to the host, or to the proxy selected by a proxy variable, and its tunnel;
- the TLS handshake;
- the request;
- each read of the status line, the headers and the body.

Name resolution alone has no timeout in the process of Kleisis. It is bounded by the resolver of the system instead. The values of the keys `git_seconds` and `download_seconds` must be numbers of seconds above 0. The local Git commands of an acquisition open no network connection, so they keep a fixed limit of 120 seconds.

When a key under `sources` is unknown, or holds a value of another type, outside its bounds or not finite, such as `.inf`, each command stops with status 2. The key is named in the message. The reasons for retrying only these failures are recorded in the decision [Retry of sources](docs/adr/source-retries.md).

## Commands

Writes are kept separate from checks by three commands:

- To build the complete candidate state without changing the repository, run the validation command `kleisis validate --root .`.
- To replace both generated outputs, run the materialization command `kleisis materialize --root .`. If either write fails, the command attempts to restore both outputs immediately. If they cannot be restored, the journal of the publication is retained in the state folder, so that they can be recovered by a later run.
- To verify both generated outputs, run the check command `kleisis check --root .`. Both outputs are rebuilt in an isolated directory, and the command fails when either generated output differs from its rebuilt version.

Each command works on one root, the consumer repository. The root is named by the option `-r`, `--root`, or else by the environment variable `KLEISIS_ROOT`. Otherwise, the root is the nearest folder, from the current folder upward, that holds the configuration in one of its places, or else the current folder. Therefore, a command can be run from any subfolder of the consumer. A root that is not a folder is a usage error.

A configuration that lies outside its three places must be named by the option `-c`, `--config PATH`. The path is read from the current folder, and must lie below the root, since the outputs of the root are named in the configuration.

The exit status is 0 on success, and 1 when the build, the validation or the check fails. The status is 2 on a usage error, on an absent, unreadable or invalid configuration, and on a SARIF log that cannot be written. Each fault in the structure, the values or the paths of the configuration, its format included, gives status 2. An export without an owned contract, or an absent required child, fails the build with status 1. The version is printed by the option `-v`, `--version`.

With the option `--format sarif` of the commands `validate` and `check`, a SARIF 2.1.0 log is written on standard output, in the findings profile of the gate Elenchos. The build stops at its first failure, so the log holds one result for that failure, or one per item when the failure lists several. After a completed build, the log of the command `check` holds one result per generated output that differs. After a successful run, the log holds no result. The line on standard error and the exit status stay unchanged.

The completeness of the run is also stated in the log. A run stopped at its first failure, or by an operating-system error, is declared in the log as a failed invocation, with the reason for the stop in its notification. An operating-system error yields no result.

To write the log to a file instead of standard output, use the option `-o`, `--output PATH`. This option serves a caller that runs the command without a shell, such as the gate. The missing parent directories are created, and the exit status is 2 when the log cannot be written. The rules are listed, and the choices recorded, in the decision [Findings output](docs/adr/findings-output.md). For example, the log of the command `check` is written to a file as follows:

```console
kleisis check --root . --format sarif --output build/elenchos/kleisis.sarif
```

No URI is fetched by any command. Each command fails, naming the URI and the referring file, in two cases:

- an absolute `$ref` is mapped neither by a file of the referring source nor by a declared dependency;
- one absolute `$ref` is mapped to different bytes by two dependencies.

Each command also fails, naming the dependency or the URI, in these cases:

- a selected resource is mapped to no file by the registry of its dependency, or to a file that declares another `$id`;
- no contract is selected from a dependency, and its registry is a legacy registry of `schema_version: 1`;
- no contract and no resource is selected from a dependency, none of its resources is reached by a reference of the closure, and none of its keywords is used by an owned schema.

Finally, each command fails, naming the file and the reference, when a vault-rooted `$ref` appears in a file of an export closure or in a materialized file.

With these commands, the closure is validated through the resolver of Kleisis. The separate consumer qualification gate must still prove that every exported schema can be loaded by the released Ekphrasis bundle.

## Generated state

Two consumer outputs and one receipt are written by the materialization command. The table shows the default paths of the resources and of the receipt, and the path of the registry declared in the [configuration template](#configuration):

| Output | Version-control status | Function |
| --- | --- | --- |
| `.kleisis/resources/` | ignored | stores exact external schemas and their reference closure across declared dependencies |
| `.kleisis/resources/receipt.yml` | ignored | records each exact source and copied-file digest |
| `specs/schema-registry.yml` | tracked | maps owned, selected external and imported child identifiers, and each absolute `$id`, to local paths |

The state folder `.kleisis/` must be excluded from version control by the consumer. While the materialization command runs, the state folder also holds its stage `stage-<random>/`, and during the publication the journal `transaction.json` and one backup of each output. All three are deleted when the command ends, except after a failed rollback: the journal and the backups are then kept, so that the outputs can be recovered by a later run. A stage left by a crash is deleted by the next materialization, after the recovery of any journal. For the check and validation commands, the stage is in the system temporary folder, and nothing is written in the repository.

Each materialized file is named in the registry by its repository path. Therefore, when a record of format `kleisis:schema-resources@1` without the key `paths.resources` is upgraded, the registry changes at the next materialization, since the materialized files move from `.schema-resources/` to `.kleisis/resources/`. The former directory `.schema-resources/` is then no longer read or written, and can be deleted.

The journal of an earlier release was left at the root, as `.kleisis-transaction.json` or `.schema-closure-transaction.json`, with each backup beside its output. Such a journal is still recovered by the materialization command before the build, including a journal that names the resources at `.schema-resources/`. Publication cannot start while any journal exists, at the current place or a former one.

The first key of the receipt is `_schema: kleisis:receipt@1`. A receipt is never parsed: its bytes are compared with a fresh build by the command `check`. A receipt in another format is therefore reported as drift, until the next run of the command `materialize`.

The first key of the generated registry is `_schema: kleisis:schema-registry@2`. The registry holds three further keys, and a fourth when keywords are declared in the configuration:

- `schemas` maps each contract identifier to its file, including a dependency identifier outside the export set;
- `exports` lists only project-owned identifiers;
- `resources` maps each absolute `$id` string, exactly as written in a schema file, to the repository-relative path of that file;
- `keywords` maps each `x-` keyword declared by the configuration to its description. This key is written only when a keyword is declared in the configuration, so it adds nothing to a registry without keywords.

The key `resources` covers every owned or materialized schema file whose root declares an absolute `$id`, which starts with a URI scheme. One `$id` may be declared by two files only with identical bytes. The registry of a dependency or a child repository cannot be regenerated by the consumer, so two legacy forms are also read there: `schema_version: 1`, without the key `resources`, and `schema_version: 2`, with it. An absent `resources` is read as an empty map. A registry is rejected when `_schema` or `schema_version` holds any other value, when it holds both keys, or when it holds neither. A legacy registry of the consumer itself differs from a fresh build, so it is reported as drift by the command `check` and rewritten by the command `materialize`. The current format is recorded in the decision [Closure across sources](docs/adr/closure-across-sources.md). It is published under an absolute `$id` in the [schema of the registry](specs/schemas/schema-registry.v2.schema.json), and the verdict of a reader on each form is fixed in [its cases](specs/cases/registries.yml).

The identifier of an owned contract must be stated at the root path `properties.<binding>.const`, where `<binding>` is the binding of the configuration, `_schema` by default. The binding must also be named in the root list `required` of the schema. Every contract with both entries must be exported by the configuration. A file with neither entry remains an owned support schema, which can still be the target of a `$ref`. A file with only one entry or an invalid value is rejected by each command.

## Child projects

The exports of a child are imported by its parent from explicitly declared repositories:

```yaml
projects:
  - path: projects/mixture-input-encoding
    registry: specs/schema-registry.yml
    required: true
```

The path of the generated registry of the child must be given in the key `registry`, relative to the child, as declared in the configuration of the child.

Each child registry and dependency closure is treated as immutable input by the three commands. These invalid states are rejected by the parent:

- an absent required child checkout or registry;
- an export absent from the child `schemas` entries;
- an export target outside its child repository;
- an invalid or incomplete child reference closure;
- duplicate exports across repositories;
- a child dependency absent from the parent registry;
- different bytes for one shared contract;
- different bytes for one absolute `$id` in the parent and a child `resources` map.

Each child `resources` entry is imported under the child path, unless its `$id` is already mapped by the parent.

## Public interface

The public interface of Kleisis is formed by two Python modules and one TypeScript package, and the other modules may change in any release:

- The module `kleisis.registry` reads a generated registry: the function `read_registry(path)` returns its `schemas`, `exports`, `resources` and `keywords`, with its layout version, or raises `RegistryError`, with the rule broken named in its findings.
- The module `kleisis.contracts` checks and parses a contract identifier, `<namespace>:<name>@<version>`.
- The package [`@kleisis/registry`](packages/registry/README.md) reads a generated registry in TypeScript, with the verdicts of `kleisis.registry`, and checks a contract identifier.

Both Python modules import PyYAML and the standard library only. To read a registry, another tool should use the module `kleisis.registry`, or run the [cases of the registry](specs/cases/registries.yml) on its own reader. To check a contract identifier, it should use the module `kleisis.contracts` or the [schema of the grammar](specs/schemas/contract-identifier.v1.schema.json) by its `$id`, or run the [cases of the grammar](specs/cases/contract-identifiers.yml) on its own checker.

## Design

Three properties are specified in [Architecture and invariants](docs/architecture.md):

- the permitted dependencies between modules;
- the resolution of each reference `$ref`;
- the safe replacement of both outputs.

The formats and the rules that bind later changes are fixed in the [decision records](docs/adr/_index.md).

## Development

The targeted project gates can be run in the dedicated Conda environment with the following commands:

```console
conda run -n kleisis python -m pytest
conda run -n kleisis ruff check --no-cache .
conda run -n kleisis mypy src tests
```

The SARIF logs are written with the package `elenchos-profile` of Elenchos, and each log is checked by the tests with the same package. That package is pinned at a commit in the file `environment.yml`.

## License

Kleisis is distributed under the [GNU General Public License](LICENSE), release 3 or any subsequent release.
