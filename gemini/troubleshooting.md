# Troubleshooting `agy` permission prompts

## Files

- `agy` ACP server logs: `~/.gemini/antigravity-cli/log/acp-server-*.log`
- `agy` conversation DB: `~/.gemini/antigravity-cli/conversations/<sessionId>.db`
- Settings: `~/.gemini/antigravity-cli/settings.json` (`permissions.allow`)

## Find the session log

```bash
grep -l "<sessionId>" ~/.gemini/antigravity-cli/log/acp-server-*.log
```

## Check mode changes, prompts, and sandbox runs

```bash
grep -E "<sessionId>.*(modes\.go|Tool confirmation)|trusted_escape\.go" <acp-server.log>
```

- `modes.go:95`: confirms the active mode (`auto`, `accept-edits`, `default`, `plan`).
- `Tool confirmation ... approved=true|false`: each permission request returned by the client.
- `trusted_escape.go`: logged when a command actually ran inside the sandbox. If absent and not in `permissions.allow`, it ran unsandboxed.

## Read `autoReview` verdicts from the SQLite DB

```bash
python3 - <<'EOF'
import sqlite3, re
from pathlib import Path
db = Path.home() / ".gemini/antigravity-cli/conversations/<sessionId>.db"
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
for idx, payload in con.execute("SELECT idx, step_payload FROM steps WHERE step_payload IS NOT NULL ORDER BY idx"):
    strs = [s.decode("ascii", "ignore") for s in re.findall(rb"[ -~]{12,}", payload)]
    verdict = "auto_approve" if any("auto_approve" in s for s in strs) else "other"
    reason = next((s for s in strs if any(k in s.lower() for k in ("pre-existing", "this session", "modifies", "outside", "read-only"))), "")
    if reason or verdict == "auto_approve":
        print(f"step {idx:3d} [{verdict}]: {reason[:160]}")
EOF
```
