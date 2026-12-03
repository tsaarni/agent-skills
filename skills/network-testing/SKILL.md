---
name: network-testing
description: "Network testing of pods in kind: packet capture, TLS decryption with key logs (Java, OpenSSL, Go, curl), load generation, and fault injection (latency, loss, timeouts, resets) with tc/netem and iptables."
---

# Network testing

Pick the lightest tool for the question:

- **What is on the wire** (protocol, headers, who closes, retries): capture with tcpdump, read with `tshark`.
- **What is inside TLS**: capture plus a key log from one end of the connection.
- **How the system behaves under load**: [echoclient](../echoclient/SKILL.md).
- **How it behaves when the network breaks**: `tc`/`netem` and `iptables` in the pod's network namespace.
- **Several at once, with a timeline** (fault on/off, probe results, load errors): [scripts/net_driver.py](./scripts/net_driver.py) in `pysess`.

Everything below uses standard tools; the driver only adds cleanup, background probes and a merged timeline.

## Entering a pod's network namespace (kind)

The kind node is a Docker container named after the node (`kubectl get pod <pod> -o jsonpath='{.spec.nodeName}'`). It has `nsenter`, `crictl`, `tc`, `iptables`, `ip`, `ss` and `curl`, but not `tcpdump`.

```bash
NODE=<cluster>-control-plane
PID=$(docker exec $NODE bash -c 'crictl inspect --output go-template --template "{{.info.pid}}" \
      $(crictl ps -q --name "^<container>$" --label io.kubernetes.pod.name=<pod>)')
docker exec $NODE nsenter -t $PID -n ss -tnp      # any node binary, in the pod's network namespace
```

- `nsenter -n` switches only the network namespace: the node's binaries and filesystem are used, and pod DNS does not work. Use Service ClusterIPs or pod IPs.
- In the pod's namespace the destination of Service traffic is the ClusterIP; DNAT to the pod IP happens later in the node namespace.
- The PID changes when the pod restarts, and everything set in the old namespace is gone.

## Capture

`tcpdump` runs from a throwaway `nicolaka/netshoot` container that shares the node's PID namespace, so the same `$PID` works. The pcap streams to the host:

```bash
docker run --rm --name netcap --privileged --pid=container:$NODE nicolaka/netshoot \
  nsenter -t $PID -n tcpdump -U -i any -w - 'tcp port 18200' > /tmp/cap.pcap
# stop: docker kill netcap   (killing the docker client does not stop tcpdump)
```

`-U` flushes per packet; without it a killed capture loses the buffer. Analyze on the host with `tshark` first; offer Wireshark (`wireshark -k -i -` reading the same pipe, or `wireshark -r`) to the user afterwards.

```bash
tshark -r cap.pcap -q -z conv,tcp                       # connections, bytes, durations
tshark -r cap.pcap -q -z expert                         # retransmissions, resets, zero windows
tshark -r cap.pcap -Y 'tcp.flags.reset==1' -T fields -e frame.time_relative -e ip.src -e tcp.stream
tshark -r cap.pcap -Y 'tcp.stream==3'                   # one connection
```

- A non-standard TLS port needs `-d tcp.port==18200,tls`. For another protocol inside TLS add a second layer: `-d tcp.port==9011,tls -d tls.port==9011,ldap`.
- Check `http2` as well as `http`: clients that negotiate h2 by ALPN (curl, Go) show nothing for `-Y http`.
- RSTs at the end of otherwise normal connections are common (client closes with unread data); look at when they occur, not only how many.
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

- Only handshakes after attaching are logged. A pooled connection opened earlier stays undecryptable: start the capture and agent, then cause new connections (restart the client, wait for idle timeout, or use the agent at startup).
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
- When the netshoot capture cannot be used (no Docker access to the node), build the image with `tshark`, capture with `-i any` to a file in a mounted volume, and raise the pod memory limit.

Decrypt and share:

```bash
tshark -r cap.pcap -o tls.keylog_file:/tmp/keys.log -d tcp.port==18200,tls -Y 'http || http2'
editcap --inject-secrets tls,/tmp/keys.log cap.pcap cap-with-keys.pcapng   # self-contained file
wireshark -o tls.keylog_file:/tmp/keys.log -r cap.pcap
```

## Load

Use [echoclient](../echoclient/SKILL.md). For correlating with faults, write a Go program that dumps `metrics.DumpMetricsJSON` every second to a file, and run it in the background with [runagent](../runagent/SKILL.md). The driver's `load_jsonl()` turns that file into per-second deltas on the timeline.

