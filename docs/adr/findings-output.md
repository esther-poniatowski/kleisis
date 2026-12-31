# Findings output

**Status**: Accepted. It implements the Kleisis row of the producer migration of Elenchos.

## Problem

The gate Elenchos reads the failures of each domain tool as a SARIF 2.1.0 log in its findings profile, version 1. It builds the identity of each failure from the tool, the rule, the resource and the locus. Before this decision, the commands `validate` and `check` reported a failure as one line on standard error. That line named neither a rule nor a file in a form that a reader can parse. Moreover, the paths in the line named the staging directory of the run, so the line changed from one run to the next.

## Decision

The decision has six parts: an output option, a catalogue of rules, the subject and the locus of each failure, the choice between the first failure and every failure, the completeness that each run declares, and the objects that the log omits.

### Output option

The commands `validate` and `check` accept `--format sarif`. The command then writes one log on standard output, and keeps the line on standard error and the exit status. The default `--format text` writes the line alone. The command `materialize` refuses `--format sarif`: it writes the outputs instead of checking them, and the profile serves checkers.

The option `--output PATH`, valid with `--format sarif` only, writes the log to `PATH` instead of standard output, and creates the missing parent directories. A relative path resolves against the current directory. The gate of Elenchos runs each check without a shell and reads the log at a declared path, so it cannot redirect standard output. When the log cannot be written, the command reports the failure on standard error and exits with status 2. The gate then reports the check as failed, since status 2 lies outside the statuses `[0, 1]` that a check admits by default.

The log holds one run. Its driver `kleisis` declares the package version and every rule of the catalogue, whether or not the run emits it, as the profile requires. The run declares one invocation. It declares `columnKind` as `unicodeCodePoints` when it holds a result (amended on 2026-12-31). The package `elenchos-profile` writes the log in the canonical form of the profile (amended on 2026-12-31). That form also fixes `isComprehensive` and the bytes of the log. Each result holds its `ruleId`, the level `error`, its message, one physical location relative to `SRCROOT`, and one logical location. The level is always `error`, since every failure of Kleisis stops the command. A successful run yields a log with an empty `results` list.

### Rules

Each kind of failure has one stable `ruleId` of the form `<area>/<kind>`. The catalogue lives in `src/kleisis/findings.py`, together with the description of each rule. The table fixes the subject and the locus of each rule:

| Rule | Subject | Locus | Discriminator |
| --- | --- | --- | --- |
| `record/unreadable` | the record | empty | — |
| `record/invalid` | the record | the pointer of the field | — |
| `record/path-overlap` | the record | `/paths/resources` or `/paths/registry` | the overlapped path |
| `path/escape` | the file declaring the path | the pointer of the declaration | the dependency or the project, when listed |
| `path/absent` | the file declaring the path | the pointer of the declaration | the project, when listed |
| `source/unavailable` | the record | `/dependencies` | the dependency |
| `registry/invalid` | the registry | the pointer of the field, or empty | — |
| `schema/unreadable` | the schema file | empty | — |
| `schema/link` | the link or non-regular file | empty | — |
| `schema/file-name` | the misnamed schema file | `/properties/_schema/const` for a contract, empty for a support schema | — |
| `contract/binding` | the schema file | `/properties/_schema`, its `const`, or `/required` | — |
| `contract/binding-mismatch` | the selected schema | `/properties/_schema/const` | — |
| `contract/duplicate` | the later owned schema, the owned schema shadowing a dependency, or the record or child registry that lists the identifier | `/properties/_schema/const`, `/dependencies` or `/schemas/<id>` | the identifier, under `/dependencies` |
| `contract/unexported` | the owned schema | `/properties/_schema/const` | — |
| `contract/unowned-export` | the record | `/exports` | the identifier |
| `contract/unprovided` | the record | `/dependencies` | the identifier |
| `resource/unprovided` | the record | `/dependencies` | the URI |
| `dependency/no-resources`, `dependency/unused` | the record | `/dependencies` | the dependency |
| `reference/unmapped`, `reference/conflicting-bytes`, `reference/leaves-source`, `reference/vault-rooted`, `reference/target-absent`, `reference/unresolved`, `reference/chain-too-long` | the file holding the `$ref` | `link:<$ref as written>` | — |
| `reference/identifier-mismatch` | the mapped file | `/$id` | the URI |
| `resources/conflicting-bytes` | the later file declaring the `$id` | `/$id` | — |
| `child/missing-dependency` | the child registry | `/schemas/<id>` | — |
| `child/shared-bytes` | the child copy of the contract | empty | — |
| `drift/resources` | the resource directory, as a folder | empty | — |
| `drift/registry` | the generated registry | empty | — |

