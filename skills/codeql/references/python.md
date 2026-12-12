# Python

## Explore

```ql
import python
from ExceptStmt e
where not exists(e.getType())
select e, "bare except"
```

## Taint

API graphs match calls through imports and aliases.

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
