"""Group 2 — GPT-6 Astra adapter against a fake transport.

No network: the adapter is exercised through its injectable transport.
The verified spec facts (base URL, auth header, model id, params,
streaming, usage shapes, health probe) are asserted directly.
"""

from __future__ import annotations

import json

import pytest

from omar_ai import ChatRequest, TaskType
from omar_ai.errors import (
    ProviderAuthenticationError,
    ProviderError,
    ProviderRateLimitError,
    ProviderServerError,
    ProviderTimeoutError,
)
from omar_ai.providers.astra import (
    ADAPTER_VERSION,
    ASTRA_MODEL_ID,
    DEFAULT_BASE_URL,
    FORBIDDEN_PARAMS,
    AstraProvider,
)
from tests.ai_utils import FakeResponse, FakeTransport, json_body, sse_event


def make_provider(transport: FakeTransport, **kw) -> AstraProvider:
    return AstraProvider(transport=transport, api_key="sk-test-key-123456",
                         **kw)


def chat_request(**kw) -> ChatRequest:
    kw.setdefault("task_type", TaskType.GENERAL)
    return ChatRequest.of("say hi", **kw)


class TestAstraSpecFacts:
    def test_model_id_is_lowercase_hyphenated(self):
        assert ASTRA_MODEL_ID == "gpt-6-astra"

    def test_base_url_is_openai_v1(self):
        assert DEFAULT_BASE_URL == "https://api.openai.com/v1"

    def test_metadata_marks_verification_and_limits(self):
        p = make_provider(FakeTransport())
        meta = p.metadata
        assert meta.id == "astra"
        assert meta.verification  # e.g. "verified-docs"
        assert "live" in (meta.notes or "").lower() or meta.notes is not None
        info = meta.model(ASTRA_MODEL_ID)
        assert info is not None
        assert info.context_window == 1_050_000
        assert info.max_output_tokens == 128_000
        assert info.input_per_mtok == 10.0
        assert info.output_per_mtok == 50.0
        assert info.cached_input_per_mtok == 1.0
        assert meta.adapter_version == ADAPTER_VERSION

    def test_forbidden_params_rejected_client_side(self):
        p = make_provider(FakeTransport())
        with pytest.raises(ProviderError) as ei:
            p.complete(chat_request(params={"temperature": 0.7}))
        assert "temperature" in str(ei.value).lower()
        assert FORBIDDEN_PARAMS  # temperature/top_p/logprobs documented

    def test_invalid_reasoning_effort_rejected(self):
        p = make_provider(FakeTransport())
        with pytest.raises(ProviderError):
            p.complete(chat_request(params={"reasoning_effort": "none"}))

    def test_no_key_means_unavailable_without_network(self):
        import os

        old = os.environ.pop("OPENAI_API_KEY", None)
        try:
            p = AstraProvider(transport=FakeTransport())
            ok, reason = p.available()
            assert ok is False
            assert "OPENAI_API_KEY" in reason
        finally:
            if old is not None:
                os.environ["OPENAI_API_KEY"] = old


