---
name: my-hunt-bugs
description: "Hunt security vulnerabilities in a codebase: from known bugs (GHSA, fix commit) to bug families, variants, fix bypasses and new findings with no CVE behind them. Any language; Opengrep + CodeQL."
disable-model-invocation: true
argument-hint: "[area | known bug (GHSA, CVE, fix commit) | bug family | diff/range] [extra instructions]"
---
# Hunt bugs

Goal: new, reproducible findings that cross a trust boundary. Variants of old bugs are the warm-up.
Arguments: text after the command; they pick the pass and scope (Workflow). Review record exists: Session first.
Skills: memory (ledger), opengrep, codeql, project dev skill (repro), cve-analysis, `my-map-codebase` (surface).

## Terms

- Invariant: a rule the system must always keep ("a revoked session is rejected on every endpoint"). A bug breaks one.
- Trust boundary: the line between actors with different rights (anonymous / member / org admin / operator). A security finding crosses one.
- Lead: a suspicion not yet checked. Finding: a lead confirmed by a repro. Verdict: the outcome written for a lead.
- Ceiling: the worst realistic impact if the lead is true. Kill step: the cheapest check that can disprove it (docs lookup, grep for the guard, one request).
- Negative control: the same request on the correct path, showing the difference.
- Variant: the same mistake in another place. Family: bugs that break the same kind of invariant.
- Ledger: the bookkeeping of the review: queue (open leads), log (verdicts), findings.

## Principles

