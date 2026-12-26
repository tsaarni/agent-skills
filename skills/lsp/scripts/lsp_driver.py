"""Language servers from a pysess session. Usage: lsp SKILL.md.

Standard library only. Import it with
`pysess.import_file("<skill-dir>/scripts/lsp_driver.py", name="lspd")`.

- `lsp = lspd.start(root)` starts (or returns the running) language server for a project:
  jdtls, gopls, TypeScript 7 (`tsc --lsp`) or ty. Results are `Location`/`Locations` and
  `Diagnostic`/`Diagnostics` with plain-text repr.
- `lsp.rename()` returns a `WorkspaceEdit`: the server's edits, previewed as a diff, checked,
  applied and undone, plus text `leftovers` the server did not change.

Positions are 1-based lines and 1-based columns in characters. Paths in results are relative to
the server root; `Location.abspath` is absolute.

Checks (run after editing):
    uvx ruff format --line-length 100 lsp_driver.py
    uvx ruff check --line-length 100 --select E,W,F,I,UP,B,SIM lsp_driver.py
    uvx ty check lsp_driver.py
    python3 test_lsp_driver.py   # copies lsp-fixtures/<lang> to temporary git repositories and
                                 # runs every installed server (about 45 s)
"""

from __future__ import annotations

import atexit
import bisect
import collections
import concurrent.futures
import contextlib
import dataclasses
import difflib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable
from typing import Any

__all__ = [
    "TYPESCRIPT_VERSION",
    "TY_VERSION",
    "AmbiguousTarget",
    "Diagnostic",
    "Diagnostics",
    "Location",
    "Locations",
    "LspError",
    "NotSupported",
    "Server",
    "ServerExited",
    "ServerMissing",
    "StaleFile",
    "TargetNotFound",
    "WorkspaceEdit",
    "servers",
    "start",
    "stop_all",
]

TY_VERSION = "0.0.112"  # used through uvx when `ty` is not on PATH
TYPESCRIPT_VERSION = "7.1.2"  # TypeScript 7 has a native language server: `tsc --lsp --stdio`

_WORK = os.path.join(tempfile.gettempdir(), "pysess-lsp")
_MAX_OPEN = 50  # documents kept open in a server; the oldest are closed beyond this
_SKIP_DIRS = {
    ".git",
    "node_modules",
    "target",
    "build",
    "dist",
    ".venv",
    "venv",
    "__pycache__",
    ".tox",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    ".gradle",
    ".idea",
}

# Kept across re-imports: pysess.import_file() reruns this file in the same module dict.
_servers: dict[tuple[str, str], Server] = globals().get("_servers", {})


class LspError(Exception):
    """The server answered a request with an error."""

    def __init__(self, code: int, message: str, method: str) -> None:
        super().__init__(f"{method}: {message} (code {code})")
        self.code, self.message, self.method = code, message, method


class AmbiguousTarget(LookupError):
    """A target matched more than one symbol: pass one of `.candidates` instead."""

    def __init__(self, target: str, candidates: Locations) -> None:
        self.target, self.candidates = target, candidates
        lines = [f"[{i}] {c!r}" for i, c in enumerate(candidates)]
        super().__init__(
            f"{target!r} matches {len(candidates)} symbols; pass err.candidates[i] or "
            "'path:line:needle':\n" + "\n".join(lines)
        )


class TargetNotFound(LookupError):
    """No occurrence of the target, or none that the server resolves to a symbol."""


class NotSupported(Exception):
    """The server does not advertise a capability, or the operation cannot be simulated."""


class ServerMissing(FileNotFoundError):
    """The language server command is not installed; the message has the install hint."""


class StaleFile(Exception):
    """Files changed on disk since the edit read them."""

    def __init__(self, paths: list[str]) -> None:
        super().__init__("changed on disk since the edit read them: " + ", ".join(paths))
        self.paths = paths


class ServerExited(RuntimeError):
    """The server process ended; `lspd.start()` starts a new one."""


class _Text(str):
    """str whose repr() is the text itself, so multi-line results print cleanly in pysess."""

    def __repr__(self) -> str:
        return str(self)


@dataclasses.dataclass(frozen=True)
class Location:
    """A range in a file: 1-based line and column (characters); `text` is the stripped line."""

    path: str
    line: int
    col: int
    end_line: int
    end_col: int
    text: str
    raw: Any = dataclasses.field(default=None, compare=False, repr=False)
    abspath: str = dataclasses.field(default="", compare=False, repr=False)

    def __repr__(self) -> str:
        return f"{self.path}:{self.line}:{self.col}: {self.text}"


@dataclasses.dataclass(frozen=True, repr=False)
class Diagnostic(Location):
    """A diagnostic: a Location with severity ("error", "warning", "info", "hint") and message."""

    severity: str = "error"
    message: str = ""
    source: str = ""
    code: str = ""

    def __repr__(self) -> str:
        tag = " ".join(x for x in (self.source, self.code) if x)
        msg = self.message.replace("\n", " ")
        return f"{self.path}:{self.line}:{self.col}: {self.severity}: {msg}" + (
            f" [{tag}]" if tag else ""
        )


class Locations(list):
    """A list of Location, printed one per line."""

    def __repr__(self) -> str:
        if not self:
            return "(no locations)"
        files = len({loc.path for loc in self})
        return (
            "\n".join(map(repr, self)) + f"\n({_n(len(self), 'location')} in {_n(files, 'file')})"
        )

    def __getitem__(self, i: Any) -> Any:
        r = super().__getitem__(i)
        return type(self)(r) if isinstance(i, slice) else r

    def files(self) -> dict[str, Locations]:
        """Group by path."""
        out: dict[str, Locations] = {}
        for loc in self:
            out.setdefault(loc.path, type(self)()).append(loc)
        return out

    def where(self, glob: str | None = None, text: str | None = None) -> Locations:
        """Locations whose path matches the glob (`**/` crosses directories; a glob without `/`
        matches the file name) and whose line matches the regex `text`."""
        g = _glob_re(glob) if glob else None
        base = bool(glob) and "/" not in glob
        t = re.compile(text) if text else None

        def ok(loc: Location) -> bool:
            if g is not None and not (g.match(loc.path) or (base and g.match(_basename(loc.path)))):
                return False
            return t is None or bool(t.search(loc.text))

        return type(self)(loc for loc in self if ok(loc))


class Diagnostics(Locations):
    """A list of Diagnostic, printed one per line with counts by severity."""

    def __repr__(self) -> str:
        if not self:
            return "(no diagnostics)"
        counts = collections.Counter(d.severity for d in self)
        summary = ", ".join(f"{n} {s}" for s, n in counts.most_common())
        return "\n".join(map(repr, self)) + f"\n({summary})"

    def errors(self) -> Diagnostics:
        return Diagnostics(d for d in self if d.severity == "error")


_SEVERITY = {1: "error", 2: "warning", 3: "info", 4: "hint"}
_SEVERITY_RANK = {"error": 1, "warning": 2, "info": 3, "hint": 4}
_KINDS = (
    "file",
    "module",
    "namespace",
    "package",
    "class",
    "method",
    "property",
    "field",
    "constructor",
    "enum",
    "interface",
    "function",
    "variable",
    "constant",
    "string",
    "number",
    "boolean",
    "array",
    "object",
    "key",
    "null",
    "enum-member",
    "struct",
    "event",
    "operator",
    "type-parameter",
)


_TYPE_KINDS = {"class", "interface", "enum", "struct"}


def _n(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _basename(p: str) -> str:
    return p.rsplit("/", 1)[-1]


def _glob_re(glob: str) -> re.Pattern[str]:
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def _read(path: str) -> str:
    # newline="" keeps \r\n; surrogateescape round-trips bytes that are not UTF-8
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
        return f.read()


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)


def _remove(path: str) -> None:
    """Remove a file and the directories that this leaves empty, as os.renames() does."""
    os.remove(path)
    with contextlib.suppress(OSError):
        os.removedirs(os.path.dirname(path))


def _sha(text: str | None) -> str | None:
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def _disk_sha(path: str) -> str | None:
    try:
        return _sha(_read(path))
    except FileNotFoundError:
        return None


def _starts(text: str) -> list[int]:
    """Offsets where lines start; LSP lines end at \\n, \\r\\n or \\r."""
    return [0] + [m.end() for m in re.finditer(r"\r\n|\r|\n", text)]


def _units(s: str, enc: str) -> int:
    if enc == "utf-32" or s.isascii():
        return len(s)
    if enc == "utf-8":
        return len(s.encode("utf-8", "surrogateescape"))
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def _line_end(text: str, starts: list[int], line: int) -> int:
    """Offset of the end of line `line` (0-based), before its newline."""
    end = starts[line + 1] if line + 1 < len(starts) else len(text)
    while end > starts[line] and text[end - 1] in "\r\n":
        end -= 1
    return end


def _offset(text: str, starts: list[int], line: int, units: int, enc: str) -> int:
    """String offset of an LSP position (0-based line, column in `enc` code units)."""
    if line >= len(starts):
        return len(text)
    start, end = starts[line], _line_end(text, starts, line)
    seg = text[start:end]
    if enc == "utf-32" or seg.isascii():
        return start + min(units, len(seg))
    n = 0
    for i, ch in enumerate(seg):
        if n >= units:
            return start + i
        n += _units(ch, enc)
    return end


def _position(text: str, starts: list[int], off: int, enc: str) -> dict[str, int]:
    line = bisect.bisect_right(starts, off) - 1
    return {"line": line, "character": _units(text[starts[line] : off], enc)}


def _loc(
    path: str,
    abspath: str,
    text: str,
    starts: list[int],
    s: int,
    e: int,
    raw: Any = None,
    cls: type[Location] = Location,
    **extra: Any,
) -> Any:
    line = bisect.bisect_right(starts, s) - 1
    end_line = bisect.bisect_right(starts, e) - 1
    line_text = text[starts[line] : _line_end(text, starts, line)].strip()
    return cls(
        path,
        line + 1,
        s - starts[line] + 1,
        end_line + 1,
        e - starts[end_line] + 1,
        line_text,
        raw,
        abspath,
        **extra,
    )