An entrypoint that designates no regular file is reported with `reference/target-absent` against the entrypoint itself, with the empty locus.

### Subject and locus

The resource of a result is `path:<path>`, relative to the root of the consumer repository. Messages name files and folders by the same repository-relative paths as resources (amended on 2026-12-31). The service maps each file with a repository location to that root (amended on 2026-12-31):

- a file of the candidate repository keeps its repository path;
- a file of a dependency source is reported at the path where the closure materializes it, `<resources>/<dependency>/<path>`. This holds even when the failure prevents the materialization, so the identity does not depend on the progress of the run;
- a file of a child project keeps its path below the child checkout.

When a reference leaves its source, the message names the referring file and quotes the `$ref` as written (amended on 2026-12-31). For a temporary file with no repository location, the message names the failed operation and the dependency when known (amended on 2026-12-31). When only an external filename is available, the message identifies it as a file outside the repository (amended on 2026-12-31).

The service formats path fields with the same mapping as subjects and supplies the mapped name to the YAML parser for its marks (amended on 2026-12-31). A Git failure names the dependency and the failed command when known, with the recognized cause or the exit status. The original Git diagnostic remains in the exception cause (amended on 2026-12-31).

A `$ref` is named by the locus `link:<$ref as written>`, the typed locus of the profile for a link target. The locus of a key path is a JSON Pointer. An entry of a list keyed by an identifier, such as a dependency, an export or a selected contract, is named by the pointer of the list and a discriminator holding the identifier. Therefore, reordering the list keeps each identity. A structural error of the record keeps the pointer with the index that the parser reports. Each check builds that pointer from the keys and the positions that lead to the field, and never from a printed field path, as [Loci from key paths](loci-from-key-paths.md) states.

Kleisis does not track lines in the files it reads. No result holds a region, and each physical location denotes the whole file or folder.

### First failure or every failure

The build stops at the first failure, and the log reports that failure. A failure listing several items, such as several unowned exports, yields one result per item. The command `check` compares the resource directory and the registry independently, so it yields one result for each output that differs.

### Completeness of a run

The profile calls a run *complete* when the producer evaluated every rule on every target. Each run of Kleisis falls in one of three cases:

| Case | Invocation | Notification of level `error` | `results` |
| --- | --- | --- | --- |
| complete: `validate` built every output, or `check` compared every output, whether or not one differs | `executionSuccessful: true` | none | every finding, possibly none |
| partial: the build stopped at its first failure | `executionSuccessful: false` | `the build stopped at its first failure (<rules>); later stages were not evaluated` | the findings of that failure |
| failed: an operating-system operation raised an error | `executionSuccessful: false` | `filesystem operation failed: <error>` | empty |

The command `check` raises its drift error only after comparing both outputs, so a drift ends a complete run. Every other failure of `validate` or `check` ends a partial run. The gate reads either incomplete form as an incomplete check, reported by its own rule `check/incomplete`.

A failed run of Kleisis always holds `results`, possibly empty. The profile omits `results` only when the analysis never began, and the analysis of Kleisis begins with the command: its first action reads the record, and a record that cannot be read is the finding `record/unreadable` of a partial run. An operating-system error therefore stops a begun analysis, whose run holds every result detected before the stop. Under the first-failure rule, that set is empty.

### Omitted objects

