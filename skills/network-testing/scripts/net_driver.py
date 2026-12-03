"""Fault injection, probing, capture and timeline for kind pods, from a pysess session.

Usage: see network-testing SKILL.md.
Commands run in the pod's network namespace with the kind node's own tools
(`docker exec <node> nsenter -t <pid> -n ...`), so tc/iptables arguments are passed unchanged.

Checks (run after editing):
    uvx ruff format --line-length 100 net_driver.py
    uvx ruff check --line-length 100 --select E,W,F,I,UP,B,SIM net_driver.py
    uvx ty check net_driver.py
"""

from __future__ import annotations

import atexit
import contextlib
import datetime
import json
import os
import shlex
import statistics
import subprocess
import threading
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Self

NETSHOOT_IMAGE = "nicolaka/netshoot"

# curl exit codes seen when faults are injected.
CURL_ERRORS: dict[int, str] = {
    6: "dns",
    7: "refused",
    28: "timeout",
    35: "tls",
    52: "empty-reply",
    55: "send-error",
    56: "recv-error/reset",
}


class _Text(str):
    """str subclass whose repr() renders multi-line text cleanly in pysess."""

    def __repr__(self) -> str:
        return str(self)


@dataclass
class Event:
    t: float
    source: str
    key: str
    text: str
    ms: float | None = None


_events: list[Event] = []
_events_lock = threading.Lock()
_pods: list[Pod] = []
_probes: list[Probe] = []
_captures: list[Capture] = []


def note(source: str, text: str, key: str | None = None, t: float | None = None) -> None:
    """Add an event to the timeline. Events with a unique key are never collapsed."""
    ev = Event(t if t is not None else time.time(), source, key or uuid.uuid4().hex, text)
    with _events_lock:
        _events.append(ev)


def mark(name: str) -> float:
    """Add a named marker to the timeline and return its time, for timeline(since=...)."""
    t = time.time()
    note("mark", name, t=t)
    return t


def _run(args: Sequence[str], timeout: float = 30, check: bool = True) -> str:
    p = subprocess.run(
        args, capture_output=True, text=True, timeout=timeout, env={**os.environ, "LC_ALL": "C"}
    )
    if check and p.returncode != 0:
        raise RuntimeError(
            f"exit {p.returncode}: {shlex.join(args)}\n{p.stderr.strip() or p.stdout.strip()}"
        )
    return p.stdout


def _derive_undo(cmd: str) -> str | None:
    """Undo for iptables -A/-I and tc qdisc add. tc filters go away with their qdisc."""
    tok = shlex.split(cmd)
    if not tok:
        raise ValueError("empty command")
    if tok[0] in ("iptables", "ip6tables"):
        for i, t in enumerate(tok):
            if t in ("-A", "-I", "--append", "--insert"):
                rest = tok[i + 2 :]
                if t in ("-I", "--insert") and rest and rest[0].isdigit():
                    rest = rest[1:]
                return shlex.join([*tok[:i], "-D", tok[i + 1], *rest])
    if tok[0] == "tc" and len(tok) > 3 and tok[1] == "qdisc" and tok[2] in ("add", "replace"):
        dev = tok[tok.index("dev") + 1]
        if "root" in tok:
            return f"tc qdisc del dev {dev} root"
        where = ["parent", tok[tok.index("parent") + 1]] if "parent" in tok else []
        if "handle" in tok:
            where += ["handle", tok[tok.index("handle") + 1]]
        return shlex.join(["tc", "qdisc", "del", "dev", dev, *where])
    if (
        tok[0] == "tc"
        and len(tok) > 2
        and (tok[1], tok[2]) in (("qdisc", "change"), ("filter", "add"))
    ):
        return None
    raise ValueError(f"cannot derive undo for {cmd!r}; pass undo=...")


