---
name: codeql
description: "Find bugs and trace data flow with CodeQL (Java, Go, Python): run stock suites, write and iterate on custom queries against one database with a warm query server (Python driver for pysess)."
---

# CodeQL

CodeQL turns the source into a database and runs QL queries on it: stock suites for security and quality bugs, or your own queries for project rules (e.g. "secrets never reach a log", "no catch of Exception").

## Rules

- Create the database once per code snapshot and run all queries against it. Recreate it (`q.create()`) only after the code changes.
- Run queries from a `pysess` session with [scripts/codeql_driver.py](./scripts/codeql_driver.py) (see the [pysess skill](../pysess/SKILL.md)). It keeps `codeql execute query-server2` running: an unchanged query reruns in under a second instead of 5 s per CLI call.
- Use `security-and-quality` to find bugs. The default GitHub suite (`code-scanning`) has security queries only.
- Before writing a query, look for a stock one (see [references/queries.md](./references/queries.md)). Read its `.ql`: stock queries are often narrower than their names.
- Never trust zero results from a new query: run its source and sink predicates on their own (`predicate=`), and check it on a planted bad case in a copy of the code.
- Never edit the user's source tree to test a query.
- License: the CodeQL CLI may be used on OSI-licensed open source code only (or with GitHub Advanced Security). Check the repository license before running it.

## Install

```bash
gh extensions install github/gh-codeql
gh codeql version          # first run downloads the CLI (~750 MB) into ~/.local/share/gh/extensions/gh-codeql/dist/
gh codeql set-version latest; gh codeql list-installed; gh codeql cleanup <version>   # upgrade, remove old ones
```

The CLI download has no queries. Query packs are downloaded on first use (`analyze` downloads them, the driver installs `codeql/<lang>-all` for its scratch pack) into `~/.codeql/packages`.
The driver calls the downloaded binary directly (`cqld.find_codeql()`: `$CODEQL`, newest gh-codeql version, `codeql` on `PATH`).

## Session

```bash
pysess new -n cq -c 'pysess.import_file("<skill-dir>/scripts/codeql_driver.py", name="cqld")'
pysess exec cq -t 600 <<'EOF'
q = cqld.CodeQL("/path/to/repo", "java")          # creates the database if missing (20-60 s), starts the servers
alerts = q.analyze()                              # security-and-quality suite -> [Alert file:line [rule] message]
rows = q.run("""
import java
from CatchClause cc
where cc.getVariable().getType().(RefType).hasQualifiedName("java.lang", "Exception")
select cc, "catches Exception"
""")                                              # Rows: tuples, elements shown as 'text @ file:line'
print(rows)                                       # as a table
EOF
```

The driver is imported as module `cqld`; use its names as `cqld.Name` (`cqld.CodeQL`, `cqld.CodeQLError`); `help(cqld.Name)` shows the details. After editing the driver, import it again with `pysess exec cq -c 'pysess.import_file(cqld.__file__, name="cqld")'` (same `name`, or a second module is created) and create the objects again.

- `q.run(text_or_path, predicate=None)`: QL text goes into a scratch pack that depends on `codeql/<lang>-all`, so no `qlpack.yml` is needed. A `.ql` path uses its own pack (run `codeql pack install` in it once). `predicate="isSink"` evaluates one predicate or class of the file alone (quick evaluation).
- `q.analyze(*suites_or_queries)`: like code scanning, returns `Alert`s with `path` (data flow steps) for path queries. Short names `code-scanning`, `security-extended`, `security-and-quality`; also suite files, query files or `codeql/java-queries:<dir>`. Local files are always re-evaluated (`--rerun`): without it, `database analyze` returns the stored results of an earlier version of an edited query.
- `q.create()` after code changes. `q.close()` stops both JVMs; the database stays in `/tmp/codeql-driver/db/`. Open it later with `create=False`.
- Errors raise `cqld.CodeQLError` with CodeQL's message (compilation errors include `file:line,col`).
- Logs: `/tmp/codeql-driver/{create,query-server,cli-server}.log`.

## Costs (8k line Java project)

| Step | Time |
|---|---|
| Create database | 20-35 s (mostly Maven dependency resolution) |
| Unchanged query, warm server | 0.3-0.5 s |
| Edited exploration query (AST only) | 6-12 s |
| Edited taint tracking query | 13-25 s |
| `analyze` security-and-quality (244 queries) | 20 s, 4 s when the database has cached results |

