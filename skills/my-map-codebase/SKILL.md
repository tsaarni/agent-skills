---
name: my-map-codebase
description: Create an evidence-backed map of the current codebase for any coding or review work (build and run, areas, entry points, request pipeline, invariants), stored as a memory record
disable-model-invocation: true
argument-hint: "[focus or subproject] [ops]"
---
# Map codebase

Produce a short index that tells a developer, reviewer or agent how to build and run the project, where to look, and what the code promises there. The same map serves feature work, debugging and reviews; a review adds its own notes in its own record and builds on this one. The index is read at the start of every session; detail lives in per-area files read on demand.

Arguments: text after the command. Empty: whole repository. A focus: map that part only. `ops`: also write `operations.md`.

## Output

A memory record of its own per project, `<Project>Map` (memory skill), holding only the map:

```
records/<Project>Map.md              commit, areas, pointer to the index
attachments/<Project>Map/
├── index.md                         always read; about 3 KB
├── <area>.md                        one per area, written when the area is first worked
└── operations.md                    with `ops`: release, CI/CD, deployment
```

```markdown
---
tags: [<project>, map, architecture]
summary: <Project> codebase map - build/run, areas, entry points, pipeline, invariants
created: 2026-01-12
updated: 2026-01-12
---
## Facts
- Mapped commit 1a2b3c4 (2026-01-12). Index: [index](../attachments/<Project>Map/index.md); area files beside it.
- Areas: http-api, login, sessions, permissions, orgs, documents, sharing, uploads, export-jobs, webhooks, billing, admin
```

The record exists: update. `git diff --stat <mapped commit>..HEAD`, rework the rows and area files the diff touches, set the new commit. Append one memory log line per run.

## Gather

Facts a command can print come from the command; reading goes to what commands cannot give: the order of steps, who is trusted, what is promised. Use what is installed; the first column works everywhere.

| Fact | Always available | Better when installed |
|---|---|---|
| size, languages | `git ls-files \| sed 's\|/[^/]*$\|\|' \| sort \| uniq -c \| sort -rn \| head -40` | `scc`, `tokei` |
| what runs | Go: `go list -f '{{if eq .Name "main"}}{{.ImportPath}}{{end}}' ./...`; others: manifests (`bin`, `scripts`, `[project.scripts]`), Dockerfile `ENTRYPOINT` | |
| build, test, run | Makefile targets, package scripts, CI workflow steps | |
| churn and ownership | `git log --since='12 months ago' --name-only --format= \| sed 's\|/[^/]*$\|\|' \| sort \| uniq -c \| sort -rn \| head -20` | |
| dependencies | `go mod graph`, `npm ls`, `cargo tree`, `pipdeptree`, `mvn dependency:tree` | `syft` (SBOM) |
| routes, handlers | framework listing (`rails routes`, `manage.py show_urls`, Spring `/actuator/mappings`), OpenAPI file or endpoint, grep for registrations | Opengrep rule, CodeQL query, OWASP `noir` |
| symbols, call graph | `ctags -R`, language server | CodeQL, `callgraph` (Go), `joern`, `graphify-out/` |
| listening sockets of a running build | `ss -ltnp`, `lsof -iTCP -sTCP:LISTEN -P` | |

Write the command behind a derived table under it in the index, so the next run repeats it.

Then read, in this order:

1. **Docs**: README, architecture and contributing docs for vocabulary; the security doc for what the project promises its users.
2. **Entry points**: complete the derived list with the internal ones: requests the program builds itself, background jobs, replay and forwarding, plugin and RPC callbacks, config and file loaders, CLI commands.
3. **Pipeline**: follow one request (or one command, one job, one message) from where it enters to the handler and back. Write the steps in order: decode, authenticate, route, authorize, limit, handle, filter, audit, persist. For each entry point note which steps it skips or reorders. A library: the main call path from the public API.
4. **Callers**: the kinds of caller the code distinguishes (anonymous, user, admin, operator, peer node, plugin) and what each may do, as the code and docs state it.
5. **Invariants**: rules the code must always keep: restrictions (policy, quota, filter, lock, limit, isolation) and correctness rules (ordering, idempotency, consistency). One sentence each, with the function that enforces it.
6. **Config that changes behaviour**: options that open an entry point, relax a check or switch an implementation; note the default.
7. **State and integrations**: stores, secrets at rest, outbound calls, plugins.
8. **Areas**: 10-25 short names that partition the code. Every entry point and invariant belongs to one.

