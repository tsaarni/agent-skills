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
