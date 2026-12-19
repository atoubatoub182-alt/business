"""Safe HTTP layer for provider access.

* ``Transport`` ABC — real implementation uses urllib (stdlib);
  tests inject ``MockTransport`` (deterministic, offline).
* ``SafeHttpClient`` enforces: HTTPS-only by default, host allow-lists
  per provider, private/loopback/link-local address blocking (SSRF),
  bounded redirects with re-validation, response size caps, timeouts,
  and redacted request logging. Provider base URLs are hardcoded in
  provider modules — never taken from unvalidated user input.
"""

from __future__ import annotations

import ipaddress
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .errors import (
    ProviderTimeoutError,
    ProviderTransportError,
    ResponseTooLargeError,
    UnsafeURLError,
)

#: default User-Agent (providers may require their own; SEC requires a
#: declared UA with contact info — configured via env for that provider)
DEFAULT_USER_AGENT = "AI-OMAR-Acquisition/1.4 (+https://github.com/atoubatoub182-alt/business)"

_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localdomain")


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes
    url: str = ""

    @property
    def text(self) -> str:
        charset = "utf-8"
        ct = str(self.headers.get("content-type", "")).lower()
        if "charset=" in ct:
            charset = ct.split("charset=")[-1].split(";")[0].strip() or "utf-8"
        return self.body.decode(charset, errors="replace")

    def json(self) -> Any:
        import json

        return json.loads(self.text)


class Transport:
    """Abstract HTTP transport."""

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        timeout: float = 10.0,
        max_bytes: int = 5_000_000,
    ) -> HttpResponse:  # pragma: no cover - interface
        raise NotImplementedError


class UrllibTransport(Transport):
    """Real network transport (stdlib urllib)."""

    def __init__(self, *, allow_private: bool = False) -> None:
        self._allow_private = allow_private

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        timeout: float = 10.0,
        max_bytes: int = 5_000_000,
    ) -> HttpResponse:
        # pre-resolve and block private targets BEFORE connecting
        _assert_public_url(url, allow_private=self._allow_private)
        req = urllib.request.Request(url, method=method)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        ctx = ssl.create_default_context()
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                body = resp.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise ResponseTooLargeError(
                        "response exceeds size limit",
                        context={"url": _redact_url(url), "max_bytes": max_bytes},
                    )
                return HttpResponse(
                    status=getattr(resp, "status", 200) or 200,
                    headers={k.lower(): v for k, v in resp.headers.items()},
                    body=body,
                    url=resp.geturl(),
                )
        except (UnsafeURLError, ResponseTooLargeError):
            raise
        except urllib.error.HTTPError as exc:
            # non-2xx still carries a body worth reading
            body = b""
            try:
                body = exc.read(max_bytes)
            except Exception:  # noqa: BLE001
                pass
            return HttpResponse(
                status=exc.code,
                headers={k.lower(): v for k, v in (exc.headers or {}).items()},
                body=body,
                url=url,
            )
        except socket.timeout as exc:
            raise ProviderTimeoutError(
                f"request timed out after {timeout}s",
                context={"url": _redact_url(url)},
            ) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise ProviderTimeoutError(
                    f"request timed out after {timeout}s",
                    context={"url": _redact_url(url)},
                ) from exc
            raise ProviderTransportError(
                f"transport failure: {type(reason).__name__}",
                context={"url": _redact_url(url)},
            ) from exc
        except ssl.SSLError as exc:
            raise ProviderTransportError(
                "tls failure", context={"url": _redact_url(url)}
            ) from exc


@dataclass
class MockTransport(Transport):
    """Deterministic offline transport for tests.

    ``routes`` maps "METHOD url-prefix" (or bare url-prefix) to either
    an ``HttpResponse``, a callable ``(url, headers) -> HttpResponse``,
    an ``Exception`` to raise, or a list cycled per call.
    """

    routes: dict[str, Any] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)
    default_status: int = 404

    def add(self, url_prefix: str, response: Any) -> None:
        self.routes[url_prefix] = response

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        timeout: float = 10.0,
        max_bytes: int = 5_000_000,
    ) -> HttpResponse:
        self.calls.append(
            {"url": url, "method": method, "headers": dict(headers or {}),
             "timeout": timeout}
        )
        # longest prefix wins so specific routes override generics
        for prefix in sorted(self.routes, key=len, reverse=True):
            if url.startswith(prefix):
                target = self.routes[prefix]
                if isinstance(target, list):
                    target = target.pop(0) if len(target) > 1 else target[0]
                if isinstance(target, Exception):
                    raise target
                if callable(target):
                    return target(url, dict(headers or {}))
                return target
        return HttpResponse(
            status=self.default_status,
            headers={"content-type": "text/plain"},
            body=b"not found",
            url=url,
        )


# ------------------------------------------------------------------ safety --

def _redact_url(url: str) -> str:
    """URL without query values (query strings may carry tokens)."""
    parts = urllib.parse.urlsplit(url)
    if not parts.query:
        return url
    keys = [kv.split("=", 1)[0] for kv in parts.query.split("&") if kv]
    q = "&".join(f"{k}=REDACTED" for k in keys) if keys else ""
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, q, "")
    )


