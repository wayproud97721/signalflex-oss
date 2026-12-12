import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from signalflex.runtime import Runtime
from signalflex import onboarding


def test_apply_configuration_reconciles_only_on_active_runtime():
    async def scenario():
        runtime=Runtime(None)
        runtime.verify_ownership=AsyncMock();runtime.reconcile_accounts=AsyncMock(return_value=({},True))
        await runtime.apply_configuration()
        runtime.reconcile_accounts.assert_not_awaited()
        runtime.supervisor=asyncio.create_task(asyncio.Event().wait());runtime.lock=object()
        await runtime.apply_configuration()
        runtime.verify_ownership.assert_awaited_once();runtime.reconcile_accounts.assert_awaited_once()
        runtime.reconcile_accounts.side_effect=RuntimeError('db blip')
        await runtime.apply_configuration()  # committed change must not turn into a request error
        runtime.supervisor.cancel()
    asyncio.run(scenario())


def test_live_configuration_drains_when_paused_and_applies_when_forwarding(monkeypatch):
    async def scenario():
        for enabled in (False,True):
            runtime=SimpleNamespace(lifecycle_lock=asyncio.Lock(),drain_paused=AsyncMock(),apply_configuration=AsyncMock())
            monkeypatch.setattr(onboarding,'configuration',AsyncMock(return_value=(None,None,enabled)))
            request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(runtime=runtime,pool=None)))
            async with onboarding.live_configuration(request):
                assert runtime.lifecycle_lock.locked()
            assert runtime.drain_paused.await_count==(0 if enabled else 1)
            assert runtime.apply_configuration.await_count==(1 if enabled else 0)
    asyncio.run(scenario())
