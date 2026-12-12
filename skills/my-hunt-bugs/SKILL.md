---
name: my-hunt-bugs
description: "Hunt security bugs in a codebase: from known bugs to bug families to new findings with no CVE behind them. Opengrep + CodeQL."
disable-model-invocation: true
argument-hint: "[area | known bug (GHSA, fix commit) | bug family] [extra instructions]"
---
# Hunt bugs

Arguments: text after the command. Empty: whole repo, start at step 1.

Goal: new findings, not only variants of old ones. Skills: opengrep, codeql, project dev skill (repro), cve-analysis.

## Steps

1. **Surface**: entry points incl. unauthenticated, trust boundaries, threat model (what is trusted = not a bug). `my-map-codebase` output if present.
2. **Known bugs**: GHSAs of project + upstream (fork parent, closest competitor). Fix commit -> root cause -> the rule it broke, one sentence.
3. **Families**: group rules; hunt per family, not per CVE. Seen so far:
   - sibling skips check (branch, route, renew vs login, merge vs insert)
   - two names, one thing (case, trailing slash, joined key, path vs identity)
   - side-door input (decoded blob, header, workflow/def, plugin response)
   - effect before guard (respond/forward before audit/authz, continue after error)
   - intent vs effective config (setting accepted, silently ignored)
4. **Rule per family**: must hit known bug pre-fix (`git archive <fix>^`), gone post-fix. Then sweep whole repo + related repos.
5. **No-CVE sources** (where new bugs come from):
   - majority vs outliers: 95% do Y, list who doesn't (rule pair X / X+Y, diff).
   - matrix: every entry point x every enforcement point (authz, audit, tenant); entry missing one = lead.
   - upstream divergence: code removed then rebuilt (stubs, "enterprise", reverts): `git log -S<ident>` re-adds, diff rebuilt vs original for dropped branches.
   - design inversion vs upstream: where permission state lives, does it die with what it protects. Read docs first: may be by design.
6. **Triage**: threat model, opt-in vs default. Every lead -> live repro before calling it a bug.

## Tools

- Opengrep first: no DB, seconds, any commit/repo/pre-fix tree; shape + taint. Sweep, calibrate on known bug, diff review.
- -> CodeQL: reachability ("unauth entry reaches X?"), missing things (never read, check in other function = Opengrep control rule 0), long cross-file flow, precision (types, consts across files).
- -> back to Opengrep: CodeQL finding generalized to code shape = cheap rule for other repos.
- Measured (~400k LoC Go, 14 CodeQL queries ported): all known bugs hit pre-fix; 3 equal, rest noisier or multi-stage + join. Shape known -> Opengrep enough.
- Zero rows prove nothing: control rule (check present) must hit real code.
- Check parse errors and timeouts: unscanned files are silent holes.
- Porting a rule with known answers proves expressiveness, not discovery. Blind test: fix commit only, no expected rows.

## Bookkeeping

- Log one line per area: `DATE [SEC|BUG|LEAD|OK] (evidence) area - file func: finding. Outcome.` Check log before starting; resolve LEADs in place.
- Team: rules agent -> CodeQL agent rows as `file:line | rule | why outlier`; CodeQL agent confirms call tree.
- Never file issues or reports; user writes them. Follow repo AGENTS.md.
