"""CodeQL from a pysess session: one database, many queries, a warm query server.

Usage: see the codeql SKILL.md.

Stdlib only. Import it with `pysess.import_file("codeql_driver.py", name="cqld")` and use
`cqld.CodeQL`. Imports are aliased (`_json`), so running the file in the session's globals
instead does not let caller variables (json = ...) shadow them.

Checks (run after editing):
    uvx ruff format --line-length 100 codeql_driver.py
    uvx ruff check --line-length 100 --select E,W,F,I,UP,B,SIM codeql_driver.py
    uvx ty check codeql_driver.py
"""

from __future__ import annotations

import atexit as _atexit
import glob as _glob
import hashlib as _hashlib
import io as _io
import json as _json
import os as _os
import re as _re
import shutil as _shutil
import signal as _signal
import subprocess as _subprocess
import tempfile as _tempfile
import threading as _threading
import time as _time
from typing import Any, NamedTuple
from typing import cast as _cast

__all__ = ["Alert", "Cli", "CodeQL", "CodeQLError", "Rows", "db_path", "find_codeql", "status"]

_WORK = _os.path.join(_tempfile.gettempdir(), "codeql-driver")
_RESULT_TYPES = {
    0: "success",
    1: "error",
    2: "compilation error",
    3: "out of memory",
    4: "timeout",
    5: "cancelled",
}


def _stop(proc: _subprocess.Popen) -> None:
    """Stop the launcher and its JVM: `codeql` is a shell script, so signal the process group."""
    try:
        _os.killpg(proc.pid, _signal.SIGTERM)
        proc.wait(10)
    except ProcessLookupError:
        pass
    except _subprocess.TimeoutExpired:
        _os.killpg(proc.pid, _signal.SIGKILL)
        proc.wait()


class CodeQLError(Exception):
    """A CodeQL command or query failed; the message has CodeQL's own error text."""


def find_codeql() -> str:
    """Path of the codeql launcher: $CODEQL, the newest gh-codeql download, or codeql on PATH.

    The gh-managed binary is preferred over `gh codeql`: the gh wrapper adds a process per call.
    """
    if _os.environ.get("CODEQL"):
        return _os.environ["CODEQL"]
    gh = _os.path.expanduser("~/.local/share/gh/extensions/gh-codeql/dist/release/v*/codeql")
    found = sorted(_glob.glob(gh), key=lambda p: [int(x) for x in _re.findall(r"\d+", p)[-3:]])
    if found:
        return found[-1]
    on_path = _shutil.which("codeql")
    if on_path:
        return on_path
    raise CodeQLError(
        "codeql not found: gh extensions install github/gh-codeql && gh codeql version"
    )


class Cli:
    """codeql CLI commands in one JVM (`codeql execute cli-server`): no JVM start per command.

    cli("database", "create", ...) returns stdout; CodeQLError with stderr on failure.
    """

    def __init__(self, codeql: str | None = None) -> None:
        self.codeql = codeql or find_codeql()
        _os.makedirs(_WORK, exist_ok=True)
        self._log = open(_os.path.join(_WORK, "cli-server.log"), "ab")  # noqa: SIM115
        self._lock = _threading.Lock()
        self._start()
        _atexit.register(self.close)

    def _start(self) -> None:
        self._proc = _subprocess.Popen(
            [self.codeql, "execute", "cli-server"],
            stdin=_subprocess.PIPE,
            stdout=_subprocess.PIPE,
            stderr=self._log,
            start_new_session=True,
        )

    def __call__(self, *args: str) -> str:
        """Run one codeql command (arguments without the leading `codeql`)."""
        with self._lock:
            if self._proc.poll() is not None:
                self._start()  # a fatal error ends the server; start a new one
            pos = self._log.tell()
            assert self._proc.stdin and self._proc.stdout
            self._proc.stdin.write(_json.dumps(list(args)).encode() + b"\0")
            self._proc.stdin.flush()
            out = b""
            while not out.endswith(b"\0"):
                chunk = _cast(_io.BufferedReader, self._proc.stdout).read1(65536)
                if not chunk:
                    break
                out += chunk
        self._log.flush()
        with open(self._log.name, "rb") as f:
            f.seek(pos)
            err = f.read().decode("utf-8", "replace")
        if not out.endswith(b"\0"):
            raise CodeQLError(f"codeql {' '.join(args[:2])}: {err.strip()[-3000:]}")
        if "A fatal error occurred" in err or _re.search(r"^ERROR:", err, _re.M):
            raise CodeQLError(err.strip()[-3000:])
        return out[:-1].decode("utf-8", "replace")

    def close(self) -> None:
        """Stop the cli-server JVM."""
        _stop(self._proc)


