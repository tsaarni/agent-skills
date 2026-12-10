---
name: openbao-development
description: "OpenBao: dev environment, testing, troubleshooting, runtime behavior."
---

# OpenBao Development

## Build and Run

Quick setup without compiling: dev server with fixed root token:

```bash
go run . server -dev -dev-root-token-id=root  # fixed root token
```

Compile and run with integrated storage (Raft):

```bash
make   # binary in bin/bao
```

Create configuration file and data directories:

```bash
TMP_DATA=$(mktemp -d)
mkdir -p ${TMP_DATA}/node1/data
cat > ${TMP_DATA}/node1/config.hcl <<EOF
storage "raft" { path = "${TMP_DATA}/node1/data" }
listener "tcp" { address = "127.0.0.1:8200"; tls_disable = true }
telemetry { prometheus_retention_time = "24h"; disable_hostname = true }
api_addr     = "http://127.0.0.1:8200"
cluster_addr = "https://127.0.0.1:8201"
EOF
```

Run the server on background and initialize/unseal it (store unseal keys and root token in `init.json` for later use):

```bash
runagent run -n bao -- bin/bao server -config=${TMP_DATA}/node1/config.hcl

export BAO_ADDR=http://127.0.0.1:8200
bin/bao operator init -key-shares=1 -key-threshold=1 -format=json > ${TMP_DATA}/init.json
bin/bao operator unseal $(jq -r '.unseal_keys_b64[0]' ${TMP_DATA}/init.json)

# Use with bao CLI
export BAO_TOKEN=$(jq -r '.root_token' ${TMP_DATA}/init.json)
bin/bao secrets enable -path=secret kv
```

Raft data files and inspecting them with raft-inspector: [references/raft-storage.md](./references/raft-storage.md).

## Run Tests

```bash
make test TEST=./path/to/pkg TESTARGS="-v"    # run specific tests
```

## Debugging

Debug and profile with the [go-debugging skill](../go-debugging/SKILL.md): headless Delve driven from `pysess`, pprof, execution trace. OpenBao specifics:

- Build without optimizations so locals and inlined functions stay visible: `go build -gcflags="all=-N -l" -o bin/bao .`
- Start the server under Delve with runagent, e.g. `runagent run -n dlv-bao -- dlv exec bin/bao --headless --listen=127.0.0.1:2345 --api-version=2 --accept-multiclient -- server -dev -dev-root-token-id=root`, or `dlv attach` to a running server.
- A running server serves pprof under `/v1/sys/pprof/` (root token or `sudo`); no rebuild or restart needed. From the driver session: `open("cpu.pb.gz", "wb").write(bao.get("sys/pprof/profile", {"seconds": 30}).expect(200).content)`, stacks with `print(bao.get("sys/pprof/goroutine", {"debug": 1}).text)`.

VS Code: `program: "${workspaceFolder}"`, args: `["server", "-dev", "-dev-root-token-id=root", "-log-level=debug"]`.

## Audit Log

API creation of audit devices is disabled. Add to the server config (applied on start or SIGHUP):

```hcl
audit {
  type    = "file"
  path    = "stdout"
  options { file_path = "stdout" }
}
```

```json
"audit": [{"type": "file", "path": "stdout", "options": {"file_path": "stdout"}}]
```

## Load Testing

Load testing with the echoclient Go SDK: [references/load-testing.md](./references/load-testing.md).

## OpenBao REST API Reference

### Python driver (pysess)

Talk to OpenBao / Vault from a `pysess` session (see the [pysess skill](../pysess/SKILL.md)) with [scripts/bao_driver.py](./scripts/bao_driver.py) (stdlib only). Use it for all REST calls instead of curl or httpie. The driver keeps only what repeats on every call or is easy to get wrong: one-line responses, switching identity, Transit encoding, metrics deltas. Everything else is a plain call; see the reference below.

```bash
pysess new -n bao -c 'pysess.import_file("<skill-dir>/scripts/bao_driver.py", name="baod")'
pysess exec bao <<'EOF'
bao = baod.Bao("http://127.0.0.1:8200", token="root")   # paths relative to /v1/
ct = bao.encrypt("k", "secret", aad="tenant-1")  # base64 handled; list = batch_input
bao.decrypt("k", ct, aad="tenant-1")           # b'secret'; baod.HTTPError on failure
sa = bao.login("auth/kubernetes/login", role="r", jwt=sa_token)   # client with the login token
with bao.counting() as n: ...                  # route metrics delta, e.g. {"update transit": 2}
EOF
```

The driver is imported as module `baod`; use its names as `baod.Name` (`baod.Bao`, `except baod.HTTPError`); `help(baod.Name)` shows the details.

