# Writing CodeQL queries

All templates compiled and ran with CodeQL 2.27.6. Pass the text to `q.run(...)`, or save it as a `.ql` file.

## Find existing queries first

Stock queries live in `~/.codeql/packages/codeql/<lang>-queries/<version>/`. Each `.ql` has metadata (`@id`, `@precision`, `@tags`) and a `.qhelp` file next to it. Read the `.ql` to see what it really matches: zero results can mean the query is narrower than its name.

```bash
grep -rl "@tags.*exceptions\|@id java/.*catch" ~/.codeql/packages/codeql/java-queries/*/   # by tag or id
codeql resolve queries codeql/java-queries:codeql-suites/java-security-and-quality.qls       # queries of a suite
```

Low precision queries are in no suite. Select them by id in a suite file and pass the file to `q.analyze(...)`:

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

## Exploring the code (no data flow)

Exploration queries compile in about half the time of data flow queries. Select the elements; the driver shows each as `text @ file:line`.

```ql
import java
from CatchClause cc
where cc.getVariable().getType().(RefType).hasQualifiedName("java.lang", ["Exception", "RuntimeException", "Throwable"])
select cc, cc.getVariable().getType().toString()
```

```ql
import java
from MethodCall mc
where mc.getMethod().hasQualifiedName("org.jboss.logging", "Logger", _)
select mc, mc.getMethod().getName()
```

```ql
import go
from CallExpr c
where c.getTarget().hasQualifiedName("fmt", "Println")
select c
```

```ql
import python
from ExceptStmt e
where not exists(e.getType())
select e, "bare except"
```

To get a library class's predicates, read its `.qll` under `~/.codeql/packages/codeql/<lang>-all/<version>/`, e.g. `semmle/code/java/Statement.qll` for `CatchClause`.

## Problem query (for analyze and SARIF)

`q.run()` needs no metadata. `q.analyze()` needs at least `@kind`, `@id`, `@problem.severity`:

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

## Taint tracking (path query)

Check the source and sink predicates on their own before the full query:
`q.run(text, predicate="isSource")` and `predicate="isSink"` list the matched nodes. If either is empty, the flow query returns nothing whatever the flow is.

`q.run()` returns only the end points of a path; `q.analyze(path_to_ql)` returns `Alert.path` with every step.

Java:

```ql
/**
 * @name Secret flows to log or exception message
 * @kind path-problem
 * @problem.severity error
 * @id local/secret-to-log
 */
import java
import semmle.code.java.dataflow.TaintTracking
import Flow::PathGraph

module Config implements DataFlow::ConfigSig {
  predicate isSource(DataFlow::Node n) {
    // Replace with the project's secret-returning methods, e.g. a secrets client or a decrypt method.
    exists(MethodCall mc | mc = n.asExpr() |
      mc.getMethod().getDeclaringType().hasName("SecretStore") and
      mc.getMethod().getName() in ["getSecret", "decrypt"]
    )
    or
    n.asExpr().(MethodCall).getMethod().hasQualifiedName("java.lang", "System", "getenv")
  }

  predicate isSink(DataFlow::Node n) {
    exists(MethodCall mc | n.asExpr() = mc.getAnArgument() |
      mc.getMethod().getDeclaringType().getASupertype*().hasQualifiedName("org.slf4j", "Logger")
      or
      mc.getMethod().getDeclaringType().getASupertype*().hasQualifiedName("org.jboss.logging", "Logger")
      or
      mc.getMethod().getDeclaringType().getASupertype*().hasQualifiedName("java.util.logging", "Logger")
    )
    or
    // Exception messages; getASupertype* also matches library exception classes.
    exists(ClassInstanceExpr c | n.asExpr() = c.getAnArgument() |
      c.getConstructedType().getASupertype*().hasQualifiedName("java.lang", "Throwable")
    )
  }
}

module Flow = TaintTracking::Global<Config>;

from Flow::PathNode src, Flow::PathNode sink
where Flow::flowPath(src, sink)
select sink.getNode(), src, sink, "Secret from $@ reaches a log or exception message.", src.getNode(), "source"
```

Go:

```ql
/**
 * @name Environment value reaches log output
 * @kind path-problem
 * @problem.severity warning
 * @id local/env-to-log
 */
import go
import Flow::PathGraph

module Config implements DataFlow::ConfigSig {
  predicate isSource(DataFlow::Node n) {
    n.(DataFlow::CallNode).getTarget().hasQualifiedName("os", "Getenv")
  }

  predicate isSink(DataFlow::Node n) {
    exists(DataFlow::CallNode c |
      c.getTarget().hasQualifiedName(["log", "fmt"], _) and n = c.getAnArgument()
    )
  }
}

module Flow = TaintTracking::Global<Config>;

from Flow::PathNode src, Flow::PathNode sink
where Flow::flowPath(src, sink)
select sink.getNode(), src, sink, "Value from $@ is logged.", src.getNode(), "environment"
```

