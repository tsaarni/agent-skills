"""OpenBao / HashiCorp Vault from a pysess session. Usage: see openbao-development SKILL.md.

api() prints the API: signatures and docstring summaries; help(name) shows the details.

Covers what is repeated on every call or easy to get wrong by hand: one-line responses with
cleaned-up errors, LIST/SCAN, switching identity, Transit base64 + associated_data + batch
results, and call counting from Prometheus metrics. Everything else is plain bao.get/post/...
with OpenBao REST paths (reference snippets in SKILL.md).

Stdlib only. Import it with `pysess new -n bao --import bao_driver.py`: it runs as its own module
and only `__all__` is assigned in the session. Imports are aliased (`_json`), so running the
file in the session's globals instead does not let caller variables shadow them.

Checks (run after editing):
    uvx ruff format --line-length 100 bao_driver.py
    uvx ruff check --line-length 100 --select E,W,F,I,UP,B,SIM bao_driver.py
    uvx ty check bao_driver.py
"""

from __future__ import annotations

import base64 as _base64
import collections as _collections
import contextlib as _contextlib
import inspect as _inspect
import json as _json
import re as _re
import ssl as _ssl
import sys as _sys
import urllib.error as _urlerror
import urllib.parse as _urlparse
import urllib.request as _urlrequest
from collections.abc import Generator
from email.message import Message as _Message
from typing import Any

__all__ = ["Bao", "BatchError", "Counts", "HTTPError", "Metrics", "Response", "api"]

_PREVIEW = 300
_List = list  # Bao.list() shadows the builtin inside the class body (annotations)


class HTTPError(Exception):
    """Raised by Response.expect() and by the helpers (login, encrypt, decrypt, metrics)."""

    def __init__(self, message: str, response: Response) -> None:
        super().__init__(message)
        self.response = response


class Response:
    """HTTP response; never raised on 4xx/5xx.

    Attributes: method, url, status_code, headers, content. r["key"] is r.json()["key"].
    r.data is the "data" object, r.errors the "errors" list. repr: one line; print(r): whole body.
    """

    def __init__(
        self, method: str, url: str, status: int, headers: _Message, content: bytes
    ) -> None:
        self.method, self.url, self.status_code = method, url, status
        self.headers, self.content = headers, content
        self._json: Any = None
        self._parsed = False

    @property
    def ok(self) -> bool:
        """status_code < 400."""
        return self.status_code < 400

    @property
    def text(self) -> str:
        """Body as text (UTF-8)."""
        return self.content.decode("utf-8", "replace")

    def json(self) -> Any:
        """Parsed body (None for an empty body); ValueError if not JSON."""
        if not self._parsed:
            self._json = _json.loads(self.content) if self.content.strip() else None
            self._parsed = True
        return self._json

    def _obj(self) -> dict[str, Any]:
        try:
            body = self.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    def __getitem__(self, key: Any) -> Any:
        return self.json()[key]

    @property
    def data(self) -> Any:
        """The "data" object of the body (None if absent)."""
        return self._obj().get("data")

    @property
    def errors(self) -> list[str]:
        """The "errors" list of the body ([] if absent); "1 error occurred: * x" shown as "x"."""
        return [_clean_error(e) for e in self._obj().get("errors") or []]

    @property
    def warnings(self) -> list[str]:
        """The "warnings" list of the body ([] if absent)."""
        return self._obj().get("warnings") or []

    def expect(self, *codes: int) -> Response:
        """Return self if status is in codes (default 2xx), else raise HTTPError."""
        good = self.status_code in codes if codes else 200 <= self.status_code < 300
        if not good:
            want = ", ".join(map(str, codes)) or "2xx"
            raise HTTPError(f"expected {want}, got {self!r}", self)
        return self

    def _body_preview(self) -> str:
        if self.errors or "errors" in self._obj():
            return f"errors={self.errors}"
        try:
            body = self.json()
        except ValueError:
            return " ".join(self.text.split())[:_PREVIEW]
        if isinstance(body, dict) and "request_id" in body:
            # Standard response wrapper: show its data (a 404 with only warnings shows nothing).
            body = body.get("data")
            if body is None:
                return ""
        elif isinstance(body, dict) and isinstance(body.get("data"), dict | list):
            body = body["data"]
        s = _json.dumps(body)
        return s if len(s) <= _PREVIEW else s[:_PREVIEW] + "..."

    def __repr__(self) -> str:
        path = _urlparse.urlsplit(self.url).path
        parts = [f"<{self.status_code} {self.method} {path}"]
        preview = self._body_preview() if self.content.strip() else ""
        if preview:
            parts.append(preview)
        if self.warnings:
            parts.append(f"warnings={self.warnings}")
        return " ".join(parts) + ">"

    def __str__(self) -> str:
        if not self.content:
            return repr(self)
        try:
            return _json.dumps(self.json(), indent=2)
        except ValueError:
            return self.text