Responses never raise on 4xx/5xx; repr shows status, path and `errors` (go-multierror text cleaned). Check setup steps with `.expect(...)`. After editing the driver, import it again with `pysess exec bao -c 'pysess.import_file(baod.__file__, name="baod")'` (same `name`, or a second module is created) and create the objects again.

Reference (plain calls, `bao` from above):

```python
# Tokens and policies
bao.put("sys/policies/acl/app", json={"policy": 'path "transit/encrypt/k" { capabilities = ["update"] }'})
app = bao.with_token(bao.post("auth/token/create", json={"policies": ["app"], "ttl": "1h"})["auth"]["client_token"])
app.get("auth/token/lookup-self").data            # display_name, policies, ttl, meta
app.post("sys/capabilities-self", json={"paths": ["transit/encrypt/k"]}).data   # {path: [caps]}
app.post("auth/token/revoke-self")
bao.login("auth/userpass/login/joe", password="pw")

# Mounts (existing path: 400 "path is already in use at <path>/")
bao.post("sys/mounts/transit", json={"type": "transit"})
bao.post("sys/mounts/kv2", json={"type": "kv", "options": {"version": "2"}})
bao.post("sys/auth/kubernetes", json={"type": "kubernetes"})
bao.get("sys/mounts").data                        # {"kv2/": {"type": "kv", "options": {"version": "2"}}, ...}

# KV v1: <mount>/<path>, body = the secret
bao.post("secret/app/db", json={"password": "x"}); bao.get("secret/app/db").data; bao.list("secret/app").data["keys"]
# KV v2: data/ for read/write/delete (body wrapped in "data"), metadata/ for list and full delete
bao.post("kv2/data/app/db", json={"data": {"password": "x"}})
bao.get("kv2/data/app/db", {"version": 1}).data["data"]
bao.list("kv2/metadata/app"); bao.delete("kv2/data/app/db"); bao.delete("kv2/metadata/app/db")
# Missing secret / empty list: 404. v2 path without data/: 404 with a warning "Invalid path for a versioned K/V".

# Transit keys
bao.post("transit/keys/k", json={"type": "aes256-gcm96"}); bao.post("transit/keys/k/rotate")
bao.get("transit/keys/k").data                    # type, latest_version, min_decryption_version, keys {version: time}
bao.post("transit/keys/k/config", json={"min_decryption_version": 2})   # older versions become unusable
bao.post("transit/keys/k/config", json={"deletion_allowed": True}); bao.delete("transit/keys/k")

# Seal state (no token needed for status / unseal)
bao.get("sys/seal-status", token="").json()       # sealed, t, n, progress, version
bao.put("sys/seal"); bao.put("sys/unseal", json={"key": unseal_key}, token="")
```

Gotcha: Transit encrypt to a key that does not exist yet creates it, which is a `create` operation. A policy with only `update` on `transit/encrypt/<key>` then gives 403; add `create`, or create the key first.

### Docs

Read the local copy first, `~/work/openbao/website/content/docs/` (`.mdx`), fallback online https://openbao.org/docs/ and https://openbao.org/docs/api/.

- `api/` — HTTP API reference (method, path, parameters, examples)
  - `api/secret/` — secrets engines: `kv/kv-v1.mdx`, `kv/kv-v2.mdx`, `transit.mdx`, `pki.mdx`, ...
  - `api/auth/` — auth methods: `token.mdx`, `kubernetes.mdx`, `jwt.mdx`, `approle.mdx`, `userpass.mdx`, `cert.mdx`, ...
  - `api/system/` — `sys/` endpoints: mounts, policies, seal/unseal, health, metrics, pprof, storage/raft, ...
- `secrets/`, `auth/` — concepts and setup of each engine and auth method
- `concepts/` — tokens, policies, seal, integrated storage, ...
- `configuration/` — server config file (listener, storage, seal, telemetry, audit)
- `commands/` — `bao` CLI

## Run Website Locally

```bash
cd website
make          # serves at http://localhost:3000/openbao
```

## Reproduction Scripts

When the user wants to show a bug to others, write a standalone reproduction script. Example of a good one: https://github.com/hashicorp/vault/issues/32099


## Run on Kubernetes (Kind)

Locally built bao in a Kind cluster without a container image, Kubernetes auth method, JWT auth with Kubernetes as OIDC provider: [references/kubernetes.md](./references/kubernetes.md).

## Appendix: Tools

- **runagent** — background process manager (on PATH; fallback `go run github.com/tsaarni/runagent/cmd/runagent@latest`)
- **pysess** — persistent Python sessions, used for the [Python driver](#python-driver-pysess); see the [pysess skill](../pysess/SKILL.md)
- **raft-inspector** — `go run github.com/tsaarni/raft-inspector@latest` — raft storage inspector, see [references/raft-storage.md](./references/raft-storage.md)
- **echoclient** — `github.com/tsaarni/echoclient` — Go SDK for load testing, see [references/load-testing.md](./references/load-testing.md)