Python (API graphs match calls through imports and aliases):

```ql
/**
 * @name Environment value reaches log output
 * @kind path-problem
 * @problem.severity warning
 * @id local/env-to-log
 */
import python
import semmle.python.dataflow.new.DataFlow
import semmle.python.dataflow.new.TaintTracking
import semmle.python.ApiGraphs
import Flow::PathGraph

module Config implements DataFlow::ConfigSig {
  predicate isSource(DataFlow::Node n) {
    n = API::moduleImport("os").getMember("environ").getMember("get").getACall()
    or
    n = API::moduleImport("os").getMember("getenv").getACall()
  }

  predicate isSink(DataFlow::Node n) {
    exists(API::CallNode c |
      c = API::moduleImport("logging").getMember(["debug", "info", "warning", "error", "exception"]).getACall()
      or
      c = API::moduleImport("logging").getMember("getLogger").getReturn().getMember(_).getACall()
      or
      c = API::builtin("print").getACall()
    |
      n = c.getArg(_)
    )
  }
}

module Flow = TaintTracking::Global<Config>;

from Flow::PathNode src, Flow::PathNode sink
where Flow::flowPath(src, sink)
select sink.getNode(), src, sink, "Value from $@ is logged.", src.getNode(), "environment"
```

Add `predicate isBarrier(DataFlow::Node n) { ... }` to the config to stop flow at sanitizers (e.g. a hashing or masking call).

## When a taint query finds nothing

Taint is lost silently where CodeQL has no model of a library method, and a sink can fail to match because of a type check. Find out where it stops before concluding there is no flow:

1. Count sources and sinks: `q.run(text, predicate="isSource")`, `predicate="isSink"`.
2. List every node the taint reaches, with a copy of the config whose sink is any node:

```ql
module Any implements DataFlow::ConfigSig {
  predicate isSource = Config::isSource/1;
  predicate isSink(DataFlow::Node n) { any() }
  predicate isAdditionalFlowStep = Config::isAdditionalFlowStep/2;   // if Config has one
}
module AnyFlow = TaintTracking::Global<Any>;

from DataFlow::Node n
where AnyFlow::flowTo(n) and n.getLocation().getFile().getRelativePath().matches("%src/main/%")
select n, n.getLocation().getFile().getBaseName(), n.getLocation().getStartLine()
```

The last reached node in the code shows where the flow ends. Typical causes and fixes:

- An unmodelled library call (an encoder or a codec of a framework): add an `isAdditionalFlowStep`, e.g. argument to result of static library methods:

```ql
predicate isAdditionalFlowStep(DataFlow::Node a, DataFlow::Node b) {
  exists(MethodCall mc | b.asExpr() = mc and a.asExpr() = mc.getAnArgument() |
    mc.getMethod().isStatic() and not mc.getMethod().fromSource()
  )
}
```

- A value passed through a `Function` parameter or out of a map's `computeIfAbsent` lambda: add steps from the `apply` argument to its result, and from the lambda's result to the `computeIfAbsent` call.
- A type test on a library type: `getASourceSupertype*()` climbs source types only. Use `getASupertype*()` to match subclasses of library types (e.g. a framework exception class extending `Throwable`).

## Call graphs (diagrams and invariant checks)

