---
name: lsp
description: "Language servers from a pysess session."
---

# Language servers

[scripts/lsp_driver.py](./scripts/lsp_driver.py) keeps a language server running in a [pysess](https://github.com/tsaarni/pysess) session.

```bash
pysess new -n lsp-<project> -t 120 <<'EOF'
pysess.import_file("<skill-dir>/scripts/lsp_driver.py", name="lspd")
lsp = lspd.start("/path/to/project")   # language from pom.xml, go.mod, tsconfig.json, pyproject.toml...; waits until indexed
EOF
pysess exec lsp-<project> -c 'lsp.references("Options")'
```

```python
lsp.references("Options.fromMap")        # Locations: path:line:col: line text
lsp.definition("src/Use.java:greet")     # first "greet" in the file that is a symbol, not a comment or string
lsp.implementations("src/Use.java:42:Service")   # on line 42; "path:42:7" is line 42, column 7
lsp.callers(loc)                         # a Location from an earlier result works as a target too
lsp.callees(t)                           # functions that t calls; outside=True adds those of libraries
lsp.hover(t); lsp.symbols("Opt"); lsp.outline(path)
lsp.diagnostics(path_or_paths, min_severity="error")    # no argument: everything published
```

A name that matches several symbols raises `lspd.AmbiguousTarget` with numbered `err.candidates`; locals and parameters need `"path:line:needle"`. A class name is the class, not its constructors (`"path:line:needle"` for one). `Locations` has `.files()` and `.where(glob=, text=regex)`; each `Location` has `.path .line .col .text .abspath .raw`.

## Edits

```python
refs = lsp.references("new_greeter")
lsp.check({path: new_text}, also=refs.files())   # errors the change would add; nothing is written
edit = lsp.rename("Options", "ClientOptions")    # WorkspaceEdit; evaluating `edit` shows summary, diff, leftovers
edit.take(edit.leftovers.where(glob="**/META-INF/services/*"))   # text hits the server did not change
edit.apply()                                     # StaleFile if a file changed since rename()
lsp.diagnostics(refs.files(), min_severity="error")
edit.undo()                                      # skips files edited after apply()

edit = lsp.move("lib/a.ts", "src/a.ts")          # file or directory, with the imports of it; not for Go
fixes = lsp.actions(diagnostic)                  # numbered quick fixes; also for a target or a file path
edit = fixes[0].edit()                           # WorkspaceEdit
lsp.actions(path, only="source.organizeImports")[0].edit().apply()   # not in ty
```

- Only gopls reports errors in other files by itself; for the others pass the callers (`also=`, `diagnostics(paths)`).
- In Go, move a package with `rename()` on its name in the `package` line.
- `check()` cannot simulate a file move (a Java class rename): `apply()`, `diagnostics()`, `undo()`.
- Leftovers (strings, comments, docs, build and config files) are never applied without `take()`; qualified names come first.
- The server sees `apply()`, `undo()`, edits to open files, and git checkout/reset/stash. After your edit tool writes files the server has not opened: `lsp.sync()`.

## Servers

| | Server | Start-up |
|---|---|---|
| Java | `jdtls` on `PATH` | 2-16 s |
| Go | `gopls` | 0.1 s |
| TypeScript | TypeScript 7 `tsc --lsp` through `npx` | 1 s |
| Python | `ty server`, else `uvx ty` | 0.01 s |

- jdtls runs without auto-build, which would compile into `target/classes` over Maven's output. So it checks only open files, and annotation-processor output exists only after a Maven build. Opt in: `lspd.start(root, settings={"java": {"autobuild": {"enabled": True}}})`.
- jdtls `symbols()` lists only types: find methods with `outline(path)`. Targets like `"Class.method"` still work.
- `lspd.start(root, lang=, wait=False, settings=, cmd=)`; `lsp.request(method, params)` for raw LSP; `lsp.log()` for the server log.
- `lspd.stop_all()` or `pysess kill` stops the servers. After editing the driver: `lspd.stop_all()`, import it again, start again.
