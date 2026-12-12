import asyncio
import os
from types import SimpleNamespace

import asyncpg
from cryptography.fernet import Fernet
from datetime import timedelta

import httpx
import pytest
from pydantic import ValidationError

from signalflex import ai_connections, ai_connections_api, ai_provider


class Rows:
    def __init__(self, rows):
        self.rows = rows

    async def fetch(self, query):
        return [r for r in self.rows if r["role"] in ("primary", "fallback")]


def row(identifier, provider, *, confirmed=False, role="fallback", paused=None):
    return {"id": identifier, "provider": provider, "role": role, "paused_until": paused,
            "name": identifier, "secret": {"free_tier": confirmed}}


def test_free_route_never_falls_back_to_paid_or_unconfirmed_connections(monkeypatch):
    monkeypatch.setattr(ai_connections, "secret_of", lambda r: r["secret"])
    called = []
    async def attempt(pool, r, *args, **kwargs):
        called.append(r["id"])
        raise ai_provider.QuotaExhausted(ai_connections.now() + timedelta(minutes=1), "per-minute", "free")
    monkeypatch.setattr(ai_connections, "attempt", attempt)
    pool = Rows([row("paid", "custom", role="primary", confirmed=True),
                 row("free", "gemini", confirmed=True),
                 row("unconfirmed", "gemini"), row("disabled", "gemini", confirmed=True, role="off")])
    with pytest.raises(ai_provider.QuotaExhausted):
        asyncio.run(ai_connections.generate_json(pool, "p", {}, free_only=True))
    assert called == ["free"]


def test_free_route_fails_closed_when_not_explicitly_confirmed(monkeypatch):
    monkeypatch.setattr(ai_connections, "secret_of", lambda r: r["secret"])
    pool = Rows([row("paid", "custom", role="primary"), row("gemini", "gemini")])
    with pytest.raises(ai_provider.KeyRejected, match="confirmed as free tier"):
        asyncio.run(ai_connections.generate_json(pool, "p", {}, free_only=True))


def test_free_route_honors_provider_pause_without_another_call(monkeypatch):
    monkeypatch.setattr(ai_connections, "secret_of", lambda r: r["secret"])
    reset = ai_connections.now() + timedelta(minutes=3)
    pool = Rows([row("free", "gemini", confirmed=True, paused=reset)])
    with pytest.raises(ai_provider.QuotaExhausted) as caught:
        asyncio.run(ai_connections.generate_json(pool, "p", {}, free_only=True))
    assert caught.value.resume_at == reset


def test_free_attestation_is_explicit_and_gemini_only():
    body = dict(provider="gemini", name="Gemini", model="gemini-3.5-flash-lite", api_key="fake-key-123456")
    assert ai_connections_api.ConnectionCreate(**body).free_tier is None
    assert ai_connections_api.ConnectionCreate(**body, free_tier=True).free_tier is True
    with pytest.raises(ValidationError, match="Google Gemini"):
        ai_connections_api.ConnectionCreate(**{**body, "provider": "openai"}, free_tier=True)


def test_http_transport_is_reused_and_closed_without_storing_key_headers(monkeypatch):
    clients = []
    original = httpx.AsyncClient
    def factory(**kwargs):
        client = original(**kwargs, transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})))
        clients.append(client)
        return client
    monkeypatch.setattr(ai_provider.httpx, "AsyncClient", factory)

    async def scenario():
        first = ai_provider.GeminiProvider("first-fake-key")
        second = ai_provider.GeminiProvider("second-fake-key")
        await first.list_models()
        await second.list_models()
        assert len(clients) == 1
        assert "x-goog-api-key" not in clients[0].headers
        assert not clients[0].is_closed
        await ai_provider.close_shared_http_client()
        assert clients[0].is_closed
    asyncio.run(scenario())


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="Dedicated PostgreSQL test database required")
def test_free_attestation_persists_on_edit_and_resets_for_replaced_key(monkeypatch):
    monkeypatch.setenv("SESSION_ENCRYPTION_KEY", Fernet.generate_key().decode())
    async def scenario():
        pool = await asyncpg.create_pool(os.environ["TEST_DATABASE_URL"], min_size=1, max_size=3)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool, ai_wake=asyncio.Event())))
        identifier = None
        try:
            created = await ai_connections_api.create_connection(ai_connections_api.ConnectionCreate(
                provider="gemini", name="Free route acceptance test", model="gemini-3.5-flash-lite",
                api_key="fake-gemini-key-12345", role="fallback", free_tier=True), request)
            identifier = created["id"]
            assert created["free_tier"] is True
            edited = await ai_connections_api.update_connection(identifier,
                ai_connections_api.ConnectionFields(name="Free route renamed"), request)
            assert edited["free_tier"] is True
            changed = await ai_connections_api.update_connection(identifier,
                ai_connections_api.ConnectionFields(api_key="different-fake-key-12345"), request)
            assert changed["free_tier"] is False
            restored = await ai_connections_api.update_connection(identifier,
                ai_connections_api.ConnectionFields(free_tier=True), request)
            assert restored["free_tier"] is True
            assert "different-fake" not in str(restored)
        finally:
            if identifier is not None:
                await pool.execute("DELETE FROM ai_connections WHERE id=$1", identifier)
            await pool.close()
    asyncio.run(scenario())


def test_explicit_selected_provider_is_used_without_paid_fallback(monkeypatch):
    called = []
    async def attempt(pool, r, *args, **kwargs):
        called.append(r["id"])
        raise ai_provider.KeyRejected("test failure")
    monkeypatch.setattr(ai_connections, "attempt", attempt)
    pool = Rows([row("claude", "anthropic", role="primary"), row("other", "custom")])
    with pytest.raises(ai_provider.KeyRejected):
        asyncio.run(ai_connections.generate_json(pool, "p", {}, connection_id="claude"))
    assert called == ["claude"]
