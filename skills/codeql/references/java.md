# Java

## Explore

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

## Taint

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

## Empty taint

All nodes taint reaches (last one = where it stops):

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

Causes: unmodelled library call → `isAdditionalFlowStep`:

```ql
predicate isAdditionalFlowStep(DataFlow::Node a, DataFlow::Node b) {
  exists(MethodCall mc | b.asExpr() = mc and a.asExpr() = mc.getAnArgument() |
    mc.getMethod().isStatic() and not mc.getMethod().fromSource()
  )
}
```

- `Function.apply` / `computeIfAbsent` lambda: add steps arg→result, lambda result→call.
- `getASourceSupertype*()` source types only; `getASupertype*()` for library types.

## Call graph

Lambda passed to library code (`computeIfAbsent`, streams) not connected: add edge; skip deferred (stored/returned `Supplier`).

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

Rows = edges (Mermaid `a --> b`). Invariant "entry never reaches X": `entry(e) and target(t) and edge+(e, t)`, expect none.

## Endpoint inventory

JAX-RS endpoints, method, path, permission checks called. `mount` = Keycloak (`AdminRealmResourceProviderFactory`), drop otherwise.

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

Empty check column: read code (may throw `ForbiddenException`). Sub-resource locators not followed.