class Pod:
    """A pod's network namespace on a kind node."""

    def __init__(
        self,
        name: str,
        namespace: str = "default",
        container: str | None = None,
        context: str | None = None,
    ) -> None:
        self.name = name
        self.namespace = namespace
        self.container = container
        self._kubectl = ["kubectl", *(["--context", context] if context else []), "-n", namespace]
        self._undo: list[tuple[str, str | None]] = []
        self._tc_devs: set[str] = set()
        self.refresh()
        _pods.append(self)

    def refresh(self) -> Self:
        """Resolve node, IP and PID again, e.g. after the pod restarted (rules are lost then)."""
        info = json.loads(_run([*self._kubectl, "get", "pod", self.name, "-o", "json"]))
        self.node: str = info["spec"]["nodeName"]
        self.ip: str = info["status"].get("podIP", "")
        statuses = info["status"].get("containerStatuses") or []
        want = self.container or info["spec"]["containers"][0]["name"]
        cid = next((s.get("containerID", "") for s in statuses if s["name"] == want), "")
        if not cid:
            raise RuntimeError(f"container {want!r} of {self.name} is not running")
        tmpl = "{{.info.pid}}"
        self.pid = int(
            _run(
                [
                    "docker", "exec", self.node, "crictl", "inspect",
                    "--output", "go-template", "--template", tmpl, cid.split("://")[-1],
                ]
            ).strip()
        )  # fmt: skip
        self._undo.clear()
        self._tc_devs.clear()
        return self

    def __repr__(self) -> str:
        return f"Pod({self.name}, node={self.node}, pid={self.pid}, ip={self.ip})"

    def nsenter(self) -> list[str]:
        """Command prefix that runs a node binary in the pod's network namespace."""
        return ["docker", "exec", self.node, "nsenter", "-t", str(self.pid), "-n"]

    def sh(self, cmd: str, timeout: float = 30, check: bool = True) -> _Text:
        """Run a shell command in the pod's network namespace (not tracked for reset)."""
        return _Text(_run([*self.nsenter(), "bash", "-c", cmd], timeout=timeout, check=check))

    def apply(self, cmd: str, undo: str | None = None) -> None:
        """Run a tc/iptables command and remember how to undo it."""
        undo = undo if undo is not None else _derive_undo(cmd)
        self.sh(cmd)
        tok = shlex.split(cmd)
        if tok[0] == "tc" and "dev" in tok:
            self._tc_devs.add(tok[tok.index("dev") + 1])
        self._undo.append((cmd, undo))
        note("fault", f"{self.name}: + {cmd}")

    def fault(
        self, cmds: str | Iterable[str], seconds: float | None = None, undo: str | None = None
    ) -> Fault:
        """Apply one command or a list as one fault. Use as a context manager, or remove().

        undo= is only accepted with a single command.
        """
        cmds = [cmds] if isinstance(cmds, str) else list(cmds)
        if undo is not None and len(cmds) != 1:
            raise ValueError("undo= needs a single command")
        return Fault(self, cmds, seconds, undo)

    def reset(self) -> None:
        """Undo everything applied through this object, then delete root qdiscs it touched."""
        while self._undo:
            cmd, undo = self._undo.pop()
            if undo:
                self.sh(undo, check=False)
        for dev in sorted(self._tc_devs):
            self.sh(f"tc qdisc del dev {dev} root 2>/dev/null", check=False)
        self._tc_devs.clear()
        note("fault", f"{self.name}: reset")

    def state(self) -> _Text:
        """Current qdiscs, filters and iptables rules in the namespace."""
        return self.sh(
            "tc qdisc show; for d in $(ls /sys/class/net); do tc filter show dev $d; done;"
            " iptables -S | grep -v '^-P'; ip6tables -S 2>/dev/null | grep -v '^-P'",
            check=False,
        )