class Alert(NamedTuple):
    """One result of `analyze`: rule id, message, location and the data flow path (path queries)."""

    rule: str
    message: str
    file: str
    line: int
    path: list[str]

    def __repr__(self) -> str:
        return f"{self.file}:{self.line}: [{self.rule}] {self.message}"


class Rows(list):
    """Result rows of a query: list of tuples, `columns` has the column names.

    Elements with a location are 'text @ file:line'. print(rows) shows a table.
    """

    columns: list[str]
    seconds: float

    def __str__(self) -> str:
        cells = [[str(c) for c in self.columns]] + [[str(v) for v in r] for r in self]
        widths = [max(len(r[i]) for r in cells) for i in range(len(self.columns))]
        lines = ["  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)) for r in cells]
        lines.insert(1, "  ".join("-" * w for w in widths))
        return "\n".join(lines)

    def __repr__(self) -> str:
        head = f"<Rows {len(self)} rows, {self.seconds}s, columns={self.columns}>"
        return head + "".join(f"\n  {r}" for r in self[:20]) + ("\n  ..." if len(self) > 20 else "")


def _entity(v: Any, src: str) -> Any:
    if not isinstance(v, dict):
        return v
    label = v.get("label", "")
    uri = (v.get("url") or {}).get("uri", "")
    line = (v.get("url") or {}).get("startLine")
    if uri and line:
        path = uri.removeprefix("file://")
        path = _os.path.relpath(path, src) if src and path.startswith(src) else path
        return f"{label} @ {path}:{line}"
    return label


def db_path(src: str, language: str) -> str:
    """Default database dir of `src`: <tempdir>/codeql-driver/db/<name>-<language>-<hash>."""
    src = _os.path.abspath(src)
    name = _os.path.basename(src.rstrip("/"))
    digest = _hashlib.sha1(src.encode()).hexdigest()[:8]
    return _os.path.join(_WORK, "db", f"{name}-{language}-{digest}")


# Extracted source files: Go and Java write one trap/<lang>/<realpath of file>.trap.gz per file
# (Python: flat hashed names mixed with stdlib, not countable).
_SOURCE_EXT = {"go": ".go", "java": ".java"}
_source_counts: dict[str, int] = {}


def _count_sources(src: str, ext: str) -> int:
    """Source files the extractor sees, counted once per tree (skips tests and hidden/vendored)."""
    key = f"{src}|{ext}"
    if key not in _source_counts:
        n = 0
        for _root, dirs, files in _os.walk(src):
            dirs[:] = [
                d
                for d in dirs
                if not d.startswith((".", "_")) and d not in ("testdata", "node_modules", "vendor")
            ]
            n += sum(1 for f in files if f.endswith(ext) and not f.endswith("_test" + ext))
        _source_counts[key] = n
    return _source_counts[key]


def _minutes(seconds: float) -> str:
    return f"{int(seconds) // 60}m{int(seconds) % 60:02d}s"


def status(src: str, language: str, db: str | None = None) -> str:
    """One line on a database build, read from its directory; for a build running elsewhere.

    fut = pysess.bg(cqld.CodeQL, src, "go"); cqld.status(src, "go") -> 'extracting 612/~951
    files, 3m10s'. Phases: preparing (autobuild), extracting, importing, finished. Success or
    failure: the Future. Best effort: parts the directory does not show are left out.
    """
    db = db or db_path(src, language)
    if not _os.path.isdir(db):
        return "no database"
    try:
        start = _os.path.getmtime(_os.path.join(db, "baseline-info.json"))
    except OSError:
        start = _os.path.getmtime(db)
    trap = _os.path.join(db, "trap")
    zipped = _os.path.join(db, "src.zip")
    if _os.path.exists(zipped) and not _os.path.exists(trap):
        line = f"finished in {_minutes(_os.path.getmtime(zipped) - start)}"
    else:
        if _os.path.isdir(_os.path.join(db, f"db-{language}")):
            phase = "importing"
        elif _os.path.isdir(trap):
            phase = "extracting"
            ext = _SOURCE_EXT.get(language)
            root = _os.path.realpath(src)
            done = 0
            for dirpath, _dirs, files in _os.walk(trap):
                if ext and (dirpath + _os.sep).find(root + _os.sep) >= 0:
                    done += sum(1 for f in files if f.endswith(ext + ".trap.gz"))
            if ext:
                phase += f" {done}/~{_count_sources(root, ext)} files"
        else:
            phase = "preparing"
        line = f"{phase}, {_minutes(_time.time() - start)}"
    problems = _diagnostics(db)
    if problems:
        line += f", {len(problems)} warning(s)/error(s), first: {problems[0]}"
    return line


def _diagnostics(db: str) -> list[str]:
    """Warnings and errors from <db>/diagnostic/**/*.json (JSON lines), written during the build."""
    found = []
    for path in sorted(_glob.glob(_os.path.join(db, "diagnostic", "**", "*.json"), recursive=True)):
        try:
            with open(path) as f:
                entries = [_json.loads(t) for t in f if t.strip()]
        except (OSError, ValueError):
            continue
        for d in entries:
            if d.get("severity") in ("warning", "error"):
                msg = (d.get("plaintextMessage") or d.get("markdownMessage") or "").strip()
                found.append(f"{d['severity']} {msg.splitlines()[0][:120] if msg else ''}".strip())
    return found


class CodeQL:
    """One CodeQL database and a warm query server (`codeql execute query-server2`).

    CodeQL("/src", "java") creates the database (or opens an existing one) and starts the servers.
    q.run(ql_text_or_path) compiles and evaluates a query; an unchanged query runs from the
    compilation cache in under a second, an edited one recompiles (5-25 s).
    """

    def __init__(
        self,
        src: str,
        language: str,
        db: str | None = None,
        *,
        create: bool | None = None,
        build_mode: str | None = None,
        command: str | None = None,
        options: dict[str, str] | None = None,
        config: str | None = None,
        threads: int = 0,
        ram_mb: int | None = None,
    ) -> None:
        """Open or create the database of `src` for `language` (java, go, python, ...).

        db: database dir (default <tempdir>/codeql-driver/db/<name>-<language>-<hash>).
        create: None = create if missing, True = always recreate, False = must exist.
        build_mode: "none" (default for java, python), "autobuild" (go); command: traced build.
        options: extractor options, e.g. {"extract_tests": "true"} for Go test files.
        config: code scanning config file (paths-ignore etc.).
        """
        self.src = _os.path.abspath(src)
        self.language = language
        self.db = db or db_path(self.src, language)
        self.threads = threads
        self.coverage: list[str] = []
        # Held while the database is in use: run() waits for analyze()/create(), which
        # deregister the database from the query server, instead of failing.
        self._db_lock = _threading.RLock()
        self.cli = Cli()
        self._packs = _os.path.join(_WORK, "packs", language)
        exists = _os.path.exists(_os.path.join(self.db, "codeql-database.yml"))
        if create is False and not exists:
            raise CodeQLError(f"no database at {self.db}")
        if create or not exists:
            self.create(
                build_mode=build_mode, command=command, options=options or {}, config=config
            )
        self._start_server(ram_mb)

    # ---- database ----

    def create(
        self,
        *,
        build_mode: str | None = None,
        command: str | None = None,
        options: dict[str, str] | None = None,
        config: str | None = None,
    ) -> float:
        """(Re)create the database from the current source; returns seconds.

        Call after the code changed. The query server keeps running (database re-registered).
        """
        if build_mode is None and command is None:
            build_mode = "autobuild" if self.language in ("go", "cpp", "swift") else "none"
        args = ["database", "create", self.db, f"--language={self.language}"]
        args += [f"--source-root={self.src}", "--overwrite", f"--threads={self.threads}"]
        if build_mode:
            args.append(f"--build-mode={build_mode}")
        if command:
            args.append(f"--command={command}")
        if config:
            args.append(f"--codescanning-config={_os.path.abspath(config)}")
        for k, v in (options or {}).items():
            args.append(f"-O{k}={v}")
        t = _time.time()
        with self._db_lock:
            server = getattr(self, "_qs", None)
            if server is not None:
                self._rpc("evaluation/deregisterDatabases", {"databases": [self.db]})
            try:
                # database create runs extractors as subprocesses; plain process for exit codes.
                _os.makedirs(_os.path.dirname(self.db) or ".", exist_ok=True)
                p = _subprocess.run(
                    [self.cli.codeql, *args],
                    cwd=self.src,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                _os.makedirs(_WORK, exist_ok=True)
                log = _os.path.join(_WORK, f"create-{_os.path.basename(self.db)}.log")
                with open(log, "w") as f:
                    f.write(p.stdout + p.stderr)
                if p.returncode != 0 or "could not process any of it" in p.stdout + p.stderr:
                    raise CodeQLError((p.stdout + p.stderr).strip()[-3000:])
            finally:
                if server is not None:
                    self._rpc("evaluation/registerDatabases", {"databases": [self.db]})
        return round(_time.time() - t, 1)

    # ---- query server ----

    def _start_server(self, ram_mb: int | None) -> None:
        args = [self.cli.codeql, "execute", "query-server2", f"--threads={self.threads}"]
        if ram_mb:
            args.append(f"--ram={ram_mb}")
        self._qs_log = open(_os.path.join(_WORK, "query-server.log"), "ab")  # noqa: SIM115
        self._qs = _subprocess.Popen(
            args,
            stdin=_subprocess.PIPE,
            stdout=_subprocess.PIPE,
            stderr=self._qs_log,
            start_new_session=True,
        )
        self._replies: dict[int, dict] = {}
        self._seq = 0
        self._cond = _threading.Condition()
        _threading.Thread(target=self._reader, daemon=True).start()
        _atexit.register(self.close)
        self._rpc("evaluation/registerDatabases", {"databases": [self.db]})

    def _reader(self) -> None:
        f = self._qs.stdout
        assert f
        while True:
            headers: dict[str, str] = {}
            while True:
                line = f.readline()
                if not line:
                    with self._cond:
                        self._cond.notify_all()
                    return
                line = line.strip()
                if not line:
                    break
                k, _, v = line.decode().partition(":")
                headers[k.lower()] = v.strip()
            msg = _json.loads(f.read(int(headers["content-length"])))
            if "id" in msg and "method" not in msg:
                with self._cond:
                    self._replies[msg["id"]] = msg
                    self._cond.notify_all()

    def _rpc(self, method: str, body: dict, timeout: float = 3600) -> Any:
        with self._cond:
            self._seq += 1
            i = self._seq
        params = {"body": body, "progressId": i}
        data = _json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params})
        raw = data.encode()
        assert self._qs.stdin
        self._qs.stdin.write(b"Content-Length: %d\r\n\r\n" % len(raw) + raw)
        self._qs.stdin.flush()
        deadline = _time.time() + timeout
        with self._cond:
            while i not in self._replies:
                if self._qs.poll() is not None:
                    raise CodeQLError("query server exited; see " + self._qs_log.name)
                if not self._cond.wait(max(0.0, deadline - _time.time())):
                    raise CodeQLError(f"{method}: no reply in {timeout} s")
            reply = self._replies.pop(i)
        if "error" in reply:
            raise CodeQLError(
                f"{method}: {reply['error'].get('message')}\n{reply['error'].get('data', '')}"
            )
        return reply.get("result")

    # ---- queries ----

    def _pack(self) -> str:
        """Scratch query pack depending on codeql/<language>-all (installed once)."""
        if not _os.path.exists(_os.path.join(self._packs, "codeql-pack.lock.yml")):
            _os.makedirs(self._packs, exist_ok=True)
            with open(_os.path.join(self._packs, "qlpack.yml"), "w") as f:
                f.write(
                    f"name: local/scratch-{self.language}\nversion: 0.0.1\n"
                    f'dependencies:\n  codeql/{self.language}-all: "*"\n'
                )
            self.cli("pack", "install", self._packs)
        return self._packs

    def _query_file(self, query: str) -> str:
        if "\n" not in query and query.endswith(".ql") and _os.path.exists(query):
            return _os.path.abspath(query)
        digest = _hashlib.sha1(query.encode()).hexdigest()[:12]
        path = _os.path.join(self._pack(), f"q_{digest}.ql")
        if not _os.path.exists(path):
            with open(path, "w") as f:
                f.write(query)
        return path

    def run(self, query: str, *, predicate: str | None = None, timeout: float = 3600) -> Rows:
        """Evaluate a query (QL text or a .ql path) and return its rows.

        QL text is written to a scratch pack that depends on codeql/<language>-all, so
        `import java` (go, python) works without a qlpack. A .ql path uses its own pack.
        predicate: evaluate only this predicate or class of the file (quick evaluation),
        e.g. a source or sink predicate of a data flow config, without the select.
        """
        path = self._query_file(query)
        target: dict[str, Any] = {"query": {}}
        if predicate:
            target = {"quickEval": {"quickEvalPos": self._position(path, predicate)}}
        # own result file per call: concurrent run() calls (pysess.bg, other databases)
        fd, out = _tempfile.mkstemp(suffix=".bqrs", dir=_WORK)
        _os.close(fd)
        _os.remove(out)
        try:
            with self._db_lock:
                t = _time.time()
                r = self._rpc(
                    "evaluation/runQuery",
                    {
                        "db": self.db,
                        "queryPath": path,
                        "outputPath": out,
                        "additionalPacks": [],
                        "externalInputs": {},
                        "singletonExternalInputs": {},
                        "target": target,
                    },
                    timeout,
                )
                seconds = round(_time.time() - t, 1)
            if r.get("resultType", 0) != 0:
                kind = _RESULT_TYPES.get(r.get("resultType"), str(r.get("resultType")))
                raise CodeQLError(f"{kind}: {r.get('message', '').strip()}")
            return self._decode(out, seconds)
        finally:
            if _os.path.exists(out):
                _os.remove(out)

    def _position(self, path: str, name: str) -> dict:
        with open(path) as f:
            lines = f.read().split("\n")
        n = _re.escape(name)
        # Declarations only: `predicate n(`, `class n`, `module n`, `Type n(` (with result type).
        definition = _re.compile(
            rf"\b(?:predicate|class|module)\s+({n})\b|^\s*(?:\w+\s+)*[A-Z][\w:]*\s+({n})\s*\("
        )
        for i, line in enumerate(lines, 1):
            if line.lstrip().startswith(("//", "*", "/*", "import")):
                continue
            m = definition.search(line)
            if m:
                col = m.start(1 if m.group(1) else 2) + 1
                return {
                    "fileName": path,
                    "line": i,
                    "column": col,
                    "endLine": i,
                    "endColumn": col + len(name) - 1,
                }
        raise CodeQLError(f"predicate or class {name!r} not found in {path}")

    def _decode(self, bqrs: str, seconds: float) -> Rows:
        info = _json.loads(self.cli("bqrs", "info", "--format=json", bqrs))
        sets = [s["name"] for s in info.get("result-sets", [])]
        name = "#select" if "#select" in sets else (sets[0] if sets else None)
        rows = Rows()
        rows.columns, rows.seconds = [], seconds
        if name is None:
            return rows
        data = _json.loads(
            self.cli(
                "bqrs",
                "decode",
                "--format=json",
                "--entities=url,string",
                f"--result-set={name}",
                bqrs,
            )
        )
        rs = data.get(name, data)
        rows.columns = [c.get("name") or f"col{i}" for i, c in enumerate(rs.get("columns", []))]
        rows.extend(tuple(_entity(v, self.src) for v in t) for t in rs.get("tuples", []))
        return rows

    def analyze(
        self, *queries: str, extra: list[str] | None = None, output: str | None = None
    ) -> list[Alert]:
        """Run query suites or queries like code scanning and return alerts (from SARIF).

        queries: suite or query references, default "<language>-security-and-quality".
        Short names: "code-scanning", "security-extended", "security-and-quality".
        Missing query packs are downloaded. output: also keep the SARIF file there.
        Slower than run(): it uses a separate CLI evaluator, not the warm query server.
        Sets self.coverage to the "CodeQL scanned X out of Y files" lines.
        """
        refs = []
        for qref in queries or ("security-and-quality",):
            if qref in ("code-scanning", "security-extended", "security-and-quality"):
                lang = self.language
                qref = f"codeql/{lang}-queries:codeql-suites/{lang}-{qref}.qls"
            refs.append(_os.path.abspath(qref) if _os.path.exists(qref) else qref)
        sarif = output or _os.path.join(_WORK, f"results-{_os.path.basename(self.db)}.sarif")
        # analyze reuses the stored results of a query it ran before, even if the file was edited.
        rerun = ["--rerun"] if any(_os.path.exists(r) for r in refs) else []
        # The query server holds the database's disk cache lock; release it while the CLI runs.
        # _db_lock: run() calls from other threads wait instead of hitting an unregistered db.
        with self._db_lock:
            self._rpc("evaluation/deregisterDatabases", {"databases": [self.db]})
            try:
                stdout = self.cli(
                    "database",
                    "analyze",
                    self.db,
                    *refs,
                    "--download",
                    "--format=sarif-latest",
                    f"--output={sarif}",
                    f"--threads={self.threads}",
                    *rerun,
                    *(extra or []),
                )
            finally:
                self._rpc("evaluation/registerDatabases", {"databases": [self.db]})
        self.coverage = [line for line in stdout.splitlines() if line.startswith("CodeQL scanned")]
        with open(sarif) as f:
            doc = _json.load(f)
        alerts = []
        for run in doc.get("runs", []):
            for r in run.get("results", []):
                loc = r["locations"][0]["physicalLocation"]
                path = []
                for flow in r.get("codeFlows", [])[:1]:
                    for step in flow["threadFlows"][0]["locations"]:
                        pl = step["location"]["physicalLocation"]
                        msg = step["location"].get("message", {}).get("text", "")
                        line = pl.get("region", {}).get("startLine", 0)
                        path.append(f"{pl['artifactLocation']['uri']}:{line}  {msg}")
                alerts.append(
                    Alert(
                        r.get("ruleId", ""),
                        r["message"]["text"],
                        loc["artifactLocation"]["uri"],
                        loc.get("region", {}).get("startLine", 0),
                        path,
                    )
                )
        return alerts

    def close(self) -> None:
        """Stop the query server and the cli-server (the database stays on disk)."""
        qs = getattr(self, "_qs", None)
        if qs is not None:
            _stop(qs)
        self.cli.close()