- Depth follows the ceiling: rate it first, then work.
- Verify each instance on its own; similar code elsewhere is a reason to look, the repro is the proof.
- A tool result counts after a control (rule, query, planted case) shows the tool sees the code.
- "Trusted" has a scope: an org admin, a project owner, an integration or plugin author are trusted inside their scope. An effect outside it (another org, the whole server, another user's credentials) crosses a boundary.
- Write each verdict when it is reached, as one line, in the log.

## Workflow

Five passes, wide before deep. The request picks the pass and scope; the ledger holds every item's status, so any pass can start in any session.

| Pass | Do | Result | Status |
|---|---|---|---|
| 1 Survey | map entry points, trust boundaries, threat model | areas in the record | |
| 2 Collect | gather suspicions; write each down, keep moving | queue lines | `lead`: waiting for its turn |
| 3 Triage | rate the ceiling, run the kill step | `OK`, `BUG`, `DROP` line, or the lead stays | `lead` |
| 4 Prove | reproduce with a negative control | `SEC` log line, finding directory | `proven`: severity is a first estimate, deeper work owed |
| 5 Deepen | variants, affected versions, root cause | finished finding.md | `complete`: severity final |

| Request | Pass | Scope |
|---|---|---|
| empty, no record yet | 1, then 2 | whole repo |
| "scan for new findings", "look at <area> on a high level", a diff/range | 2, then 3 | the area or diff, or areas with the fewest log lines |
| a known bug (GHSA, CVE, fix commit) or a bug family | 2 (Seeds, Families) | that bug or family |
| "what looks promising?" | 3 | the queue |
| "check L119", "is this real?" | 3, then 4 | that lead |
| "go deep into L43" | 5 (4 first for a `lead`) | that finding |
| "continue", empty with a record | the pass in `## Work` | |

- Inside a pass: highest ceiling first; among equals, the cheapest kill step. Pass 5: `SEC high`, then `SEC medium`, others on request.
- Work that belongs to another pass becomes a queue line, and the current work goes on: a suspicion met during Deepen is a new `lead`.
- A scan ends with leads triaged and `SEC` candidates named; proving them is the user's next choice.

## Ledger

One memory record per target, `<Project>SecurityReview`. The whole review lives in it and its attachments. The codebase map is a separate record, `<Project>Map` (`my-map-codebase`); the review reads it and keeps only security notes of its own.

```
records/<Project>SecurityReview.md            threat model, areas, decisions, handoff
attachments/<Project>SecurityReview/
├── queue.md                                  open leads, one line each
├── log.md                                    verdicts, one line each, append-only
├── findings/L<n>-<slug>/                     one directory per SEC finding: finding.md + repro script
├── surface.md                                actors and trust scopes, entry x enforcement matrix
├── repro/<topic>/                            scripts that back a BUG or OK line
└── rules/                                    rules and queries worth keeping, with fixtures
```

Every lead gets an ID `L<n>` when first written (highest number in `queue.md` and `log.md`, plus one). The ID stays with it in the queue, the log and the finding directory.

### Record

```markdown
## Facts
- Threat model: attacker = unauthenticated client, member, org admin. Trusted: server operator, storage. Source: docs/security.md.
- Areas: http-api, login, sessions, permissions, orgs, documents, sharing, uploads, export-jobs, webhooks, billing, admin
- Test setup: dev server `make run` on port 8080, admin user `admin`; throwaway instances on 8081+.

## Decisions
- Judge org isolation against this project's docs only (user, 2026-01-10).

## Work
- Reviewed commit: 1a2b3c4 (2026-01-12).
- Next: L31, L27.
- Waiting on user: report decision for L12, L19.
```

Every queue and log line names one area from `Areas`.

### queue.md

`ID | ceiling | area | invariant that may break; attacker | kill step`

```
L31 | high | permissions | every endpoint that changes a document checks the caller's role; member with read role | PATCH through the bulk endpoint, expect 403
L27 | medium | sharing | a revoked share link stops working everywhere; anonymous with an old link | fetch the export URL with a revoked link, expect 404
L35 | medium | permissions | follow-up of L31: import endpoints use the same check | run rules/role-check.yaml on api/
```

A lead leaves the queue when its verdict is appended to the log. Open work on a confirmed finding is a queue line too (L35).

### log.md

`DATE | ID | VERDICT | EVIDENCE | area | what: outcome | pointer`

```
2026-01-12 | L31 | SEC high | repro | permissions | bulk update skips the role check of single update: read-only member edits documents | findings/L31-bulk-update-role-check/
2026-01-12 | L29 | BUG | repro | export-jobs | export ignores the page limit setting: oversized file; only an org admin starts exports | repro/export-limit/
2026-01-12 | L30 | OK | code | sessions | refresh re-reads account state: by design, docs/sessions.md |
2026-01-12 | L32 | OK | codeql:security-extended | http-api | 212 alerts with model pack; read ssrf, command-injection: admin only | rules/models/
2026-01-12 | L33 | DROP | - | login | lockout on legacy endpoint: ceiling low, needs second environment |
```

Evidence: `repro` (ran against a build), `code` (read the full path), `<tool>:<rule>`, or `-`.
A result that changes an earlier verdict is a new line naming the old one: `... | L30 | SEC low | repro | sessions | supersedes OK of 2026-01-12: ... |`.

```bash
cd ~/storage/memory/attachments/<Project>SecurityReview
cat queue.md log.md | grep -o 'L[0-9][0-9]*' | tr -d L | sort -n | tail -1      # highest ID in use
echo "2026-01-12 | L30 | OK | code | sessions | ... |" >> log.md                  # verdict
sed -i.bak '/^L30 /d' queue.md && rm queue.md.bak                                 # lead resolved
grep ' | SEC ' log.md; grep -h '^Status:' findings/*/finding.md                   # findings and where they stand
grep -c ' | permissions | ' log.md                                                 # how much an area was looked at
```

### findings/L\<n\>-\<slug\>/finding.md

```markdown
# L31 Bulk update skips the role check
Status: proven
SEC high | commit 1a2b3c4 | since v2.4.0 | default config: yes

Invariant: every endpoint that changes a document checks the caller's role on that document.
Attacker: member with the read role.
Impact: edits documents the role allows only to view.
Repro: ./repro.sh against a dev server. Expected: `control 403`, `attack 200`.
Root cause: the bulk handler writes to the store directly (package api, function BulkUpdate).
Devil's advocate: docs say the read role is view-only on all endpoints; the behaviour contradicts them.
Variants: bulk delete same; bulk import holds. Open: L35.
Fix idea: route each bulk item through the single-item check.
How found: family "sibling skips check".
```

`Status:` is `proven` after pass 4 and `complete` after pass 5. At `proven` fill Invariant, Attacker, Impact, Repro; pass 5 fills the rest. The user writes and files reports; follow the repo's AGENTS.md and security policy for what a report needs.

## Verdicts

| Verdict | Meaning | Write |
|---|---|---|
| `SEC high` | reproduced; unauthenticated or low-privilege attacker, default config; auth or policy bypass, secret disclosure, cross-tenant access, code execution | log line, finding directory. Ask the user: "Create a separate memory record for L<n>?" |
| `SEC medium` | reproduced; needs a scoped admin, a non-default option or a victim action; or the impact is service-wide denial of service or leak of protected metadata | log line, finding directory |
| `SEC low` | reproduced; defense-in-depth gap, weakened brute-force control, small leak | log line, finding directory |
| `BUG` | real defect inside one trust scope: trusted actor only, self-harm, fails closed | log line |
| `OK` | holds: disproved, by design, documented, opt-in misconfiguration; also a tool run with nothing found | log line with the reason |
| `DROP` | set aside | log line with the reason |

A lead's ceiling in the queue is `high`, `medium` or `low`, read from the same table assuming the lead is true.

## Session

Start: read the record, the `<Project>Map` index, `surface.md`, `queue.md` and the finding statuses; say which pass and scope the session works on (Workflow table). `git log <reviewed commit>..` for changes in auth, ACL, crypto, parsing: one queue line per risky change. Before entering an area: `grep ' | <area> | ' log.md`.

End: every lead touched has a log line or a queue line. Rewrite `## Work` (reviewed commit, next leads, what waits on the user). Stop the processes this session started. Append one memory log line for the session. Tell the user: new `SEC` with IDs, `BUG` count, top of the queue.

## Passes

### 1 Survey

- Map: read the `<Project>Map` record; missing or behind the reviewed commit: run `my-map-codebase` first. Copy its `Areas` line into the review record's `Facts`.
- Threat model: the project's security doc. Attacker, what they control, what is out of scope. Summary into `Facts`.
- Write `surface.md` from the map's callers, pipeline and entry points:

  ```markdown
  ## Actors
  | Actor | Controls | Trusted for | Trust ends at |
  |---|---|---|---|
  | anonymous | any request without credentials | nothing | |
  | org admin | members, roles, integrations in own org | own org | other orgs, server health, other users' credentials |
  | operator | config, storage, plugins | everything (out of scope) | |

  ## Entry x enforcement
  | Entry | authn | org | authz | limit | audit |
  |---|---|---|---|---|---|
  | /api/* | yes | yes | yes | yes | yes |
  | login | - | yes | - | by address | yes |
  | webhook receiver | signature | from payload | - | ? | ? |
  | export job | - (internal) | from job row | ? | - | yes |
  ```
- Each `?` and each unexpected `-` in the matrix, each open question in the map, and each config option that relaxes a check is a queue line.
- Assumptions, per area when it is first worked, into the map's `<area>.md`: what each security-relevant function assumes, guarantees, and relies on callers/callees for. Follow the calls: a helper named `checkX` may check something else. Assumptions nobody enforces are the best leads.

### 2 Collect

**Seeds: known bugs.** GHSAs/CVEs of the project, its upstream (fork parent), and closest competitors. Per bug:
- Fix commit -> root cause -> the invariant it broke, one sentence ("why wrong").
- Trigger: attacker, input, precondition. Bug class.
- Fix review: which assumptions the fix relies on; whether all paths to the same state are covered (siblings, concurrent sessions, other encodings). Blocklist, normalize-then-compare and null-after-free fixes are bypass candidates.
- Whether one change could kill the whole class, and where that change is missing.

**Families.** Group invariants; hunt per family. Seed list (add what Seeds finds):
- sibling skips check: branch, route, method, version, renew vs login, merge vs insert, batch vs single
- two names, one thing: case, unicode, trailing slash, `..`, joined key, encoding, path vs identity, parser A vs parser B
- side-door input: decoded blob, header, filename, config/workflow definition, plugin or upstream response, DB row written by a lower-privilege actor
- effect before guard: respond/forward/write before authz or audit, continue after error, partial state on failure
- intent vs effective config: setting accepted, silently ignored, or default fails open (0, "", nil, empty list = allow all)
- lifetime and time: state outlives what it protects (revoked, deleted, logged out), TOCTOU, races on shared objects, expiry unchecked
- sharp edges: attacker-chosen algorithm/type, verify returning ok on malformed input, ignored return value, non-constant-time secret compare
- resource: unbounded size, count, depth, or recursion reachable unauthenticated
- guard keyed on carried state: limit or marker lives in something a sibling path re-creates (request ID, header, context value); re-entry through that path resets it
- filter leaks through the unfiltered: hidden items still shape count, order, paging, status code, size or timing of the visible answer
- helper does more than its name: decode that also decompresses, follows refs or expands templates; compare that normalizes; lookup that falls back
- same field, other transport: JSON, form, header and query carry different byte sets and types; validation written for one

**Rule per family.** Exact match first: it hits the known bug pre-fix (`git archive <fix>^`) and is gone post-fix. A miss means the root cause is misunderstood: back to Seeds. Then generalize one element at a time and read all matches after each step, until over half are noise. Sweep the whole repo and related repos. Kept rules go to `rules/`; each run is a log line.

**Sources of new bugs.**
- feature x feature: reach each security feature (filter, lock, quota, approval, recursion limit, containment) through every other request-producing feature (impersonation, batch, scheduled or deferred replay, forwarding, internal re-routing). Guards are written against the direct path.
- matrix: every entry point, internal ones included, x every enforcement point (authn, authz, audit, tenant, rate limit); a cell missing one is a lead.
- majority vs outliers: 95% do Y, list who differs (rule pair X / X+Y, diff).
- upstream divergence: code removed then rebuilt (stubs, "enterprise", reverts): `git log -S<ident>` for re-adds, diff rebuilt vs original for dropped branches.
- design inversion vs upstream: where permission state lives, whether it dies with what it protects. Read the docs first: may be by design.
- recent change: risky by what it touches (auth, crypto, parsing, validation). `git log -p`/blame on removed checks; a removal in or after a fix commit ranks high.
- design docs: RFC "unresolved questions", "future work", TODO/FIXME near a guard, doc warnings. Check whether the consequence is larger than the authors wrote.
- neighbours of a confirmed finding: the same struct's other fields, the same feature's other guards, features added in the same release.
- boundary values: 0, empty, negative, max, duplicate keys, absent vs null vs empty, concurrent identical requests.
- stock tool alerts as a sink inventory: unbounded copy, exec, TLS config, weak compare. Ask who reaches each sink with what bytes.
- "this makes no sense": odd code, odd docs, odd error. Chase it to the end.

### 3 Triage

Each queue lead has invariant, attacker, ceiling, kill step. Run the kill step. Disproved: `OK` line. Real but inside one trust scope: `BUG` line. Still alive: it stays in the queue for pass 4.

### 4 Prove

The first step that fails ends the lead with a log line.
1. Restate: root cause, attacker, privilege needed, trigger, impact.
2. Full path source -> sink: upstream validation, middleware, caller constraints, config that makes it unreachable.
3. Devil's advocate: the strongest argument that it is fine, answered from docs, RFCs, threat model.
4. Live repro with a negative control (same request on the fixed or authorized path behaves correctly). Bounded loops; print as it goes.
5. Lowest privilege: repeat with the weakest actor that can set it up. This sets the severity.
6. Pick the verdict, write the log line and the finding directory with `Status: proven`.

### 5 Deepen

- Variants: the same mistake in sibling code, other entry points, related repos; each new place is a queue line.
- Affected versions (`git log -S`, tags) and whether upstream or the fork parent shares the code.
- Root cause and fix idea; an independent reader argues the other side for `SEC high`.
- Final severity; set `Status: complete`.

## Tools

- Stock rules first: community Opengrep packs, CodeQL security-extended and experimental suites (opengrep, codeql skills). They give hygiene and a sink inventory; logic and authorization bugs come from Families and Sources.
- Model the project's own input API as sources before reading stock taint results (CodeQL model pack, Opengrep source patterns). Control: source count above zero and the alert count changes.
- A shared sink (decode or exec helper) shows few of its callers in one alert: list all callers of the sink with a separate query.
- Triage tool output per rule: read three hits, keep or dismiss the rule, one log line.
- Opengrep: seconds, any commit or pre-fix tree; shape and taint. Sweep, calibrate on a known bug, diff review.
- CodeQL: reachability ("unauthenticated entry reaches X?"), missing things (never read; check in another function), long cross-file flow, types and constants across files.
- A CodeQL finding generalized to a code shape becomes a cheap Opengrep rule for other repos.
- Dependencies and repo hygiene, one log line per run: `osv-scanner` or `govulncheck` (known-vulnerable deps), `capslock` (what Go dependencies can do), `gitleaks` (secrets), `zizmor` (CI workflows).
- Check parse errors and timeouts in every run: unscanned files are silent holes.
- A rule ported with known answers proves expressiveness. Blind test for discovery: fix commit only, no expected rows.
- Reading finds logic bugs: rules give candidates, a read of the full call tree confirms. Give a reader agent one bug class and one function with callees about three deep, and ask for queue and log lines backed by evidence.
