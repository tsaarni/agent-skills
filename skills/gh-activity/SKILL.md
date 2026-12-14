---
name: gh-activity
description: "Script for bulk GitHub PR/issue analysis that plain gh can't do cheaply: whose turn and how long across many PRs, PRs waiting on me across all repos, repo PR backlog/merge-speed stats, a user's contributions over a period (impact summary), checking/merging/rebasing my pending dependabot PRs. Not for single-PR or routine gh operations."
---

`G` = `~/work/agent-skills/scripts/gh-activity/gh-activity`. Read-only. `G <cmd> --help` for flags.

## Scenarios

Find the user's request below and run its commands exactly as written, in order. Replace only `<…>` placeholders. Add no other flags.
- `<repo>` = `owner/repo`. `<period>` = `7d`, `30d`, `2026-09`, `q3`, `2026` or `2026-01-01..2026-06-30`; "last N days" = `Nd` (previous N calendar days). `<since>` = `Nd` or `YYYY-MM-DD` only.
- After every `status` command: if the header shows `matched` > `shown`, run the same command once more with `--limit=<matched>`.
- One PR, no inline comments needed: plain `gh pr view <N> -R <repo>` instead of any command here.

### "What can be merged?" / "Check PRs in <repo>"
1. `G status --ready --format=line --limit=100 <repo>`
2. `G status --format=line --limit=100 <repo>`
3. For each PR the user picks: `G inspect <repo>#<N>`
4. Report four groups: ready (from 1) · maintainers must act (`workflow_approval`, `workflows_never_ran`, `(bot_pr)`) · waiting on author · waiting on review.

### "Approve / run workflows of PR <N>" (`workflow_approval` or `workflows_never_ran`; only on explicit request naming the PR)
1. `gh pr diff <N> -R <repo> --name-only`. Any file under `.github/`, or a build/test script (`Makefile`, `hack/`, `*.sh`) → show the user, stop, ask before continuing.
2. `SHA=$(gh pr view <N> -R <repo> --json headRefOid --jq .headRefOid)`
3. `workflow_approval`: `for id in $(gh api "repos/<repo>/actions/runs?head_sha=$SHA&status=action_required" --jq '.workflow_runs[].id'); do gh api -X POST "repos/<repo>/actions/runs/$id/approve"; done`
4. `workflows_never_ran`: `for id in $(gh api "repos/<repo>/actions/runs?head_sha=$SHA&status=failure" --jq '.workflow_runs[].id'); do [ "$(gh api repos/<repo>/actions/runs/$id/jobs --jq .total_count)" = 0 ] && gh run rerun "$id" -R <repo>; done`, then run step 3 (re-runs may need approval again).
5. Check: `G status --format=line --limit=100 <repo>`. The PR must now show `reason=ci_running` or a later reason.

### "Is dependabot PR <N> safe?" / "Check PRs <list> for suspicious activity"
1. `G provenance <repo>#<N> <repo>#<N>…`
2. Report the verdict per PR. `FAIL` → don't approve, show the line. `WARN` → show the line, ask. `SKIP` → say what wasn't verified.

### "Oldest / stalest PRs in <repo>"
1. `G status --sort=waiting --top=10 --format=line --limit=100 <repo>`

### "PRs by <login> in <repo>"
1. `G status --author=<login> --format=line --limit=100 <repo>`

### "What was merged in <repo> since <since>?"
1. `G status --state=merged --since=<since> --format=line --limit=100 <repo>`

### "What is waiting on me?"
1. `G status --mine --format=line`
   - User named repos: `G status --mine --format=line <repo> <repo>…`
2. For each PR the user picks: `G inspect <repo>#<N>`

### "What should I look at first?"
1. `G status --mine --top=5 --format=line`

### "Check / list / merge / rebase my dependabot PRs"
Follow [dependabot.md](dependabot.md). Run no other command from this file.

### "Dependabot PRs in <repo>" (not one of my repos)
1. `G status --author=app/dependabot --body=1500 --limit=100 <repo>`

### "PR backlog of <repo>"
1. `G status --stats --limit=0 <repo>`

### "How fast are PRs merged in <repo>?"
1. `G status --state=merged --since=30d --stats --format=line --limit=100 <repo>` → read `time_to_merge`.

### "Flaky CI in <repo>?"
1. `G status --stats --format=line --limit=100 <repo>` → read `fetched checks failing on >=2 PRs`.