The call graph answers "what can this entry point reach", e.g. which public methods end in a network call, or which code may run inside a lock. A lambda body is a separate callable: the stock call graph does not connect the method that creates a lambda to its body when the lambda is passed to library code (`computeIfAbsent`, a client's `call(...)`, streams). Add that edge yourself, and decide whether a lambda runs now or later: e.g. treat `Supplier`s that are stored or returned as deferred and leave them out.

```ql
import java

class M extends Callable {
  M() { this.fromSource() and this.getFile().getRelativePath().matches("%src/main/%") }
}

predicate edge(M a, M b) {
  exists(Call c | c.getEnclosingCallable() = a |
    b = c.getCallee().getSourceDeclaration() or b.(Method).overridesOrInstantiates*(c.getCallee())
  )
  or
  exists(LambdaExpr l | l.getEnclosingCallable() = a and b = l.asMethod())
  or
  exists(MemberRefExpr r | r.getEnclosingCallable() = a and b = r.getReferencedCallable())
}

predicate entry(M m) { m.getDeclaringType().hasName("MyService") and m.isPublic() }
predicate target(M m) { m.getDeclaringType().hasName("HttpGateway") }

/** Only methods on some path from an entry to a target. */
predicate onPath(M m) {
  exists(M e, M t | entry(e) and target(t) and (e = m or edge+(e, m)) and (m = t or edge+(m, t)))
}

string name(M m) {
  if exists(LambdaExpr l | l.asMethod() = m)
  then exists(LambdaExpr l | l.asMethod() = m |
      result = l.getEnclosingCallable().getName() + " lambda@" + m.getLocation().getStartLine())
  else result = m.getDeclaringType().getName() + "." + m.getName()
}

from M a, M b
where edge(a, b) and onPath(a) and onPath(b)
select name(a), name(b)
```

The rows are the edges: draw them as a diagram, or print them as Mermaid / Graphviz (`a --> b`). Pruning with `onPath` keeps the graph small. For an invariant ("entry points never reach X"), select `entry(e) and target(t) and edge+(e, t)` and expect no rows; then plant a violation to check that the query sees it.

## Inventory: REST endpoints and their permission checks (JAX-RS, Keycloak extensions)

An inventory query extracts facts as a table. This one lists JAX-RS endpoints with their HTTP method, full path and the permission checks the handler calls, directly or through helpers in the source. The JAX-RS part works for any JAX-RS application. The mount point is Keycloak specific: a realm admin REST extension (`AdminRealmResourceProviderFactory`) is served under `/admin/realms/{realm}/<factory getId()>`; replace `mount` (or drop it) for other frameworks.

```ql
import java

/** Value of a JAX-RS annotation, "" for one without a value (e.g. @GET). */
string ann(Annotatable a, string name) {
  exists(Annotation an |
    an = a.getAnAnnotation() and
    an.getType().getName() = name and
    an.getType().getPackage().getName() in ["jakarta.ws.rs", "javax.ws.rs"]
  |
    if exists(an.getStringValue("value")) then result = an.getStringValue("value") else result = ""
  )
}

bindingset[name]
string opt(Annotatable a, string name) { result = ann(a, name) or not exists(ann(a, name)) and result = "" }

predicate httpMethod(Method m, string verb) {
  verb in ["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"] and exists(ann(m, verb))
}

predicate calls(Callable a, Callable b) {
  exists(Call c | c.getEnclosingCallable() = a and b = c.getCallee().getSourceDeclaration())
}

/** Permission checks called by the handler or by source methods it calls. Adjust the names to the framework. */
string check(Method m) {
  exists(Callable c, Method chk |
    (c = m or calls+(m, c) and c.fromSource()) and
    calls(c, chk) and
    not chk.getDeclaringType().getPackage().getName().matches("java.%") and
    chk.getName().regexpMatch("require.*|is(Admin|Manage|View).*|canManage.*|has(Realm)?Role")
  |
    result = chk.getName()
  )
}

/** Keycloak: the extension's mount point is the constant returned by getId() of a factory in the same package. */
string mount(RefType t) {
  exists(Method g, ReturnStmt r, Field f |
    g.getName() = "getId" and
    g.getDeclaringType().getPackage() = t.getPackage() and
    g.getDeclaringType().getName().matches("%ProviderFactory") and
    r.getEnclosingCallable() = g and
    r.getExpr() = f.getAnAccess()
  |
    result = "/admin/realms/{realm}/" + f.getInitializer().(CompileTimeConstantExpr).getStringValue()
  )
}

from Method m, string verb, string path
where
  m.fromSource() and
  m.getFile().getRelativePath().matches("%src/main/%") and
  httpMethod(m, verb) and
  path =
    (mount(m.getDeclaringType()) + "/" + opt(m.getDeclaringType(), "Path") + "/" + opt(m, "Path"))
        .regexpReplaceAll("/+", "/")
        .regexpReplaceAll("/$", "")
select verb, path, m.getDeclaringType().getName() + "." + m.getName(),
  concat(string c | c = check(m) | c, ", "), m.getFile().getRelativePath() + ":" + m.getLocation().getStartLine()
```

An endpoint with an empty check column calls nothing that matches the name pattern; read its code before reporting it as unprotected (it may check in a way the pattern does not cover, such as testing roles and throwing `ForbiddenException` itself). Sub-resource locators (`@Path` without an HTTP method) are not followed.

## Check that a query works

Zero results on real code do not prove the absence of the problem. Plant a known-bad case in a copy of the code (never in the user's tree), create a database from the copy and run the query. In a multi-module build, copy only the modules involved and remove the others from the root build file, so the database is created faster:

```python
import shutil
shutil.copytree("/path/to/repo", "/tmp/plant", ignore=shutil.ignore_patterns("target", ".git"))
# edit a file under /tmp/plant to add the bad pattern
t = cqld.CodeQL("/tmp/plant", "java")
t.analyze("/path/to/query.ql")     # expect the planted alert, with its path
t.close()
```