class BatchError(Exception):
    """Failed item of a batch encrypt/decrypt; returned in the result list, not raised."""


_MULTIERROR = _re.compile(r"^\d+ errors? occurred:\s*")


def _clean_error(e: Any) -> Any:
    # hashicorp/go-multierror format: "1 error occurred:\n\t* permission denied\n\n"
    if not isinstance(e, str) or not _MULTIERROR.match(e):
        return e
    items = [s.strip() for s in _MULTIERROR.sub("", e).split("\n\t* ")]
    return "; ".join(s.lstrip("* ").strip() for s in items if s.strip())


def _b64(value: str | bytes) -> str:
    raw = value.encode() if isinstance(value, str) else value
    return _base64.b64encode(raw).decode()


class Bao:
    """OpenBao / Vault REST client: bao.get/post/put/delete/list/scan(path, ...).

    path is relative to /v1/ ("transit/keys/k" or "/v1/transit/keys/k"); a full URL is used as is.
    token: sent as X-Vault-Token; per call token= overrides it ("" = no token).
    Other identities: with_token(), login() return a new Bao that shares url and TLS settings.
    ca: CA file for https; verify=False skips verification.

    Attributes: url, token, namespace, headers, timeout.
    """

    def __init__(
        self,
        url: str = "http://127.0.0.1:8200",
        token: str | None = None,
        namespace: str | None = None,
        timeout: float = 30,
        verify: bool = True,
        ca: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.token, self.namespace, self.timeout = token, namespace, timeout
        self.headers = dict(headers or {})
        self.ssl = _ssl.create_default_context(cafile=ca)
        if not verify:
            self.ssl.check_hostname = False
            self.ssl.verify_mode = _ssl.CERT_NONE
        self._opener = _urlrequest.build_opener(_urlrequest.HTTPSHandler(context=self.ssl))

    def __repr__(self) -> str:
        tok = f"...{self.token[-4:]}" if self.token else None
        return f"Bao({self.url!r}, token={tok!r})"

    def abs_url(self, path: str) -> str:
        """Full URL of an API path."""
        if "://" in path:
            return path
        path = path.lstrip("/")
        return f"{self.url}/{path if path.startswith('v1/') else 'v1/' + path}"

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json: Any = None,
        data: bytes | str | None = None,
        *,
        token: str | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> Response:
        """Send a request; json: JSON body, data: raw body. Any method (LIST, SCAN, ...)."""
        url = self.abs_url(path)
        if params:
            url += ("&" if "?" in url else "?") + _urlparse.urlencode(params, doseq=True)
        hdrs: dict[str, str] = {}
        body: bytes | None = None
        if json is not None:
            body, hdrs["Content-Type"] = _json.dumps(json).encode(), "application/json"
        elif data is not None:
            body = data.encode() if isinstance(data, str) else data
        tok = self.token if token is None else token
        if tok:
            hdrs["X-Vault-Token"] = tok
        if self.namespace:
            hdrs["X-Vault-Namespace"] = self.namespace
        hdrs.update(self.headers)
        hdrs.update(headers or {})
        req = _urlrequest.Request(url, data=body, method=method, headers=hdrs)
        try:
            with self._opener.open(req, timeout=timeout or self.timeout) as r:
                return Response(method, r.url, r.status, r.headers, r.read())
        except _urlerror.HTTPError as e:
            return Response(method, url, e.code, e.headers, e.read())

    def get(self, path: str, params: dict[str, Any] | None = None, **kw: Any) -> Response:
        """request("GET", ...)."""
        return self.request("GET", path, params, **kw)

    def post(self, path: str, json: Any = None, **kw: Any) -> Response:
        """request("POST", ...); keyword json is the body."""
        return self.request("POST", path, json=json, **kw)

    def put(self, path: str, json: Any = None, **kw: Any) -> Response:
        """request("PUT", ...)."""
        return self.request("PUT", path, json=json, **kw)

    def delete(self, path: str, **kw: Any) -> Response:
        """request("DELETE", ...)."""
        return self.request("DELETE", path, **kw)

    def list(self, path: str, **kw: Any) -> Response:
        """request("LIST", ...); r.data["keys"] (404 = nothing below path)."""
        return self.request("LIST", path, **kw)

    def scan(self, path: str, **kw: Any) -> Response:
        """request("SCAN", ...): recursive list (OpenBao only, needs "scan" capability)."""
        return self.request("SCAN", path, **kw)

    # Identities

    def with_token(self, token: str | None) -> Bao:
        """Copy of this client with another token."""
        other = object.__new__(Bao)
        other.__dict__.update(self.__dict__)
        other.headers = dict(self.headers)
        other.token = token
        return other

    def login(self, path: str, **body: Any) -> Bao:
        """Log in without a token -> client with the returned auth.client_token.

        bao.login("auth/userpass/login/joe", password="pw"),
        bao.login("auth/kubernetes/login", role="r", jwt=sa_token). For a child token use
        with_token(bao.post("auth/token/create", json={...})["auth"]["client_token"]).
        """
        r = self.post(path, json=body, token="").expect(200)
        return self.with_token(r["auth"]["client_token"])

    # Transit

    def encrypt(
        self,
        key: str,
        plaintext: str | bytes | _List[str | bytes],
        aad: str | bytes | None = None,
        context: str | bytes | None = None,
        mount: str = "transit",
        **body: Any,
    ) -> Any:
        """Ciphertext "vault:vN:..." (missing key is created if allowed); a list = batch_input.

        aad: associated_data (AES-GCM / ChaCha keys), context: derived keys. Batch result items
        that failed are BatchError objects. Raises HTTPError on request failure.
        """
        extra = {"associated_data": aad, "context": context}
        extra = {k: _b64(v) for k, v in extra.items() if v is not None}
        if isinstance(plaintext, list):
            items = [{"plaintext": _b64(p), **extra} for p in plaintext]
            r = self.post(f"{mount}/encrypt/{key}", json={"batch_input": items, **body})
            return _batch(r, "ciphertext", str)
        r = self.post(
            f"{mount}/encrypt/{key}", json={"plaintext": _b64(plaintext), **extra, **body}
        )
        return r.expect(200).data["ciphertext"]

    def decrypt(
        self,
        key: str,
        ciphertext: str | _List[str],
        aad: str | bytes | None = None,
        context: str | bytes | None = None,
        mount: str = "transit",
        **body: Any,
    ) -> Any:
        """Plaintext bytes; a list = batch_input (failed items are BatchError objects).

        Raises HTTPError on failure.
        """
        extra = {"associated_data": aad, "context": context}
        extra = {k: _b64(v) for k, v in extra.items() if v is not None}
        if isinstance(ciphertext, list):
            items = [{"ciphertext": c, **extra} for c in ciphertext]
            r = self.post(f"{mount}/decrypt/{key}", json={"batch_input": items, **body})
            return _batch(r, "plaintext", _base64.b64decode)
        r = self.post(f"{mount}/decrypt/{key}", json={"ciphertext": ciphertext, **extra, **body})
        return _base64.b64decode(r.expect(200).data["plaintext"])

    # Metrics

    def metrics(self) -> Metrics:
        """Snapshot of Prometheus metrics (sys/metrics?format=prometheus)."""
        r = self.get("sys/metrics", {"format": "prometheus"}).expect(200)
        return Metrics.parse(r.text)

    @_contextlib.contextmanager
    def counting(self) -> Generator[Counts]:
        """with bao.counting() as c: ...  -> c: route counts that changed inside the block.

        Counts all clients of the server, not only this one. Route metrics are per operation +
        mount (e.g. "update transit"): Transit encrypt and decrypt are both "update"; encrypt
        that creates the key is "create".
        """
        before = self.metrics()
        counts = Counts()
        try:
            yield counts
        finally:
            counts.update(self.metrics().routes() - before.routes())


def _batch(r: Response, field: str, conv: Any) -> list[Any]:
    # Batch requests answer 400 if any item fails (and 200 otherwise); items carry "error".
    if r.status_code not in (200, 400) or not isinstance(r.data, dict):
        r.expect(200)
    out: list[Any] = []
    for item in r.data.get("batch_results", []):
        out.append(BatchError(item["error"]) if item.get("error") else conv(item[field]))
    return out


class Counts(_collections.Counter):
    """Route call counts, e.g. {"update transit": 2, "read secret": 1}."""

    def __repr__(self) -> str:
        return f"Counts({dict(self)})" if self else "Counts()"


_ROUTE = _re.compile(r"^vault_route_([a-z]+)_(.*)__count$")


class Metrics(dict):
    """Prometheus metrics: {"name{labels}": value}. routes(): per route call counts."""

    @classmethod
    def parse(cls, text: str) -> Metrics:
        """Parse Prometheus text format."""
        m = cls()
        for line in text.splitlines():
            if not line or line.startswith("#"):
                continue
            name, _, value = line.rpartition(" ")
            try:
                m[name] = float(value)
            except ValueError:
                continue
        return m

    def routes(self) -> Counts:
        """Calls per "operation mount" from vault_route_<op>_<mount>__count.

        The metric name has "/" and "-" replaced by "_", so they cannot be told apart: a mount
        named "my-kv" or "my_kv" shows as "my/kv".
        """
        out = Counts()
        for name, value in self.items():
            match = _ROUTE.match(name)
            if match:
                out[f"{match[1]} {match[2].replace('_', '/').rstrip('/')}"] = int(value)
        return out


# api()

_API: list[Any] = [Bao, Response, Metrics, Counts, BatchError, HTTPError]


def _summary(obj: Any) -> str:
    return ((_inspect.getdoc(obj) or "").splitlines() or [""])[0]


def _signature(obj: Any) -> str:
    try:
        sig = _inspect.signature(obj)
    except (TypeError, ValueError):
        return "(...)"
    params = [
        p.replace(annotation=_inspect.Parameter.empty)
        for p in sig.parameters.values()
        if p.name not in ("self", "cls")
    ]
    ret = sig.return_annotation
    text = str(sig.replace(parameters=params, return_annotation=_inspect.Signature.empty))
    text += f" -> {ret}" if ret is not _inspect.Signature.empty and ret != "None" else ""
    return text.replace("_List[", "list[")


def _driver_api(name: Any = None) -> None:
    """Print this driver's API; api() calls it for every loaded driver."""
    for obj in [name] if name is not None else _API:
        print(f"{obj.__name__}{_signature(obj)}  # {_summary(obj)}")
        if not isinstance(obj, type):
            continue
        seen: set[str] = set()
        for cls in obj.__mro__:
            if cls in (object, dict, _collections.Counter, Exception, BaseException):
                break
            for attr, member in vars(cls).items():
                if attr.startswith("_") or attr in seen:
                    continue
                seen.add(attr)
                if isinstance(member, property):
                    print(f"  .{attr}  # {_summary(member)}")
                elif isinstance(member, (classmethod, staticmethod)):
                    fn = member.__func__
                    print(f"  .{attr}{_signature(fn)}  # {_summary(fn)}")
                elif callable(member):
                    print(f"  .{attr}{_signature(member)}  # {_summary(member)}")


def api(name: Any = None) -> None:
    """Print the driver API: signatures and one-line summaries.

    api(Bao) prints one class; help(Bao.encrypt) shows the details.
    With several drivers imported (pysess --import), api() lists each driver, and api(name) uses
    the driver that defines name.
    """
    # Every loaded driver module has _driver_api(); the same code is in each driver.
    drivers = {
        getattr(m, "__name__", ""): f
        for m in list(_sys.modules.values())
        if callable(f := getattr(m, "__dict__", {}).get("_driver_api"))
    }
    if name is not None:
        drivers.get(getattr(name, "__module__", "") or "", _driver_api)(name)
        return
    if len(drivers) <= 1:
        _driver_api()
        return
    for mod, show in drivers.items():
        print(f"# {mod}")
        show()
