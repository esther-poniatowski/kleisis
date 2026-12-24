# Names of schema files

**Status**: Accepted on 2026-12-24. It implements the check that the rule on the names of schema files, stated in the [conventions of Keystone](https://github.com/esther-poniatowski/keystone/blob/main/docs/internals/cli-conventions.md), assigns to Kleisis.

## Problem

Kleisis rejects two files that declare one `$id`, or one shared contract, with different bytes. A schema file that keeps its name, and therefore its `$id`, while its content changes across commits thus fails every closure that meets two commits of its tool. The conventions of Keystone therefore name each schema file that binds a contract after the major of that contract, `<unit>.v<N>[.<role>].schema.<ext>`, and give each support file that such a file reaches a counter of its own. A published numbered file is never rewritten; a new major adds a file.

No tool checked these names. Kleisis already reads the binding of every owned schema, so it holds the facts that the check compares: the name of the file and the identifier of its contract. The check must stay optional, since a consumer of Kleisis may follow another convention, and the published format `kleisis:configuration@1` cannot receive a new key, since the rule forbids rewriting its file.

## Decision

The decision has five parts: a new format of the configuration, the form of the key, the names that a contract and a support file must bear, the exempt files, and the finding.

### Format 2 of the configuration

The key belongs to the format `kleisis:configuration@2`, published in the new file `specs/schemas/configuration.v2.schema.json`. Format 2 holds every key of format 1, and adds `schemas.file_name`. Kleisis reads both formats. A configuration of format 1 is read as before, and the key `file_name` under `schemas` is an unknown field there. A message that asks for a format names format 2, and names format 1 as the former format, until format 3 replaces this rule, as [Retry of sources](source-retries.md) states.

### Form of the key

```yaml
schemas:
  file_name:
    pattern: "{name}.v{version}"
    exclude:
      - index-types/*
```

The key `pattern` is required, and `exclude` is optional. A pattern holds `{name}` and `{version}` once each, `{namespace}` at most once, and beside them only letters, digits, `_`, `.` and `-`. Without the key `file_name`, the check does not run.

### Names of contract and support files

The name of a file, before the longest of the configured suffixes that ends it, is compared with the pattern:

- **Contract file.** A file that binds a contract must bear the name that the pattern renders from that contract: `{name}` renders the whole name, dots included, `{version}` the major and `{namespace}` the namespace.
- **Support file.** A file that binds no contract must bear a name that the pattern admits when each placeholder is read as its grammar: words for the namespace and the name, a positive integer for the version.
- **Role.** Either name may end with one role, a word in lower kebab case after a dot. A role of the form `v<N>` is rejected, since it would read as a second version.

The folder of a file below the owned schemas is free.

### Exempt files

Each entry of `exclude` is a shell-style pattern matched, with `fnmatch`, against the path of a file below the owned schemas, where `*` also matches `/`. An entry may not open with `/` or hold a segment `..`. An excluded file keeps any name: the rule exempts the schema of an index type, which Anagraphe names after the last segment of its `$id`, and a retained compatibility file.

### Finding

Each misnamed file yields one finding of the rule `schema/file-name`. Its subject is the file. Its locus is the pointer of the binding, `/properties/<binding>/const`, for a contract file, since the identifier fixes the name, and empty for a support file. The check runs after the discovery of the owned contracts and before the comparison with the exports, and the build stops with status 1 after it reports every misnamed file.

Kleisis sets the key on its own configuration, with the pattern `{name}.v{version}` and no exclusion, so that `kleisis check` enforces on its schemas the rule that Kleisis checks for its consumers.

## Options weighed

The options are compared on four criteria:

- configurability: a consumer with another convention states it, or leaves the names free;
- extensibility: a later setting of the check finds a place beside the pattern;
- separation of concerns: the configuration of a repository states its exemptions, and a schema file states its contract only;
- robustness: the check reads one name per contract and admits no second reading of a version.

### Place of the key

| Option | Benefit | Limitation | Verdict |
| --- | --- | --- | --- |
| a new format 2, in a new file | the published file of format 1 keeps its bytes and its `$id`; an older Kleisis stops on a configuration of format 2 with a message that names its format | each consumer that sets the key raises its configuration to format 2 | selected |
| the key added to format 1 | no consumer changes its `_schema` | rewrites a published numbered file, which the rule forbids; an older Kleisis rejects the key as an unknown field without naming the format | rejected |

### Form of the key

| Option | Benefit | Limitation | Verdict |
| --- | --- | --- | --- |
| a mapping with `pattern` and `exclude` | the pattern and the exemptions of one check stay under one key; a later setting adds a key of the mapping | two lines for the common case | selected |
| a string, `file_name: "{name}.v{version}"` | one line | the exemptions need a second key beside it, or a later change of the value type | rejected |
| a boolean that switches the rule of Keystone on | no pattern to write | fixes one convention in Kleisis, which serves consumers outside the workspace | rejected |

The string would win if no repository needed an exemption. Ekthesis and Synedrion hold index types below their owned schemas, so two repositories need one.

### Dotted names

| Option | Benefit | Limitation | Verdict |
| --- | --- | --- | --- |
| `{name}` renders the whole name, dots included | one reading of the name; the file name alone states the contract | the views of Gnomon, such as `gnomon:view.next-act@8` in `views/next-act`, would take the name `view.next-act.v8` | selected |
| the last word of the name in the file, the earlier words as folders | matches the folders of Gnomon | ties the check to a folder layout, and the folder `views` of Gnomon differs from the word `view` | rejected |

The second option would win if the conventions of Keystone mapped the words of a dotted name to folders. The conventions leave that mapping open, so Kleisis reads the name whole until they fix it.

### Support files

| Option | Benefit | Limitation | Verdict |
| --- | --- | --- | --- |
| every owned support file follows the pattern with free placeholders | one pattern serves both kinds of file; no closure is needed | also checks a support file that no contract reaches, which `exclude` must exempt | selected |
| only the support files that a contract reaches | follows the scope of the rule exactly | the check depends on the closure, which runs later and stops at its first failure | rejected |
| no check of support files | no false finding | an unnumbered shared support file, the third coupling that the rule removes, goes unseen | rejected |

### Exemptions

| Option | Benefit | Limitation | Verdict |
| --- | --- | --- | --- |
| shell-style patterns in the configuration | one entry exempts a folder of index types; the configuration owns the policy of its repository | `*` crossing `/` differs from a shell | selected |
| a marker keyword in each exempt schema | the exemption travels with the file | adds a keyword to published schemas, which must then change bytes, for a policy of one repository | rejected |

## Consequences

- A consumer that sets `schemas.file_name` writes `_schema: kleisis:configuration@2`. A consumer of format 1 needs no edit.
- The rule `schema/file-name` joins the catalogue of `src/kleisis/findings.py` and the table of [Findings output](findings-output.md#rules).
- The check reads names only. Whether a published numbered file keeps its bytes across commits, which the rule also requires, has no check yet.
- A change of the conventions of Keystone on dotted names, on roles or on the separator changes the pattern that a consumer writes, or the reading of `{name}`, under a new decision.