def _uri(path: str) -> str:
    return "file://" + urllib.parse.quote(os.path.abspath(path))


def _path(uri: str) -> str:
    if uri.startswith("file:"):
        return os.path.realpath(urllib.parse.unquote(urllib.parse.urlparse(uri).path))
    return uri  # jdt://, other schemes: kept as given


def _rel(path: str, root: str) -> str:
    if path.startswith(root + os.sep):
        return path[len(root) + 1 :]
    return path


def _git_root(path: str) -> str | None:
    r = subprocess.run(
        ["git", "-C", path, "rev-parse", "--show-toplevel"],
        check=False,
        capture_output=True,
        text=True,
    )
    return r.stdout.strip() if r.returncode == 0 else None


def _list_files(root: str) -> list[str]:
    """Files under root (relative paths): git-tracked plus untracked non-ignored, or a walk."""
    if _git_root(root):
        args = ["git", "-C", root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
        r = subprocess.run(args, capture_output=True, text=True, check=True)
        files = sorted({f for f in r.stdout.split("\0") if f})
        return [f for f in files if os.path.isfile(os.path.join(root, f))]
    out = []
    for d, dirs, names in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in _SKIP_DIRS)
        out += [os.path.relpath(os.path.join(d, n), root) for n in sorted(names)]
    return out


