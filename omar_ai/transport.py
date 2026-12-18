"""HTTP transport for AI providers (stdlib only).

* :class:`HttpTransport` — abstract POST interface (JSON in, status +
  headers + body out; streaming variant yields byte lines).
* :class:`UrllibTransport` — production transport built on
  ``http.client`` with **connection reuse** (keep-alive per host),
  per-request timeouts and safe teardown.
* :class:`SSEParser` — server-sent-event decoding used by streaming.

No API keys ever appear in logs: the transport only forwards headers
it is given and never logs them.
"""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
from abc import ABC, abstractmethod
from typing import Any, Iterator, Mapping
from urllib.parse import urlparse

from .errors import (
    ProviderProtocolError,
    ProviderTimeoutError,
    TransportError,
)


class HttpTransport(ABC):
    """Minimal HTTP interface a provider needs."""

    @abstractmethod
    def post_json(
        self,
        url: str,
        headers: Mapping[str, str],
        body: Mapping[str, Any],
        timeout: float,
    ) -> tuple[int, dict[str, str], bytes]:
        """POST JSON; returns (status, headers, body_bytes)."""

    @abstractmethod
    def stream_post(
        self,
        url: str,
        headers: Mapping[str, str],
        body: Mapping[str, Any],
        timeout: float,
    ) -> Iterator[bytes]:
        """POST with ``stream: true``; yields raw response lines."""

    @abstractmethod
    def get(
        self, url: str, headers: Mapping[str, str], timeout: float
    ) -> tuple[int, dict[str, str], bytes]:
        """GET (used for explicit health probes only)."""

    @abstractmethod
    def close(self) -> None:
        """Release any pooled connections."""


