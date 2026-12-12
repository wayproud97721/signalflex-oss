import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from signalflex.delivery import DeliveryOutcomeUnknown,run_worker
from signalflex.outbox import PostgresDeliveryStore,receipt_ids
from test_media import message,setup_transport
import json
from signalflex.media import media_reference


def test_album_complete_receipts_persist_together():
    async def scenario():
        pool=SimpleNamespace(execute=AsyncMock())
        await PostgresDeliveryStore(pool).delivered({'id':5},[101,102])
        assert pool.execute.await_args.args[1:]==(5,101,[101,102])
        assert 'destination_message_ids=$3' in pool.execute.await_args.args[0]
    asyncio.run(scenario())


def test_partial_album_receipt_is_quarantined_without_retry(monkeypatch):
    async def verified(pool): return pool.bot
    monkeypatch.setattr('signalflex.transport.verified_bot',verified)
    monkeypatch.setattr('signalflex.transport.configured_thread',AsyncMock(return_value=None))
    async def scenario():
        originals=[message(1,700),message(2,700)]
        members=[{'message_id':m.id,'text':m.message,'entities_json':[e.to_dict() for e in m.entities],
            'posted_at':m.date.isoformat(),'reference':media_reference(m)} for m in originals]
        transport,client=setup_transport(originals[0],json.dumps({'kind':'album','members':members}))
        client.get_messages=AsyncMock(return_value=originals)
        client.send_file=AsyncMock(return_value=[SimpleNamespace(id=101)])
        store=SimpleNamespace(claim=AsyncMock(side_effect=[{'id':5,'message_id':1,'destination_peer_id':-2,'destination_thread_id':None},asyncio.CancelledError()]),
            uncertain=AsyncMock(),delivered=AsyncMock(),retry=AsyncMock(),failed=AsyncMock())
        with pytest.raises(asyncio.CancelledError):
            await run_worker(store,transport)
        assert store.uncertain.await_args.args[1]==(101,)
        store.retry.assert_not_awaited()
        store.delivered.assert_not_awaited()
        assert client.send_file.await_count==1
        assert not hasattr(client.collector,'send_file')
        assert not hasattr(client.collector,'send_message')
    asyncio.run(scenario())


@pytest.mark.parametrize('ids',[[],[1,1],[0],[True],list(range(1,102))])
def test_invalid_receipt_cannot_be_marked_delivered(ids):
    with pytest.raises(ValueError):
        receipt_ids(ids)



def test_text_only_skip_is_not_a_delivery_or_failure():
    from signalflex.delivery import DeliverySkipped
    async def run():
        job={'id':1}
        store=SimpleNamespace(claim=AsyncMock(side_effect=[job,asyncio.CancelledError()]),
            skipped=AsyncMock(),delivered=AsyncMock(),uncertain=AsyncMock(),failed=AsyncMock())
        transport=SimpleNamespace(send=AsyncMock(side_effect=DeliverySkipped('No caption')))
        with pytest.raises(asyncio.CancelledError): await run_worker(store,transport)
        store.skipped.assert_awaited_once_with(job,'No caption')
        store.delivered.assert_not_awaited();store.uncertain.assert_not_awaited();store.failed.assert_not_awaited()
        pool=SimpleNamespace(execute=AsyncMock())
        await PostgresDeliveryStore(pool).skipped(job,'No caption')
        assert "status='skipped'" in pool.execute.await_args.args[0]
        assert 'expected_message_count=NULL' in pool.execute.await_args.args[0]
    asyncio.run(run())