class Fault:
    def __init__(self, pod: Pod, cmds: list[str], seconds: float | None, undo: str | None) -> None:
        self.pod = pod
        self._entries: list[tuple[str, str | None]] = []
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        try:
            for cmd in cmds:
                pod.apply(cmd, undo)
                self._entries.append(pod._undo[-1])
        except Exception:
            self.remove()
            raise
        if seconds is not None:
            self._timer = threading.Timer(seconds, self.remove)
            self._timer.daemon = True
            self._timer.start()

    def remove(self) -> None:
        with self._lock:
            if self._timer:
                self._timer.cancel()
            for entry in reversed(self._entries):
                with contextlib.suppress(ValueError):
                    self.pod._undo.remove(entry)
                if entry[1]:
                    self.pod.sh(entry[1], check=False)
                    note("fault", f"{self.pod.name}: - {entry[0]}")
            self._entries.clear()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.remove()


class Probe:
    """Repeated curl (URL) or TCP connect (tcp://host:port) from the pod's namespace.

    Runs one long-lived loop on the node; stop() kills it by its marker.
    """

    def __init__(
        self,
        pod: Pod,
        target: str,
        interval: float = 0.5,
        timeout: float = 3,
        label: str | None = None,
        curl_args: str = "-k",
        duration: float = 600,
    ) -> None:
        self.pod = pod
        self.target = target
        self.label = label or f"probe {pod.name}"
        self.samples: list[tuple[float, str, float | None]] = []
        self._marker = f"netprobe-{uuid.uuid4().hex[:8]}"
        if target.startswith("tcp://"):
            host, port = target[6:].rsplit(":", 1)
            body = (
                f"timeout {timeout} bash -c '</dev/tcp/{host}/{port}' 2>/dev/null; rc=$?;"
                ' e=$(date +%s.%N); echo "$s $rc tcp $e"'
            )
        else:
            fmt = "%{http_code} %{time_connect} %{time_appconnect} %{time_total}"
            body = (
                f"out=$(curl -s -o /dev/null --max-time {timeout} {curl_args}"
                f" -w '{fmt}' {shlex.quote(target)} 2>/dev/null); rc=$?;"
                ' echo "$s $rc $out"'
            )
        script = (
            f"M={self._marker}; end=$(( $(date +%s) + {int(duration)} ));"
            f" while [ $(date +%s) -lt $end ]; do s=$(date +%s.%N); {body}; sleep {interval}; done"
        )
        self._proc = subprocess.Popen(
            [*pod.nsenter(), "bash", "-c", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        _probes.append(self)

    def _read(self) -> None:
        assert self._proc.stdout
        for line in self._proc.stdout:
            parts = line.split()
            if len(parts) < 2:
                continue
            t, rc = float(parts[0]), int(parts[1])
            if len(parts) >= 4 and parts[2] == "tcp":
                ms = (float(parts[3]) - t) * 1000
                key = "connected" if rc == 0 else ("timeout" if rc == 124 else "refused/error")
                text = f"tcp {key} {ms:.0f}ms"
            elif rc == 0 and len(parts) >= 6:
                code, conn, tls, total = parts[2], *map(float, parts[3:6])
                ms = total * 1000
                key = code
                tls_ms = f" tls={tls * 1000:.0f}ms" if tls else ""
                text = f"{code} connect={conn * 1000:.0f}ms{tls_ms} total={ms:.0f}ms"
            else:
                ms = None
                key = f"ERR {CURL_ERRORS.get(rc, f'curl {rc}')}"
                text = key
            self.samples.append((t, key, ms))
            with _events_lock:
                _events.append(Event(t, self.label, key, text, ms))

    def stop(self) -> None:
        _run(["docker", "exec", self.pod.node, "pkill", "-f", self._marker], check=False)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._proc.wait(timeout=5)
        if self in _probes:
            _probes.remove(self)


class Capture:
    """tcpdump in the pod's namespace from a netshoot container, written to a local pcap."""

    def __init__(
        self,
        pod: Pod,
        bpf: str = "",
        path: str | None = None,
        iface: str = "any",
        image: str = NETSHOOT_IMAGE,
        start_timeout: float = 120,
    ) -> None:
        self.pod = pod
        self.name = f"netcap-{pod.name}-{uuid.uuid4().hex[:6]}"
        self.path = path or f"/tmp/{self.name}.pcap"
        cmd = [
            "docker", "run", "--rm", "--name", self.name, "--privileged",
            f"--pid=container:{pod.node}", image,
            "nsenter", "-t", str(pod.pid), "-n", "tcpdump", "-U", "-i", iface, "-w", "-",
            *shlex.split(bpf),
        ]  # fmt: skip
        self._out = open(self.path, "wb")  # noqa: SIM115
        self._proc = subprocess.Popen(cmd, stdout=self._out, stderr=subprocess.PIPE, text=True)
        self.stderr: list[str] = []
        ready = threading.Event()

        def read_err() -> None:
            assert self._proc.stderr
            for line in self._proc.stderr:
                self.stderr.append(line.rstrip())
                if "listening on" in line:
                    ready.set()
            ready.set()

        threading.Thread(target=read_err, daemon=True).start()
        if not ready.wait(start_timeout) or self._proc.poll() is not None:
            self.stop()
            raise RuntimeError("tcpdump did not start:\n" + "\n".join(self.stderr[-10:]))
        _captures.append(self)
        note("capture", f"{pod.name}: start {self.path} {bpf}".rstrip())

    def stop(self) -> str:
        _run(["docker", "kill", self.name], check=False)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._proc.wait(timeout=10)
        self._out.close()
        if self in _captures:
            _captures.remove(self)
            note("capture", f"{self.pod.name}: stop {self.path}")
        return self.path


def pcap_summary(
    path: str,
    keylog: str | None = None,
    decode: Iterable[str] = (),
    display_filter: str = "",
    limit: int = 40,
) -> _Text:
    """Counts of SYN/RST/retransmissions, TCP conversations and (decrypted) HTTP messages.

    decode: tshark -d values, e.g. ["tcp.port==18200,tls"].
    """
    base = ["tshark", "-n", "-r", path]
    for d in decode:
        base += ["-d", d]
    if keylog:
        base += ["-o", f"tls.keylog_file:{keylog}"]
    scope = f"({display_filter}) && " if display_filter else ""

    def count(flt: str) -> int:
        out = _run([*base, "-Y", scope + flt, "-T", "fields", "-e", "frame.number"], check=False)
        return len(out.split())

    lines = [
        f"frames={count('frame')} syn={count('tcp.flags.syn==1 && tcp.flags.ack==0')}"
        f" rst={count('tcp.flags.reset==1')} retrans={count('tcp.analysis.retransmission')}"
        f" tls_fatal_alerts={count('tls.alert_message.level==2')}"
    ]
    conv = _run([*base, "-q", "-z", "conv,tcp"], check=False).splitlines()
    rows = []
    for c in conv:
        tok = c.split()
        # A <-> B framesB bytesB unit framesA bytesA unit frames bytes unit start duration
        if len(tok) == 14 and tok[1] == "<->":
            unit = "" if tok[11] == "bytes" else tok[11]
            start, dur = float(tok[12]), float(tok[13])
            rows.append(
                (start, f"{tok[0]} <-> {tok[2]} frames={tok[9]} bytes={tok[10]}{unit}"
                 f" start={start:.2f}s dur={dur:.3f}s")
            )  # fmt: skip
    rows.sort()
    lines.append(f"tcp conversations: {len(rows)}")
    lines += [r for _, r in rows[:limit]]
    http = _run(
        [
            *base, "-Y", scope + "http.request || http.response || http2.headers.method"
            " || http2.headers.status",
            "-T", "fields", "-E", "separator=/s",
            "-e", "frame.time_relative", "-e", "tcp.stream",
            "-e", "http.request.method", "-e", "http.request.uri", "-e", "http.response.code",
            "-e", "http2.headers.method", "-e", "http2.headers.path", "-e", "http2.headers.status",
        ],
        check=False,
    ).splitlines()  # fmt: skip
    if http:
        lines.append(f"http messages: {len(http)}")
        lines += [" ".join(h.split()) for h in http[:limit]]
    elif keylog:
        lines.append("http messages: 0 (check decode= for non-standard ports and the keylog)")
    return _Text("\n".join(lines))


def load_jsonl(path: str, source: str = "load") -> int:
    """Read echoclient DumpMetricsJSON output into the timeline as per-interval deltas.

    Re-reading replaces earlier events from the same source. Returns the number of intervals.
    """
    prev: dict[str, float] = {}
    new: list[Event] = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rep: dict[str, Any] = json.loads(line)
            t = datetime.datetime.fromisoformat(rep["ts"]).timestamp()
            cur: dict[str, float] = {}
            for m in rep.get("metrics", []):
                lbl = m.get("labels") or {}
                if m["name"] == "http_client_requests_total":
                    k = f"code={lbl.get('code', '?')}"
                elif m["name"] == "http_client_errors_total":
                    k = f"err={lbl.get('error', '?')}"
                elif m["name"] == "worker_errors_total":
                    k = "worker_err"
                else:
                    continue
                cur[k] = cur.get(k, 0) + m["value"]
            delta = {k: v - prev.get(k, 0) for k, v in cur.items() if v - prev.get(k, 0) > 0}
            prev = cur
            if not delta:
                continue
            key = ",".join(sorted(k for k in delta if not k.startswith("code=2")) or ["ok"])
            text = " ".join(f"{k}:+{v:.0f}" for k, v in sorted(delta.items()))
            new.append(Event(t, source, key, text))
    with _events_lock:
        _events[:] = [e for e in _events if e.source != source] + new
    return len(new)


@dataclass
class _Group:
    first: Event
    last: Event
    n: int = 1
    ms: list[float] = field(default_factory=list)


def timeline(since: float | None = None, collapse: bool = True, clear: bool = False) -> _Text:
    """Merged events, with runs of the same result from one source collapsed into one line."""
    with _events_lock:
        evs = sorted((e for e in _events if since is None or e.t >= since), key=lambda e: e.t)
        if clear:
            _events.clear()
    if not evs:
        return _Text("(no events)")
    t0 = evs[0].t
    groups: list[_Group] = []
    open_: dict[str, _Group] = {}
    for e in evs:
        g = open_.get(e.source)
        if collapse and g and g.first.key == e.key:
            g.last, g.n = e, g.n + 1
        else:
            g = _Group(e, e)
            groups.append(g)
            open_[e.source] = g
        if e.ms is not None:
            g.ms.append(e.ms)
    out = []
    for g in groups:
        span = f"+{g.first.t - t0:7.2f}s"
        if g.n == 1:
            out.append(f"{span}  {g.first.source:<16} {g.first.text}")
            continue
        stats = ""
        if g.ms:
            stats = (
                f" ms p50={statistics.median(g.ms):.0f} max={max(g.ms):.0f}"
                if len(g.ms) > 1
                else f" {g.ms[0]:.0f}ms"
            )
        elif g.last.text != g.last.key:
            stats = f" (last: {g.last.text})"
        out.append(
            f"{span}  {g.first.source:<16} {g.first.key} x{g.n} until +{g.last.t - t0:.2f}s{stats}"
        )
    return _Text("\n".join(out))


def cleanup() -> None:
    """Stop probes and captures and reset all faults applied in this session."""
    for p in list(_probes):
        p.stop()
    for c in list(_captures):
        c.stop()
    for pod in _pods:
        with contextlib.suppress(Exception):
            pod.reset()


atexit.register(cleanup)