The log holds no `suppressions`, no `fingerprints` and no `baselineState`. The profile reserves the first two for the gate, and excludes the third from version 1. A result holds `partialFingerprints["discriminator/v1"]` only for the rules whose locus can be shared by two distinct failures, as the table states.

## Options weighed

### Crash of the command

The criterion is the definition of a result: a defect that the analysis detected in a file of the consumer, with an identity that a baseline may tolerate.

| Option | Benefit | Limitation | Verdict |
| --- | --- | --- | --- |
| the notification of a failed run, with an empty `results` | follows the profile, which reports a crashed producer that can still write its log as a failed run; the gate reports the check through `check/incomplete`, which no suppression tolerates | the crash keeps no identity of its own; the notification and the line on standard error carry its message | selected |
| the result `filesystem/failed`, located at the record, in a partial run | the crash keeps a rule identifier | the error is no defect of the record, so its subject is a placeholder. All crashes would share one identity, so one suppression would tolerate every later crash | rejected |

The rejected option would win if an operating-system error designated a file of the consumer. The error may name a temporary file, so the notification identifies the operation that failed (amended on 2026-12-31). A failure to read the record already yields `record/unreadable`.

### Invocation of a complete run

The profile admits a complete run that omits `invocations`, or one that holds a successful invocation. Kleisis writes the successful invocation. Every run then holds exactly one invocation, so a reader learns the completeness of a run from one flag rather than from the absence of a property. The omission would save one line of the log and nothing else.

### First failure or every failure

The options are compared on four criteria:

- each result denotes a defect, not the consequence of another failure;
- one run reports as many defects as possible;
- the text output, the log and the exit status describe the same failures;
- the reported set is deterministic for given inputs.

| Option | Benefit | Limitation | Verdict |
| --- | --- | --- | --- |
| the first failure of the build, and each drifted output of `check` | each result is a defect; the log and the text line report one failure | a run reveals one build failure; a later failure appears once the first is repaired | selected |
| every independent failure, each stage continuing past its failed units | one run reveals the failures of a whole stage | each stage consumes the outputs of the previous one, so a skipped unit produces consequential failures: an unreadable owned contract yields an unowned export, and an unavailable dependency yields unmapped references. Avoiding them requires a rule tracking which failure causes which | rejected |

The rejected option would win if a baseline tolerated Kleisis findings, since a tolerated first failure then hides the failures behind it. Every failure of Kleisis blocks the closure, so the gate should not tolerate one.

### Locus of a reference

| Option | Benefit | Limitation | Verdict |
| --- | --- | --- | --- |
| `link:<$ref as written>` | stable under any restructuring of the schema; a typed locus of the profile | two equal `$ref` strings in one file share the locus, but they denote the same failure | selected |
| the JSON Pointer of the `$ref` keyword | separates two occurrences | changes whenever a property above the reference moves, and the resolver tracks no pointer | rejected |

### Path of a dependency file

| Option | Benefit | Limitation | Verdict |
| --- | --- | --- | --- |
| the path of materialization below the resource directory | names the dependency and the file; equals the path of the drift results | the file is absent from the repository while the build fails | selected |
| the record, with the dependency as locus | the physical location exists | loses the file, which the message alone would name | rejected |

## Consequences

- A new kind of failure takes a new rule in `src/kleisis/findings.py`. Renaming a rule changes the identity of its results, so it requires a rename map in the gate.
- The tests of `tests/test_sarif.py` check each log that `check` and `validate` write, with the package `elenchos-profile` of Elenchos at a pinned commit (amended on 2026-12-31). The function `violations` checks the log against the profile, and `identities` states the identity of each result. The tests keep no rule of the profile and no copy of its test vectors, since Elenchos tests both.
- Every failing run of `validate`, and every failing run of `check` other than a drift, is incomplete. The gate therefore reports it twice: through its findings, and through `check/incomplete`.
- The rule `filesystem/failed` no longer exists, so a suppression naming it can no longer match a result.
- The profile reserves `suppressions` for the gate, so the log omits it, although the migration brief asked for an empty list on each result.
