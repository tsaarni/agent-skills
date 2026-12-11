---
name: kind
description: "Create or access a local Kind Kubernetes cluster."
---

# Kind Clusters

Each cluster publishes its ports on its own address: a loopback address on Linux, a VM address on macOS (see "macOS (colima)"). Examples use cluster `mycluster` at `127.0.0.101`, with hostnames `*.127-0-0-101.nip.io`.

---

## Create Cluster

List the addresses of existing clusters. Reuse the cluster's address if it already exists, otherwise pick an address not in the list: any `127.x.x.x` on Linux, any `192.168.64.2`-`192.168.64.254` on macOS:

```bash
docker ps --filter label=io.x-k8s.kind.cluster --format '{{.Label "io.x-k8s.kind.cluster"}} {{.Ports}}'
```

```bash
kind get clusters | grep -qx mycluster || kind create cluster --name mycluster --config - <<EOF
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
nodes:
- role: control-plane
- role: worker
  extraPortMappings:
  - containerPort: 80
    hostPort: 80
    listenAddress: "127.0.0.101"
  - containerPort: 443
    hostPort: 443
    listenAddress: "127.0.0.101"
EOF
```

Options:

- NodePort services on low ports such as 80:
  ```yaml
  kubeadmConfigPatches:
  - |
    kind: ClusterConfiguration
    apiServer:
      extraArgs:
        service-node-port-range: "80-32767"
  ```
- Host directories:
  ```yaml
    extraMounts:
    - hostPath: /absolute/path/on/host
      containerPath: /path/in/node
      readOnly: true
  ```

---

## Reach Host Processes from Pods

Point a selector-less Service at the host's address as seen from pods, the `kind` network gateway:

```bash
docker network inspect kind | jq -r '.[0].IPAM.Config[] | select(.Subnet | contains(":") | not) | .Gateway'
```

The host process must listen on `0.0.0.0`. With gateway `172.18.0.1`:

```bash
cat <<EOF | kubectl apply -f -
kind: Service
apiVersion: v1
metadata:
  name: <service>
  namespace: <namespace>
spec:
  type: ClusterIP
  ports:
  - port: <port>
    targetPort: <port>
---
kind: EndpointSlice
apiVersion: discovery.k8s.io/v1
metadata:
  name: <service>-1
  namespace: <namespace>
  labels:
    kubernetes.io/service-name: <service>
addressType: IPv4
endpoints:
- addresses:
  - 172.18.0.1
ports:
- port: <port>
EOF
```

---

## Load Local Images

```bash
kind load docker-image <image>:<tag> --name mycluster
```

---

## macOS (colima)

Use `192.168.64.X` instead of `127.0.0.X` everywhere, also in hostnames (`*.192-168-64-101.nip.io`). X = 2-254.

Check:

```bash
colima ssh -- ip route show table local | grep -q '^local 192.168.64.0/24 ' && echo OK
```

If not OK on an existing VM: write `override.yaml` as below, then `colima stop && colima start` (restarts Kind clusters).

Setup from scratch:

```bash
brew install colima docker kind kubectl
mkdir -p ~/.colima/_lima/_config && cat > ~/.colima/_lima/_config/override.yaml <<'EOF'
networks:
- vzNAT: true
provision:
- mode: system
  script: |
    #!/bin/sh
    ip route replace local 192.168.64.0/24 dev lo
    ip route replace 192.168.64.1 dev lima1 table local
EOF
colima start --vm-type vz --mount-type virtiofs --cpu 2 --memory 2
colima ssh -- ip -4 -br addr show lima1   # expect 192.168.64.2/24, else use that subnet
```

Test from Mac:

```bash
docker run -d --rm --name nettest -p 192.168.64.101:8099:8080 busybox sh -c 'echo ok > /i; httpd -f -p 8080 -h /'
curl -s -m 5 http://192.168.64.101:8099/i; docker rm -f nettest
```

Apply routes to running VM without restart:

```bash
colima ssh -- sh -c 'sudo ip route replace local 192.168.64.0/24 dev lo; sudo ip route replace 192.168.64.1 dev lima1 table local'
```

Rules:

- Routes go in `override.yaml`, never in colima's `provision: after-boot` (first boot hangs ~4 min).
- One Kind cluster at a time; VM is 2 CPU / 2 GiB. Ask before deleting another cluster.
- Host from pods: `192.168.5.2`.
- `extraMounts` `hostPath` must be under `$HOME`.
- `colima delete` removes VM and `~/.colima/default/colima.yaml`, keeps `override.yaml` and Docker data (`--data` removes it).