def _is_text(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return b"\0" not in f.read(8192)
    except OSError:
        return False


def _find(word: str, root: str) -> Locations:
    """Whole-word occurrences of literal `word` in the files under root (git grep picks the
    files, Python finds the exact spans)."""
    rx = re.compile(rf"(?<!\w){re.escape(word)}(?!\w)")
    files = _list_files(root)
    if _git_root(root):
        args = ["git", "-C", root, "grep", "-l", "-z", "-I", "-F", "-w", "--untracked", "-e", word]
        r = subprocess.run(args, check=False, capture_output=True, text=True)
        if r.returncode in (0, 1):
            hits = set(r.stdout.split("\0"))
            files = [f for f in files if f in hits]
    out = Locations()
    for rel in files:
        p = os.path.join(root, rel)
        if not _is_text(p):
            continue
        try:
            text = _read(p)
        except OSError:
            continue
        starts = None
        for m in rx.finditer(text):
            if m.start() == m.end():
                continue
            starts = starts or _starts(text)
            out.append(_loc(rel, p, text, starts, m.start(), m.end()))
    return out


@dataclasses.dataclass
class _File:
    path: str  # absolute, original location
    text: str | None  # original text; None for a file the edit creates
    sha: str | None
    edits: list[tuple[int, int, str]] = dataclasses.field(default_factory=list)
    dest: str | None = None  # move target
    delete: bool = False

    def new_text(self) -> str:
        t = self.text or ""
        for s, e, new in sorted(self.edits, key=lambda x: (x[0], x[1]), reverse=True):
            t = t[:s] + new + t[e:]
        return t

    def add(self, s: int, e: int, new: str) -> None:
        for s2, e2, _ in self.edits:
            if (s < e2 and s2 < e) or (s == e == s2 == e2) or (s == s2 and e == e2):
                raise ValueError(f"{self.path}: overlapping edits at offsets {s}-{e} and {s2}-{e2}")
        self.edits.append((s, e, new))

    def unmap(self, off: int) -> int:
        """Offset in new_text() -> offset in the original text."""
        delta = 0
        for s, e, new in sorted(self.edits):
            ns = s + delta
            ne = ns + len(new)
            if off <= ns:
                break
            if off >= ne:
                delta += len(new) - (e - s)
                continue
            raise ValueError(f"{self.path}: an edit falls inside text inserted by another edit")
        return off - delta


def _split_edit(old: str, new: str) -> list[tuple[int, int, str]]:
    """Split one replacement into word-level edits (offsets into `old`). jdtls sends a rename as
    one edit over a whole region; small edits keep leftovers and the edit count accurate."""
    if len(old) + len(new) > 200_000 or "\n" not in old + new and len(old) < 80:
        return [(0, len(old), new)]
    tok = re.compile(r"\w+|\s+|.", re.DOTALL)
    a = tok.findall(old)
    b = tok.findall(new)
    offs = [0]
    for t in a:
        offs.append(offs[-1] + len(t))
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            out.append((offs[i1], offs[i2], "".join(b[j1:j2])))
    return out


class WorkspaceEdit:
    """The edits of an LSP WorkspaceEdit (from lsp.rename()), applied by the driver.

    Not the protocol object itself (`.raw` is that): it adds a diff preview (repr, diff()),
    check() for errors before writing, apply() and undo(), and for renames `leftovers` with
    take(). Each file's text is recorded when the edit is built; apply() refuses files that
    changed since (StaleFile), and undo() restores only files that still have the text apply()
    wrote.
    """

    def __init__(self, root: str, raw: dict[str, Any] | None = None) -> None:
        self.root = os.path.realpath(root)
        self.raw = raw
        self._files: dict[str, _File] = {}
        self.leftovers = Locations()
        self._rename: tuple[str, str] | None = None
        self._undo: list[tuple[str, str | None, str | None, str | None]] | None = None

    def _abs(self, path: str) -> str:
        return os.path.realpath(os.path.join(self.root, path))

    def _file(self, path: str, create: bool = False) -> _File:
        f = self._files.get(path)
        if f is not None:
            if f.text is not None and _disk_sha(path) != f.sha:
                raise StaleFile([_rel(path, self.root)])
            return f
        if not os.path.exists(path):
            if not create:
                raise FileNotFoundError(path)
            f = _File(path, None, None)
        else:
            text = _read(path)
            f = _File(path, text, _sha(text))
        self._files[path] = f
        return f

    def _put(self, locs: Iterable[Location], new: str) -> None:
        """Replace the span of each Location with `new`."""
        for loc in locs:
            f = self._file(loc.abspath or self._abs(loc.path))
            text = f.text or ""
            starts = _starts(text)
            if loc.line > len(starts) or (
                text[starts[loc.line - 1] : _line_end(text, starts, loc.line - 1)].strip()
                != loc.text
            ):
                raise StaleFile([f"{loc.path}:{loc.line} (line text differs from the Location)"])
            s = starts[loc.line - 1] + loc.col - 1
            e = starts[loc.end_line - 1] + loc.end_col - 1
            f.add(s, e, new)

    def take(self, locs: Location | Iterable[Location] | None = None) -> WorkspaceEdit:
        """Add leftovers of a rename (default: all) as edits to the new name, and drop them from
        `leftovers`."""
        if self._rename is None:
            raise ValueError("take() is for edits from lsp.rename()")
        chosen = (
            list(self.leftovers)
            if locs is None
            else ([locs] if isinstance(locs, Location) else list(locs))
        )
        self._put(chosen, self._rename[1])
        keys = {(c.abspath, c.line, c.col) for c in chosen}
        self.leftovers = Locations(
            x for x in self.leftovers if (x.abspath, x.line, x.col) not in keys
        )
        return self

    def _files_at(self, path: str, virtual: dict[str, str]) -> list[str]:
        """The file at path, or the files under a directory, after the operations so far."""
        gone = {p for p, f in self._files.items() if (f.dest or f.delete) and p not in virtual}
        disk = [os.path.join(d, n) for d, _, names in os.walk(path) for n in names]
        inside = [p for p in {*virtual, *disk} - gone if p.startswith(path + os.sep)]
        return inside if inside or path in gone or os.path.isdir(path) else [path]

    def _add_workspace_edit(self, we: dict[str, Any], enc: str) -> None:
        ops: list[dict[str, Any]] = []
        if we.get("documentChanges"):
            ops = list(we["documentChanges"])
        else:
            ops = [
                {"textDocument": {"uri": u}, "edits": e}
                for u, e in (we.get("changes") or {}).items()
            ]
        virtual: dict[str, str] = {}  # path after a rename -> original path
        for op in ops:
            kind = op.get("kind")
            options = op.get("options") or {}
            if kind == "create":
                p = _path(op["uri"])
                if not os.path.exists(p):
                    self._file(p, create=True)
                    virtual[p] = p
                elif options.get("overwrite"):
                    f = self._file(p)
                    f.add(0, len(f.text or ""), "")
                elif not options.get("ignoreIfExists"):
                    raise FileExistsError(p)
            elif kind == "rename":
                old, new = _path(op["oldUri"]), _path(op["newUri"])
                for p in self._files_at(old, virtual):
                    f = self._file(virtual.pop(p, p))
                    f.dest = new + p[len(old) :]
                    virtual[f.dest] = f.path
            elif kind == "delete":
                old = _path(op["uri"])
                if options.get("ignoreIfNotExists") and not (old in virtual or os.path.exists(old)):
                    continue
                # Nothing is left in a package that gopls renamed: it moves the files first.
                for p in self._files_at(old, virtual):
                    f = self._file(virtual.pop(p, p))
                    f.delete = True
                    if f.text is None:  # created by this edit, as jdtls does with a .temp file
                        del self._files[f.path]
            else:
                p = _path(op["textDocument"]["uri"])
                f = self._file(virtual.get(p, p), create=True)
                cur = f.new_text()
                starts = _starts(cur)
                spans = []
                for te in op["edits"]:
                    r = te["range"]
                    s = _offset(cur, starts, r["start"]["line"], r["start"]["character"], enc)
                    e = _offset(cur, starts, r["end"]["line"], r["end"]["character"], enc)
                    for a, b, t in _split_edit(cur[s:e], te["newText"]):
                        spans.append((f.unmap(s + a), f.unmap(s + b), t))
                for s, e, new in spans:
                    f.add(s, e, new)

    def files(self) -> list[str]:
        out = []
        for f in self._files.values():
            p = _rel(f.path, self.root)
            out.append(p if not f.dest else f"{p} -> {_rel(f.dest, self.root)}")
        return out

    def _summary(self) -> str:
        edits = sum(len(f.edits) for f in self._files.values())
        parts = [f"{_n(edits, 'edit')} in {_n(len(self._files), 'file')}"]
        moves = sum(1 for f in self._files.values() if f.dest)
        creates = sum(1 for f in self._files.values() if f.text is None)
        deletes = sum(1 for f in self._files.values() if f.delete)
        for n, w in ((moves, "move"), (creates, "create"), (deletes, "delete")):
            if n:
                parts.append(f"{n} {w}{'s' if n > 1 else ''}")
        return ", ".join(parts)

    def diff(self, context: int = 3) -> str:
        """Unified diff of the edit."""
        out: list[str] = []
        for f in sorted(self._files.values(), key=lambda x: x.path):
            a = _rel(f.path, self.root)
            b = _rel(f.dest, self.root) if f.dest else a
            old = (f.text or "").splitlines(keepends=True)
            new = [] if f.delete else f.new_text().splitlines(keepends=True)
            if f.dest:
                out.append(f"rename {a} -> {b}\n")
            lines = list(
                difflib.unified_diff(
                    old,
                    new,
                    "/dev/null" if f.text is None else f"a/{a}",
                    "/dev/null" if f.delete else f"b/{b}",
                    n=context,
                )
            )
            out += [
                x if x.endswith("\n") else x + "\n\\ No newline at end of file\n" for x in lines
            ]
        return _Text("".join(out).rstrip("\n"))

    def __repr__(self) -> str:
        lines = [self._summary()]
        if self._undo is not None:
            lines[0] += " (applied; undo() restores)"
        d = self.diff(context=1)
        if d:
            lines += d.split("\n")
        if self.leftovers:
            lines.append(f"leftovers, not applied ({len(self.leftovers)}; edit.take(locs) adds):")
            lines += [f"  {x!r}" for x in self.leftovers]
        if len(lines) > 200:
            lines = lines[:200] + [
                f"... {len(lines) - 200} more lines: print(edit.diff()), edit.leftovers"
            ]
        return "\n".join(lines)

    def check(
        self,
        srv: Server,
        wait: float | None = None,
        min_severity: str = "warning",
        also: Iterable[str] = (),
    ) -> Diagnostics:
        """Diagnostics the edit would add, without writing (Server.check)."""
        return srv.check(self, wait=wait, min_severity=min_severity, also=also)

    def _stale(self) -> list[str]:
        stale = []
        for f in self._files.values():
            if f.text is not None and _disk_sha(f.path) != f.sha:
                stale.append(_rel(f.path, self.root))
            if f.text is None and os.path.exists(f.path):
                stale.append(_rel(f.path, self.root) + " (exists)")
            # The file itself exists there if only the case of its name changes on macOS.
            if f.dest and os.path.exists(f.dest) and not os.path.samefile(f.dest, f.path):
                stale.append(_rel(f.dest, self.root) + " (move target exists)")
        return stale

    def apply(self) -> WorkspaceEdit:
        """Write all files (StaleFile if any changed since the edit read them) and tell the
        running servers."""
        if self._undo is not None:
            raise RuntimeError("already applied; undo() first")
        stale = self._stale()
        if stale:
            raise StaleFile(stale)
        done: list[tuple[str, str | None, str | None, str | None]] = []
        changed: dict[str, int] = {}
        try:
            for f in self._files.values():
                if f.delete:
                    _remove(f.path)
                    done.append((f.path, f.text, None, None))
                    changed[f.path] = 3
                    continue
                new = f.new_text()
                final = f.dest or f.path
                if final != f.path:
                    os.renames(f.path, final)  # keeps the mode; also makes and removes directories
                    changed[f.path] = 3
                if new != f.text:
                    _write(final, new)
                done.append((f.path, f.text, final, _sha(new)))
                changed[final] = 1 if f.text is None or f.dest else 2
        except BaseException:
            self._restore(done)
            raise
        self._undo = done
        _notify(changed)
        return self

    def _restore(self, records: list[tuple[str, str | None, str | None, str | None]]) -> list[str]:
        skipped, changed = [], {}
        for orig, text, final, sha in reversed(records):
            if final is not None and _disk_sha(final) != sha:
                skipped.append(_rel(final, self.root))
                continue
            if final is None and os.path.exists(orig):
                skipped.append(_rel(orig, self.root))
                continue
            if final is not None and text is None:
                _remove(final)
                changed[final] = 3
            elif final is not None and final != orig:
                os.renames(final, orig)
                changed[final] = 3
            if text is not None and _disk_sha(orig) != _sha(text):
                _write(orig, text)
            if text is not None:
                changed[orig] = 2 if final == orig else 1
        _notify(changed)
        return skipped

    def undo(self) -> str:
        """Restore the files of the last apply() that still have the text it wrote."""
        if self._undo is None:
            raise RuntimeError("not applied")
        skipped = self._restore(self._undo)
        self._undo = None
        if skipped:
            return _Text("restored, except files edited since apply(): " + ", ".join(skipped))
        return _Text(f"restored {len(self._files)} files")


@dataclasses.dataclass
class Action:
    """A change that the server offers, such as a quick fix. edit() returns it as a
    WorkspaceEdit, which is applied with apply()."""

    title: str
    kind: str
    raw: dict[str, Any] = dataclasses.field(repr=False)
    server: Server = dataclasses.field(repr=False)

    def edit(self) -> WorkspaceEdit:
        we = self.raw.get("edit")
        if not we:
            we = (self.server.request("codeAction/resolve", self.raw, timeout=60) or {}).get("edit")
        if not we:
            raise NotSupported(f"{self.title!r}: the server returned no edit for it")
        return self.server._edit(we)


class Actions(list):
    """Actions; repr numbers them, so that actions[i] picks one."""

    def __repr__(self) -> str:
        return "\n".join(f"[{i}] {a.kind}: {a.title}" for i, a in enumerate(self)) or "(no actions)"


def _notify(changed: dict[str, int]) -> None:
    """Tell running servers about files written outside them (1 created, 2 changed, 3 deleted)."""
    for srv in list(_servers.values()):
        mine = {p: k for p, k in changed.items() if p.startswith(srv.root + os.sep)}
        if mine and srv.alive:
            with contextlib.suppress(Exception):
                srv._files_changed(mine)


def _ts_cmd(root: str) -> list[str]:
    return ["npx", "-y", "-p", f"typescript@{TYPESCRIPT_VERSION}", "tsc", "--lsp", "--stdio"]


def _ty_cmd(root: str) -> list[str]:
    return ["ty", "server"] if shutil.which("ty") else ["uvx", f"ty@{TY_VERSION}", "server"]


def _jdtls_cmd(root: str) -> list[str]:
    data = os.path.join(_WORK, "jdtls", hashlib.sha256(root.encode()).hexdigest()[:12])
    # Without the property, jdtls writes .project, .classpath and .settings/ into every module.
    return [
        "jdtls",
        "--jvm-arg=-Djava.import.generatesMetadataFilesAtProjectRoot=false",
        "-data",
        data,
    ]


@dataclasses.dataclass(frozen=True)
class _Lang:
    markers: tuple[str, ...]
    exts: dict[str, str]  # file extension -> languageId
    cmd: Callable[[str], list[str]]
    quiet: float  # seconds without messages after progress ended that count as ready
    hint: str
    settings: dict[str, Any] = dataclasses.field(default_factory=dict)  # defaults for the server
    recheck: bool = False  # re-send open documents so the server checks them again
    wait: float = 2.0  # seconds to wait at most for diagnostics


_LANGS: dict[str, _Lang] = {
    "java": _Lang(
        ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle"),
        {".java": "java"},
        _jdtls_cmd,
        3.0,
        "install jdtls (https://download.eclipse.org/jdtls/snapshots/) and put bin/jdtls on PATH",
        # Auto-build compiles into Maven's target/classes, mixing its classes with javac's and
        # deleting Maven's output on a full build. Without it, jdtls checks open documents
        # only, and checks them again when they are re-sent.
        settings={"java": {"autobuild": {"enabled": False}}},
        recheck=True,
        wait=15.0,  # re-checking a few files took 4-6 s in a 7-module project
    ),
    "go": _Lang(
        ("go.mod", "go.work"),
        {".go": "go"},
        lambda root: ["gopls"],
        0.5,
        "go install golang.org/x/tools/gopls@latest",
    ),
    "typescript": _Lang(
        ("tsconfig.json", "jsconfig.json", "package.json"),
        {
            ".ts": "typescript",
            ".tsx": "typescriptreact",
            ".mts": "typescript",
            ".cts": "typescript",
            ".js": "javascript",
            ".jsx": "javascriptreact",
            ".mjs": "javascript",
            ".cjs": "javascript",
        },
        _ts_cmd,
        0.5,
        "install Node.js 22 or newer so that npx is on PATH",
    ),
    "python": _Lang(
        ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"),
        {".py": "python", ".pyi": "python"},
        _ty_cmd,
        0.2,
        "install uv (https://docs.astral.sh/uv/) or ty",
    ),
}


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Nested dict merge; values in `over` win."""
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _detect(root: str) -> str:
    found = [
        name
        for name, lang in _LANGS.items()
        if any(os.path.exists(os.path.join(root, m)) for m in lang.markers)
    ]
    if len(found) == 1:
        return found[0]
    if not found:
        raise ValueError(f"no project marker in {root}; pass lang= one of {sorted(_LANGS)}")
    raise ValueError(f"{root} has markers for {found}; pass lang=")


@dataclasses.dataclass
class _Doc:
    path: str
    text: str
    starts: list[int]
    version: int
    stat: tuple[int, int]
    lang_id: str


def _stat(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


class Server:
    """A running language server for one project root. Create with lspd.start()."""

    def __init__(
        self,
        root: str,
        lang: str,
        cmd: list[str] | None = None,
        settings: dict[str, Any] | None = None,
        init_options: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.root, self.lang = root, lang
        self.timeout = timeout
        self._spec = _LANGS[lang]
        self.settings = _merge(self._spec.settings, settings or {})
        init_options = dict(init_options or {})
        if self._spec.settings:
            init_options.setdefault("settings", self.settings)
        self.cmd = cmd or self._spec.cmd(root)
        if shutil.which(self.cmd[0]) is None:
            raise ServerMissing(f"{self.cmd[0]} not found: {self._spec.hint}")
        os.makedirs(_WORK, exist_ok=True)
        self.log_path = os.path.join(
            _WORK, f"{lang}-{hashlib.sha256(root.encode()).hexdigest()[:12]}.log"
        )
        self._log = open(self.log_path, "a", encoding="utf-8")  # noqa: SIM115 - lives with server
        self._log.write(f"\n--- {time.strftime('%F %T')} {' '.join(self.cmd)}\n")
        self._log.flush()
        self._proc = subprocess.Popen(
            self.cmd,
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._log,
            start_new_session=True,
        )
        self._wlock = threading.Lock()
        self._cond = threading.Condition()
        self._next_id = 0
        self._pending: dict[int, tuple[str, concurrent.futures.Future[Any]]] = {}
        self._progress: dict[Any, str] = {}
        self._last_msg = time.monotonic()
        self._diags: dict[str, list[dict[str, Any]]] = {}
        self._published: dict[str, float] = {}  # path -> time of last publishDiagnostics
        self._sent: dict[str, float] = {}  # path -> time of last didOpen/didChange
        self._docs: collections.OrderedDict[str, _Doc] = collections.OrderedDict()
        self._pinned: set[str] = set()
        self._written = False  # files written since open documents were last re-sent
        self._exit: int | None = None
        threading.Thread(target=self._reader, daemon=True, name=f"lsp-{lang}").start()
        self._snap = self._snapshot()
        r = subprocess.run(
            ["git", "-C", root, "rev-parse", "--absolute-git-dir"],
            check=False,
            capture_output=True,
            text=True,
        )
        gitdir = r.stdout.strip() if r.returncode == 0 else ""
        self._git_files = [os.path.join(gitdir, f) for f in ("HEAD", "index")] if gitdir else []
        self._git_seen = self._git_state()
        t0 = time.monotonic()
        caps = {
            "general": {"positionEncodings": ["utf-8", "utf-16"]},
            "window": {"workDoneProgress": True},
            "workspace": {
                "configuration": True,
                "workspaceFolders": True,
                "symbol": {},
                "didChangeWatchedFiles": {"dynamicRegistration": True},
                "workspaceEdit": {
                    "documentChanges": True,
                    "resourceOperations": ["create", "rename", "delete"],
                },
                "fileOperations": {"willRename": True},
            },
            "textDocument": {
                "synchronization": {"didSave": True},
                "publishDiagnostics": {"versionSupport": True},
                "diagnostic": {},
                "rename": {"prepareSupport": True},
                "definition": {"linkSupport": True},
                "implementation": {"linkSupport": True},
                "references": {},
                "hover": {"contentFormat": ["plaintext", "markdown"]},
                "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                "callHierarchy": {},
                "codeAction": {
                    "codeActionLiteralSupport": {
                        "codeActionKind": {"valueSet": ["", "quickfix", "refactor", "source"]}
                    },
                    "dataSupport": True,
                    "resolveSupport": {"properties": ["edit"]},
                },
            },
        }
        result = self._request(
            "initialize",
            {
                "processId": os.getpid(),
                "rootUri": _uri(root),
                "rootPath": root,
                "workspaceFolders": [{"uri": _uri(root), "name": os.path.basename(root)}],
                "initializationOptions": init_options or {},
                "capabilities": caps,
            },
            timeout=120,
        )
        self.caps: dict[str, Any] = result.get("capabilities", {})
        self.info: dict[str, Any] = result.get("serverInfo", {})
        self.encoding: str = self.caps.get("positionEncoding", "utf-16")
        self.notify("initialized", {})
        if self.settings:
            self.notify("workspace/didChangeConfiguration", {"settings": self.settings})
        self.started = time.monotonic() - t0
        if lang == "typescript":
            # tsserver loads a project only when one of its files is open; workspace/symbol is
            # empty until then
            first = next((p for p in sorted(self._snap) if self._lang_id(p)), None)
            if first:
                self._doc(first)

    def __repr__(self) -> str:
        state = "exited" if not self.alive else ("indexing" if self._progress else "running")
        name = self.info.get("name", self.cmd[0])
        return f"<Server {self.lang} {name} {self.root} {state} pid={self._proc.pid}>"

    @property
    def alive(self) -> bool:
        return self._exit is None and self._proc.poll() is None

    def _send(self, msg: dict[str, Any]) -> None:
        if not self.alive:
            raise ServerExited(
                f"{self.lang} server exited ({self._proc.returncode}); "
                f"log: {self.log_path}\n{self.log(20)}"
            )
        body = json.dumps({"jsonrpc": "2.0", **msg}).encode()
        with self._wlock:
            assert self._proc.stdin is not None
            self._proc.stdin.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
            self._proc.stdin.flush()

    def _reader(self) -> None:
        f = self._proc.stdout
        assert f is not None
        try:
            while True:
                n = -1
                while True:
                    line = f.readline()
                    if not line:
                        return
                    if line in (b"\r\n", b"\n"):
                        if n >= 0:
                            break
                        continue
                    k, _, v = line.partition(b":")
                    if k.strip().lower() == b"content-length":
                        n = int(v)
                msg = json.loads(f.read(n))
                with self._cond:
                    self._last_msg = time.monotonic()
                try:
                    self._handle(msg)
                except Exception as e:  # noqa: BLE001 - keep reading
                    self._logline(f"driver error handling {msg.get('method')}: {e!r}")
        finally:
            self._exit = self._proc.wait()
            err = ServerExited(f"{self.lang} server exited ({self._exit}); log: {self.log_path}")
            for _, fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(err)
            with self._cond:
                self._cond.notify_all()

    def _logline(self, text: str) -> None:
        with contextlib.suppress(ValueError):
            self._log.write(text.rstrip("\n") + "\n")
            self._log.flush()

    def _handle(self, msg: dict[str, Any]) -> None:
        if "method" not in msg:  # response
            method, fut = self._pending.pop(msg.get("id"), ("", None))
            if fut is None or fut.done():
                return
            if "error" in msg:
                e = msg["error"]
                fut.set_exception(LspError(e.get("code", 0), e.get("message", ""), method))
            else:
                fut.set_result(msg.get("result"))
            return
        method, params = msg["method"], msg.get("params") or {}
        if "id" in msg:  # request from the server
            result: Any = None
            if method == "workspace/configuration":
                result = [self._setting(i.get("section")) for i in params.get("items", [])]
            elif method == "workspace/workspaceFolders":
                result = [{"uri": _uri(self.root), "name": os.path.basename(self.root)}]
            elif method == "workspace/applyEdit":
                result = {"applied": False, "failureReason": "the lsp driver applies edits itself"}
            self._send({"id": msg["id"], "result": result})
            return
        if method == "textDocument/publishDiagnostics":
            p = _path(params["uri"])
            if self._spec.recheck and p not in self._docs:
                return  # checks open documents only; a late publish for a closed one is stale
            with self._cond:
                self._diags[p] = params.get("diagnostics", [])
                self._published[p] = time.monotonic()
                self._cond.notify_all()
        elif method == "$/progress":
            v = params.get("value") or {}
            with self._cond:
                if v.get("kind") == "begin":
                    self._progress[params.get("token")] = v.get("title", "")
                elif v.get("kind") == "end":
                    self._progress.pop(params.get("token"), None)
                self._cond.notify_all()
        elif method in ("window/logMessage", "window/showMessage"):
            self._logline(f"[{method}] {params.get('message', '')}")
        elif method == "language/status":  # jdtls
            self._logline(f"[status] {params.get('type')}: {params.get('message')}")

    def _setting(self, section: str | None) -> Any:
        node: Any = self.settings
        for part in (section or "").split(".") if section else []:
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node

    def _request(self, method: str, params: Any, timeout: float | None = None) -> Any:
        with self._cond:
            self._next_id += 1
            rid = self._next_id
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._pending[rid] = (method, fut)
        self._send({"id": rid, "method": method, "params": params})
        t = self.timeout if timeout is None else timeout
        try:
            return fut.result(t)
        except concurrent.futures.TimeoutError:
            self._pending.pop(rid, None)
            with contextlib.suppress(ServerExited):
                self.notify("$/cancelRequest", {"id": rid})
            busy = f" (indexing: {', '.join(self._progress.values())})" if self._progress else ""
            raise TimeoutError(
                f"{method}: no answer within {t}s{busy}; lsp.log() shows the server log"
            ) from None

    def request(self, method: str, params: Any = None, timeout: float | None = None) -> Any:
        """Send a raw LSP request and return its JSON result. Retries once on ContentModified."""
        try:
            return self._request(method, params, timeout)
        except LspError as e:
            if e.code != -32801:
                raise
            time.sleep(0.5)
            return self._request(method, params, timeout)

    def notify(self, method: str, params: Any = None) -> None:
        """Send a raw LSP notification."""
        self._send({"method": method, "params": params})

    def wait_ready(self, timeout: float = 120.0) -> bool:
        """Wait until no progress is running and the server was quiet for a while (jdtls: 3 s).
        Returns False on timeout."""
        end = time.monotonic() + timeout
        quiet = self._spec.quiet
        with self._cond:
            while self.alive:
                now = time.monotonic()
                if not self._progress and now - self._last_msg >= quiet:
                    return True
                if now >= end:
                    return False
                self._cond.wait(min(0.1, end - now))
        raise ServerExited(f"{self.lang} server exited; log: {self.log_path}\n{self.log(20)}")

    def log(self, tail: int = 50) -> str:
        """The last lines of the server's log (stderr and log messages)."""
        try:
            lines = _read(self.log_path).splitlines()
        except FileNotFoundError:
            return _Text("")
        return _Text("\n".join(lines[-tail:]))

    def close(self) -> None:
        """Shut the server down; kills its process group if it does not exit."""
        if self.alive:
            with contextlib.suppress(Exception):
                self._request("shutdown", None, timeout=5)
                self.notify("exit", None)
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._proc.wait(5)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(self._proc.pid, sig)
            except ProcessLookupError:
                break
            try:
                self._proc.wait(5)
                break
            except subprocess.TimeoutExpired:
                continue
        with contextlib.suppress(Exception):
            self._log.close()
        for k, v in list(_servers.items()):
            if v is self:
                del _servers[k]

    def _abs(self, path: str) -> str:
        return os.path.realpath(os.path.join(self.root, path))

    def _lang_id(self, path: str) -> str | None:
        return self._spec.exts.get(os.path.splitext(path)[1])

    def _doc(self, path: str) -> _Doc:
        """Open the file in the server (or return the open document)."""
        p = self._abs(path)
        d = self._docs.get(p)
        if d is not None:
            self._docs.move_to_end(p)
            return d
        st = _stat(p)
        if st is None:
            raise FileNotFoundError(p)
        text = _read(p)
        d = _Doc(p, text, _starts(text), 1, st, self._lang_id(p) or "plaintext")
        self.notify(
            "textDocument/didOpen",
            {"textDocument": {"uri": _uri(p), "languageId": d.lang_id, "version": 1, "text": text}},
        )
        self._docs[p] = d
        self._sent[p] = time.monotonic()
        while len(self._docs) > _MAX_OPEN:
            old = next((k for k in self._docs if k not in self._pinned and k != p), None)
            if old is None:
                break
            self._close_doc(old)
        return d

    def _close_doc(self, p: str) -> None:
        self._docs.pop(p, None)
        self._sent.pop(p, None)
        if self._spec.recheck:
            with self._cond:
                self._diags.pop(p, None)
        self.notify("textDocument/didClose", {"textDocument": {"uri": _uri(p)}})

    def _change(self, d: _Doc, text: str, saved: bool = False) -> None:
        """Send new text; saved=True when it is the disk text (jdtls builds other files only
        on didSave)."""
        d.version += 1
        d.text, d.starts = text, _starts(text)
        self.notify(
            "textDocument/didChange",
            {
                "textDocument": {"uri": _uri(d.path), "version": d.version},
                "contentChanges": [{"text": text}],
            },
        )
        if saved:
            self.notify("textDocument/didSave", {"textDocument": {"uri": _uri(d.path)}})
            self._written = True
        self._sent[d.path] = time.monotonic()

    def _git_state(self) -> tuple[tuple[int, int] | None, ...]:
        return tuple(_stat(f) for f in self._git_files)

    def _refresh(self) -> None:
        """Re-send open documents that changed on disk; after git changed HEAD or the index
        (checkout, switch, reset, stash), compare all files as sync() does."""
        if self._git_files:
            state = self._git_state()
            if state != self._git_seen:
                self._git_seen = state
                self.sync()  # open documents outside the snapshot are checked below
        for p, d in list(self._docs.items()):
            if p in self._pinned:
                continue
            st = _stat(p)
            if st is None:
                self._close_doc(p)
                self._snap.pop(p, None)
            elif st != d.stat:
                d.stat = st
                self._snap[p] = st
                text = _read(p)
                if text != d.text:
                    self._change(d, text, saved=True)

    def _snapshot(self) -> dict[str, tuple[int, int]]:
        snap = {}
        for rel in _list_files(self.root):
            p = os.path.join(self.root, rel)  # root is resolved already
            st = _stat(p)
            if st:
                snap[p] = st
        return snap

    def _parents(self, paths: Iterable[str]) -> set[str]:
        """The directories under the root that contain the files."""
        out: set[str] = set()
        for p in paths:
            d = os.path.dirname(p)
            while d.startswith(self.root + os.sep) and d not in out:
                out.add(d)
                d = os.path.dirname(d)
        return out

    def _files_changed(self, changed: dict[str, int]) -> None:
        # ty finds a new package only if it is told about the directory too.
        new_dirs = self._parents(p for p, k in changed.items() if k == 1)
        new_dirs -= self._parents(self._snap)
        events = dict.fromkeys(sorted(new_dirs), 1)
        for p, kind in changed.items():
            st = _stat(p)
            if st is None:
                self._snap.pop(p, None)
            else:
                self._snap[p] = st
            d = self._docs.get(p)
            if d is not None and p not in self._pinned:
                if st is None:
                    self._close_doc(p)
                else:
                    d.stat = st
                    text = _read(p)
                    if text != d.text:
                        self._change(d, text, saved=True)
                    continue
            events[p] = kind
        if events:
            self._watched(events)
            self._written = True

    def sync(self, paths: Iterable[str] | None = None) -> str:
        """Tell the server about files changed outside the session (git checkout, other tools).

        With paths, those files and the changed files in those directories; without, compares all
        files under the root with the last sync.
        """
        changed = {}
        dirs = [self.root + os.sep] if paths is None else []
        for path in paths or ():
            p = self._abs(path)
            if p in self._snap or os.path.isfile(p):
                changed[p] = 3 if not os.path.exists(p) else (2 if p in self._snap else 1)
            else:
                dirs.append(p + os.sep)
        if dirs:
            new = self._snapshot()
            for p in {*self._snap, *new}:
                if p.startswith(tuple(dirs)) and self._snap.get(p) != new.get(p):
                    changed[p] = 3 if p not in new else (2 if p in self._snap else 1)
        self._files_changed(changed)
        counts = collections.Counter(changed.values())
        return _Text(f"{counts[2]} changed, {counts[1]} created, {counts[3]} deleted")

    def _text_of(self, p: str, cache: dict[str, tuple[str, list[int]]]) -> tuple[str, list[int]]:
        if p not in cache:
            d = self._docs.get(p)
            if d is not None:
                cache[p] = (d.text, d.starts)
            else:
                try:
                    t = _read(p)
                except (OSError, ValueError):
                    t = ""
                cache[p] = (t, _starts(t))
        return cache[p]

    def _range_loc(
        self,
        uri: str,
        rng: dict[str, Any],
        raw: Any,
        cache: dict[str, tuple[str, list[int]]],
        cls: type[Location] = Location,
        **extra: Any,
    ) -> Any:
        p = _path(uri)
        text, starts = self._text_of(p, cache)
        s = _offset(text, starts, rng["start"]["line"], rng["start"]["character"], self.encoding)
        e = _offset(text, starts, rng["end"]["line"], rng["end"]["character"], self.encoding)
        return _loc(_rel(p, self.root), p, text, starts, s, e, raw, cls, **extra)

    def _symbol_loc(self, s: dict[str, Any], cache: dict[str, tuple[str, list[int]]]) -> Any:
        """The Location of the name of a workspace symbol. The range of the server can be the
        whole declaration (ty), whose start is not a valid target."""
        uri, rng = s["location"]["uri"], s["location"]["range"]
        text, starts = self._text_of(_path(uri), cache)
        a = _offset(text, starts, rng["start"]["line"], rng["start"]["character"], self.encoding)
        b = _offset(text, starts, rng["end"]["line"], rng["end"]["character"], self.encoding)
        last = _norm_symbol(s["name"]).rsplit(".", 1)[-1]
        m = re.compile(rf"(?<!\w){re.escape(last)}(?!\w)").search(text, a, max(b, a + 1))
        if m:
            a, b = m.span()
        p = _path(uri)
        return _loc(_rel(p, self.root), p, text, starts, a, b, s)

    def _locs(self, result: Any) -> Locations:
        if result is None:
            return Locations()
        items = result if isinstance(result, list) else [result]
        cache: dict[str, tuple[str, list[int]]] = {}
        out = Locations()
        for it in items:
            uri = it.get("uri") or it.get("targetUri")
            rng = it.get("range") or it.get("targetSelectionRange") or it.get("targetRange")
            out.append(self._range_loc(uri, rng, it, cache))
        return out

    def _diag(self, p: str, raw: dict[str, Any], text: str, starts: list[int]) -> Diagnostic:
        r = raw["range"]
        s = _offset(text, starts, r["start"]["line"], r["start"]["character"], self.encoding)
        e = _offset(text, starts, r["end"]["line"], r["end"]["character"], self.encoding)
        return _loc(
            _rel(p, self.root),
            p,
            text,
            starts,
            s,
            e,
            raw,
            Diagnostic,
            severity=_SEVERITY.get(raw.get("severity", 1), "error"),
            message=raw.get("message", ""),
            source=str(raw.get("source") or ""),
            code=str(raw.get("code") or ""),
        )

    def _need(self, cap: str) -> None:
        if not self.caps.get(cap):
            raise NotSupported(f"{self.lang} server does not support {cap}")

    def _target(self, target: Any) -> tuple[_Doc, int]:
        """Resolve a target to an open document and a string offset."""
        self._refresh()
        if isinstance(target, Location):
            d = self._doc(target.abspath or target.path)
            if target.line > len(d.starts):
                raise TargetNotFound(f"{target!r}: the file has {len(d.starts)} lines now")
            return d, d.starts[target.line - 1] + target.col - 1
        if not isinstance(target, str):
            raise TypeError(f"target must be str or Location, not {type(target).__name__}")
        if ":" not in target:
            return self._symbol_target(target)
        path, rest = target.split(":", 1)
        head, sep, tail = rest.partition(":")
        line = None
        if head.strip().isdigit():
            line = int(head)
            if not sep:
                raise ValueError(
                    f"{target!r}: add a needle or a column after the line: "
                    f"'{path}:{line}:name' or '{path}:{line}:col'"
                )
            if tail.strip().isdigit():
                d = self._doc(path)
                if line > len(d.starts):
                    raise TargetNotFound(f"{target!r}: the file has {len(d.starts)} lines")
                return d, min(
                    d.starts[line - 1] + int(tail) - 1, _line_end(d.text, d.starts, line - 1)
                )
            needle = tail
        else:
            needle = rest
        return self._needle_target(self._doc(path), needle, line, target)

    def _needle_target(
        self, d: _Doc, needle: str, line: int | None, target: str
    ) -> tuple[_Doc, int]:
        if not needle:
            raise ValueError(f"{target!r}: empty needle")
        body = re.escape(needle)
        if re.match(r"\w", needle):
            body = r"(?<!\w)" + body
        if re.search(r"\w\Z", needle):
            body += r"(?!\w)"
        idents = list(re.finditer(r"\w+", needle))
        anchor = idents[-1].start() if idents else 0
        lo, hi = 0, len(d.text)
        if line is not None:
            if line > len(d.starts):
                raise TargetNotFound(f"{target!r}: the file has {len(d.starts)} lines")
            lo, hi = d.starts[line - 1], _line_end(d.text, d.starts, line - 1)
        offs = [m.start() + anchor for m in re.compile(body).finditer(d.text, lo, hi)]
        if not offs:
            raise TargetNotFound(f"{target!r}: text not found in {_rel(d.path, self.root)}")
        if line is not None and len(offs) == 1:
            return d, offs[0]
        if len(offs) > 50 and line is None:
            raise TargetNotFound(
                f"{target!r}: {len(offs)} occurrences in {_rel(d.path, self.root)}; "
                "give the line: 'path:line:needle'"
            )
        groups: dict[Any, list[int]] = {}
        defs: dict[Any, tuple[str, dict[str, Any]]] = {}  # group -> (uri, range of definition)
        for off in offs:
            res = self.request(
                "textDocument/definition",
                {
                    "textDocument": {"uri": _uri(d.path)},
                    "position": _position(d.text, d.starts, off, self.encoding),
                },
            )
            locs = res if isinstance(res, list) else ([res] if res else [])
            if not locs:
                continue
            first = locs[0]
            rng = first.get("targetSelectionRange") or first.get("range") or {}
            key = (
                first.get("uri") or first.get("targetUri"),
                json.dumps(rng.get("start"), sort_keys=True),
            )
            groups.setdefault(key, []).append(off)
            defs.setdefault(key, (key[0], rng))
        if len(groups) > 1:
            groups = self._drop_constructors(d, groups, defs)
        if len(groups) == 1:
            key, g = next(iter(groups.items()))
            return d, self._declaration_occurrence(d, g, defs[key])
        if not groups:
            if line is not None:
                return d, offs[0]
            raise TargetNotFound(
                f"{target!r}: {len(offs)} occurrences, none resolves to a symbol "
                "(comments or strings?); use 'path:line:col'"
            )
        rel = _rel(d.path, self.root)
        width = len(idents[-1].group()) if idents else 0
        firsts = [self._declaration_occurrence(d, g, defs[k]) for k, g in groups.items()]
        cands = Locations(_loc(rel, d.path, d.text, d.starts, o, o + width) for o in firsts)
        raise AmbiguousTarget(target, cands)

    def _declaration_occurrence(
        self, d: _Doc, occurrences: list[int], definition: tuple[str, dict[str, Any]]
    ) -> int:
        """The occurrence at the definition itself when it is in this file (the declaration,
        not a comment or import that resolves to it), else the first one."""
        uri, rng = definition
        if rng and _path(uri) == d.path:
            s = _offset(
                d.text, d.starts, rng["start"]["line"], rng["start"]["character"], self.encoding
            )
            e = _offset(
                d.text, d.starts, rng["end"]["line"], rng["end"]["character"], self.encoding
            )
            for o in occurrences:
                if o == s or s <= o < e:  # LSP ranges are half-open
                    return o
        return occurrences[0]

    def _drop_constructors(
        self,
        d: _Doc,
        groups: dict[Any, list[int]],
        defs: dict[Any, tuple[str, dict[str, Any]]],
    ) -> dict[Any, list[int]]:
        """A class name resolves to the class and to its constructors (jdtls). When exactly one
        group is a type and every other group is one of its constructors, all declared in one
        file, keep the type. Anything else stays ambiguous."""
        if not self.caps.get("documentSymbolProvider"):
            return groups
        def_paths = {_path(uri) for k, (uri, rng) in defs.items() if k in groups and rng}
        if len(def_paths) != 1 or len(defs) < len(groups):
            return groups
        def_path = def_paths.pop()
        if not def_path.startswith("/"):
            return groups  # jdt:// and other non-file definitions
        self._doc(def_path)
        tree = self.request(
            "textDocument/documentSymbol", {"textDocument": {"uri": _uri(def_path)}}
        )
        if not tree or "location" in tree[0]:  # flat SymbolInformation[] has no nesting
            return groups

        def pos(p: dict[str, int]) -> tuple[int, int]:
            return p["line"], p["character"]

        def within(p: dict[str, int], r: dict[str, Any]) -> bool:
            return pos(r["start"]) <= pos(p) <= pos(r["end"])

        nodes: list[tuple[dict[str, Any], dict[str, Any] | None]] = []  # (symbol, parent)

        def walk(items: list[dict[str, Any]], parent: dict[str, Any] | None) -> None:
            for n in items:
                nodes.append((n, parent))
                walk(n.get("children") or [], n)

        walk(tree, None)
        kinds: dict[Any, tuple[str, dict[str, Any], dict[str, Any] | None]] = {}
        for key, (_, rng) in defs.items():
            if key not in groups:
                continue
            hit = [
                (n, parent)
                for n, parent in nodes
                if within(rng["start"], n.get("selectionRange") or n["range"])
            ]
            if not hit:
                return groups
            n, parent = hit[-1]  # innermost
            k = n.get("kind", 0)
            kinds[key] = (_KINDS[k - 1] if 0 < k <= len(_KINDS) else "?", n, parent)
        types = [k for k, (kind, _, _) in kinds.items() if kind in _TYPE_KINDS]
        if len(types) != 1:
            return groups
        _, tnode, _ = kinds[types[0]]
        for k, (kind, n, parent) in kinds.items():
            if k == types[0]:
                continue
            if kind != "constructor" or parent is not tnode:
                return groups
            if _norm_symbol(n["name"]) != _norm_symbol(tnode["name"]):
                return groups
        return {types[0]: groups[types[0]]}

    def _symbol_target(self, name: str) -> tuple[_Doc, int]:
        self._need("workspaceSymbolProvider")
        last = name.rsplit(".", 1)[-1]
        res = self.request("workspace/symbol", {"query": last}) or []
        seen, matches = set(), []
        for s in res:
            loc = s.get("location") or {}
            if "range" not in loc or not _sym_match(s, name):
                continue
            key = (loc["uri"], json.dumps(loc["range"]["start"], sort_keys=True))
            if key not in seen:
                seen.add(key)
                matches.append(s)
        if not matches and "." in name:
            matches = self._contained(name)
        inside = [s for s in matches if _path(s["location"]["uri"]).startswith(self.root + os.sep)]
        if inside:  # gopls and jdtls also list the SDK and dependencies
            matches = inside
        if not matches:
            raise TargetNotFound(
                f"no symbol {name!r} from workspace/symbol (it often skips locals, parameters "
                "and, on some servers, unexported names); use 'path:needle' or 'path:line:needle'"
            )
        cache: dict[str, tuple[str, list[int]]] = {}
        if len(matches) > 1:
            cands = Locations(
                self._symbol_loc(s, cache)
                for s in matches
            )
            raise AmbiguousTarget(name, cands)
        loc = self._symbol_loc(matches[0], cache)
        d = self._doc(loc.abspath)
        return d, d.starts[loc.line - 1] + loc.col - 1

    def _contained(self, name: str) -> list[dict[str, Any]]:
        """Symbols `C.m` that workspace/symbol does not list (jdtls lists only types) or lists
        without containerName (ty): find `C`, then `m` among its children in documentSymbol."""
        container, last = name.rsplit(".", 1)
        clast = container.rsplit(".", 1)[-1]
        outers = [
            s
            for s in self.request("workspace/symbol", {"query": clast}) or []
            if "range" in (s.get("location") or {}) and _sym_match(s, container)
        ]
        if not outers and "." in container:  # ty: no containerName to match "Outer.Inner"
            outers = self._contained(container)
        found: list[dict[str, Any]] = []
        for uri in dict.fromkeys(c["location"]["uri"] for c in outers):
            if uri.startswith("file:"):
                self._doc(_path(uri))  # some servers answer documentSymbol only for open files
            starts = [
                (
                    c["location"]["range"]["start"]["line"],
                    c["location"]["range"]["start"]["character"],
                )
                for c in outers
                if c["location"]["uri"] == uri
            ]
            tree = self.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}}) or []
            flat = bool(tree) and "location" in tree[0]
            if flat:  # SymbolInformation[]: children by containerName
                for s in tree:
                    cn = _norm_symbol(s.get("containerName", ""))
                    if _norm_symbol(s["name"]) == last and (
                        cn == clast or cn.endswith("." + clast)
                    ):
                        found.append(s)
                continue

            def walk(items: list[dict[str, Any]], uri: str, starts: list[tuple[int, int]]) -> None:
                for n in items:
                    r = n["range"]
                    lo = (r["start"]["line"], r["start"]["character"])
                    hi = (r["end"]["line"], r["end"]["character"])
                    if _norm_symbol(n["name"]) == clast and any(lo <= p <= hi for p in starts):
                        for ch in n.get("children") or []:
                            if _norm_symbol(ch["name"]) == last:
                                rng = ch.get("selectionRange") or ch["range"]
                                found.append({**ch, "location": {"uri": uri, "range": rng}})
                    walk(n.get("children") or [], uri, starts)

            walk(tree, uri, starts)
        return found

    def _params(self, target: Any) -> tuple[_Doc, int, dict[str, Any]]:
        d, off = self._target(target)
        return (
            d,
            off,
            {
                "textDocument": {"uri": _uri(d.path)},
                "position": _position(d.text, d.starts, off, self.encoding),
            },
        )

    def definition(self, target: Any) -> Locations:
        """Where the symbol at the target is defined."""
        return self._locs(self.request("textDocument/definition", self._params(target)[2]))

    def references(self, target: Any, decl: bool = True) -> Locations:
        """All references to the symbol at the target (with its declaration if decl)."""
        self._need("referencesProvider")
        p = {**self._params(target)[2], "context": {"includeDeclaration": decl}}
        return self._locs(self.request("textDocument/references", p, timeout=120))

    def implementations(self, target: Any) -> Locations:
        """Implementations of an interface or abstract method."""
        self._need("implementationProvider")
        return self._locs(
            self.request("textDocument/implementation", self._params(target)[2], timeout=120)
        )

    def callers(self, target: Any) -> Locations:
        """Call sites of the function at the target (incoming call hierarchy)."""
        out, cache = Locations(), {}
        for call in self._calls("incomingCalls", target):
            frm = call["from"]
            for r in call.get("fromRanges") or [frm["selectionRange"]]:
                out.append(self._range_loc(frm["uri"], r, call, cache))
        return out

    def callees(self, target: Any, outside: bool = False) -> Locations:
        """Definitions of the functions that the function at the target calls. Only files under
        the root unless outside=True, which adds the standard library and dependencies."""
        out, cache = Locations(), {}
        for call in self._calls("outgoingCalls", target):
            to = call["to"]
            if outside or _path(to["uri"]).startswith(self.root + os.sep):
                out.append(self._range_loc(to["uri"], to["selectionRange"], call, cache))
        return out

    def _calls(self, direction: str, target: Any) -> list[dict[str, Any]]:
        self._need("callHierarchyProvider")
        items = self.request("textDocument/prepareCallHierarchy", self._params(target)[2]) or []
        out = []
        for item in items:
            out += self.request(f"callHierarchy/{direction}", {"item": item}, timeout=120) or []
        return out

    def symbols(self, query: str, outside: bool = False) -> Locations:
        """Workspace symbols matching the query (servers match fuzzily); text is
        'kind name  (container)'. Only files under the root unless outside=True."""
        self._need("workspaceSymbolProvider")
        self._refresh()
        out, cache = Locations(), {}
        for s in self.request("workspace/symbol", {"query": query}) or []:
            loc = s.get("location") or {}
            if "range" not in loc:
                continue
            if not outside and not _path(loc["uri"]).startswith(self.root + os.sep):
                continue
            base = self._symbol_loc(s, cache)
            kind = _KINDS[s.get("kind", 1) - 1] if 0 < s.get("kind", 0) <= len(_KINDS) else "?"
            container = f"  ({s['containerName']})" if s.get("containerName") else ""
            out.append(dataclasses.replace(base, text=f"{kind} {s['name']}{container}"))
        return out

    def outline(self, path: str) -> str:
        """The symbols of a file as an indented tree with line numbers."""
        self._need("documentSymbolProvider")
        self._refresh()
        d = self._doc(path)
        res = self.request("textDocument/documentSymbol", {"textDocument": {"uri": _uri(d.path)}})
        lines: list[str] = []

        def kind(s: dict[str, Any]) -> str:
            k = s.get("kind", 0)
            return _KINDS[k - 1] if 0 < k <= len(_KINDS) else "?"

        def walk(items: list[dict[str, Any]], depth: int) -> None:
            for s in items:
                r = s.get("selectionRange") or s.get("range") or s["location"]["range"]
                detail = f" {s['detail']}" if s.get("detail") else ""
                lines.append(
                    f"{r['start']['line'] + 1:>5}  {'  ' * depth}{kind(s)} {s['name']}{detail}"
                )
                walk(s.get("children") or [], depth + 1)

        walk(res or [], 0)
        return _Text("\n".join(lines))

    def hover(self, target: Any) -> str:
        """Hover text (signature, docs) for the symbol at the target."""
        res = self.request("textDocument/hover", self._params(target)[2])
        if not res:
            return _Text("")
        c = res.get("contents")
        parts = c if isinstance(c, list) else [c]
        out = []
        for x in parts:
            out.append(x if isinstance(x, str) else x.get("value", ""))
        return _Text("\n".join(out).strip())

    def _pull(self, d: _Doc) -> list[dict[str, Any]]:
        res = self.request("textDocument/diagnostic", {"textDocument": {"uri": _uri(d.path)}})
        items = (res or {}).get("items", [])
        with self._cond:
            self._diags[d.path] = items
            self._published[d.path] = time.monotonic()
        return items

    def _wait_published(self, paths: list[str], wait: float, quiet: float = 0.3) -> None:
        """Wait until each path was published after its last change, then `quiet` s without new
        publishes; at most `wait` s."""
        end = time.monotonic() + wait
        with self._cond:
            while time.monotonic() < end and self.alive:
                now = time.monotonic()
                done = all(self._published.get(p, -1) >= self._sent.get(p, 0) for p in paths)
                last = max(self._published.values(), default=0)
                if done and now - last >= quiet:
                    return
                self._cond.wait(min(0.05, end - now))

    def _collect(
        self,
        min_severity: str,
        texts: dict[str, str] | None = None,
        paths: Iterable[str] | None = None,
    ) -> Diagnostics:
        limit = _SEVERITY_RANK[min_severity]
        cache: dict[str, tuple[str, list[int]]] = {}
        for p, t in (texts or {}).items():
            cache[p] = (t, _starts(t))
        out = Diagnostics()
        with self._cond:
            items = {p: list(v) for p, v in self._diags.items()}
        for p in sorted(items if paths is None else paths):
            text, starts = self._text_of(p, cache)
            for raw in items.get(p, []):
                if _SEVERITY_RANK.get(_SEVERITY.get(raw.get("severity", 1), "error"), 1) <= limit:
                    out.append(self._diag(p, raw, text, starts))
        return out

    def _recheck(self, paths: Iterable[str]) -> None:
        """Re-send documents unchanged, so a server without auto-build (jdtls) checks them
        again against the other documents."""
        for p in paths:
            d = self._docs.get(p)
            if d is not None:
                self._change(d, d.text)

    def _recheck_written(self, wait: float) -> bool:
        if not (self._spec.recheck and self._written):
            return False
        self._written = False
        changed = self._unpublished()
        # Re-sent together with the changed files, jdtls can check them against the old text
        # and then publish nothing more: let it publish the changed files first.
        if changed:
            self._wait_published(changed, wait)
        self._recheck([p for p in self._docs if p not in self._pinned and p not in changed])
        return True

    def _unpublished(self) -> list[str]:
        """Open documents sent since the server last published diagnostics for them."""
        return [p for p, t in self._sent.items() if self._published.get(p, -1) < t]

    def diagnostics(
        self,
        path: str | Iterable[str] | None = None,
        wait: float | None = None,
        min_severity: str = "warning",
    ) -> Diagnostics:
        """Diagnostics of a file or of several (opened if needed, such as
        `lsp.diagnostics(refs.files())`), or all diagnostics the server published.

        After files were written (WorkspaceEdit.apply, sync), jdtls's open documents are
        re-sent first: without auto-build it checks only open documents, and does not check
        them again by itself."""
        wait = self._spec.wait if wait is None else wait
        self._refresh()
        rechecked = self._recheck_written(wait)
        pull = bool(self.caps.get("diagnosticProvider"))
        if path is None:
            if pull:
                for d in list(self._docs.values()):
                    self._pull(d)
            else:
                pending = self._unpublished()
                if pending or rechecked:
                    self._wait_published(pending, wait)
            return self._collect(min_severity)
        paths = [path] if isinstance(path, str) else list(path)
        docs = [self._doc(p) for p in paths]
        if pull:
            for d in docs:
                self._pull(d)
        else:
            self._wait_published([d.path for d in docs], wait)
        return self._collect(min_severity, paths=list(dict.fromkeys(d.path for d in docs)))

    def check(
        self,
        edits: WorkspaceEdit | dict[str, str],
        wait: float | None = None,
        min_severity: str = "warning",
        also: Iterable[str] = (),
    ) -> Diagnostics:
        """Diagnostics that edits would add, without writing to disk.

        `edits` is a WorkspaceEdit or {path: new_text}. Sends the new text to the server,
        collects the diagnostics, then restores the disk text. gopls reports errors in other
        files by itself; ty, TypeScript and jdtls only for open files: pass their paths in
        `also` (`also=lsp.references(t).files()`); jdtls gets them re-sent after the change.
        Edits that create, move or delete files raise NotSupported: apply() them and use
        diagnostics(), and undo() to go back.
        """
        if isinstance(edits, WorkspaceEdit):
            files = list(edits._files.values())
            if any(f.dest or f.delete or f.text is None for f in files):
                raise NotSupported(
                    "check() cannot simulate file creates, moves or deletes; apply() the edit, "
                    "call lsp.diagnostics(), and edit.undo() to go back"
                )
            stale = [_rel(f.path, self.root) for f in files if _disk_sha(f.path) != f.sha]
            if stale:
                raise StaleFile(stale)
            new: dict[str, str] = {f.path: f.new_text() for f in files}
        else:
            new = {self._abs(p): t for p, t in edits.items()}
        new = {p: t for p, t in new.items() if self._lang_id(p)}
        if not new:
            return Diagnostics()
        wait = self._spec.wait if wait is None else wait
        self._refresh()
        self._recheck_written(wait)
        pull = bool(self.caps.get("diagnosticProvider"))
        extra = [q for q in (self._abs(x) for x in also) if q not in new and self._lang_id(q)]
        recheck = extra if self._spec.recheck else []
        watch = list(new) + extra
        opened = [p for p in watch if p not in self._docs]
        baseline: dict[str, list[dict[str, Any]]] = {}
        try:
            self._pinned |= set(watch)
            docs = {p: self._doc(p) for p in new}
            for q in extra:
                self._doc(q)
            if pull:
                for d in list(self._docs.values()):
                    self._pull(d)
            else:
                # jdtls can publish a newly opened file twice; a late one must not be taken for
                # the result of the change
                settle = 1.0 if opened and self._spec.recheck else 0.3
                self._wait_published(watch, max(wait, settle + 0.5), quiet=settle)
            before = self._collect(min_severity)
            with self._cond:
                baseline = {p: list(self._diags.get(p, [])) for p in opened}
            for p, d in docs.items():
                self._change(d, new[p])
            if recheck:
                self._wait_published(list(new), wait)  # as in _recheck_written()
                self._recheck(recheck)
            if pull:
                for d in list(self._docs.values()):
                    self._pull(d)
            else:
                self._wait_published(watch, wait)
            after = self._collect(min_severity, texts=new)
        finally:
            restored = []
            for p in new:
                d = self._docs.get(p)
                if d is not None:
                    text = _read(p)
                    if text != d.text:
                        self._change(d, text)
                        restored.append(p)
                    d.stat = _stat(p) or d.stat
            keep = [q for q in recheck if q not in opened]
            if keep:  # back to the disk text, re-sent after it as in the try block
                if restored:
                    self._wait_published(restored, wait)
                self._recheck(keep)
            self._pinned -= set(watch)
            for p in opened:
                self._close_doc(p)
                # a closed file may get no new publish: keep the diagnostics of the disk text
                with self._cond:
                    if self._spec.recheck:
                        pass  # _close_doc() dropped them: only open documents are checked
                    elif p in baseline:
                        self._diags[p] = baseline[p]
                    else:
                        self._diags.pop(p, None)

        def key(x: Diagnostic) -> tuple[str, str, str, str]:
            return x.path, x.severity, x.message, x.text

        base = collections.Counter(key(x) for x in before)
        out = Diagnostics()
        for x in after:
            k = key(x)
            if base[k]:
                base[k] -= 1
            else:
                out.append(x)
        return out

    def actions(self, target: Any, only: str | None = None) -> Actions:
        """What the server offers to change: quick fixes for a Diagnostic, fixes and refactorings
        at another target, or for a path the source actions of the file, such as organizing the
        imports. `only` is a kind, such as "quickfix" or "source.organizeImports"."""
        self._need("codeActionProvider")
        diags: list[dict[str, Any]] = []
        if isinstance(target, Diagnostic):
            d, rng = self._doc(target.abspath), target.raw["range"]
            diags = [target.raw]
        elif isinstance(target, str) and os.path.isfile(self._abs(target)):
            self._refresh()
            d = self._doc(target)
            only = only or "source"
            end = _position(d.text, d.starts, len(d.text), self.encoding)
            rng = {"start": {"line": 0, "character": 0}, "end": end}
        else:
            d, _, params = self._params(target)
            pos = params["position"]
            rng = {"start": pos, "end": pos}
            diags = [
                x.raw
                for x in self.diagnostics(d.path, min_severity="hint")
                if x.raw["range"]["start"]["line"] <= pos["line"] <= x.raw["range"]["end"]["line"]
            ]
        res = self.request(
            "textDocument/codeAction",
            {
                "textDocument": {"uri": _uri(d.path)},
                "range": rng,
                "context": {"diagnostics": diags, **({"only": [only]} if only else {})},
            },
            timeout=60,
        )
        # The others only run a command, such as opening the documentation in a browser.
        return Actions(
            Action(a["title"], a.get("kind", ""), a, self)
            for a in res or []
            if (a.get("edit") or a.get("data") is not None) and not a.get("disabled")
        )

    def move(self, old: str, new: str) -> WorkspaceEdit:
        """A WorkspaceEdit that moves a file or directory and updates the imports of it. gopls
        does not offer this: rename the package instead."""
        ops = (self.caps.get("workspace") or {}).get("fileOperations") or {}
        if not ops.get("willRename"):
            raise NotSupported(
                f"{self.lang} server cannot update imports for a move; rename() the package"
            )
        src, dst = self._abs(old), self._abs(new)
        if not os.path.exists(src):
            raise FileNotFoundError(src)
        self._refresh()
        op = {"oldUri": _uri(src), "newUri": _uri(dst)}
        we = self._will_rename(op, dst)
        edit = self._edit(we or {})
        edit._add_workspace_edit({"documentChanges": [{"kind": "rename", **op}]}, self.encoding)
        return edit

    def _will_rename(self, op: dict[str, str], dst: str) -> dict[str, Any] | None:
        def ask() -> dict[str, Any] | None:
            return self.request("workspace/willRenameFiles", {"files": [op]}, timeout=120)

        new = sorted(d for d in self._parents([dst]) if not os.path.exists(d))
        if self.lang != "java" or not dst.endswith(".java") or not new:
            return ask()
        # jdtls returns no edits for a package that does not exist, so it exists while we ask.
        # jdtls notices the directory a moment after the event.
        os.makedirs(new[-1])
        try:
            self._watched({d: 1 for d in new})
            end = time.time() + 5
            while not (we := ask()) and time.time() < end:
                time.sleep(0.1)
        finally:
            for d in reversed(new):
                os.rmdir(d)
            self._watched({d: 3 for d in new})
        if not we:
            raise LspError(0, f"no edits for the new package of {dst}", "willRenameFiles")
        return we

    def _watched(self, kinds: dict[str, int]) -> None:
        events = [{"uri": _uri(p), "type": k} for p, k in kinds.items()]
        self.notify("workspace/didChangeWatchedFiles", {"changes": events})

    def _edit(self, we: dict[str, Any]) -> WorkspaceEdit:
        edit = WorkspaceEdit(self.root, we)
        edit._add_workspace_edit(we, self.encoding)
        return edit

    def rename(self, target: Any, new_name: str, *, text: bool = True) -> WorkspaceEdit:
        """A WorkspaceEdit with the server's rename edits. With text=True, `edit.leftovers` lists
        other whole-word occurrences of the old name (strings, comments, build files, docs,
        config) that the server did not change; edit.take(locs) adds chosen ones."""
        self._need("renameProvider")
        d, off, params = self._params(target)
        m = None
        for m in re.finditer(r"\w+", d.text[max(0, off - 200) : off + 200]):
            if m.start() <= off - max(0, off - 200) < m.end():
                break
            m = None
        old = m.group() if m else ""
        we = self.request("textDocument/rename", {**params, "newName": new_name}, timeout=120)
        if not we:
            raise TargetNotFound(f"{target!r}: the server cannot rename this")
        edit = self._edit(we)
        edit._rename = (old, new_name)
        if text and old:
            hits = []
            for h in _find(old, self.root):
                f = edit._files.get(h.abspath)
                if f is not None and f.text is not None:
                    starts = _starts(f.text)
                    s = starts[h.line - 1] + h.col - 1
                    e = starts[h.end_line - 1] + h.end_col - 1
                    if any(s < e2 and s2 < e for s2, e2, _ in f.edits):
                        continue
                hits.append(h)

            def rank(h: Location) -> int:
                if re.search(rf"\w[./]{re.escape(old)}(?!\w)", h.text):
                    return 0  # qualified name: pkg.Name, path/Name
                return 1 if not self._lang_id(h.path) else 2

            edit.leftovers = Locations(sorted(hits, key=rank))
        return edit


