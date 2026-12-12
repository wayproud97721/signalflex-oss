import asyncio
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from signalflex import ai_api, ai_engine


def test_owner_input_requires_aware_original_time_and_preserves_unknown():
    base = {"source_label": "Test", "text": "data", "authorized": True}
    assert ai_api.JobInput(**base).posted_at is None
    with pytest.raises(ValidationError):
        ai_api.JobInput(**base, posted_at="2026-11-26T10:00:00")
    assert ai_api.JobInput(**base, posted_at="2026-11-26T10:00:00+06:00").posted_at.utcoffset() == timedelta(hours=6)


def test_owner_input_snapshots_route_and_keeps_original_whitespace(monkeypatch):
    class Pool:
        async def fetchval(self, sql, *args):
            if sql.startswith("SELECT id"):
                return None
            assert "standardized_connection_id" in sql
            self.insert_args = args
            return 912
        async def execute(self, *args):
            pass
    pool = Pool()
    async def settings(_):
        return {"standardized_output": True, "standardized_free_only": False, "standardized_connection_id": 17}
    monkeypatch.setattr(ai_engine, "ai_settings", settings)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool)),
                              state=SimpleNamespace(principal={"id": None}))
    body = ai_api.JobInput(source_label="Test", text="  BUY\n  keep whitespace  \n", authorized=True)
    result = asyncio.run(ai_api.create_job(body, request))
    assert result["id"] == 912
    assert pool.insert_args[2] == body.text
    assert pool.insert_args[-4:] == (None, True, False, 17)


def test_elapsed_never_invents_or_negates_measurement():
    start = datetime(2026, 11, 26, tzinfo=timezone.utc)
    assert ai_api.elapsed(None, start) is None
    assert ai_api.elapsed(start, None) is None
    assert ai_api.elapsed(start, start - timedelta(seconds=1)) is None
    assert ai_api.elapsed(start, start + timedelta(seconds=2.5)) == 2.5


def test_standardized_resend_requires_original_receipt(monkeypatch):
    async def load(*args):
        return {"standardized_output": True, "extraction": {"kind": "signal"},
                "original_status": "uncertain"}
    monkeypatch.setattr(ai_api, "load", load)
    with pytest.raises(ai_api.HTTPException) as error:
        asyncio.run(ai_api.resend(1, SimpleNamespace()))
    assert error.value.status_code == 409
    assert "never replayed" in error.value.detail


@pytest.mark.parametrize("route,selected,ready", [(False, None, True), (True, None, False), (False, 7, False)])
def test_settings_reject_unconfigured_standardized_route(monkeypatch, route, selected, ready):
    class Connection:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        def acquire(self):
            return self
        def transaction(self):
            return self
        async def execute(self, *args):
            pass
    conn = Connection()
    async def settings(_):
        return {"enabled": False, "standardized_output": False}
    async def is_ready(*args, **kwargs):
        return [], [1] if ready else []
    monkeypatch.setattr(ai_engine, "ai_settings", settings)
    monkeypatch.setattr(ai_api.restricted_posts.FreeRouter, "eligible", is_ready)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=conn)))
    with pytest.raises(ai_api.HTTPException) as caught:
        asyncio.run(ai_api.put_settings(ai_api.AISettingsInput(enabled=True, standardized_output=True,
            standardized_free_only=route, standardized_connection_id=selected), request))
    assert caught.value.status_code == 422