- Counters (`http_client_requests_total`, `http_client_errors_total`, `worker_errors_total`) are cumulative; compare consecutive lines.
- Percentiles are over the whole run, so a short fault window is diluted. For latency during a fault, use the driver's probe or a separate histogram per phase.
- `ts` has one-second resolution.
- Load from the host passes through the faulted pod only if the request path does (for example, faults on a backend's outbound traffic while the load hits its frontend).

## Faults

Run in the pod's namespace (`docker exec $NODE nsenter -t $PID -n ...`). These shape the pod's outgoing traffic, which covers requests the pod makes and responses it sends.

```bash
# Limit netem to one destination port: band 3 of a prio qdisc
tc qdisc add dev eth0 root handle 1: prio
tc filter add dev eth0 parent 1: protocol ip u32 match ip dport 18200 0xffff flowid 1:3
tc qdisc add dev eth0 parent 1:3 handle 30: netem delay 500ms 100ms
tc qdisc change dev eth0 parent 1:3 handle 30: netem loss 30%        # also: duplicate, corrupt, reorder, rate

iptables -A OUTPUT -p tcp --dport 18200 --syn -j DROP                # connect timeout
iptables -A OUTPUT -p tcp --dport 18200 ! --syn -j DROP              # hang on established connections
iptables -A OUTPUT -p tcp --dport 18200 --syn -j REJECT --reject-with tcp-reset    # connection refused
iptables -A OUTPUT -p tcp --dport 18200 ! --syn -j REJECT --reject-with tcp-reset  # reset mid-stream

tc qdisc del dev eth0 root; iptables -F OUTPUT                       # remove everything
```

- netem delays each packet, so a new connection pays the delay once per round trip: TCP handshake, TLS handshake, request. 500 ms delay is about 1.5 s for a new HTTPS request, 0.5 s on a reused connection.
- netem loss causes TCP retransmissions, which the application sees as latency, not errors. Use iptables for errors.
- A SYN drop retries with backoff (1 s, 2 s, ...): a request that starts just before the rule is removed succeeds late, and one may see "refused" from a later SYN if the rule changes while it waits.
- Packets dropped or rejected in `OUTPUT` never reach the interface, so a capture in the same namespace does not show them. Capture on the other side, or count with `iptables -L OUTPUT -v -n`.
- Rules stay until removed, also when the test that set them failed. Check with `tc qdisc show; iptables -S`.
- Faults that netem and iptables cannot produce (close after N bytes, slicing data into small packets), and delaying incoming traffic: [references/advanced.md](./references/advanced.md).

## Driver (`pysess`)

[scripts/net_driver.py](./scripts/net_driver.py) runs the same commands, remembers how to undo them, and collects a timeline.

```bash
pysess new -n net <skill-dir>/scripts/net_driver.py
pysess exec net -c 'kc = Pod("keycloak-0")'      # namespace=, container=, context=
```

| Call | Does |
|---|---|
| `Pod(name, namespace="default", container=None, context=None)` | Resolve node, PID and IP. `refresh()` after a pod restart. |
| `p.sh(cmd)` | Run a shell command in the namespace (not tracked). |
| `p.fault(cmd_or_list, seconds=None, undo=None)` | Apply tc/iptables commands as one fault; context manager, `.remove()`, or auto-remove after `seconds`. Undo is derived for `iptables -A/-I` and `tc qdisc add`; pass `undo=` otherwise. |
| `p.reset()` / `p.state()` | Undo everything applied through `p` / show qdiscs, filters and rules. |
| `Probe(p, url_or_tcp, interval=0.5, timeout=3, label=None, curl_args="-k")` | Repeated curl (status, connect/TLS/total time, error kind) or `tcp://host:port` connect from the namespace. `.stop()`. Times are request start times. |
| `Capture(p, bpf="", path=None)` | Background tcpdump via netshoot; `.stop()` returns the pcap path. |
| `pcap_summary(path, keylog=None, decode=(), display_filter="")` | SYN/RST/retransmission/fatal alert counts, TCP conversations, decrypted HTTP/1 and HTTP/2 messages. |
| `load_jsonl(path, source="load")` | Add echoclient JSONL metrics to the timeline (re-read to update). |
| `mark(name)`, `note(source, text)` | Add your own events. |
| `timeline(since=None, collapse=True, clear=False)` | Merged events; runs of the same result from one source are collapsed with p50/max. |
| `cleanup()` | Stop probes and captures, reset faults. Also runs at interpreter exit; call it before `pysess kill`. |

```bash
pysess exec net -t 60 <<'EOF'
import time
pr = Probe(kc, "https://10.96.29.96:18200/v1/sys/health", interval=0.3, timeout=2)
cap = Capture(kc, "tcp port 18200")
with kc.fault("iptables -A OUTPUT -p tcp --dport 18200 --syn -j DROP"):
    time.sleep(5)
time.sleep(3)
pr.stop(); path = cap.stop()
print(timeline())
print(pcap_summary(path))
EOF
```

```
+   0.00s  probe keycloak-0 200 x2 until +0.32s ms p50=3 max=4
+   0.33s  capture          keycloak-0: start /tmp/netcap-keycloak-0-3fc4ee.pcap tcp port 18200
+   0.39s  fault            keycloak-0: + iptables -A OUTPUT -p tcp --dport 18200 --syn -j DROP
+   0.64s  probe keycloak-0 ERR timeout x2 until +2.97s
+   5.29s  probe keycloak-0 200 x7 until +8.29s ms p50=4 max=1065
+   5.45s  fault            keycloak-0: - iptables -A OUTPUT -p tcp --dport 18200 --syn -j DROP
+   8.98s  capture          keycloak-0: stop /tmp/netcap-keycloak-0-3fc4ee.pcap
frames=190 syn=8 rst=12 retrans=0 tls_fatal_alerts=0
```

The request started at 5.29 s, just before the rule was removed, succeeded after one SYN retry (1065 ms). The capture has no dropped SYNs: see the pitfall under Faults.

Reloading the file (`pysess exec net <file>`) clears the timeline and the list of pods to reset; call `cleanup()` first.