class UrllibTransport(HttpTransport):
    """Keep-alive HTTPS transport using ``http.client``.

    Connections are pooled per (host, port). On any connection error the
    pooled socket is discarded and the call fails with a typed
    :class:`TransportError` (the reliability layer decides about
    retries — the transport itself never retries).
    """

    def __init__(self) -> None:
        self._conns: dict[tuple[str, int], http.client.HTTPConnection] = {}
        self._lock = __import__("threading").RLock()

    # -- helpers ---------------------------------------------------------
    def _split(self, url: str) -> tuple[str, int, str, bool]:
        parts = urlparse(url)
        if parts.scheme not in ("http", "https"):
            raise TransportError(
                f"Unsupported URL scheme: {parts.scheme!r}",
                context={"url": url},
            )
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "https" else 80)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        return host, port, path, parts.scheme == "https"

    def _acquire(
        self, host: str, port: int, https: bool, timeout: float
    ) -> http.client.HTTPConnection:
        key = (host, port)
        with self._lock:
            conn = self._conns.get(key)
            if conn is not None:
                return conn
            if https:
                ctx = ssl.create_default_context()
                conn = http.client.HTTPSConnection(
                    host, port, timeout=timeout, context=ctx
                )
            else:
                conn = http.client.HTTPConnection(host, port, timeout=timeout)
            self._conns[key] = conn
            return conn

    def _drop(self, host: str, port: int) -> None:
        key = (host, port)
        with self._lock:
            conn = self._conns.pop(key, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - best effort
                pass

    @staticmethod
    def _request(
        conn: http.client.HTTPConnection,
        method: str,
        path: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, dict[str, str], bytes]:
        conn.timeout = timeout
        conn.request(method, path, body=body, headers=dict(headers))
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data

    def _post_once(
        self,
        url: str,
        headers: Mapping[str, str],
        payload: bytes,
        timeout: float,
    ) -> tuple[int, dict[str, str], bytes]:
        host, port, path, https = self._split(url)
        conn = self._acquire(host, port, https, timeout)
        try:
            return self._request(conn, "POST", path, headers, payload, timeout)
        except (socket.timeout, TimeoutError) as exc:
            self._drop(host, port)
            raise ProviderTimeoutError(
                f"Request to {host} timed out after {timeout}s",
                context={"host": host, "cause": type(exc).__name__},
            ) from exc
        except (http.client.HTTPException, OSError, ConnectionError) as exc:
            # Stale pooled connection or network failure: drop and retry
            # once on a fresh connection (transparent re-connect, not a
            # retry of the *logical* request — safe even for POSTs that
            # may have been partially sent? To stay strictly safe we do
            # NOT resend bodies automatically: surface the error and let
            # the reliability layer own retry semantics.
            self._drop(host, port)
            raise TransportError(
                f"Connection to {host} failed: {type(exc).__name__}: {exc}",
                context={"host": host, "cause": type(exc).__name__},
            ) from exc

    # -- interface -------------------------------------------------------
    def post_json(
        self,
        url: str,
        headers: Mapping[str, str],
        body: Mapping[str, Any],
        timeout: float,
    ) -> tuple[int, dict[str, str], bytes]:
        payload = json.dumps(body).encode("utf-8")
        hdrs = dict(headers)
        hdrs.setdefault("Content-Type", "application/json")
        hdrs.setdefault("Accept", "application/json")
        return self._post_once(url, hdrs, payload, timeout)

    def stream_post(
        self,
        url: str,
        headers: Mapping[str, str],
        body: Mapping[str, Any],
        timeout: float,
    ) -> Iterator[bytes]:
        payload = json.dumps(body).encode("utf-8")
        hdrs = dict(headers)
        hdrs.setdefault("Content-Type", "application/json")
        hdrs.setdefault("Accept", "text/event-stream")
        host, port, path, https = self._split(url)
        conn = self._acquire(host, port, https, timeout)
        try:
            conn.timeout = timeout
            conn.request("POST", path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            if resp.status >= 400:
                data = resp.read()
                # Hand the error back through the provider's normal path.
                yield b"__ERROR__" + str(resp.status).encode() + b"__" + data
                return
            while True:
                line = resp.readline()
                if not line:
                    break
                yield line
        except (socket.timeout, TimeoutError) as exc:
            self._drop(host, port)
            raise ProviderTimeoutError(
                f"Stream from {host} timed out after {timeout}s",
                context={"host": host},
            ) from exc
        except (http.client.HTTPException, OSError, ConnectionError) as exc:
            self._drop(host, port)
            raise TransportError(
                f"Stream connection to {host} failed: {type(exc).__name__}",
                context={"host": host, "cause": type(exc).__name__},
            ) from exc

    def get(
        self, url: str, headers: Mapping[str, str], timeout: float
    ) -> tuple[int, dict[str, str], bytes]:
        host, port, path, https = self._split(url)
        conn = self._acquire(host, port, https, timeout)
        try:
            return self._request(conn, "GET", path, headers, None, timeout)
        except (socket.timeout, TimeoutError) as exc:
            self._drop(host, port)
            raise ProviderTimeoutError(
                f"GET to {host} timed out after {timeout}s",
                context={"host": host},
            ) from exc
        except (http.client.HTTPException, OSError, ConnectionError) as exc:
            self._drop(host, port)
            raise TransportError(
                f"GET to {host} failed: {type(exc).__name__}",
                context={"host": host, "cause": type(exc).__name__},
            ) from exc

    def close(self) -> None:
        with self._lock:
            conns = list(self._conns.values())
            self._conns.clear()
        for conn in conns:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


class SSEParser:
    """Decode server-sent-event byte lines into (event, json_payload)."""

    def __init__(self) -> None:
        self._data_lines: list[str] = []
        self._event: str | None = None

    def feed(self, line: bytes) -> tuple[str | None, Any] | None:
        """Feed one raw line; returns (event, parsed_json) at event end."""
        try:
            text = line.decode("utf-8").rstrip("\n").rstrip("\r")
        except UnicodeDecodeError:
            return None
        if text == "":
            # Dispatch accumulated event.
            if not self._data_lines and self._event is None:
                return None
            raw = "\n".join(self._data_lines)
            event = self._event or "message"
            self._data_lines = []
            self._event = None
            if raw == "[DONE]":
                return ("done", None)
            try:
                return (event, json.loads(raw))
            except json.JSONDecodeError:
                return (event, {"_unparsed": raw})
        if text.startswith(":"):
            return None  # comment/keep-alive
        if text.startswith("event:"):
            self._event = text[6:].strip()
            return None
        if text.startswith("data:"):
            self._data_lines.append(text[5:].lstrip())
            return None
        return None


def raise_for_stream_error(line: bytes, provider: str, correlation_id: str) -> None:
    """Handle the transport-level ``__ERROR__`` marker line."""
    if not line.startswith(b"__ERROR__"):
        return
    try:
        rest = line[len(b"__ERROR__") :]
        status_bytes, _, body = rest.partition(b"__")
        status = int(status_bytes.decode())
    except (ValueError, UnicodeDecodeError):
        raise ProviderProtocolError(
            f"{provider}: malformed stream error marker",
            context={"correlation_id": correlation_id},
        ) from None
    from .errors import ai_error_from_status

    raise ai_error_from_status(
        status,
        provider=provider,
        correlation_id=correlation_id,
        body_snippet=body.decode("utf-8", errors="replace"),
    )


def elapsed_ms(started: float) -> float:
    return (time.time() - started) * 1000.0
