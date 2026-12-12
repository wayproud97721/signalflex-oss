"""Synthetic provider catalogs only. No sockets, provider generation or database writes."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from signalflex import ai_connections_api as api
from signalflex.ai_provider import KeyRejected, ProviderRejected


def request(role='owner', row=None):
    pool = SimpleNamespace(fetchrow=AsyncMock(return_value=row))
    return SimpleNamespace(state=SimpleNamespace(principal={'role': role}),
                           app=SimpleNamespace(state=SimpleNamespace(pool=pool)))


def lookup(req, **fields):
    return asyncio.run(api.discover_models(api.ModelLookup(**fields), req))


@pytest.fixture
def provider(monkeypatch):
    client = SimpleNamespace(list_models=AsyncMock(return_value=[]), generate_json=AsyncMock())
    factory = Mock(return_value=client)
    monkeypatch.setattr(api, 'provider_for_connection', factory)
    yield factory
    client.generate_json.assert_not_called()


@pytest.mark.parametrize('kind', ['openai', 'openrouter', 'anthropic', 'gemini'])
def test_only_identifiers_are_returned_and_no_changes_written(kind, provider):
    key = 'synthetic-access'
    provider.return_value.list_models.return_value = [
        {'id': 'vendor/b:free', 'name': key}, {'id': 'model-a'}, {'id': 'model-a'},
        {'id': 'secret-' + key}, {'id': 'echo-private-header'}, {'id': 'bad model'}, None,
    ]
    req = request()
    assert lookup(req, provider=kind, api_key=key, extra_headers={'X-Team': 'private-header'}) == {
        'models': ['model-a', 'vendor/b:free']}
    req.app.state.pool.fetchrow.assert_not_called()
    assert provider.call_args.args[0]['base_url'] is None
    assert provider.call_args.args[0]['api_format'] == api.store.PRESETS[kind]['api_format']


def test_invalid_owner_or_endpoint_stops_before_lookup(provider):
    req = request('member')
    with pytest.raises(HTTPException) as exc:
        lookup(req, provider='openai', connection_id=1)
    assert exc.value.status_code == 403
    req.app.state.pool.fetchrow.assert_not_called()
    for values in ({'provider': 'custom'}, {'provider': 'openai', 'base_url': 'https://api.example/v1'}):
        with pytest.raises(HTTPException) as exc:
            lookup(request(), api_key='synthetic-access', **values)
        assert exc.value.status_code == 422
    for values in ({'base_url': 'https://localhost/v1'}, {'base_url': 'http://gateway.example'},
                   {'extra_headers': {'Host': 'example'}}, {'api_key': 'short'}, {'model': 'ignored'}):
        with pytest.raises(ValidationError):
            api.ModelLookup(provider='custom', **values)
    provider.assert_not_called()


def test_saved_credentials_bound_to_configured_provider_and_address(monkeypatch, provider):
    row = {'id': 1, 'provider': 'custom', 'base_url': 'https://gateway.example/v1',
           'api_format': 'anthropic', 'auth_style': 'both'}
    saved = {'api_key': 'synthetic-access', 'extra_headers': {'X-Project': 'synthetic-header'}}
    monkeypatch.setattr(api.store, 'secret_of', lambda _: saved)
    req = request(row=row)
    for params in ({'provider': 'openai'}, {'provider': 'custom', 'base_url': 'https://new.example'},
                   {'provider': 'custom', 'base_url': 'https://new.example', 'api_key': 'replacement'}):
        with pytest.raises(HTTPException):
            lookup(req, connection_id=1, **params)
    provider.assert_not_called()
    assert lookup(req, connection_id=1, provider='custom') == {'models': []}
    config = provider.call_args.args[0]
    assert config['api_key'] == saved['api_key'] and config['extra_headers'] == saved['extra_headers']
    assert config['api_format'] == 'anthropic' and config['auth_style'] == 'both'
    lookup(req, connection_id=1, provider='custom', base_url='https://new.example',
           api_key='replacement', extra_headers={})
    assert provider.call_args.args[0]['extra_headers'] == {}


def test_catalog_failure_never_echoes_provider_text(provider):
    for error, status in [(KeyRejected, 422), (ProviderRejected, 502), (TimeoutError, 504), (ValueError, 502)]:
        provider.return_value.list_models.side_effect = error('synthetic-access')
        with pytest.raises(HTTPException) as exc:
            lookup(request(), provider='openai', api_key='synthetic-access')
        assert exc.value.status_code == status and 'synthetic-access' not in exc.value.detail
    error = ProviderRejected('no list')
    error.http_status = 404
    provider.return_value.list_models.side_effect = error
    assert lookup(request(), provider='openai', api_key='synthetic-access') == {'models': []}


def test_discovery_uses_existing_public_host_check(monkeypatch):
    check = AsyncMock(side_effect=ProviderRejected('not public'))
    monkeypatch.setattr('signalflex.ai_provider._check_public_host', check)
    with pytest.raises(HTTPException) as exc:
        lookup(request(), provider='custom', base_url='https://gateway.example/v1', api_key='synthetic-access')
    assert exc.value.status_code == 502
    check.assert_awaited_once_with('https://gateway.example/v1/models')
