#!/usr/bin/env python3
"""Summarize opengrep --json output.

ogsum.py RUN.json                 counts per rule, errors, findings
ogsum.py RUN.json --traces        + dataflow trace per finding (needs --dataflow-traces)
ogsum.py BEFORE.json AFTER.json   gone / new findings (key: rule, path, code line; no line numbers)
"""

import json
import sys
from collections import Counter


def load(p):
    with open(p) as f:
        return json.load(f)


def rule(x):
    return x["check_id"].rsplit(".", 1)[-1]


def key(x):
    return (rule(x), x["path"], x["extra"].get("lines", "").strip())


def where(x):
    ctx = x["extra"].get("enclosing_context") or []
    fn = next((c.get("name") for c in reversed(ctx) if c.get("name")), "")
    return f'{x["path"]}:{x["start"]["line"]} [{rule(x)}]' + (f" {fn}" if fn else "")


def walk(nodes, acc):
    # opengrep 2.x trace: list of {kind, location, content, children}
    for n in nodes or []:
        acc.append(n)
        walk(n.get("children"), acc)
    return acc


def summary(d, traces):
    r = d["results"]
    print(f'findings {len(r)}  scanned {len(d.get("paths", {}).get("scanned", []))}  errors {len(d["errors"])}')
    for e in d["errors"]:
        print("  ERR", e.get("path") or "", str(e.get("message", "")).splitlines()[0][:150])
    for k, v in Counter(rule(x) for x in r).most_common():
        print(f"  {v:5} {k}")
    for x in sorted(r, key=lambda x: (x["path"], x["start"]["line"])):
        print(where(x), "|", x["extra"].get("lines", "").strip()[:100])
        if traces:
            ns = walk(x["extra"].get("dataflow_trace"), [])
            files = {n["location"]["path"] for n in ns}
            print("    files", len(files), "|", " > ".join(
                f'{n["kind"]}@{n["location"]["path"].rsplit("/", 1)[-1]}:{n["location"]["start"]["line"]}' for n in ns))


def diff(a, b):
    ka = {key(x): x for x in a["results"]}
    kb = {key(x): x for x in b["results"]}
    for name, ks, src in (("gone", ka.keys() - kb.keys(), ka), ("new", kb.keys() - ka.keys(), kb)):
        print(f"{name} {len(ks)}")
        for k in sorted(ks):
            print("  ", where(src[k]), "|", k[2][:100])
    print(f"both {len(ka.keys() & kb.keys())}")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) == 2:
        diff(load(args[0]), load(args[1]))
    elif len(args) == 1:
        summary(load(args[0]), "--traces" in sys.argv)
    else:
        sys.exit(__doc__)
