# Suites and stock queries

Stock queries: `~/.codeql/packages/codeql/<lang>-queries/<version>/`.

```bash
grep -rl "@tags.*exceptions\|@id java/.*catch" ~/.codeql/packages/codeql/java-queries/*/   # by tag or id
gh codeql resolve queries codeql/<lang>-queries:codeql-suites/<lang>-security-and-quality.qls   # queries of a suite (java, go, python)
```

Low precision queries by id, for `q.analyze("suite.qls")`:

```yaml
- import: codeql-suites/java-security-and-quality.qls
  from: codeql/java-queries
- queries: .
  from: codeql/java-queries
- include:
    id:
      - java/overly-general-catch
      - java/discarded-exception
```

Or include by tag: `- include: {tags contain: exceptions}`.

Sweep all problem queries except doc/style noise, then filter alerts by path and rule:

```yaml
- queries: .
  from: codeql/java-queries
- include:
    kind: [problem, path-problem]
- exclude:
    query path: [/^experimental\/.*/, /^utils\/.*/, /^Metrics\/.*/]   # utils/: model generator debug output
- exclude:
    tags contain: [documentation, readability]
```

## Beyond the default suites

| What | Reference for `q.analyze(...)` | Notes |
|---|---|---|
| Experimental security | `codeql/<lang>-queries:codeql-suites/<lang>-security-experimental.qls` | not in security-extended. Go: 19 queries (decompression bomb, timing, SSRF, condition bypass, DSN/LDAP injection, hard-coded keys, integer overflow) |
| GitHub Security Lab | `githubsecuritylab/codeql-<lang>-queries` | audit suites (all sinks, no source needed), debugging queries for sources/sinks/partial paths; MIT |
| Trail of Bits | `trailofbits/go-queries` (also `cpp-queries`) | few, specific (TLS min version, file perms, trim misuse, unhashed signature input); AGPL |

Community packs: unmeasured cost. `trailofbits/go-queries` (4 queries) did not finish in 30 min on ~400k LoC Go and added 1.6 GB cache: run one query at a time (`q.analyze("<pack dir>/<query>.ql")`) in `pysess.bg`, kill the CLI `java` if it runs away.

`extra=["--threat-model", "local"]`: adds env, file, CLI args, stdin as sources (default: remote only). For CLIs, agents, config loaders.

## Model packs

Sources, sinks, summaries as data; applies to every stock query, no QL. Pack dir:

```yaml
# qlpack.yml
name: local/<project>-models
version: 0.0.1
library: true
extensionTargets:
  codeql/go-all: "*"          # keep "*": unsatisfied range silently drops the pack
dataExtensions:
  - "*.model.yml"
```
```yaml
# framework.model.yml  -  package, type, subtypes, name, signature, ext, output, kind, provenance
extensions:
  - addsTo: {pack: codeql/go-all, extensible: sourceModel}
    data:
      - ["example.com/app/api", "Params", true, "Get", "", "", "ReturnValue", "remote", "manual"]
      - ["example.com/app/api", "Params", true, "Lookup", "", "", "ReturnValue[0]", "remote", "manual"]
      - ["example.com/app/api", "Request", true, "Body", "", "", "", "remote", "manual"]   # field: empty output
```
```python
q.analyze("security-extended", EXPERIMENTAL,
          extra=["--rerun", "--additional-packs=/dir/above/pack", "--model-packs=local/<project>-models"])
```

- Also `sinkModel` (kinds: `path-injection`, `command-injection`, `sql-injection`, `request-forgery`, `log-injection`, ...) and `summaryModel` (taint through a helper the analysis loses). Row formats: `~/.codeql/packages/codeql/<lang>-all/*/ext/*.model.*`.
- Control: alert counts must change with the pack. Example, ~400k LoC Go, 9 source rows: 483 -> 699 alerts; `go/ssrf`, `go/request-forgery`, `go/command-injection`, `go/timing-attack` fire only with it. No change = pack not applied (name, `extensionTargets`, missing `--rerun`) or wrong package path (module `/v2` suffix).
- `q.run()` ignores model packs: for own queries put the same sources in a `.qll` (`RemoteFlowSource::Range`).
- Expect noise classes to grow too (`log-injection`, `user-controlled-bypass`): filter by rule id, triage the new rule ids first.

## Problem query metadata

`q.analyze()` needs `@kind`, `@id`, `@problem.severity`; `q.run()` none.

```ql
/**
 * @name Exception rethrown without its cause
 * @kind problem
 * @problem.severity warning
 * @id local/lost-exception-cause
 */
import java

from CatchClause cc, ThrowStmt ts, ClassInstanceExpr cie
where
  ts.getEnclosingStmt*() = cc.getBlock() and
  cie = ts.getExpr() and
  not exists(cc.getVariable().getAnAccess())
select ts, "New exception thrown without the caught exception as cause."
```
