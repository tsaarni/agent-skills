---
name: opengrep
description: "Find bugs with Opengrep (Semgrep fork, same rule syntax): syntactic rules, missing-check rules, taint across functions and files (free, Semgrep CE can't), rule tests, before/after-fix compare. Go examples."
---

# Opengrep

Semgrep 1.100 fork, rule YAML same. Extra free: `--taint-intrafile` (across functions, one file), `--enable-interfile` (across files).

Reachability, "never read", check in other function (control rule 0): codeql skill.

## Rules

- Each rule gets fixture `X.yaml` + `X.go` with `// ruleid:` / `// ok:` lines, `opengrep test` passes before scan.
- Zero findings proves nothing: missing-check rule ships with control rule (check present) that must hit real code. Control 0 = rule blind (check in other function) -> taint or codeql.
- Known bug: rule must hit pre-fix tree (`git archive <fix>^ | tar -x -C /tmp/pre`), `ogsum.py pre.json post.json` gone = the bug.
- Interfile can lose findings intrafile has: run both, union.
- Check `errors` in every JSON: unparsed file = silent hole.

## Install (macOS, no brew)

```bash
d=$(mktemp -d); gh release download v2.1.0 -R opengrep/opengrep -p opengrep_osx_arm64 -D $d
mv $d/opengrep_osx_arm64 ~/.local/bin/opengrep && chmod 755 ~/.local/bin/opengrep && opengrep --version
```
Signed `.sig`/`.cert` (cosign `verify-blob`, identity regexp `https://github.com/opengrep/opengrep.+`, issuer `https://token.actions.githubusercontent.com`). Binary 175 MB.

## Run

```bash
opengrep scan --config rules/ --include '*.go' --exclude '*_test.go' --json -o out.json .     # rules/ = dir or file
opengrep scan --taint-intrafile ...                                                          # or rule options: {taint_intrafile: true}
opengrep scan --enable-interfile --dataflow-traces ...                                       # rule needs options: {interfile: true}
opengrep scan --output-enclosing-context ...                                                 # function name in results
opengrep scan --baseline-commit <sha> ...                                                    # only new since sha; aborts on unstaged changes
opengrep scan --x-ignore-semgrepignore-files ...                                             # include *_test.go
opengrep test --enable-interfile examples/                                                   # exit 1 on fail, --json
opengrep validate rules/                                                                     # no --config
opengrep show dump-ast go f.go; opengrep show dump-interfile-graph go <root>
python3 scripts/ogsum.py out.json [--traces]; python3 scripts/ogsum.py before.json after.json
python3 scripts/ogjoin.py out.json groups|missing A B|diff A B '$M'|region R '$...BODY' S '$M'   # needs --output-enclosing-context
```

~400k LoC Go: 28 rules 8 s; one taint rule intra 5 s, inter 31 s.

## Stock rule packs

Baseline before own rules; hygiene + sink inventory, not logic bugs. Clone each into its own dir, `--config <pack>/go` (rule dir; fixture `.go` files ignored).

| Pack | Go rules | Good for | License |
|---|---|---|---|
| `semgrep/semgrep-rules` `go/` | 78 | injection sinks, crypto, TLS, file perms, decompression | Semgrep Rules License (internal use, no redistribution) |
| `trailofbits/semgrep-rules` `go/` | 18 | locks, goroutines, races, nil-after-use | AGPL-3.0 |
| `dgryski/semgrep-go` | 43 | Go correctness idioms (err checks, odd compares) | MIT |

`opengrep/opengrep-rules` is archived (2025-11); `p/...` registry configs need network.