Evidence:
- Code and config over docs. A disagreement between them is a line in `Open questions`.
- One path per row, relative to the repo root, with the function name where it helps: `http/handler.go wrapAuth`.
- Mark a conclusion not read directly from code `(inferred)`. Unknown: `?` and a line in `Open questions`.

Verify before finishing: every path in the index exists; the build and test commands run; three entry-point rows confirmed against the code or a running build (an unauthenticated row answers without credentials, an authenticated one returns 401/403).

Reply with the path, the Areas line and the Open questions.

## index.md

```markdown
# Map: <repo> [focus]
Commit 1a2b3c4 | 2026-01-12 | API server and worker, Go; web client in the same repo

## Build, test, run
- build: `make build` (3 min); one package: `go build ./api/...`
- test: `go test ./permissions/...`; integration: `make test-integration` (needs Docker)
- run: `make run` on port 8080, admin user `admin`
- generated code: `make generate` after editing `api/openapi.yaml`

## Callers
| Caller | May do | Identified by |
|---|---|---|
| anonymous | login, signup, shared links | |
| member | documents under own roles | session cookie or API key |
| org admin | members, roles, integrations in own org | session with admin role |
| operator | config file, database, plugins | host access |

## Request pipeline
1. decode body: api/server.go decode
2. authenticate: sessions/middleware.go Authenticate
3. resolve org: orgs/resolve.go FromRequest
4. authorize: permissions/check.go Allow
5. rate limit: api/limit.go
6. handler
7. audit: audit/log.go Record

## Entry points
| Entry | Auth | Differs from pipeline | Area |
|---|---|---|---|
| /api/* | session or API key | | http-api |
| /api/login | none | no 2, 4; 5 keyed by address | login |
| /healthz | none | 1 only | http-api |
| /s/<token> shared link | link token | 2 replaced by token lookup; 4 by link scope | sharing |
| /hooks/<integration> | payload signature | no 2, 4; org from payload | webhooks |
| export job (worker) | none (internal) | handler only; org from job row | export-jobs |

Derived with: `grep -rn 'router\.\(Get\|Post\|Handle\)' api/`

## Invariants
| Rule | Promise | Enforced at | Area |
|---|---|---|---|
| role check | every change to a document checks the caller's role on it | permissions/check.go Allow | permissions |
| org isolation | a query returns rows of the caller's org only | store/scope.go | orgs |
| link revocation | a revoked share link stops working at once | sharing/links.go | sharing |
| export once | a retried export job writes one file | jobs/export.go | export-jobs |

## Config that changes behaviour
| Option | Default | Effect |
|---|---|---|
| allow_signup | false | account creation without invitation |
| trust_proxy_headers | false | client address from a header |
| storage_driver | local | files on disk or object store |

## State and integrations
| What | Where | Holds |
|---|---|---|
| database | postgres | accounts, roles, documents, job queue |
| files | local disk or object store | uploads, exports |
| outbound | SMTP, OIDC provider, payment API | credentials from config |

## Areas
http-api, login, sessions, permissions, orgs, documents, sharing, uploads, export-jobs, webhooks, billing, admin

Most changed in 12 months: api/ (310 commits touching), permissions/ (120), jobs/ (85).

## Open questions
- docs say exports respect the page limit; jobs/export.go reads no limit.
```

## \<area\>.md

Written when the area is first worked, by whoever works it. Keep to one screen.

```markdown
# permissions
Paths: permissions/, sessions/middleware.go (Authenticate .. Allow)

Key functions
- Allow(user, doc, action) : assumes the org is already resolved; guarantees deny for unknown roles; relies on the caller to pass the stored document, not request data.
- effectiveRole(user, doc) : assumes one org per document; guarantees the highest of direct and group roles.

Data in: document ID, action (caller); roles (org admin).
Invariants: every change checks the role; an unknown role allows nothing.
Tests: permissions/check_test.go; table-driven, add a row per new case.
Notes: bulk handlers call the store directly.
```

## operations.md

Only with `ops`. One table: release path, CI/CD permissions and token use, publishing and signing, deployment manifests, runtime configuration and secret injection, monitoring, dependency and SAST tooling. One path per row.
