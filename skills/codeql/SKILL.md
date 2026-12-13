---
name: codeql
description: "Find bugs and trace data flow with CodeQL (Java, Go, Python): run stock suites, write and iterate on custom queries against one database with a warm query server (Python driver for pysess)."
---

# CodeQL

## Rules

- Run queries from a `pysess` session with [scripts/codeql_driver.py](./scripts/codeql_driver.py) (warm query server). Create the database once per code snapshot.
- Look for a stock query first ([suites.md](./references/suites.md)); read its `.ql`, often narrower than name.
- Stock taint queries know only modelled sources (net/http etc.). Project with own request API (framework, RPC, plugin SDK): add a model pack first ([suites.md](./references/suites.md#model-packs)), else the suites are blind to most input.
- Never trust zero results: run source/sink predicates alone (`predicate=`), plant a bad case in a copy (never the user's tree). "Missing check" query: select both outcomes (checked / NOT); known-good rows prove the check is seen.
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
- Kept queries: pack dir, `qlpack.yml` (`name: local/x`, `dependencies: {codeql/<lang>-all: "*"}`), `gh codeql pack install` once; helpers `lib/X.qll` -> `import lib.X`. Same speed as text. Explore as text, move to pack when kept.
- `q.analyze(*suites_or_queries)`: `Alert`s with `path` steps for path queries. Default `security-and-quality`; also `code-scanning`, `security-extended`, suite/query files, `codeql/java-queries:<dir>`.
- `q.create()` after code changes; `q.close()`; reopen with `create=False`. Databases and logs: `<tempdir>/codeql-driver/` (`/tmp` on Linux, `$TMPDIR` on macOS); query packs: `~/.codeql/packages/`.
- Errors: `cqld.CodeQLError` with CodeQL's message.
- An edited query recompiles in 6-25 s, an unchanged one runs in <1 s: batch questions into one query.

## Long steps

Create (minutes), `analyze`, slow `run`: `pysess.bg`, then `pysess wait` as a background shell command (exit = notice). The session stays free.

```bash
pysess exec cq -c 'pre = pysess.bg(cqld.CodeQL, "/tmp/pre", "go"); None'
# [pysess: cq | bg#1 started: CodeQL('/tmp/pre', 'go')]
pysess wait cq -t 3000          # background shell
# [pysess: cq | bg#1 done (221.4s): CodeQL('/tmp/pre', 'go') -> <CodeQL pre-go-1d20cf30>]
pysess exec cq -c 'pre = pre.result(); None'
```

| | same db | other db |
|---|---|---|
| `run` + `run` | in turn | parallel |
| `run` + `analyze`/`create` | `run` waits | parallel |
| `create` + `create` | - | parallel; split cores: `threads=` |

## Databases

```python
q = cqld.CodeQL(src, "java")                                   # build-mode none; Kotlin: command="./mvnw -B clean package -DskipTests"
q = cqld.CodeQL(src, "go", options={"extract_tests": "true"})  # tests skipped without it; `go test` as command fails
q = cqld.CodeQL(src, "python")
q = cqld.CodeQL(src, "go", config="cs.yml")                    # paths-ignore; for Go excludes non-Go files only
q.run("import go\nfrom File f select f.getRelativePath()")     # coverage: compare with git ls-files
t = cqld.CodeQL("/tmp/plant", "java")                         # planted bad case: copytree repo, edit, expect alert
```

Same db twice: `CodeQLError` "already open". A build that did not finish is rebuilt.

## Known bug before / after fix

```bash
mkdir /tmp/pre && git -C repo archive <fix>^ | tar -x -C /tmp/pre   # copy, not worktree: autobuild edits the tree
```
```python
c = cqld.compare(pre.run(Q), q.run(Q))   # rows equal without :line
c.gone   # must hold the known bug; c.new, c.both
```

## Gotchas

- The query server locks the database: no other CodeQL CLI on it while the session is open.
- Go autobuild changes the source tree: `go mod tidy -e` in every module (go.mod/go.sum), and `make` if there is a Makefile. Build a copy when that matters.
- Killing the `codeql` launcher leaves the JVM; after a crash: `ps -eo pid,args | grep '[c]odeql.jar'`.
- A slow query keeps running in the server after `pysess cancel` or a `run()` timeout and can fill the disk with cache (tens of GB in the database dir). Stop it with `q.close()`, then `gh codeql database cleanup --cache-cleanup=brutal <db>`. Pass `timeout=` to exploratory runs, watch `du -sh <db>`.
- Stock queries skip test code.
- `q.run()` on a path query gives end points only; `q.analyze("<file>.ql")` for steps. Rows are unordered with repeats: `sorted(set(rows))`.
- `analyze` reuses stored results per query: after changing model packs or threat models pass `extra=["--rerun", ...]`, else identical alerts in seconds.
- One alert per sink with 4 paths (`--max-paths`): a shared sink (helper called from many places) shows a few sources only. List callers of the helper with an own query or grep.

## Patterns

Library source: `~/.codeql/packages/codeql/<lang>-all/<version>/`. Examples per language, same headings:

| Pattern | Finds | |
|---|---|---|
| Explore | AST facts, no data flow | [java](./references/java.md#explore) [go](./references/go.md#explore) [python](./references/python.md#explore) |
| Taint | source → sink path | [java](./references/java.md#taint) [go](./references/go.md#taint) [python](./references/python.md#taint) |
| Empty taint | where taint stops | [java](./references/java.md#empty-taint) |
| Call graph | entry reaches X, diagrams | [java](./references/java.md#call-graph) [go](./references/go.md#call-graph) |
| Endpoint inventory | endpoints + permission checks | [java](./references/java.md#endpoint-inventory) |
| Error then continue | error recorded, code goes on / returns zero values | [go](./references/go.md#error-then-continue) |
| Fields never read | setting silently ignored | [go](./references/go.md#fields-never-read) |
| Construction sites | field set on one path, missing on sibling | [go](./references/go.md#construction-sites) |
| Dedup key | builder uses field, merge key ignores it | [go](./references/go.md#dedup-key) |

Suites, low precision queries, sweep, problem metadata: [suites.md](./references/suites.md).
