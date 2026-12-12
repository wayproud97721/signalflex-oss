import asyncio

import httpx
import pytest

from signalflex.ai_provider import AnthropicCompatibleProvider, OpenAICompatibleProvider, ProviderError, ProviderRejected

KEY = "sk-" + "fake-key-for-redaction"
HEADER = "fake-tenant-secret-" + "z" * 300


@pytest.mark.parametrize("status,kind", [(401, "json"), (500, "text"), (200, "text"),
                                         (200, "json_error")])
def test_echoed_header_credentials_never_reach_errors(status, kind):
    def handler(request):
        assert request.headers["x-tenant-token"] == HEADER
        message = f"Rejected {KEY} and {HEADER}"
        if kind.startswith("json"):
            return httpx.Response(status, json={"error": {"message": message,
                "metadata": {"raw": {"credential": HEADER}}}})
        return httpx.Response(status, text=message)

    provider = OpenAICompatibleProvider(KEY, extra_headers={"X-Tenant-Token": HEADER},
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(ProviderError) as caught:
        asyncio.run(provider.request("GET", "/models"))
    error = caught.value
    combined = str(error) + str(getattr(error, "provider_message", ""))
    assert KEY not in combined
    assert "fake-tenant-secret" not in combined  # no prefix leaked by truncation
    assert "[key]" in combined


def test_success_response_refusal_and_escaped_credentials_are_redacted_before_parsing():
    secret = 'fake-secret-with-"quotes"'
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {
            "refusal": f"Refused credential {secret} {KEY}"}}]})
    provider = OpenAICompatibleProvider(KEY, extra_headers={"X-Tenant-Token": secret},
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(ProviderRejected) as caught:
        asyncio.run(provider.generate_json("test-model", "test", {"type": "OBJECT"}))
    assert secret not in str(caught.value)
    assert KEY not in str(caught.value)
    assert "[key]" in str(caught.value)


def test_noncredential_provider_output_is_unchanged():
    body = {"models": [{"id": "example-model", "context": 8000}], "ok": True}
    provider = OpenAICompatibleProvider(KEY, extra_headers={"X-Tenant-Token": HEADER})
    assert provider.redact_response(body) == body


def test_successful_analysis_keeps_benign_header_values():
    answer = '{"analysis":"SignalFlex received the source chart."}'
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": answer}}]})
    provider = OpenAICompatibleProvider(KEY, extra_headers={"X-Title": "SignalFlex"},
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    output, _ = asyncio.run(provider.generate_json("test-model", "test", {"type": "OBJECT"}))
    assert output == {"analysis": "SignalFlex received the source chart."}


@pytest.mark.parametrize("content", [f"Rejected {HEADER}", '{"invalid": "' + HEADER + '}'])
def test_invalid_generated_json_redacts_before_error_preview(content):
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
    provider = OpenAICompatibleProvider(KEY, extra_headers={"X-Tenant-Token": HEADER},
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(ProviderRejected) as caught:
        asyncio.run(provider.generate_json("test-model", "test", {"type": "OBJECT"}))
    assert "fake-tenant-secret" not in str(caught.value)
    assert "[key]" in str(caught.value)


def test_anthropic_refusal_redacts_category_and_explanation():
    def handler(request):
        return httpx.Response(200, json={"stop_reason": "refusal", "stop_details": {
            "category": HEADER, "explanation": KEY}, "content": []})
    provider = AnthropicCompatibleProvider(KEY, extra_headers={"X-Tenant-Token": HEADER},
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(ProviderRejected) as caught:
        asyncio.run(provider.generate_json("test-model", "test", {"type": "OBJECT"}))
    assert "fake-tenant-secret" not in str(caught.value)
    assert KEY not in str(caught.value)
    assert "[key]" in str(caught.value)
