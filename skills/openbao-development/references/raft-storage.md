# Integrated Storage (Raft) internals

Files in the Raft data directory (`storage "raft" { path = ... }`, e.g. `${TMP_DATA}/node1/data` from SKILL.md):
* `vault.db` — FSM state (secrets, config, leases)
* `raft/raft.db` — Raft log

## raft-inspector

Inspect both files with `raft-inspector`:

```bash
go run github.com/tsaarni/raft-inspector@latest <subcommand> --data-dir ${TMP_DATA}/node1/data
```

Subcommands:
- `status` — health overview: term, log index range, applied index, bbolt stats, free pages.
- `log [range]` — list/inspect log entries. Range: `5`, `100..110`, `~10`, `2024-06-01..`.
- `log --stats` — operation distribution and hot keys.
- `fsm` — inspect vault.db data bucket. Use `--prefix` to filter keys.
- `snapshot <file>` — inspect external snapshot archive.

Key flags:
- `--data-dir PATH` — data directory (expects `raft/raft.db` and `vault.db`)
- `--unseal-key-file ${TMP_DATA}/init.json` — decrypt values
- `--prefix PREFIX` — filter keys (fsm/snapshot)
- `--max-value-length N` — truncate decrypted values (default 256, 0=unlimited)

Details in the source code: local copy `~/work/raft-inspector/`, GitHub https://github.com/tsaarni/raft-inspector