def _norm_symbol(name: str) -> str:
    name = re.sub(r"\s+<[^()]*>$", "", name)  # jdtls generic method: call(Function<C, T>) <T>
    if name.endswith(")") and "(" in name[1:]:
        name = name[: name.index("(", 1)]  # jdtls: fromMap(Map<String,String>)
    name = re.sub(r"^\(\*?([^)]*)\)", r"\1", name)  # gopls: (*T).Method
    return re.sub(r"<.*>$", "", name)


def _sym_match(s: dict[str, Any], query: str) -> bool:
    n = _norm_symbol(s.get("name", ""))
    fulls = [n]
    if s.get("containerName"):
        fulls.append(f"{s['containerName']}.{n}")
    return any(f == query or f.endswith("." + query) for f in fulls)


def start(
    root: str = ".",
    lang: str | None = None,
    *,
    wait: bool = True,
    timeout: float = 120.0,
    cmd: list[str] | None = None,
    settings: dict[str, Any] | None = None,
    init_options: dict[str, Any] | None = None,
) -> Server:
    """Start the language server for a project root, or return the running one.

    lang: "java", "go", "typescript" or "python"; detected from root markers if None.
    wait: return when the server has finished indexing (jdtls: 15-40 s); else call wait_ready().
    """
    root = os.path.realpath(root)
    lang = lang or _detect(root)
    if lang not in _LANGS:
        raise ValueError(f"unknown lang {lang!r}; one of {sorted(_LANGS)}")
    srv = _servers.get((root, lang))
    if srv is None or not srv.alive:
        srv = Server(root, lang, cmd, settings, init_options)
        _servers[(root, lang)] = srv
    if wait and not srv.wait_ready(timeout):
        print(
            f"lspd.start: {lang} server still indexing after {timeout}s; lsp.wait_ready() waits "
            "longer",
            flush=True,
        )
    return srv


def servers() -> list[Server]:
    """Running servers."""
    return [s for s in _servers.values() if s.alive]


def stop_all() -> None:
    """Close all servers, in parallel."""
    threads = [threading.Thread(target=s.close, daemon=True) for s in list(_servers.values())]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)


if not globals().get("_atexit_registered"):
    atexit.register(stop_all)
    _atexit_registered = True
