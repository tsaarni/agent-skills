---
name: network-testing
description: "Network testing of Kubernetes pods (kind) with teletap: fault injection (netem delay/loss/rate, reject, TCP-state and DNS faults, resets or clean closes after bytes or time, a share of connections redirected), lsof-style sockets, conntrack, live TCP events and drop reasons, packet capture, TLS decryption with key logs (Java, OpenSSL, Go, curl), load generation. Python driver for pysess."
---

# Network testing

Pick the lightest tool for the question:

- **How it behaves when the network breaks**: teletap faults (below).
- **What the pod's connections are doing** (which process, RTT, retransmits, Service NAT): teletap `sockets`, `conntrack`, `counters`.
- **What happens over time** (connect times, retransmits, resets, why packets are dropped): teletap `events`.
- **What is on the wire** (protocol, headers, who closes): teletap `pcap`, read with `tshark`.
- **What is inside TLS**: capture plus a key log from one end of the connection.
- **How the system behaves under load**: [echoclient](../echoclient/SKILL.md).

## teletap

[teletap](https://github.com/tsaarni/teletap) is a privileged daemon, one pod per node (DaemonSet `teletap` in namespace `teletap`), with a REST API. It tracks local pods through NRI (installing faults before new pod containers launch) and watches Services and remote pods through the Kubernetes API, working inside pod network namespaces: tc netem with a TCX classifier, nftables and cgroup connect hooks for faults, BPF for tracing, sock_diag, conntrack and AF_PACKET for inspection. Faults are kept in memory, follow pod restarts, rollouts and label changes, and are removed when teletap stops. No authentication: test clusters only.

```bash
kubectl apply -f https://raw.githubusercontent.com/tsaarni/teletap/main/deploy/teletap.yaml
kubectl -n teletap rollout status ds/teletap
# remove: kubectl delete -f <same URL>
```

- Needs Linux 6.6+ (TCX) and a runtime with NRI enabled (containerd 2.x, CRI-O) at `/var/run/nri/nri.sock`. Current kind node images have it.
- The image is `ghcr.io/tsaarni/teletap:latest`. In the teletap repository, `make cluster deploy demo` builds it, creates kind cluster `teletap` (context `kind-teletap`, two nodes) and a demo app: `demo/app=client` sends 10 req/s to Service `demo/echo` (port 80 -> echoserver 8080). The examples below use it.

### Start a session

Run [scripts/teletap_driver.py](./scripts/teletap_driver.py) in a pysess session (see the [pysess skill](../pysess/SKILL.md)). Stdlib only.

```bash
pysess new -n tt -c 'pysess.import_file("<skill-dir>/scripts/teletap_driver.py")'
pysess exec tt -t 30 <<'EOF'
api()                                   # the driver API, one line per call; details: help(name)
tt = Teletap("kind-teletap")            # kubectl context; port-forwards to every node's teletap
tt.info()                               # nodes: version, kernel, tracing available
tt.pods("demo")
tt.services("demo")                     # ClusterIPs, endpoints, ports
EOF
```

- One `Teletap` is all nodes: each node's daemon acts only on its own pods, and the driver calls every node in parallel. Faults and kills go to all nodes, so they apply wherever the selected pods run (also after they move). Results are merged: rows carry `node`, faults their status per node.
- `Teletap(context, nodes=[...])` limits to some nodes; `urls=[...]` talks to daemons directly.
- Nodes are found as the running pods with label `app=teletap` in namespace `teletap`, port 9050. For a customized deployment: `Teletap(context, namespace="tools", selector="app.kubernetes.io/name=teletap", port=9051)`.
- The port-forwards reconnect by themselves after a redeploy, and stop when the session ends. `tt.close()` stops them now.
- Tables (`pods`, `sockets`, `conntrack`, `counters`, `kill`, events, packets) print aligned as the last expression of a step, and are lists of dicts for code: `t.where(state="ESTABLISHED")`, `t[0]["tcp"]`.

### Selecting traffic

Every call selects traffic the same way, from the point of view of local pods:

- `pods`: the pods acted on (fault, kill, sockets...). Required for faults and kill; elsewhere all pods by default.
- `peers`: the other end; any peer if not given.
- `ports`: a port on either end; any port if not given.

The calls take `pods` and `peers` as their first two arguments. Each is one string or a list of selectors:

| Selector | Means |
|---|---|
| `demo/echo` | Service `echo` in `demo`: its pods; as a peer its ClusterIPs and endpoints, so traffic matches before and after kube-proxy NAT. A Pod of that name if no Service has it. |
| `demo/app=client,tier=x` | Pods with these labels |
| `echo`, `app=client` | Same, in namespace `default` |
| `10.0.0.5`, `10.0.0.0/16` | Addresses (peers only) |

For a Service, port and targetPort are both matched (`ports=80` also matches 8080).

## Faults

```python
f = tt.set("slow", "demo/app=client", "demo/echo", delay_ms=100, jitter_ms=20)
f                                        # spec, and per node: pods, installs with counters, errors
tt.faults(); tt.get("slow")
tt.delete("slow"); tt.clear()            # return what was removed

with tt.set("down", "demo/app=client", "demo/echo", reject=True):
    ...                                  # deleted on exit

with tt.scenario(dict(name="a", pods="demo/app=client", peers="demo/echo", loss_pct=5),
                 dict(name="b", pods="demo/app=client", peers="kube-system/kube-dns", delay_ms=500)):
    ...                                  # exactly these faults; the previous set comes back after
tt.apply([...])                          # replace all faults with an ordered list (same dicts)
```

A fault is `set(name, pods, peers, *, ports, direction, <match>, <action>, ttl_s, disabled)`:

- `direction`: `"egress"` (default) for packets from the pods to the peers, `"ingress"` for packets from the peers to the pods, `"both"`.
- Action: exactly one of netem parameters, `reject=True`, `dns_answer=...`, `close="reset"` or `"fin"`, or `redirect=...`.
- Match: optional conditions narrowing the packets, checked by BPF. The status shows `matched` (packets acted on), `connections` (TCP flows that started to match, per direction) and `answered`.
- Each packet gets at most one netem/dns_answer/close fault, the first matching one in order. `reject` applies before them.
- `ttl_s=` removes the fault after that many seconds; no default lifetime. `disabled=True` keeps it without installing.
- `set()` raises if a node cannot resolve the selectors (`check=False` returns the fault with its errors). A fault matching no pods on a node is not an error there: the pods may be on another node.
- Faults stay until deleted, also when the test that set them failed. Check `tt.faults()` at the start; `tt.clear()` when done.

| Action | Effect |
|---|---|
| `delay_ms`, `jitter_ms` | Delay, with random variation |
| `loss_pct`, `loss_burst` | Loss; `loss_burst` = mean packets per loss burst (Gilbert-Elliott) |
| `duplicate_pct`, `corrupt_pct`, `reorder_pct` | `reorder_pct` sends that share right away, the rest delayed (needs `delay_ms`) |
| `rate_kbit`, `limit` | Bandwidth limit; queue length in packets (default sized from the delay) |
| `reject=True` | Refuse: TCP with a reset, others with ICMP port unreachable. No match conditions. |
| `dns_answer=` | `nxdomain`, `servfail`, `refused`, `nodata`: answer the queries at once instead of letting them reach the server. Needs `dns_names`. |
| `close="reset"` | Reset matching TCP connections: the first matching segment of each becomes a reset, the peer answers the pods' next segments with resets. Without match conditions, every connection right after its handshake. |
| `close="fin"` | Close matching TCP connections cleanly, existing and new, idle ones too: teletap shuts down each socket's sending side (as `kill(fin=True)`), at once or `after_s` after it first saw the connection. Only `after_s` and `connections_pct`. |
| `redirect=` | Send the pods' new TCP connections to the peers elsewhere: `"ns/svc[:port]"` (ClusterIP, still load-balanced), a Pod, or `"ip[:port]"`. Rewrites `connect()` (cgroup BPF), so all containers, IPv4 and IPv6. Only `connections_pct` can narrow it (random per connect). |

| Match | Packets |
|---|---|
| `tcp_flags=` | TCP segments with any of these flags: `syn`, `synack`, `fin`, `rst` |
| `after_bytes=N` | TCP payload beyond N bytes per flow and direction |
| `after_s=T` | TCP segments once the flow is T seconds old (idle connections: at their next segment) |
| `connections_pct=P` | Only P% of TCP connections, the same ones for their whole life and in every fault with the same P on the same side (Service NAT changes the addresses) |
| `dns_names=` | DNS over UDP about these names or their subdomains |

Recipes:

```python
tt.set("nosyn",   "demo/app=client", "demo/echo", tcp_flags="syn", loss_pct=100)   # connect timeout
tt.set("hang",    "demo/app=client", "demo/echo", loss_pct=100)                    # established connections hang too
tt.set("slowhs",  "demo/echo", tcp_flags="synack", delay_ms=300)                   # slow handshakes only
tt.set("stall",   "demo/echo", "demo/app=client", after_bytes=100_000, loss_pct=100)  # transfers stop at ~100 kB
tt.set("nxd",     "demo/app=client", "kube-system/kube-dns",
       dns_names="echo.demo.svc.cluster.local", dns_answer="nxdomain")
tt.set("slowdns", "demo/app=client", dns_names="demo.svc.cluster.local", delay_ms=700)
tt.set("slowin",  "demo/echo", "demo/app=client", direction="ingress", delay_ms=50)  # requests arrive late
tt.set("aging",   "demo/app=client", "demo/echo", after_s=30, loss_pct=20)        # old pooled connections go bad
tt.set("some",    "demo/app=client", "demo/echo", connections_pct=10, close="reset")  # 10% of connections reset
tt.set("cut",     "demo/echo", "demo/app=client", after_bytes=1_000_000, close="reset")  # downloads reset at 1 MB
tt.set("idle",    "demo/echo", "demo/app=client", after_s=30, close="fin")       # server closes connections after 30 s
tt.set("canary",  "demo/app=client", "demo/echo", connections_pct=5, redirect="demo/echo-broken")  # 5% to a bad backend
tt.kill("demo/app=client", "demo/echo")              # reset established connections now
tt.kill("demo/app=client", "demo/echo", fin=True)    # close them cleanly now (FIN)
```

Faults are declarative: kept and reconciled, so they apply to pods and connections that appear later. `kill` acts once, on the connections that exist; it resets every connection of the pod's processes that matches `peers` and `ports` (all of them if neither is given).

- Direction matters: data of a download flows from the server, so stalling it needs `pods` = server (egress), or `pods` = client with `direction="ingress"`.
- netem delays each packet, so a new connection pays the delay once per round trip: TCP handshake, TLS handshake, request. 500 ms one-way delay is about 1.5 s for a new HTTPS request, 0.5 s on a reused connection. With `direction="both"` the delay applies on both ways.
- netem loss causes TCP retransmissions, which the application sees as latency, not errors. Use `reject`, `kill`, `dns_answer`, or 100% loss of SYNs (timeout) for errors.
- A dropped SYN is retried with backoff (1 s, 2 s, ...): a request that starts just before the fault is removed succeeds late. Look at `connect_ms` in events.
- A fault looks different depending on whether the client already has an open connection to the peer: on an open one, a request hangs until the client's request timeout; on a new one, it fails at the connect timeout. Run `kill` before the test so all requests start on new connections, or check `sockets` to see which case you measured.
- After a 100% loss test, `sockets` shows whether the client closed the hung connection (`FIN_WAIT1`) or kept it to reuse (`ESTABLISHED` with growing `RETRANS`).
- `after_bytes` and `after_s` count connections that existed before the fault from when the fault first saw them. Neither matches the handshake.
- A clean FIN at a byte position is not supported: use `close="reset"` with `after_bytes` for truncated transfers.
- `redirect` acts on new connections: `kill` existing ones to move them. Redirected connections no longer go to the original peer, so faults and `kill` with that peer miss them; select them by the target or by `ports`. Only processes in the pod are redirected, not tools entered with `nsenter -n`.
- The install counters (`packets`, `drops`) are netem's; `close` faults have no netem, see `matched` and `connections`.
- DNS names are matched in the question, case-insensitively, at most 128 bytes in wire format. DNS over TCP is not matched. Pods resolve through search domains (`echo` is tried as `echo.demo.svc.cluster.local` first), so name the full name.
- Packets dropped by egress netem never reach `pcap` (captured after the qdisc); `reject` drops before the interface too. Use `events(types="drop")`, the fault's counters, or capture on the other side.
- `fault_spec(...)` builds the JSON the REST API takes (`pods`, `peers`, `ports`, `direction`, `match`, `action`); `apply` also takes that nested form.

## Inspection

```python
tt.sockets("demo/app=client", states="ESTABLISHED")  # process, pid, fd, container, rtt, retransmits, cwnd, queues
tt.sockets(peers="demo/echo", ports=8080, proto="tcp")  # row["tcp"]: rtt, min_rtt, lost, bytes, delivery rate
tt.conntrack("demo/app=client")                       # Service NAT: original, reply, dnat
tt.conntrack("demo/app=client", flush=True)           # delete: next packets load-balanced again
tt.counters("demo/app=client")                        # connects, retransmits, resets, drops by reason
```

Addresses are `{"ip": ..., "port": ...}` in the rows (`None` when not connected); tables print them as `ip:port`. Remote IPs are annotated with Pod/Service names (`PEER`).

## Events and packet capture (background)

Both run in the background and keep the session free; look at them in later steps.

```python
ev = tt.events("demo/app=client", types=["connect", "retransmit", "reset_received", "drop"])
...                                  # cause something
ev.wait(type="connect", timeout=10)  # until a matching event arrives
ev                                   # <Events running: 7 {'drop:QDISC_DROP': 3, 'retransmit': 2, ...}>
ev.where(type="drop")                # Table: time, pod, type, src, dst, detail, node
ev.stop()

cap = tt.pcap("demo/app=client", "/tmp/x.pcap", ports=80, duration=0)  # one pod's eth0, on whichever node; 0 = until stop
cap.stop(); cap.packets().where(flags=lambda f: "S" in f)              # quick look; tshark for more
```

| Event type | Detail |
|---|---|
| `connect` | Handshake done, `connect_ms` from SYN to established |
| `state` | Other TCP state changes, `old_state` -> `state`. `SYN_SENT` -> `CLOSE` means a connect attempt was given up; its time since `SYN_SENT` is the client's connect timeout |
| `retransmit` | Retransmitted segment, with socket state (`SYN_SENT` = connect retries) |
| `reset_sent`, `reset_received` | RST, with socket state |
| `drop` | Packet freed by the kernel with a reason: `QDISC_DROP` (netem loss), `NETFILTER_DROP` (reject, firewalls), `NO_SOCKET` (nothing listening, or socket gone), ... |

For socket events `src` is the pod's end. A socket that has not bound a port yet shows its address without port.

A typical step: start events and a capture, apply a fault for a while, then compare.

```bash
pysess exec tt -t 60 <<'EOF'
import time
ev = tt.events("demo/app=client", types=["connect", "retransmit", "drop"])
cap = tt.pcap("demo/app=client", "/tmp/nosyn.pcap", ports=80, duration=0)
with tt.set("nosyn", "demo/app=client", "demo/echo", tcp_flags="syn", loss_pct=100, ttl_s=60) as f:
    tt.kill("demo/app=client", "demo/echo")   # force new connections
    time.sleep(5)
    print(tt.get("nosyn"))                    # matched / drop counters while installed
time.sleep(3)
cap.stop(); ev.stop()
print(ev.summary())
ev.where(type="connect")                      # connect_ms of connections that waited for a SYN retry
EOF
```

`ttl_s` is a safety net in case the step is interrupted before the `with` block exits.

## Reading captures with tshark

Analyze with `tshark` first; offer Wireshark (`wireshark -r`) to the user afterwards.

```bash
tshark -r cap.pcap -q -z conv,tcp                       # connections, bytes, durations
tshark -r cap.pcap -q -z expert                         # retransmissions, resets, zero windows
tshark -r cap.pcap -Y 'tcp.flags.reset==1' -T fields -e frame.time_relative -e ip.src -e tcp.stream
tshark -r cap.pcap -Y 'tcp.stream==3'                   # one connection
```

- A non-standard TLS port needs `-d tcp.port==18200,tls`. For another protocol inside TLS add a second layer: `-d tcp.port==9011,tls -d tls.port==9011,ldap`.
- Check `http2` as well as `http`: clients that negotiate h2 by ALPN (curl, Go) show nothing for `-Y http`.
- RSTs at the end of otherwise normal connections are common (client closes with unread data); look at when they occur, not only how many.
- In the pod's capture the destination of Service traffic is the ClusterIP; DNAT to the pod IP happens later in the node namespace (`tt.conntrack` shows the mapping).
- Set `LC_ALL=C` when parsing `tshark` statistics; the default locale inserts thousands separators.

## TLS decryption with key logs

Key logs from one end of the connection are enough. Wireshark/tshark read them with `-o tls.keylog_file:keys.log`. Key logs decrypt everything captured with them: `chmod 600`, keep them out of the repository, delete them after use.

| Program | How |
|---|---|
| curl, Firefox, Chrome | `SSLKEYLOGFILE=/tmp/keys.log` |
| Java (JSSE) | No built-in support (JDK-8262880 is unresolved). Use [extract-tls-secrets](https://github.com/neykov/extract-tls-secrets): `-javaagent:extract-tls-secrets-5.0.0.jar=/tmp/keys.log` at startup, or attach to a running JVM (below). [jSSLKeyLog](https://github.com/jsslkeylog/jsslkeylog) 1.4 is a startup-only alternative; its `java.lang.classfile` variant (Java 24+) is less likely to break on new JDKs, and `:detailed` adds timestamps and endpoints. |
| Go | No `SSLKEYLOGFILE` support in the standard library. Only in code: `tls.Config{KeyLogWriter: f}`. For a Go server you cannot change, log keys at the client. |
| OpenSSL apps | Only OpenSSL 3.5+ built with `enable-sslkeylog` reads `SSLKEYLOGFILE`; older versions never do, and distribution builds of 3.5 (Ubuntu 26.04, Debian 13, Alpine) do not enable it. Preload [scripts/sslkeylog/](./scripts/sslkeylog/README.md) instead (below). |
| GnuTLS apps | `SSLKEYLOGFILE` works natively. Check which library the program links (`ldd <binary> \| grep -E 'ssl\|gnutls'`): Ubuntu 24.04 slapd uses GnuTLS, Ubuntu 26.04 slapd uses OpenSSL. |

Java, attach to a running JVM in a pod. The image needs the `jdk.attach` module (`java --list-modules | grep jdk.attach`); the JVM is usually PID 1:

```bash
curl -sfLo /tmp/extract-tls-secrets.jar \
  https://repo1.maven.org/maven2/name/neykov/extract-tls-secrets/5.0.0/extract-tls-secrets-5.0.0.jar
kubectl exec -i <pod> -- sh -c 'cat > /tmp/extract-tls-secrets.jar' < /tmp/extract-tls-secrets.jar
kubectl exec <pod> -- java -jar /tmp/extract-tls-secrets.jar list
kubectl exec <pod> -- java -jar /tmp/extract-tls-secrets.jar attach 1 /tmp/keys.log
# ... capture and trigger traffic ...
kubectl exec <pod> -- cat /tmp/keys.log > /tmp/keys.log
kubectl exec <pod> -- java -jar /tmp/extract-tls-secrets.jar detach 1
kubectl exec <pod> -- rm -f /tmp/keys.log /tmp/extract-tls-secrets.jar
```

- Only handshakes after attaching are logged. A pooled connection opened earlier stays undecryptable: start the capture and agent, then cause new connections (`tt.kill(...)` on the client's connections, or use the agent at startup).
- Java 21+ prints a dynamic agent loading warning; it is harmless.
- For a test JVM (Surefire/Failsafe), add the agent to `<argLine>`.

OpenSSL apps without `SSLKEYLOGFILE` support (e.g. slapd on Ubuntu 26.04):

```bash
cc -std=gnu17 <skill-dir>/scripts/sslkeylog/sslkeylog.c -shared -o /tmp/libsslkeylog.so -fPIC -ldl
LD_PRELOAD=/tmp/libsslkeylog.so SSLKEYLOGFILE=/tmp/keys.log <program>
```

- `-std=gnu17` is needed with GCC 15+, whose default C23 rejects the file's `int (*func)()` declarations ("too many arguments to function"). It is harmless on older GCC.
- The library finds OpenSSL at runtime, so `-lssl` is not needed, but build it with the C library of the image the program runs in (glibc vs musl). A builder stage in the image's Dockerfile does this; set `LD_PRELOAD` in the entrypoint only when `SSLKEYLOGFILE` is set.
- Statically linked programs are not affected by `LD_PRELOAD`.
- For a server, the key log covers every TLS listener of the process, including StartTLS on a plain port.

OpenLDAP (slapd) in kind:

- Keep `ulimit -n 1024` in the entrypoint and set a pod memory limit. slapd sizes its connection table from the open-file limit, which is about 1e9 in kind pods, and grows to tens of GB, freezing the host ([kind#4244](https://github.com/kubernetes-sigs/kind/issues/4244)).
- Use `127.0.0.1`, not `localhost`, in `ldaps://` URLs: libldap canonicalizes `localhost` to the hostname, which is not in the certificate (`hostname (precision) does not match`).
- When teletap cannot be deployed, build the image with `tshark`, capture with `-i any` to a file in a mounted volume, and raise the pod memory limit.

Decrypt and share:

```bash
tshark -r cap.pcap -o tls.keylog_file:/tmp/keys.log -d tcp.port==18200,tls -Y 'http || http2'
editcap --inject-secrets tls,/tmp/keys.log cap.pcap cap-with-keys.pcapng   # self-contained file
wireshark -o tls.keylog_file:/tmp/keys.log -r cap.pcap
```

## Load and application metrics

Use [echoclient](../echoclient/SKILL.md), in the cluster (as the demo client does) or from the host in the background with [runagent](../runagent/SKILL.md).

- Load from the host passes through the faulted pod only if the request path does (for example, faults on a backend's outbound traffic while the load hits its frontend).
- Counters (`http_client_requests_total{code}`, `http_client_errors_total`, `worker_errors_total`) are cumulative; compare readings before and after a fault.
- Percentiles are over the whole run, so a short fault window is diluted. Compare histogram buckets (`http_client_request_duration_seconds`) read before and after the fault instead.
- In the demo, the client serves metrics on `:9090/metrics`, the echoserver on `:8080/metrics` (`http_request_duration_seconds`, `http_requests_total`, `http_connections_by_state`).

## REST API

The driver wraps each node's REST API on port 9050 (`kubectl -n teletap port-forward ds/teletap 9050` reaches one node): `GET /` info, `/pods`, `/services`, `/faults[/{name}]`, `POST /kill`, `/sockets`, `/conntrack`, `/events`, `/counters`, `/pcap`; query parameters `pods`, `peers`, `ports`, `proto`, `states`, `types`, `duration`, each repeatable. All responses are JSON. teletap serves the OpenAPI spec at `/openapi.yaml`.

## Without teletap

When teletap cannot be deployed (no NRI, no privileged pods allowed), see [references/advanced.md](./references/advanced.md) for running `tc`, `iptables` and `tcpdump` in a pod's network namespace by hand.