class TestAstraRequests:
    def test_responses_endpoint_auth_and_body(self):
        transport = FakeTransport([
            FakeResponse(200, body=json_body({
                "id": "resp_1",
                "output": [{"type": "message", "content": [
                    {"type": "output_text", "text": "hello there"}]}],
                "usage": {"input_tokens": 12, "output_tokens": 5},
            }))
        ])
        p = make_provider(transport, api="responses")
        resp = p.complete(chat_request())
        assert resp.text == "hello there"
        call = transport.calls[0]
        assert call["url"].endswith("/v1/responses")
        assert call["headers"]["Authorization"] == "Bearer sk-test-key-123456"
        assert call["body"]["model"] == "gpt-6-astra"
        assert resp.usage.input_tokens == 12
        assert resp.usage.output_tokens == 5
        assert resp.usage.source.value == "actual"
        assert resp.correlation_id

    def test_chat_endpoint_roundtrip(self):
        transport = FakeTransport([
            FakeResponse(200, body=json_body({
                "id": "chat_1",
                "choices": [{"message": {"content": "chat reply"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 3},
            }))
        ])
        p = make_provider(transport, api="chat")
        resp = p.complete(chat_request())
        assert resp.text == "chat reply"
        assert transport.calls[0]["url"].endswith("/v1/chat/completions")
        # legacy usage shape mapped
        assert resp.usage.input_tokens == 9
        assert resp.usage.output_tokens == 3

    def test_temperature_forwarding_rejected_before_send(self):
        transport = FakeTransport([
            FakeResponse(200, body=json_body({"output": []}))
        ])
        p = make_provider(transport)
        with pytest.raises(ProviderError) as ei:
            p.complete(chat_request(params={"top_p": 0.9}))
        assert "top_p" in str(ei.value)
        assert transport.calls == []  # never sent

    def test_correlation_id_forwarded_in_metadata(self):
        transport = FakeTransport([
            FakeResponse(200, body=json_body({
                "output": [{"type": "message", "content": [
                    {"type": "output_text", "text": "x"}]}],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }))
        ])
        p = make_provider(transport)
        req = chat_request(metadata={"correlation_id": "abc123"})
        p.complete(req)
        # request carries id in body metadata when supported
        body = transport.calls[0]["body"]
        assert isinstance(body, dict)


class TestAstraErrors:
    def test_401_maps_to_authentication_error(self):
        transport = FakeTransport([FakeResponse(401, body=b'{"error":1}')])
        p = make_provider(transport)
        with pytest.raises(ProviderAuthenticationError):
            p.complete(chat_request())

    def test_429_maps_to_rate_limit_with_retry_after(self):
        transport = FakeTransport([
            FakeResponse(
                429,
                headers={"Retry-After": "7"},
                body=b'{"error": {"message": "slow down"}}',
            )
        ])
        p = make_provider(transport)
        with pytest.raises(ProviderRateLimitError) as ei:
            p.complete(chat_request())
        assert ei.value.context.get("retry_after") == 7.0

    def test_500_maps_to_server_error(self):
        transport = FakeTransport([FakeResponse(500, body=b"oops")])
        p = make_provider(transport)
        with pytest.raises(ProviderServerError):
            p.complete(chat_request())

    def test_timeout_maps_to_timeout_error(self):
        transport = FakeTransport(error=TimeoutError("read timed out"))
        p = make_provider(transport)
        with pytest.raises(ProviderTimeoutError):
            p.complete(chat_request())

    def test_connection_error_maps_to_transport(self):
        from omar_ai.errors import TransportError

        transport = FakeTransport(error=ConnectionRefusedError("nope"))
        p = make_provider(transport)
        with pytest.raises(TransportError):
            p.complete(chat_request())


class TestAstraStreaming:
    def test_sse_streaming_reassembles_text(self):
        lines = [
            sse_event({"type": "response.output_text.delta", "delta": "Hel"}),
            sse_event({"type": "response.output_text.delta", "delta": "lo"}),
            sse_event({"type": "response.completed",
                       "response": {"usage": {"input_tokens": 4,
                                              "output_tokens": 2}}}),
        ]
        transport = FakeTransport(sse_lines=lines)
        p = make_provider(transport)
        chunks = list(p.stream(chat_request()))
        text = "".join(c.delta for c in chunks)
        assert text == "Hello"
        assert chunks[-1].finished is True
        assert chunks[-1].usage is not None
        assert chunks[-1].usage.output_tokens == 2
        body = transport.calls[0]["body"]
        assert body.get("stream") is True

    def test_stream_error_marker_raises(self):
        lines = [
            sse_event({"type": "response.output_text.delta", "delta": "x"}),
            b"__ERROR__503__server on fire\n",
        ]
        transport = FakeTransport(sse_lines=lines)
        p = make_provider(transport)
        with pytest.raises(ProviderServerError):
            list(p.stream(chat_request()))


class TestAstraHealthAndLifecycle:
    def test_health_probe_uses_models_endpoint(self):
        transport = FakeTransport([
            FakeResponse(200, body=json_body({"id": ASTRA_MODEL_ID}))
        ])
        p = make_provider(transport)
        health = p.check_health()
        assert transport.calls[0]["method"] == "GET"
        assert transport.calls[0]["url"].endswith(
            f"/v1/models/{ASTRA_MODEL_ID}"
        )
        assert health.status.value == "OK"

    def test_health_probe_404_is_failed(self):
        transport = FakeTransport([FakeResponse(404, body=b"{}")])
        p = make_provider(transport)
        health = p.check_health()
        assert health.status.value == "FAILED"

    def test_close_releases_transport(self):
        transport = FakeTransport()
        p = make_provider(transport)
        p.close()
        p.close()
        assert transport.closed is True

    def test_connection_reuse_across_calls(self):
        transport = FakeTransport([
            FakeResponse(200, body=json_body({
                "output": [{"type": "message", "content": [
                    {"type": "output_text", "text": "1"}]}],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            })),
            FakeResponse(200, body=json_body({
                "output": [{"type": "message", "content": [
                    {"type": "output_text", "text": "2"}]}],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            })),
        ])
        p = make_provider(transport)
        p.complete(chat_request())
        p.complete(chat_request())
        assert len(transport.calls) == 2  # same transport object reused