### "Who reviews / contributes in <repo>?"
1. `G status --state=all --since=30d --stats --format=line --limit=100 <repo>` → read `top reviewers`, `top authors`.

### "Details of PRs/issues <list>"
1. `G inspect <repo>#<N> <repo>#<N>…`

### "What did I / <login> do in <period>?"
1. Me: `G history --period=<period> --date=activity`
   - Other user: `G history --author=<login> --period=<period> --date=activity`

### "What did I / <login> review in <period>?"
1. Me: `G history --period=<period> --date=activity --role=reviewer`
   - Other user: `G history --author=<login> --period=<period> --date=activity --role=reviewer`

### "Impact summary of me / <login> for <period>"
1. `G history --author=<login> --period=<period> --date=activity` (me: `--author=@me`). From `focus:` split repos into primary / upstream / personal.
2. `G history --author=<login> --period=<period> --date=activity --include-bots --role=reviewer` → report maintenance load as one line ("reviewed N dependency PRs").
3. From 1, pick 10–20 items: authored features/fixes/security, reviews and discussions with high `c=`. Count version bumps, lint and release chores instead of listing them.
4. `G inspect --author=<login> <url> <url>…` (the items from 3). Use `files` for subsystems touched, `closes` + `referenced_by` to follow full arcs across repos (diagnosis → fix → revert/follow-up → adoption), `review`/`inline`/`comment` for bugs caught and design input. Text cut off → rerun with `--max-body=0`.
5. Write by theme/arc (problem → fix → outcome), not by repo or date, framed for the audience (review / nomination / manager update). Separate merged vs open; note reverts. Link every claim `[repo#N](url)`. State scope: period, repos, and that direct commits outside PRs aren't counted.

## Output

- In replies, link every PR/issue reference: `[#N](https://github.com/<repo>/pull/N)` (`/issues/N` for issues).
- Check header first: `matched` vs `shown` (`truncated` → raise `--limit` / narrow), `bots_hidden`, `ranges`. Big repo → start with `--stats --limit=0`.
- `turn=author|reviewers(<who>)|merge|maintainers|ci reason=… waiting=Nd [policy=label_missing]`
  - reasons: `draft conflicts dco_missing workflow_approval workflows_never_ran ci_failed ci_running changes_requested feedback_from_X approved_by_X_needs_more awaiting_review awaiting_re-review approved ready`; `(bot_pr)` suffix = bot PR, maintainers must act.
  - `workflow_approval` = Actions held for approving a first-time/outside contributor's runs; `workflows_never_ran` = approval expired (30d) or start failed → re-run or author pushes. Both: CI never ran, `ci=SUCCESS` is meaningless.
  - heuristic: last commit date, comments, reviews, thread replies; bot comments and `@dependabot`/`/cmd` ignored.
- `ci=STATE checks=N passed failed=N[names] pending=N[names] skipped [awaiting_approval=N[workflows]] [never_ran=N[workflows]]`: label/DCO-only failures are not `ci_failed`; `skipped>0` after failure = tests never ran.
- `--ready` = `turn=merge|reviewers`, no outstanding change request; `policy=label_missing` still counts as ready (maintainer adds label).
- `merge_state` CLEAN/BLOCKED/BEHIND/DIRTY; `mergeable=UNKNOWN` (rechecked once) → rerun later.
- `reviews: … requested=[…]`; `hidden(codeowner)` = team invisible to token.
- `threads: unresolved (outdated) resolved`, `closes: #N`, `last_activity …`, header `merge_methods=`.
- Closed/merged PRs: no `turn`, `state=merged@date open_for=Nd`.
- `--mine` `waiting` for review requests = since author's last push/comment (or my last review), not since the request.
- `me=<login>` in headers = authenticated user.
- inspect `referenced_by: #N(pr:merged closes-this) title | …` = items linking to this one.
- `--stats` counts whole repo (ignore `--since/--state/--no-draft`); `ci_pending` overcounts. `idle_over_30d` = no update at all; differs from `waiting` (time in current turn). `fetched …` lines cover only fetched PRs.
- history: `- role:type:state #N date c=<comments> [by=<author>] title [labels] url`; role author > reviewer > commented; period = item creation date unless `--date=activity` (user's own action date).
- Defaults: status `--limit` 30 (`--mine` 100), history 365d. `note: server timeout, retrying` = normal.