def _host_guard(hostname: str, *, allow_private: bool) -> None:
    if not hostname:
        raise UnsafeURLError("url has no host", context={"url": "<redacted>"})
    lowered = hostname.lower().rstrip(".")
    if lowered in ("localhost",) or lowered.endswith(_BLOCKED_HOST_SUFFIXES):
        if not allow_private:
            raise UnsafeURLError(
                "host is blocked by network policy",
                context={"host": lowered},
            )
    # literal IPs: block loopback/link-local/private/reserved
    try:
        addr = ipaddress.ip_address(lowered)
    except ValueError:
        addr = None
    if addr is not None and not allow_private:
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_reserved
            or addr.is_multicast
            or addr.is_unspecified
        ):
            raise UnsafeURLError(
                "address is in a blocked range",
                context={"host": lowered},
            )


def validate_url(
    url: str,
    *,
    allowed_schemes: tuple[str, ...] = ("https",),
    allow_private: bool = False,
    require_host_suffix: str | None = None,
) -> str:
    """Validate a URL before any network use (SSRF policy).

    * scheme allow-list (https by default);
    * hostname not private/loopback/link-local (unless allow_private);
    * optional required host suffix (e.g. ".sec.gov") so a compromised
      redirect or user input cannot leave the provider's domain.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in allowed_schemes:
        raise UnsafeURLError(
            "scheme not allowed",
            context={"scheme": parts.scheme, "allowed": list(allowed_schemes)},
        )
    if parts.username or parts.password:
        raise UnsafeURLError(
            "credentials embedded in url are not allowed",
            context={"url": _redact_url(url)},
        )
    host = parts.hostname or ""
    _host_guard(host, allow_private=allow_private)
    if require_host_suffix and not (
        host.lower() == require_host_suffix.lstrip(".").lower()
        or host.lower().endswith(require_host_suffix.lower())
    ):
        raise UnsafeURLError(
            "host outside provider domain",
            context={"host": host, "required_suffix": require_host_suffix},
        )
    return url


def _assert_public_url(url: str, *, allow_private: bool) -> None:
    """Deep check: resolve DNS and reject private answers."""
    validate_url(url, allow_private=allow_private)
    host = urllib.parse.urlsplit(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise ProviderTransportError(
            "dns resolution failed", context={"host": host}
        ) from exc
    if not allow_private:
        for info in infos:
            ip = info[4][0]
            try:
                addr = ipaddress.ip_address(ip)
            except ValueError:
                continue
            if addr.is_private or addr.is_loopback or addr.is_link_local:
                raise UnsafeURLError(
                    "host resolves to a blocked address",
                    context={"host": host},
                )


@dataclass
class SafeHttpClient:
    """Policy-enforcing HTTP client bound to one provider."""

    transport: Transport
    base_url: str = ""
    allowed_schemes: tuple[str, ...] = ("https",)
    host_suffix: str | None = None      # e.g. ".sec.gov"
    allow_private: bool = False
    timeout: float = 10.0
    max_bytes: int = 5_000_000
    max_redirects: int = 3
    default_headers: dict[str, str] = field(default_factory=dict)
    on_log: Callable[[str, dict[str, Any]], None] | None = None

    def build_url(self, path: str, params: Mapping[str, Any] | None = None) -> str:
        if path.startswith(("http://", "https://")):
            url = path
        else:
            base = self.base_url.rstrip("/")
            url = f"{base}/{path.lstrip('/')}"
        if params:
            clean = {
                k: v for k, v in params.items() if v is not None
            }
            if clean:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(
                    clean, doseq=True
                )
        return url

    def get(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        headers: Mapping[str, str] | None = None,
        accept: str = "application/json",
    ) -> HttpResponse:
        return self.request("GET", path, params=params, headers=headers,
                            accept=accept)

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        accept: str = "application/json",
    ) -> HttpResponse:
        url = self.build_url(path, params)
        merged = dict(self.default_headers)
        merged.setdefault("User-Agent", DEFAULT_USER_AGENT)
        merged.setdefault("Accept", accept)
        if headers:
            merged.update(headers)

        redirects = 0
        current_url, current_method, current_body_headers = url, method, merged
        while True:
            validate_url(
                current_url,
                allowed_schemes=self.allowed_schemes,
                allow_private=self.allow_private,
                require_host_suffix=self.host_suffix,
            )
            if self.on_log:
                self.on_log(
                    "http.request",
                    {"method": current_method, "url": _redact_url(current_url)},
                )
            resp = self.transport.request(
                current_url,
                method=current_method,
                headers=current_body_headers,
                timeout=self.timeout,
                max_bytes=self.max_bytes,
            )
            if resp.status in (301, 302, 303, 307, 308):
                location = str(resp.headers.get("location", ""))
                if not location:
                    return resp
                redirects += 1
                if redirects > self.max_redirects:
                    raise UnsafeURLError(
                        "too many redirects",
                        context={"url": _redact_url(current_url)},
                    )
                current_url = urllib.parse.urljoin(current_url, location)
                continue
            if len(resp.body) > self.max_bytes:
                # defense in depth: enforced regardless of transport
                raise ResponseTooLargeError(
                    "response exceeds configured size limit",
                    context={
                        "url": _redact_url(current_url),
                        "bytes": len(resp.body),
                        "max_bytes": self.max_bytes,
                    },
                )
            return resp


__all__ = [
    "HttpResponse",
    "Transport",
    "UrllibTransport",
    "MockTransport",
    "SafeHttpClient",
    "validate_url",
    "DEFAULT_USER_AGENT",
    "_redact_url",
]
