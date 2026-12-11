# Writing CodeQL queries

## Find existing queries first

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

## Exploring the code (no data flow)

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

Library predicates: `~/.codeql/packages/codeql/<lang>-all/<version>/`, e.g. `semmle/code/java/Statement.qll`.

Go: `ReturnStmt.getNumExpr()`/`getAnExpr()` (there is no `getAResult()`); field reads: `Ident.refersTo(Field f)`.

## Problem query (for analyze and SARIF)

`q.analyze()` needs `@kind`, `@id`, `@problem.severity` (`q.run()` none):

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

Check `q.run(text, predicate="isSource")` / `"isSink"` first. `q.analyze(path_to_ql)` gives `Alert.path` steps.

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

## When a taint query finds nothing

Find where taint stops:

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

Typical causes:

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

The stock call graph does not connect a method to a lambda it passes to library code (`computeIfAbsent`, streams, client `call(...)`); add that edge, and leave out deferred lambdas (stored or returned `Supplier`s).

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

Rows are edges (Mermaid `a --> b`). Invariant "entry never reaches X": select `entry(e) and target(t) and edge+(e, t)`, expect no rows.

## Invariant: nothing runs after an error is recorded

Error recorded into a status object, then execution continues (Go; adapt `isErrorCall`):

```ql
import go

predicate isErrorCall(CallExpr c) {
  c.getTarget().getName() = ["AddError", "AddErrorf"]
  or
  c.getTarget().getName() = "AddCondition" and
  c.getAnArgument().(SelectorExpr).getSelector().getName() = "ConditionFalse"
}

predicate isErrorCallStmt(Stmt n) { isErrorCall(n.(ExprStmt).getExpr()) }

/** For else-if chains, the outermost if statement. */
IfStmt outerIf(IfStmt ifs) {
  if exists(IfStmt p | p.getElse() = ifs)
  then result = outerIf(any(IfStmt p | p.getElse() = ifs))
  else result = ifs
}

/** The statement that runs after s when s falls through, out of if/else and switch-case blocks. */
Stmt fallsThroughTo(Stmt s) {
  exists(BlockStmt b, int i | b.getStmt(i) = s |
    result = b.getStmt(i + 1)
    or
    not exists(b.getStmt(i + 1)) and
    exists(IfStmt ifs | ifs.getThen() = b or ifs.getElse() = b |
      result = fallsThroughTo(outerIf(ifs)))
  )
  or
  exists(CaseClause cc, int i | cc.getStmt(i) = s |
    result = cc.getStmt(i + 1)
    or
    not exists(cc.getStmt(i + 1)) and
    exists(SwitchStmt sw | cc = sw.getBody().getAStmt() | result = fallsThroughTo(sw))
  )
}

from ExprStmt s, CallExpr c, string next
where
  c = s.getExpr() and isErrorCall(c) and
  s.getFile().getRelativePath().matches("internal/%") and
  (
    exists(Stmt n | n = fallsThroughTo(s) |
      not n instanceof ReturnStmt and not n instanceof BranchStmt and not isErrorCallStmt(n) and
      next = n.toString() + " @" + n.getLocation().getStartLine())
    or
    not exists(fallsThroughTo(s)) and next = "<end of function or loop body>"
  )
select s.getFile().getRelativePath(), s.getLocation().getStartLine(), c.getTarget().getName(), next
```

Rows are candidates to read, not bugs.

Variant, zero values returned right after the error (caller may take them as "not configured" and fail open):

```ql
from ExprStmt s, ReturnStmt r, BlockStmt b, int i
where
  isErrorCallStmt(s) and b.getStmt(i) = s and r = b.getStmt(i + 1) and r.getNumExpr() >= 2 and
  forall(Expr e | e = r.getAnExpr() | e.(Ident).getName() = ["nil", "false"])
select s, r.getEnclosingFunction().getName()
```

## Inventory: API fields never read (Go)

User-facing fields with no read site (silently ignored settings):

```ql
import go

predicate apiField(Field f, string pkg, string tname, string fname) {
  f.hasQualifiedName(pkg, tname, fname) and
  f.getPackage().getPath() = pkg and   // drop fields promoted from embedded ObjectMeta etc.
  pkg.matches(["sigs.k8s.io/gateway-api/apis/v1%", "example.com/project/apis/%"]) and
  not tname.matches(["%Status%", "%List"]) and
  not fname = ["TypeMeta", "ObjectMeta", "ListMeta", "Status", "Conditions"]
}

predicate readSite(Ident id) {
  exists(string p | p = id.getFile().getRelativePath() |
    p.regexpMatch("(internal|cmd|pkg)/.*") and
    not p.matches(["%zz_generated%", "%_test.go"])
  ) and
  not exists(KeyValueExpr kv | kv.getKey() = id)   // composite literal keys write, not read
}

from Field f, string pkg, string tname, string fname
where apiField(f, pkg, tname, fname) and not exists(Ident id | id.refersTo(f) and readSite(id))
select pkg.regexpReplaceAll("^.*/apis/", ""), tname, fname
```

Still listed: fields read only via reflection or whole-struct copy, fields of unsupported API versions.

## Inventory: REST endpoints and their permission checks (JAX-RS, Keycloak extensions)

Endpoints with HTTP method, full path and permission checks called (directly or via helpers). `mount` is Keycloak specific (`AdminRealmResourceProviderFactory` → `/admin/realms/{realm}/<getId()>`); drop it for other frameworks.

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

Empty check column: read the code (may throw `ForbiddenException` itself). Sub-resource locators are not followed.

## Check that a query works

Known bugs of the class are must-find cases. Plant a bad case in a copy (multi-module: copy only the modules involved):

```python
import shutil
shutil.copytree("/path/to/repo", "/tmp/plant", ignore=shutil.ignore_patterns("target", ".git"))
# edit a file under /tmp/plant to add the bad pattern
t = cqld.CodeQL("/tmp/plant", "java")
t.analyze("/path/to/query.ql")     # expect the planted alert, with its path
t.close()
```
