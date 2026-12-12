# Go

Notes: `ReturnStmt.getNumExpr()`/`getAnExpr()` (there is no `getAResult()`); field reads: `Ident.refersTo(Field f)`; `getEnclosingFunction()` is a `FuncDef`, `CallExpr.getTarget()` a `Function` (`.getFuncDecl()` for the `FuncDef`); `DefinedType`, not deprecated `NamedType`; `Expr.getStringValue()` resolves constants. Error-typed: `e.getType().implements(Builtin::error().getType().getUnderlyingType())`; nil: `Builtin::nil().getAReference()`. Coverage gaps vs git: usually `//go:build` tags (windows etc.), ignore.

## Explore

```ql
import go
from CallExpr c
where c.getTarget().hasQualifiedName("fmt", "Println")
select c
```

## Taint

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

## Call graph

Calls in closure (`return http.HandlerFunc(func(...){...})`) have the `FuncLit` as enclosing function: recurse to outer. Static only: interface calls, func values (factories, callbacks) missing -> "not reached" may be gap.

```ql
import go

predicate nestedIn(FuncDef f, FuncDef root) {
  f = root or nestedIn(f.(FuncLit).getEnclosingFunction(), root)
}

predicate step(FuncDef a, FuncDef b) {
  exists(CallExpr c | nestedIn(c.getEnclosingFunction(), a) |
    b = c.getTarget().getFuncDecl() and b.getFile().getRelativePath().matches("internal/%"))
}

from FuncDef entry, string checked
where
  entry.getName().matches("handle%") and
  if exists(FuncDef s | step*(entry, s) and s.getName() = "CheckToken")
  then checked = "checked" else checked = "NOT"
select entry, checked
```

## Error then continue

Status error recorded, execution goes on (adapt `isErrorCall`). Rows = candidates.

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

Variant, zero values returned after error (caller may fail open):

```ql
from ExprStmt s, ReturnStmt r, BlockStmt b, int i
where
  isErrorCallStmt(s) and b.getStmt(i) = s and r = b.getStmt(i + 1) and r.getNumExpr() >= 2 and
  forall(Expr e | e = r.getAnExpr() | e.(Ident).getName() = ["nil", "false"])
select s, r.getEnclosingFunction().getName()
```

## Fields never read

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

Still listed: reflection / whole-struct copy reads, unsupported API versions.

## Construction sites

Same struct built in several places; compare fields set. Struct in `isT`.

```ql
import go

predicate isT(Type t) {
  t.hasQualifiedName("example.com/app/model", "Upstream") or
  t.(PointerType).getBaseType().hasQualifiedName("example.com/app/model", "Upstream")
}

string setField(CompositeLit cl) {
  result = cl.getAnElement().(KeyValueExpr).getKey().(Ident).getName()
  or
  exists(Assignment a, SelectorExpr se, Field f |
    a.getLhs(_) = se and se.getSelector().(Ident).refersTo(f) and
    isT(any(DefinedType t | f.getDeclaringType() = t.getUnderlyingType())) and
    a.getEnclosingFunction() = cl.getEnclosingFunction() and result = "later:" + f.getName())
}

from CompositeLit cl
where isT(cl.getType()) and not cl.getFile().getRelativePath().matches("%_test.go")
select cl.getFile().getRelativePath() + ":" + cl.getLocation().getStartLine(),
  cl.getEnclosingFunction().getName(), concat(string k | k = setField(cl) | k, ",")
```

## Dedup key

Fields read under builder call tree, not under key function's (`[0]`-only slices too). Set `pkg`, `reach`, `root`.

```ql
import go

string pkg() { result = "example.com/app/model" }

Type strip(Type t) {
  if t instanceof PointerType then result = strip(t.(PointerType).getBaseType())
  else if t instanceof SliceType then result = strip(t.(SliceType).getElementType())
  else result = t
}

predicate reach(DefinedType t) {
  t.hasQualifiedName(pkg(), "Upstream")
  or
  exists(DefinedType p, Field f | reach(p) and f.getDeclaringType() = p.getUnderlyingType() |
    t = strip(f.getType()) and t.getPackage().getPath() = pkg())
}

predicate calls(FuncDef a, FuncDef b) {
  exists(CallExpr c | c.getEnclosingFunction() = a and c.getTarget().getFuncDecl() = b)
}

FuncDef root(string which) {
  which = "builder" and result.getName() = "buildUpstream"
  or
  which = "key" and result.getName() = "upstreamKey"
}

predicate readFrom(Field f, string which, SelectorExpr se) {
  se.getSelector().(Ident).refersTo(f) and
  not exists(Assignment a | a.getLhs(_) = se) and
  calls*(root(which), se.getEnclosingFunction())
}

from Field f, DefinedType t, string status, SelectorExpr use
where
  reach(t) and f.getDeclaringType() = t.getUnderlyingType() and
  use = min(SelectorExpr s | readFrom(f, "builder", s) | s order by s.getFile().getRelativePath(), s.getLocation().getStartLine()) and
  (
    not readFrom(f, "key", _) and status = "not in key"
    or
    exists(SelectorExpr s, IndexExpr ix |
      readFrom(f, "key", s) and ix.getBase() = s and ix.getIndex().(IntLit).getValue() = "0") and
    status = "only [0] in key"
  )
select t.getName() + "." + f.getName(), status, use.getFile().getRelativePath() + ":" + use.getLocation().getStartLine()
```

Then: which rows can differ between objects sharing rest of key (globals cannot).
