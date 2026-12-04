# Network faults without teletap

## In a pod's network namespace (kind)

The kind node is a Docker container named after the node (`kubectl get pod <pod> -o jsonpath='{.spec.nodeName}'`). It has `nsenter`, `crictl`, `tc`, `iptables`, `ip`, `ss` and `curl`, but not `tcpdump`.

```bash
NODE=<cluster>-control-plane
PID=$(docker exec $NODE bash -c 'crictl inspect --output go-template --template "{{.info.pid}}" \
      $(crictl ps -q --name "^<container>$" --label io.kubernetes.pod.name=<pod>)')
docker exec $NODE nsenter -t $PID -n ss -tnp      # any node binary, in the pod's network namespace
```

- `nsenter -n` switches only the network namespace: the node's binaries and filesystem are used, and pod DNS does not work. Use Service ClusterIPs or pod IPs.
- The PID changes when the pod restarts, and everything set in the old namespace is gone.

Capture from a throwaway `nicolaka/netshoot` container that shares the node's PID namespace:

```bash
docker run --rm --name netcap --privileged --pid=container:$NODE nicolaka/netshoot \
  nsenter -t $PID -n tcpdump -U -i any -w - 'tcp port 18200' > /tmp/cap.pcap
# stop: docker kill netcap   (killing the docker client does not stop tcpdump)
```

`-U` flushes per packet; without it a killed capture loses the buffer.

Faults (outgoing traffic of the pod), run with `docker exec $NODE nsenter -t $PID -n ...`:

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

tc qdisc show; iptables -S                                           # what is installed
tc qdisc del dev eth0 root; iptables -F OUTPUT                       # remove everything
```

- Rules stay until removed or the pod restarts, also when the test that set them failed.
- Packets dropped or rejected in `OUTPUT` never reach the interface, so a capture in the same namespace does not show them. Count with `iptables -L OUTPUT -v -n`.
- netem only shapes egress. To delay what a pod receives, fault the egress of the other side.