Compilation dominates: any edit recompiles the query with the whole standard library; evaluation is under a second. There is no option to cache the compiled library. So:

- Explore with AST queries (calls, catch clauses, types); add data flow at the end.
- Change one thing per run, and batch questions into one query with several columns or `or` cases.
- Recompiles get faster as the server's JVM warms up; keep the session.

## Query suites

| Suite | Java | Go | Python | Content |
|---|---|---|---|---|
| `code-scanning` | 80 | 36 | 45 | GitHub default, security, high precision |
| `security-extended` | 124 | 37 | 52 | more security, more false positives |
| `security-and-quality` | 244 | 59 | 174 | security + bug and maintainability queries |

Low precision queries (e.g. `java/overly-general-catch`, `java/discarded-exception`) are in no suite; select them by id, see [references/queries.md](./references/queries.md).

To sweep for anything, run every problem query of the pack except documentation and style noise (334 Java queries in 2.27.6) with this suite file, then filter the alerts by path (`a.file.startswith("module/src/main")`) and by rule:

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

Most hits of the extra queries are noise (dead code reached through frameworks or reflection, boxing, parameter assignment); the useful ones are small correctness bugs such as `java/missing-locale-argument` or `java/uncaught-number-format-exception`. Read each flagged line before reporting it.

## Languages

| Language | Database | Notes |
|---|---|---|
| Java | `cqld.CodeQL(src, "java")` | `build-mode none`: no build, dependencies from Maven/Gradle files, all sources incl. `src/test`. Kotlin needs a build: `command="./mvnw -B clean package -DskipTests"` (`clean`, so the compiler really runs). |
| Go | `cqld.CodeQL(src, "go", options={"extract_tests": "true"})` | No `build-mode none`; autobuild runs `go build`. Test files are skipped unless `extract_tests` (17/30 files vs 30/30 in one repo). `extract_vendor_dirs` for `vendor/`. A `go test` build command does not work: the build cache hides compilation ("could not process any of it"). |
| Python | `cqld.CodeQL(src, "python")` | No build or venv needed. `security-and-quality` finds plain bugs: `py/empty-except`, `py/file-not-closed`, `py/unused-import`, `py/mixed-returns`. |

Exclude directories with a code scanning config, `cqld.CodeQL(..., config="cs.yml")`, works with `build-mode none`:

```yaml
paths-ignore:
  - "**/src/test/**"
  - examples
```

Check coverage after `analyze`: `q.coverage` has the "CodeQL scanned X out of Y files" line; few files means extraction broke.

## Gotchas

- The query server locks the database's cache. A separate `codeql database analyze` on it fails with "cache directory is already locked"; the driver's `analyze` releases the lock while it runs. Do not run other CodeQL CLI processes on the same database while the session is open.
- `codeql` is a shell script that starts the JVM: killing the launcher's PID leaves the JVM running. The driver stops the process group; after a crash check `ps -eo pid,args | grep '[c]odeql.jar'`.
- Stock queries skip test code and accept many patterns, e.g. `java/overly-general-catch` reports `catch (Exception e)` only if `e` is never used; `java/discarded-exception` only empty blocks without a comment.
- `q.run()` shows only the end points of a path query. Use `q.analyze("<file>.ql")` for the steps.
- `q.run()` rows are not ordered and may repeat; use `sorted(set(rows))`.
- Several databases can be open in one session (e.g. the real code and a planted copy), each `cqld.CodeQL(...)` with its own servers; close the ones you no longer need.
- A database is a snapshot; results after editing code without `q.create()` refer to the old code.
- In GitHub Actions, CodeQL scans of pull requests for Java, Python (and C#, JS/TS, Ruby) analyze only changed code (incremental), so full-repo findings show up only on the default branch scan.

## References

- [references/queries.md](./references/queries.md): finding stock queries, custom suites, exploration queries, problem and taint tracking templates for Java, Go and Python, debugging a taint query that finds nothing, call graphs for diagrams and invariant checks, an inventory of REST endpoints and their permission checks (JAX-RS, Keycloak extensions), planting a test case.
- [CodeQL docs](https://codeql.github.com/docs/), [CLI manual](https://docs.github.com/en/code-security/codeql-cli/codeql-cli-manual), [QL standard libraries](https://codeql.github.com/codeql-standard-libraries/).
