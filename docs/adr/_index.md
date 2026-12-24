# Decisions

These records fix the formats and the rules that bind later changes of the tool.

- [Closure across sources](closure-across-sources.md): fixes the registry format version 2 and the resolution of an absolute `$ref` through declared dependencies
- [Findings output](findings-output.md): fixes the SARIF log of the validation and check commands, its rules and the identity of each failure
- [Loci from key paths](loci-from-key-paths.md): fixes how a defect of the configuration receives its locus and its label, without parsing a field path
- [Names of schema files](schema-file-names.md): fixes the optional check of the names of the owned schema files against the version of their contract
- [Retry of sources](source-retries.md): fixes which failures of an acquisition Kleisis retries, and the bound that the configuration sets