- Triage per rule, not per hit: `ogsum.py out.json` counts; read 3 hits of a rule, drop the rule if all noise.
- Example, ~400k LoC Go: 287 / 17 / 120 hits in 13 / 5 / 4 s, 0 security findings. Noise: `use-filepath-join`, `use-of-unsafe-block`, `math-random-used`, `missing-ssl-minversion` (Go default is TLS 1.2), `err-nil-check`. Worth reading: ToB lock rules, `potential-dos-via-decompression-bomb`, `dangerous-exec-command`, `gosql-sqli`.
- Syntactic rules have no project sources: hits = sink list. Feed the sink pattern into an own taint rule with the project's input API as `pattern-sources`.
- Pack rules can fail on newer Go syntax or crash ("Internal matching error"): check `errors`, same as own rules.
- gosec (types, Go-only checks) complements; binary must be built with the Go version of the target, else "package without types".

## Examples (all pass `opengrep test --enable-interfile examples/`)

| File | Shows |
|---|---|
| [mismatch-and-deny](./examples/mismatch-and-deny.yaml) | `if a != x && b != y { return err }` (needs `\|\|`) |
| [respond-without-return](./examples/respond-without-return.yaml) | `pattern-not` same block + `return ...` |
| [login-expiry-unchecked](./examples/login-expiry-unchecked.yaml) | missing check + control rule, `pattern-not-inside` sequence, `metavariable-regex` on func name |
| [secret-compare](./examples/secret-compare.yaml) | name regex on operand, exclude `== ""`, `nil`, `ConstantTimeCompare` |
| [join/load-vs-check](./examples/join/load-vs-check.yaml) | rule pair -> `ogjoin.py missing`: functions loading X without checking it (majority vs outliers) |
| [join/insert-vs-merge](./examples/join/insert-vs-merge.yaml) | region + values -> `ogjoin.py region`: field set on insert, dropped on merge |
| [interfile/request-to-path](./examples/interfile/request-to-path.yaml) | taint across files, typed source, sanitizer, `focus-metavariable` |

## Gotchas

- Quote patterns with `: ` (type patterns): `- pattern: '($R : *http.Request).FormValue(...)'`, else "Invalid YAML".
- Go: `<... $X ...>` not a statement: `if <... $E.Field ...> { ... }`.
- Block `{ ... stmt }` matches stmt nested deeper (inner if) too.
- `metavariable-regex` on `$A` = whole expression text: `subtle.ConstantTimeCompare(...secret...)` matches `(?i).*secret.*`.
- Default ignore skips `*_test.go`; `.gitignore` not read (2.1): untracked dirs scanned.
- `--enable-interfile` alone changes nothing; rule `options: interfile: true` too. Depth 3 default (`--interfile-depth=-1`), warning when cut.
- Interfile test fixture: `X.go` + companions in same dir (`X.helper.go`, `go.mod`); `opengrep test DIR` (rule + `--config` file fails: "config must be a local directory").
- No `--metrics` flag (no telemetry). Trace JSON = tree `[{kind, location, content, children}]`, not Semgrep format.
- Some valid Go files fail to parse (whole file or one line): unscanned, visible only in `errors`.
- Taint into storage/lock keys without sanitizers: most hits hashed/salted -> add `pattern-sanitizers`.
- Taint: big files (several kLoC) silently time out at default -> `--timeout 120`, check `errors`.
- Taint spreads over whole objects: rule `options: {taint_assume_safe_functions: true, taint_assume_safe_indexes: true}`.
- Interfile keeps 1 source per sink: shared sinks lose sources -> `--interfile-dedup-by=source-sink`.
- Interfile fixture needs real imports/types (`context.Context`); fake types = silently no flow.
- Metavar bound in `metavariable-pattern` not seen by `pattern-not*`; outer metavar not seen in v2 `not:` where-clause -> repeat it inside.
- Go: `'{..., Pattern: $P, ...}'` matches elided-type slice elems; elided map entries never match. `$X := <... e ...>` no parse; `switch` pattern needs a `case`.
- No types/consts across files: name regex instead -> ~2x CodeQL noise.
- Beyond one rule: rules per fact (loads, checks, sets field) in one scan -> `ogjoin.py` by function; or stage 1 rule -> script generates rules per hit -> stage 2. Reachability proxy: interfile taint from root func params to call.
