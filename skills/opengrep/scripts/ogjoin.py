#!/usr/bin/env python3
"""Join opengrep results of several rules by enclosing function (scan with --output-enclosing-context).

ogjoin.py RUN.json groups [RULE...]                 per function: hit count per rule (majority overview)
ogjoin.py RUN.json missing A B                      functions with A but no B (outliers), with A:B ratio
ogjoin.py RUN.json diff A B '$M'                    per function: values of $M in A, not in B
ogjoin.py RUN.json region R '$...BODY' S '$M'       per R match: values of $M (rule S) inside $...BODY, not after it

RULE = rule id (last dotted part). --file groups by file instead of function.
"""

import json
import sys
from collections import defaultdict


def rule(x):
    return x["check_id"].rsplit(".", 1)[-1]


def group(x, by_file):
    if by_file:
        return x["path"]
    ctx = x["extra"].get("enclosing_context") or []
    names = [c.get("name") for c in ctx if c.get("name")]
    return f'{x["path"]} {names[-1] if names else "<top>"}'


def mv(x, name):
    m = x["extra"].get("metavars", {}).get(name)
    return m and m.get("abstract_content")


def line(x):
    return x["start"]["line"]


def main(argv):
    by_file = "--file" in argv
    args = [a for a in argv if a != "--file"]
    if len(args) < 2:
        sys.exit(__doc__)
    with open(args[0]) as f:
        res = json.load(f)["results"]
    cmd, rest = args[1], args[2:]
    hits = defaultdict(lambda: defaultdict(list))  # group -> rule -> results
    for x in res:
        hits[group(x, by_file)][rule(x)].append(x)

    if cmd == "groups":
        rules = rest or sorted({rule(x) for x in res})
        print("\t".join(rules) + "\tgroup")
        for g in sorted(hits):
            print("\t".join(str(len(hits[g][r])) for r in rules) + f"\t{g}")

    elif cmd == "missing":
        a, b = rest
        with_a = [g for g in hits if hits[g][a]]
        out = sorted(g for g in with_a if not hits[g][b])
        print(f"{a}: {len(with_a)} groups, {len(with_a) - len(out)} also {b}, {len(out)} missing {b}")
        for g in out:
            print(f"  {g}:{line(hits[g][a][0])}")

    elif cmd == "diff":
        a, b, m = rest
        for g in sorted(hits):
            va = {mv(x, m) for x in hits[g][a]}
            vb = {mv(x, m) for x in hits[g][b]}
            if va - vb and hits[g][b]:
                print(f"{g}:{line(hits[g][a][0])} | only {a}: {sorted(va - vb)} | {b} has {len(vb)}")

    elif cmd == "region":
        r, body, s, m = rest
        for g in sorted(hits):
            vals = [(line(x), mv(x, m)) for x in hits[g][s]]
            for x in hits[g][r]:
                bm = x["extra"].get("metavars", {}).get(body)
                if not bm:
                    continue
                lo, hi = bm["start"]["line"], bm["end"]["line"]
                inside = {v for ln, v in vals if lo <= ln <= hi}
                after = {v for ln, v in vals if ln > hi}
                if inside - after and after:
                    print(f"{g}:{line(x)} | only inside: {sorted(inside - after)} | after has {len(after)}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
