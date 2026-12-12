import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from fastapi import HTTPException
from signalflex import rate_limits, onboarding, team, delivery_bot_management


def test_window_reset_identity_and_operation_isolation():
    now=[10.0]
    limiter=rate_limits.WindowLimiter(clock=lambda:now[0])
    limiter.check('a','read',1)
    with pytest.raises(HTTPException) as error:limiter.check('a','read',1)
    assert error.value.status_code==429 and error.value.headers['Retry-After']=='60'
    limiter.check('b','read',1)
    limiter.check('a','write',1)
    now[0]=70
    limiter.check('a','read',1)
    assert len(limiter.entries)==1
    assert all(isinstance(key[1], bytes) and len(key[1]) == 32 for key in limiter.entries)


def test_capacity_fails_closed_without_evicting_existing_limit():
    now=[0]
    limiter=rate_limits.WindowLimiter(max_keys=2,clock=lambda:now[0])
    limiter.check('a','read',1);limiter.check('b','read',1)
    for identity in ('c','a','d'):
        with pytest.raises(HTTPException):limiter.check(identity,'read',1)
    assert len(limiter.entries)==2
    now[0]=60
    limiter.check('c','read',1)
    assert len(limiter.entries)==1


@pytest.mark.parametrize('operation,limit', [('dialogs',20),('delivery_bot_test',3),('invite_accept',10)])
def test_exhausted_endpoint_never_contacts_provider_or_database(monkeypatch,operation,limit):
    async def scenario():
        limiter=rate_limits.WindowLimiter()
        monkeypatch.setattr(rate_limits,'limiter',limiter)
        for _ in range(limit):limiter.check('verified@example.test',operation,limit)
        request=SimpleNamespace(state=SimpleNamespace(principal={'email':'verified@example.test','role':'owner'}),
            app=SimpleNamespace(state=SimpleNamespace(pool=SimpleNamespace(acquire=Mock()))))
        if operation=='dialogs':
            monkeypatch.setattr(onboarding,'require_account',AsyncMock())
            provider=Mock(side_effect=AssertionError('Provider reached'))
            monkeypatch.setattr(onboarding,'account_client',provider)
            call=lambda:onboarding.dialogs(1,request)
        elif operation=='delivery_bot_test':
            provider=AsyncMock(side_effect=AssertionError('Provider reached'))
            monkeypatch.setattr(delivery_bot_management,'configured',provider)
            call=lambda:delivery_bot_management.send_test(request)
        else:
            monkeypatch.setattr(team,'identity_email',AsyncMock(return_value='verified@example.test'))
            provider=request.app.state.pool.acquire
            call=lambda:team.accept(team.Accept(token='x'*32),request)
        with pytest.raises(HTTPException) as error:await call()
        assert error.value.status_code==429
        provider.assert_not_called()
    asyncio.run(scenario())
