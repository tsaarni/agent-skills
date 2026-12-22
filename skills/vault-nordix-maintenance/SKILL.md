---
name: vault-nordix-maintenance
description: "Vault Nordix fork: new fork release after an upstream Vault release."
---

# Vault Nordix Maintenance

- Remotes: `origin` = hashicorp/vault (never push), `nordix` = Nordix/vault.
- Branch `v2.2.1-nordix` = upstream tag `v2.2.1` + Nordix cherry-picks.
- Tag `v2.2.1-nordix-1`: sequence starts at 1, increments per release of the same branch. This skill covers only `-nordix-1`.
- You push and create the draft release. Never publish: the user does.
- Never install into `~/go/bin`.
- Do not explain routine steps.

Wait for the user's OK (state choice + reason, 1-3 lines) on:

- upstream version to fork (step 1)
- commits to cherry-pick (step 2)
- continuing when a pick differs from the previous release (step 2)

Cherry-pick conflict: stop, explain, do not resolve. Any failed check: stop, show output.

## 1. Pick versions

```bash
git fetch origin --tags --force; git fetch nordix --tags --force
git tag -l --sort=-v:refname | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | head -5   # upstream
git tag -l --sort=-v:refname '*-nordix-*' | head -3                           # nordix
OLD=v2.2.0; OLD_TAG=v2.2.0-nordix-1   # upstream base of latest Nordix release
NEW=v2.2.1; NEW_TAG=v2.2.1-nordix-1   # upstream release to fork
```

## 2. Branch and cherry-pick

```bash
git branch --list $NEW-nordix; git ls-remote --heads nordix $NEW-nordix   # empty, else stop and ask
git checkout -b $NEW-nordix $NEW
git log --reverse --oneline $OLD..nordix/$OLD-nordix   # pick from previous branch, not tag
git cherry-pick <sha> ...
```

Check and report in 1-3 lines:

```bash
git range-diff $OLD..nordix/$OLD-nordix $NEW..$NEW-nordix   # every line `=` (`!` = patch changed)
files=$(git diff --name-only $NEW $NEW-nordix)
git diff --stat $OLD $NEW -- $files                          # upstream changes in touched files
diff <(git diff -W $OLD nordix/$OLD-nordix | grep -vE '^(index |@@)') \
     <(git diff -W $NEW $NEW-nordix | grep -vE '^(index |@@)')   # empty = changed functions identical to previous release
```

If `!` or non-empty function diff: show differences, explain upstream's change, wait for OK.

## 3. Test build

No `make` (installs into `$GOBIN`, enforces `.go-version`):

```bash
runagent run -n vault-build -e CGO_ENABLED=0 -- nice -n 19 go build -p 4 -tags ui -o bin/vault ./command/server/cmd; runagent wait vault-build; runagent logs vault-build --last 30
runagent ps vault-build   # exit code 0
bin/vault version         # Vault $NEW
```

Package path or tags fail: see `BUILD_SOURCE`, `BUILD_TAGS` in `scripts/build.sh`.

## 4. Release notes

`/tmp/vault-nordix-release-notes.md`, one bullet per Nordix commit. Previous: `gh release view $OLD_TAG --repo Nordix/vault`. Unknown `{N}` (related upstream issue/PR): ask.

```markdown
This release is based on Vault [{NEW}](https://github.com/hashicorp/vault/releases/tag/{NEW}) with following additional changes:

* {commit subject} ([hashicorp#{N}](https://www.github.com/hashicorp/vault/issues/{N}))

**Full Changelog**: https://github.com/Nordix/vault/commits/{NEW_TAG}
```

## 5. Verify before push

No tests.

```bash
git log --oneline --decorate -n $(( $(git rev-list --count $NEW..$NEW-nordix) + 1 )) $NEW-nordix   # show user: picks, then (tag: $NEW)
git rev-list --count $OLD..nordix/$OLD-nordix; git rev-list --count $NEW..$NEW-nordix   # equal
git rev-parse "$NEW^{commit}"; git ls-remote origin "refs/tags/$NEW" "refs/tags/$NEW^{}" | cut -f1 | tail -1   # equal
git status --porcelain --untracked-files=no   # empty
```

## 6. Release

```bash
git push nordix $NEW-nordix refs/tags/$NEW --no-verify   # upstream tag for compare/changelog links; not --tags
gh release create $NEW_TAG --repo Nordix/vault --draft --target $NEW-nordix --title $NEW_TAG --notes-file /tmp/vault-nordix-release-notes.md   # GitHub creates $NEW_TAG on publish
```

```bash
git ls-remote nordix refs/heads/$NEW-nordix | cut -f1; git rev-parse $NEW-nordix   # equal
gh api repos/Nordix/vault/releases --jq ".[] | select(.draft and .tag_name==\"$NEW_TAG\") | {name, target_commitish, html_url}"   # $NEW_TAG, $NEW-nordix
diff -B <(gh api repos/Nordix/vault/releases --jq ".[] | select(.tag_name==\"$NEW_TAG\") | .body" | tr -d '\r') /tmp/vault-nordix-release-notes.md   # empty
```

Give the user `html_url` to review and publish. Final page: https://github.com/Nordix/vault/releases/tag/$NEW_TAG

After the user publishes:

```bash
git ls-remote nordix refs/tags/$NEW_TAG | cut -f1; git rev-parse $NEW-nordix   # equal
```

## 7. Release mail

Show exactly:

```text
Subject: vault {NEW_TAG} release

Here is new vault nordix fork release https://github.com/Nordix/vault/releases/tag/{NEW_TAG}
```
