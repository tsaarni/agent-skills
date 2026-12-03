# Advanced network faults

## Delaying incoming traffic

netem only shapes egress. To delay what a pod receives, put the fault on the egress of the other side instead (the server pod's responses, or the client pod's requests); this needs no extra setup.

When only one side can be touched, redirect ingress to an `ifb` device and shape its egress. Requires the `ifb` kernel module on the host; not yet tried inside a kind pod's namespace:

```bash
ip link add ifb0 type ifb && ip link set ifb0 up
tc qdisc add dev eth0 handle ffff: ingress
tc filter add dev eth0 parent ffff: protocol ip u32 match ip sport 18200 0xffff action mirred egress redirect dev ifb0
tc qdisc add dev ifb0 root netem delay 500ms
# remove: tc qdisc del dev eth0 ingress; ip link del ifb0
```

## Toxiproxy

[Toxiproxy](https://github.com/Shopify/toxiproxy) is a TCP proxy with an HTTP API (port 8474) for faults that act on the byte stream rather than packets:

- `limit_data`: close the connection after N bytes (truncated responses)
- `slicer`: split data into small chunks with delays
- `slow_close`, `timeout` (stop data, close after N ms), `reset_peer`, `latency`, `bandwidth`
- `toxicity`: fraction of connections affected

Unlike netem it is not transparent: clients must connect to the proxy's listen address, and TLS hostname verification must accept that name. The proxy always accepts the TCP connection, so it cannot produce a connect timeout or "connection refused" from the real server. Image `ghcr.io/shopify/toxiproxy`; the API is unauthenticated unless `TOXIPROXY_AUTH_TOKEN` is set.

```bash
curl -s -XPOST localhost:8474/proxies -d '{"name":"bao","listen":"0.0.0.0:18200","upstream":"openbao-real:18200"}'
curl -s -XPOST localhost:8474/proxies/bao/toxics -d '{"type":"limit_data","attributes":{"bytes":500}}'
curl -s -XPOST localhost:8474/reset
```
