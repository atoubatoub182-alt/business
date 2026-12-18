"""GPT-6 Astra provider adapter (OpenAI first-party API).

Facts used by this adapter were verified against provider documentation
on 2026-12-18 (see ``ProviderMetadata.verification_sources``):

* Model id: ``gpt-6-astra`` (lower-case, hyphenated, no vendor prefix).
* Base URL: ``https://api.openai.com/v1``.
* Auth: ``Authorization: Bearer $OPENAI_API_KEY`` (project API key).
* Endpoints: ``/responses`` (recommended; required for tool calling),
  ``/chat/completions`` (plain text), ``/batch``. Not supported:
  Realtime, Assistants, Fine-tuning, Embeddings, moderation, legacy
  Completions, ``/v1/messages``.
* Context window: 1,050,000 tokens (≤ 922,000 prompt); max output
  128,000 tokens; text+images in, text out.
* Pricing (published 2026-09-16): $10.00 / 1M input,
  $1.00 / 1M cached input, $50.00 / 1M output tokens.
* Reasoning effort: ``low|medium|high|xhigh|max`` (``none`` → HTTP 400).
* Unsupported request fields: ``temperature``, ``top_p``,
  ``top_logprobs``, ``logprobs`` — rejected client-side with a clear
  error instead of a server 400.
* Streaming: server-sent events on both endpoints.

**Connection status in this environment: NOT verified.** No API
credentials are present and network egress is restricted, so no live
call was made. The adapter is exercised end-to-end through an injected
mock transport (see ``tests/test_ai_astra.py``).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any, Iterator, Mapping

from ..errors import (
    ProviderAuthenticationError,
    ProviderProtocolError,
    ProviderUnavailableError,
    RequestCancelledError,
    TransportError,
    ai_error_from_status,
)
from ..transport import (
    HttpTransport,
    SSEParser,
    UrllibTransport,
    raise_for_stream_error,
)
from ..types import (
    ChatRequest,
    Message,
    ProviderResponse,
    StreamChunk,
    Usage,
    UsageSource,
)
from .base import (
    AIProvider,
    HealthStatus,
    ModelInfo,
    ProviderCapability,
    ProviderHealth,
    ProviderMetadata,
)

ASTRA_MODEL_ID = "gpt-6-astra"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_API_KEY_ENV = "OPENAI_API_KEY"
ADAPTER_VERSION = "1.0.0"

#: Parameters GPT-6 Astra rejects (verified: migration guide requires
#: removing temperature/top_p/top_logprobs; logprobs unsupported).
FORBIDDEN_PARAMS = frozenset({"temperature", "top_p", "top_logprobs", "logprobs"})

#: Verified reasoning efforts (``none`` returns HTTP 400).
VALID_REASONING_EFFORTS = ("low", "medium", "high", "xhigh", "max")

#: Allow-listed extra request parameters forwarded to the API.
ALLOWED_PARAMS = frozenset(
    {"max_output_tokens", "reasoning_effort", "max_completion_tokens"}
)

VERIFICATION_SOURCES = (
    "https://www.orcarouter.ai/blog/gpt-6-astra-api",
    "https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-openai-gpt-6-astra.html",
    "https://therouter.ai/blog/gpt-6-astra-api-integration-routing-guide/",
    "https://router.one/blog/gpt-6-astra-api-guide",
)


def _astra_model_info(model_id: str) -> ModelInfo:
    return ModelInfo(
        id=model_id,
        display_name="GPT-6 Astra",
        context_window=1_050_000,
        max_output_tokens=128_000,
        capabilities=(
            ProviderCapability.CHAT,
            ProviderCapability.STREAMING,
            ProviderCapability.JSON_OBJECT,
            ProviderCapability.JSON_SCHEMA,
            ProviderCapability.TOOLS,
            ProviderCapability.VISION,
            ProviderCapability.BATCH,
            ProviderCapability.REASONING_EFFORT,
        ),
        reasoning_efforts=VALID_REASONING_EFFORTS,
        input_per_mtok=10.0,
        output_per_mtok=50.0,
        cached_input_per_mtok=1.0,
        notes=(
            "tool calling requires the /responses endpoint; "
            "temperature/top_p/logprobs unsupported"
        ),
    )


class AstraProvider(AIProvider):
    """OpenAI-compatible adapter for ``gpt-6-astra``.

    The HTTP transport is injectable so tests exercise request building,
    response parsing, streaming, retry-after and error normalisation
    without any network access.
    """

    def __init__(
        self,
        provider_id: str = "astra",
        *,
        base_url: str = DEFAULT_BASE_URL,
        api_key_env: str = DEFAULT_API_KEY_ENV,
        model: str = ASTRA_MODEL_ID,
        api: str = "responses",          # "responses" | "chat"
        timeout_seconds: float = 60.0,
        transport: HttpTransport | None = None,
        extra_headers: Mapping[str, str] | None = None,
        api_key: str | None = None,      # only for tests; prefer env var
        verification: str = "verified-docs",
    ) -> None:
        if api not in ("responses", "chat"):
            raise ValueError("api must be 'responses' or 'chat'")
        self._id = provider_id
        self._base_url = base_url.rstrip("/")
        self._api_key_env = api_key_env
        self._model = model
        self._api = api
        self._timeout = float(timeout_seconds)
        self._transport = transport or UrllibTransport()
        self._extra_headers = dict(extra_headers or {})
        self._explicit_key = api_key
        self._verification = verification
        self._last_health = ProviderHealth(status=HealthStatus.UNKNOWN)
        self._consecutive_failures = 0
        self._latencies: list[float] = []
        self._closed = False
        self._metadata = ProviderMetadata(
            id=provider_id,
            name="GPT-6 Astra (OpenAI)",
            adapter_version=ADAPTER_VERSION,
            protocol="openai-responses-v1" if api == "responses"
            else "openai-chat-completions-v1",
            models=(_astra_model_info(model),),
            capabilities=tuple(
                {c for c in _astra_model_info(model).capabilities}
            ),
            verification=verification,
            verification_sources=VERIFICATION_SOURCES,
            verification_date="2026-12-18",
            notes=(
                "live connection NOT verified in this environment "
                "(no credentials, restricted egress); adapter tested "
                "via injected transport"
            ),
        )

    # -- identity --------------------------------------------------------
    @property
    def metadata(self) -> ProviderMetadata:
        return self._metadata

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def api_mode(self) -> str:
        return self._api

    @property
    def model_id(self) -> str:
        return self._model

    # -- availability / health -------------------------------------------
    def _api_key(self) -> str | None:
        if self._explicit_key:
            return self._explicit_key
        value = os.environ.get(self._api_key_env, "").strip()
        return value or None

    def available(self) -> tuple[bool, str]:
        """Non-network check: credentials + configuration sanity."""
        if self._closed:
            return False, "provider closed"
        if not self._base_url.startswith(("http://", "https://")):
            return False, f"invalid base_url {self._base_url!r}"
        if not self._model:
            return False, "no model id configured"
        key = self._api_key()
        if key is None:
            return False, f"{self._api_key_env} not set"
        if key == "":
            return False, f"{self._api_key_env} is empty"
        return True, "credentials present"

    def check_health(self) -> ProviderHealth:
        """Explicit probe: GET /models/{model} (never runs implicitly)."""
        ok, reason = self.available()
        if not ok:
            self._last_health = ProviderHealth(
                status=HealthStatus.FAILED,
                reason=reason,
                checked_at=time.time(),
                consecutive_failures=self._consecutive_failures,
            )
            return self._last_health
        url = f"{self._base_url}/models/{self._model}"
        started = time.time()
        try:
            status, _headers, body = self._transport.get(
                url, self._headers(correlation_id="health-probe"), 15.0
            )
        except Exception as exc:  # noqa: BLE001 - probe must not raise
            self._consecutive_failures += 1
            self._last_health = ProviderHealth(
                status=HealthStatus.FAILED,
                reason=f"probe failed: {type(exc).__name__}: {exc}"[:200],
                checked_at=time.time(),
                consecutive_failures=self._consecutive_failures,
            )
            return self._last_health
        latency = (time.time() - started) * 1000.0
        if status == 200:
            self._consecutive_failures = 0
            self._last_health = ProviderHealth(
                status=HealthStatus.OK,
                reason="model reachable",
                checked_at=time.time(),
                last_latency_ms=latency,
            )
        elif status in (401, 403):
            self._last_health = ProviderHealth(
                status=HealthStatus.FAILED,
                reason=f"HTTP {status}: credentials rejected",
                checked_at=time.time(),
            )
        else:
            self._last_health = ProviderHealth(
                status=HealthStatus.DEGRADED
                if 500 <= status < 600
                else HealthStatus.FAILED,
                reason=f"HTTP {status}",
                checked_at=time.time(),
                last_latency_ms=latency,
            )
        return self._last_health

    # -- request building -------------------------------------------------
    def _headers(self, *, correlation_id: str) -> dict[str, str]:
        key = self._api_key()
        headers = {
            "Authorization": f"Bearer {key or ''}",
            "X-Correlation-ID": correlation_id,
        }
        headers.update(self._extra_headers)
        return headers

    def _endpoint(self) -> str:
        if self._api == "responses":
            return f"{self._base_url}/responses"
        return f"{self._base_url}/chat/completions"

    @staticmethod
    def _validate_params(request: ChatRequest) -> dict[str, Any]:
        """Reject parameters GPT-6 Astra does not support (client-side)."""
        bad = FORBIDDEN_PARAMS.intersection(request.params)
        if bad:
            raise ProviderProtocolError(
                "gpt-6-astra does not support: "
                + ", ".join(sorted(bad))
                + " (remove them; use reasoning effort instead)",
                context={
                    "unsupported": sorted(bad),
                    "valid_reasoning_efforts": list(VALID_REASONING_EFFORTS),
                },
            )
        extra = set(request.params) - ALLOWED_PARAMS
        if extra:
            raise ProviderProtocolError(
                "unsupported request parameters: " + ", ".join(sorted(extra)),
                context={"unsupported": sorted(extra),
                         "allowed": sorted(ALLOWED_PARAMS)},
            )
        params = dict(request.params)
        effort = params.get("reasoning_effort")
        if effort is not None and effort not in VALID_REASONING_EFFORTS:
            raise ProviderProtocolError(
                f"invalid reasoning_effort {effort!r}; must be one of "
                + ", ".join(VALID_REASONING_EFFORTS),
                context={"reasoning_effort": str(effort)},
            )
        return params

    def _build_body(self, request: ChatRequest, *, stream: bool) -> dict[str, Any]:
        params = self._validate_params(request)
        messages = [m.as_dict() for m in request.messages]
        body: dict[str, Any] = {"model": self._model, "stream": stream}
        if self._api == "responses":
            body["input"] = [
                {"role": m["role"], "content": m["content"]} for m in messages
            ]
            if "max_output_tokens" in params:
                body["max_output_tokens"] = params["max_output_tokens"]
            if "reasoning_effort" in params:
                body["reasoning"] = {"effort": params["reasoning_effort"]}
            if request.json_schema is not None:
                body["text"] = {
                    "format": {
                        "type": "json_schema",
                        "name": "structured_output",
                        "schema": dict(request.json_schema),
                        "strict": True,
                    }
                }
        else:
            body["messages"] = messages
            max_tok = params.get("max_completion_tokens") or params.get(
                "max_output_tokens"
            )
            if max_tok is not None:
                body["max_completion_tokens"] = max_tok
            if "reasoning_effort" in params:
                body["reasoning_effort"] = params["reasoning_effort"]
            if request.json_schema is not None:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "structured_output",
                        "schema": dict(request.json_schema),
                        "strict": True,
                    },
                }
        if stream and self._api == "chat":
            body["stream_options"] = {"include_usage": True}
        return body

    # -- response parsing -------------------------------------------------
    @staticmethod
    def _usage_from(usage_map: Mapping[str, Any] | None) -> Usage:
        if not usage_map:
            return Usage(0, 0, source=UsageSource.ESTIMATED)
        if "input_tokens" in usage_map:          # Responses API shape
            cached = int(
                (usage_map.get("input_tokens_details") or {}).get(
                    "cached_tokens", 0
                )
                or 0
            )
            return Usage(
                input_tokens=int(usage_map.get("input_tokens", 0) or 0),
                output_tokens=int(usage_map.get("output_tokens", 0) or 0),
                cached_input_tokens=cached,
                source=UsageSource.ACTUAL,
            )
        # Chat Completions shape
        cached = int(
            (usage_map.get("prompt_tokens_details") or {}).get(
                "cached_tokens", 0
            )
            or 0
        )
        return Usage(
            input_tokens=int(usage_map.get("prompt_tokens", 0) or 0),
            output_tokens=int(usage_map.get("completion_tokens", 0) or 0),
            cached_input_tokens=cached,
            source=UsageSource.ACTUAL,
        )

    @classmethod
    def _extract_text_responses(cls, payload: Mapping[str, Any]) -> str:
        # SDK-convenience field (present on some gateways)…
        direct = payload.get("output_text")
        if isinstance(direct, str) and direct:
            return direct
        # …otherwise walk the canonical output items.
        parts: list[str] = []
        for item in payload.get("output") or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "message":
                for content in item.get("content") or []:
                    if isinstance(content, dict) and (
                        content.get("type") in ("output_text", "text")
                    ):
                        parts.append(content.get("text", ""))
            elif item.get("type") == "reasoning":
                continue  # reasoning items are not user-visible output
        return "".join(parts)

    @classmethod
    def _extract_text_chat(cls, payload: Mapping[str, Any]) -> str:
        choices = payload.get("choices") or []
        if not choices:
            return ""
        message = (choices[0] or {}).get("message") or {}
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):  # some gateways return parts
            return "".join(
                p.get("text", "") for p in content if isinstance(p, dict)
            )
        return ""

    @staticmethod
    def _retry_after(headers: Mapping[str, str]) -> float | None:
        raw = headers.get("retry-after")
        if raw is None:
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    def _raise_for_status(
        self,
        status: int,
        headers: Mapping[str, str],
        body: bytes,
        correlation_id: str,
    ) -> None:
        if 200 <= status < 300:
            return
        raise ai_error_from_status(
            status,
            provider=self._id,
            correlation_id=correlation_id,
            body_snippet=body.decode("utf-8", errors="replace"),
            retry_after=self._retry_after(headers),
        )

    # -- calls ------------------------------------------------------------
    def complete(self, request: ChatRequest) -> ProviderResponse:
        if self._closed:
            raise ProviderUnavailableError(
                f"{self._id}: provider closed", context={"provider": self._id}
            )
        self._check_cancel(request)
        body = self._build_body(request, stream=False)
        started = time.time()
        status, headers, raw = self._transport.post_json(
            self._endpoint(),
            self._headers(correlation_id=request.correlation_id),
            body,
            request.timeout_seconds or self._timeout,
        )
        self._raise_for_status(status, headers, raw, request.correlation_id)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ProviderProtocolError(
                f"{self._id}: response is not valid JSON",
                context={
                    "correlation_id": request.correlation_id,
                    "snippet": raw[:200].decode("utf-8", errors="replace"),
                },
            ) from exc
        if self._api == "responses":
            text = self._extract_text_responses(payload)
            usage = self._usage_from(payload.get("usage"))
            finish = str(payload.get("status") or "completed")
        else:
            text = self._extract_text_chat(payload)
            usage = self._usage_from(payload.get("usage"))
            choices = payload.get("choices") or []
            finish = str(
                (choices[0] or {}).get("finish_reason") or "stop"
                if choices
                else "stop"
            )
        latency = (time.time() - started) * 1000.0
        self._record(latency, ok=True)
        structured: dict[str, Any] | None = None
        if request.json_schema is not None:
            try:
                parsed = json.loads(text)
                structured = parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                structured = None
        return ProviderResponse(
            text=text,
            provider_id=self._id,
            model=str(payload.get("model") or self._model),
            usage=usage,
            latency_ms=latency,
            finish_reason=finish,
            structured=structured,
            response_id=str(payload.get("id") or ""),
            correlation_id=request.correlation_id,
            raw_meta={"api": self._api, "http_status": status},
        )

    def stream(self, request: ChatRequest) -> Iterator[StreamChunk]:
        if self._closed:
            raise ProviderUnavailableError(
                f"{self._id}: provider closed", context={"provider": self._id}
            )
        self._check_cancel(request)
        body = self._build_body(request, stream=True)
        started = time.time()
        parser = SSEParser()
        text_parts: list[str] = []
        usage = Usage(0, 0, source=UsageSource.ESTIMATED)
        index = 0
        finished = False
        for line in self._transport.stream_post(
            self._endpoint(),
            self._headers(correlation_id=request.correlation_id),
            body,
            request.timeout_seconds or self._timeout,
        ):
            raise_for_stream_error(line, self._id, request.correlation_id)
            self._check_cancel(request)
            fed = parser.feed(line)
            if fed is None:
                continue
            event, payload = fed
            if event == "done" or payload is None:
                finished = True
                break
            delta, event_usage = self._extract_stream_delta(event, payload)
            if event_usage is not None:
                usage = event_usage
            if delta:
                text_parts.append(delta)
                yield StreamChunk(delta=delta, index=index)
                index += 1
            if event in ("response.completed", "message.stop"):
                finished = True
        latency = (time.time() - started) * 1000.0
        self._record(latency, ok=True)
        yield StreamChunk(
            delta="",
            index=index,
            finished=True,
            usage=usage,
        )

    def _extract_stream_delta(
        self, event: str, payload: Any
    ) -> tuple[str, Usage | None]:
        if not isinstance(payload, dict):
            return "", None
        # Responses API streaming events.
        if event == "response.output_text.delta" or payload.get("type") == (
            "response.output_text.delta"
        ):
            return str(payload.get("delta") or ""), None
        if event == "response.completed" or payload.get("type") == (
            "response.completed"
        ):
            resp = payload.get("response") or {}
            return "", self._usage_from(resp.get("usage"))
        # Chat Completions streaming chunks.
        choices = payload.get("choices")
        if isinstance(choices, list) and choices:
            delta_map = (choices[0] or {}).get("delta") or {}
            content = delta_map.get("content")
            out = content if isinstance(content, str) else ""
            if payload.get("usage"):
                return out, self._usage_from(payload["usage"])
            return out, None
        return "", None

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def _check_cancel(request: ChatRequest) -> None:
        token = request.cancel_token
        if token is not None and token.is_cancelled():
            raise RequestCancelledError(
                "request cancelled",
                context={"correlation_id": request.correlation_id},
            )

    def _record(self, latency_ms: float, *, ok: bool) -> None:
        self._latencies.append(latency_ms)
        if len(self._latencies) > 50:
            del self._latencies[:-50]
        if ok:
            self._consecutive_failures = 0
        else:
            self._consecutive_failures += 1

    def record_failure(self) -> None:
        """Called by the reliability layer on transport failures."""
        self._consecutive_failures += 1

    @property
    def consecutive_failures(self) -> int:
        return self._consecutive_failures

    @property
    def last_latencies(self) -> tuple[float, ...]:
        return tuple(self._latencies)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._transport.close()
            except Exception:  # noqa: BLE001
                pass


def new_correlation_id() -> str:
    return uuid.uuid4().hex


__all__ = [
    "ASTRA_MODEL_ID",
    "DEFAULT_API_KEY_ENV",
    "DEFAULT_BASE_URL",
    "FORBIDDEN_PARAMS",
    "VALID_REASONING_EFFORTS",
    "AstraProvider",
    "TransportError",
    "ProviderAuthenticationError",
]
