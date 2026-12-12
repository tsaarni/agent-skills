---
name: my-hunt-bugs
description: "Hunt security vulnerabilities in a codebase: from known bugs (GHSA, fix commit) to bug families, variants, fix bypasses and new findings with no CVE behind them. Any language; Opengrep + CodeQL."
disable-model-invocation: true
argument-hint: "[area | known bug (GHSA, CVE, fix commit) | bug family | diff/range] [extra instructions]"
---
# Hunt bugs

Arguments: text after the command. Empty: whole repo, start at step 1. Known bug: start at 2. Diff/range: 1 (scoped), then 5 "recent change".

Goal: new, reproducible findings. Variants of old bugs are the warm-up, not the goal.
Skills: opengrep, codeql, project dev skill (repro), cve-analysis, `my-map-codebase` (surface).

## Rules

- Understand before hunting. A lead without a stated broken invariant is noise.
- Nothing is a bug until it reproduces against a running build with the default or a documented config.
- Bias check: you want to find bugs. Every lead gets a devil's-advocate pass before it is reported.
- "Similar code was vulnerable elsewhere" is not evidence. Verify each instance on its own.
- Zero results prove nothing until a control (rule, query, planted case) shows the tool sees the code.
- Prefer one confirmed finding to ten plausible ones. Report misses and dead ends too.

## Steps

1. **Context** (no hunting yet)
   - Surface: entry points incl. unauthenticated, background jobs, plugin/RPC boundaries, config and file loaders. `my-map-codebase` output if present.
   - Threat model: who is the attacker, what they control, what is trusted (trusted = not a bug). Read the project's security doc first.
   - Assumptions: for each security-relevant function, what it assumes, guarantees, and relies on callers/callees for. Follow the calls: a helper named `checkX` may not check X. Assumptions nobody enforces = best leads.

2. **Seeds: known bugs.** GHSAs/CVEs of the project, its upstream (fork parent), and closest competitors. Per bug, root cause analysis:
   - Fix commit -> root cause -> the invariant it broke, one sentence ("why wrong", not "what it does").
   - Trigger: attacker, input, precondition. Bug class.
   - Fix review: what assumptions does the fix rely on? All paths to the same state covered (siblings, concurrent sessions, other encodings)? Blocklist / normalize-then-compare / null-after-free fixes are bypass candidates.
   - Could one change kill the whole class? If yes, where else is that change missing?

3. **Families**: group invariants; hunt per family, not per CVE. Seed list (add what step 2 finds):
   - sibling skips check: branch, route, method, version, renew vs login, merge vs insert, batch vs single
   - two names, one thing: case, unicode, trailing slash, `..`, joined key, encoding, path vs identity, parser A vs parser B
   - side-door input: decoded blob, header, filename, config/workflow def, plugin or upstream response, DB row written by a lower-privilege actor
   - effect before guard: respond/forward/write before authz or audit, continue after error, partial state on failure
   - intent vs effective config: setting accepted, silently ignored, or default fails open (0, "", nil, empty list = allow all)
   - lifetime and time: state outlives what it protects (revoked, deleted, logged out), TOCTOU, races on shared objects, expiry unchecked
   - sharp edges: attacker-chosen algorithm/type, verify returning ok on malformed input, ignored return value, non-constant-time secret compare
   - resource: unbounded size, count, depth, or recursion reachable unauthenticated

4. **Rule per family**: exact match first: must hit the known bug pre-fix (`git archive <fix>^`) and be gone post-fix. No hit = root cause misunderstood; go back to 2. Then generalize one element at a time, read all matches after each step; stop when over half are noise. Sweep whole repo + related repos.

5. **No-CVE sources** (where new bugs come from):
   - majority vs outliers: 95% do Y, list who doesn't (rule pair X / X+Y, diff).
   - matrix: every entry point x every enforcement point (authn, authz, audit, tenant/namespace, rate limit); a cell missing one = lead.
   - upstream divergence: code removed then rebuilt (stubs, "enterprise", reverts): `git log -S<ident>` for re-adds, diff rebuilt vs original for dropped branches.
   - design inversion vs upstream: where permission state lives, does it die with what it protects. Read docs first: may be by design.
   - recent change: risky by what it touches (auth, crypto, parsing, validation), not by size. `git log -p`/blame on removed checks; removal in or after a "fix"/CVE commit = escalate. Reintroduced old bug?
   - boundary values: 0, empty, negative, max, duplicate keys, absent vs null vs empty, concurrent identical requests.
   - "this makes no sense": odd code, odd docs, odd error. Chase it to the end.

6. **Verify** each lead, in order; stop at the first failure and log why:
   1. Restate: root cause, attacker, privilege needed, trigger, impact. Many leads die here.
   2. Full path source -> sink: upstream validation, middleware, caller constraints, config that makes it unreachable.
   3. Devil's advocate: strongest argument it is not a bug, answered with evidence.
   4. Threat model: opt-in vs default, trusted actor, documented behavior.
   5. Live repro (dev server, test, script) with a negative control (same request, fixed or authorized path, behaves correctly).
   Verdict: `SEC` (repro, crosses a trust boundary) / `BUG` (repro, no security impact) / `LEAD` (unverified) / `OK` (disproved, keep the reason).

## Tools

- Opengrep first: no DB, seconds, any commit/repo/pre-fix tree; shape + taint. Sweep, calibrate on known bug, diff review.
- -> CodeQL: reachability ("unauth entry reaches X?"), missing things (never read; check in another function = Opengrep control rule 0), long cross-file flow, precision (types, consts across files).
- -> back to Opengrep: CodeQL finding generalized to code shape = cheap rule for other repos.
- Shape known -> Opengrep is usually enough; CodeQL when the bug needs types, call graph or "absent".
- Check parse errors and timeouts: unscanned files are silent holes.
- Rule ported with known answers proves expressiveness, not discovery. Blind test: fix commit only, no expected rows.
- Reading > tools for logic bugs: rules find candidates, a human-style read of the full call tree confirms. Give a reader (agent) one bug class and the function with callees ~3 deep, not the whole repo; tell it to report nothing over a guess.

## Bookkeeping

- Log one line per area: `DATE [SEC|BUG|LEAD|OK] (evidence) area - file func: finding. Outcome.` Read the log before starting; resolve LEADs in place.
- Per family: rules tried, hits, noise ratio, failed patterns. Keep good rules as regression checks.
- Team: rules agent -> verify agent rows as `file:line | rule | invariant | why outlier`; verify agent confirms call tree and repro.
- Never file issues or reports; the user writes them. Follow repo AGENTS.md and security policy: reproducer, commit hash, supported version.
