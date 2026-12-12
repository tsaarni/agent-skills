---
name: codeql
description: "Find bugs and trace data flow with CodeQL (Java, Go, Python): run stock suites, write and iterate on custom queries against one database with a warm query server (Python driver for pysess)."
---

# CodeQL

## Rules

- Run queries from a `pysess` session with [scripts/codeql_driver.py](./scripts/codeql_driver.py) (warm query server). Create the database once per code snapshot.
- Look for a stock query first ([suites.md](./references/suites.md)); read its `.ql`, often narrower than name.
- Never trust zero results: run source/sink predicates alone (`predicate=`), plant a bad case in a copy (never the user's tree).
- Bug class hunt: turn the rule each known bug breaks into a structural query (often no data flow needed) that must find the known bugs; "setting never read" needs a query for missing reads. Confirm rows with a live test.

## Install

```bash
# downloads ~950 MB to ~/.local/share/gh/extensions/gh-codeql/dist/
runagent run -n codeql-install -- sh -c 'gh extensions install github/gh-codeql && gh codeql version'
runagent wait codeql-install; runagent logs codeql-install --last 3
```

## Session

```bash
pysess new -n cq -c 'pysess.import_file("<skill-dir>/scripts/codeql_driver.py", name="cqld")'
pysess exec cq -t 600 <<'EOF'
q = cqld.CodeQL("/path/to/repo", "java")          # creates the database if missing, starts the servers
alerts = q.analyze()                              # security-and-quality -> [Alert file:line [rule] message]
rows = q.run("""
import java
from CatchClause cc
where cc.getVariable().getType().(RefType).hasQualifiedName("java.lang", "Exception")
select cc, "catches Exception"
""")                                              # Rows: tuples, elements shown as 'text @ file:line'
print(rows)
EOF
```

`help(cqld.CodeQL)` for details. After editing the driver: `pysess exec cq -c 'pysess.import_file(cqld.__file__, name="cqld")'` and create the objects again.

- `q.run(text_or_path, predicate=None)`: text needs no pack; `.ql` path needs own pack, else "could not resolve module": `q.run(open(p).read())`. `predicate="isSink"`: one predicate.
- `q.analyze(*suites_or_queries)`: `Alert`s with `path` steps for path queries. Default `security-and-quality`; also `code-scanning`, `security-extended`, suite/query files, `codeql/java-queries:<dir>`.
- `q.create()` after code changes; `q.close()`; reopen with `create=False`. Databases and logs: `<tempdir>/codeql-driver/` (`/tmp` on Linux, `$TMPDIR` on macOS); query packs: `~/.codeql/packages/`.
- Errors: `cqld.CodeQLError` with CodeQL's message.
- An edited query recompiles in 6-25 s, an unchanged one runs in <1 s: batch questions into one query.

## Long steps

Create (minutes), `analyze` (1+ min): bg, wait in background shell (exit = notify). No poll loop.

```bash
pysess exec cq -c 'fut = pysess.bg(cqld.CodeQL, src, "go"); None'   # or pysess.bg(q.analyze, ...)
pysess exec cq -c 'cqld.status(src, "go")'   # 'extracting 612/~951 files, 3m10s' + extractor warnings
pysess exec cq -t 3000 -c 'q = fut.result()'   # run_in_background
```

- `status()` reads db dir only: build started elsewhere ok. Old db shows "finished" until create wipes it. File count Go, Java only.
- `analyze`/`create` take db from query server: `q.run()` waits. Run during analyze: second db (`db=`).

## Databases

```python
q = cqld.CodeQL(src, "java")                                   # build-mode none; Kotlin: command="./mvnw -B clean package -DskipTests"
q = cqld.CodeQL(src, "go", options={"extract_tests": "true"})  # tests skipped without it; `go test` as command fails
q = cqld.CodeQL(src, "python")
q = cqld.CodeQL(src, "go", config="cs.yml")                    # paths-ignore; for Go excludes non-Go files only
q.run("import go\nfrom File f select f.getRelativePath()")     # coverage: compare with git ls-files
t = cqld.CodeQL("/tmp/plant", "java")                         # planted bad case: copytree repo, edit, expect alert
```

## Gotchas

- The query server locks the database: no other CodeQL CLI on it while the session is open.
- Go autobuild changes the source tree: `go mod tidy -e` in every module (go.mod/go.sum), and `make` if there is a Makefile. Build a copy when that matters.
- Killing the `codeql` launcher leaves the JVM; after a crash: `ps -eo pid,args | grep '[c]odeql.jar'`.
- Stock queries skip test code.
- `q.run()` on a path query gives end points only; `q.analyze("<file>.ql")` for steps. Rows are unordered with repeats: `sorted(set(rows))`.

## Patterns

Library source: `~/.codeql/packages/codeql/<lang>-all/<version>/`. Examples per language, same headings:

| Pattern | Finds | |
|---|---|---|
| Explore | AST facts, no data flow | [java](./references/java.md#explore) [go](./references/go.md#explore) [python](./references/python.md#explore) |
| Taint | source → sink path | [java](./references/java.md#taint) [go](./references/go.md#taint) [python](./references/python.md#taint) |
| Empty taint | where taint stops | [java](./references/java.md#empty-taint) |
| Call graph | entry reaches X, diagrams | [java](./references/java.md#call-graph) |
| Endpoint inventory | endpoints + permission checks | [java](./references/java.md#endpoint-inventory) |
| Error then continue | error recorded, code goes on / returns zero values | [go](./references/go.md#error-then-continue) |
| Fields never read | setting silently ignored | [go](./references/go.md#fields-never-read) |
| Construction sites | field set on one path, missing on sibling | [go](./references/go.md#construction-sites) |
| Dedup key | builder uses field, merge key ignores it | [go](./references/go.md#dedup-key) |

Suites, low precision queries, sweep, problem metadata: [suites.md](./references/suites.md).
