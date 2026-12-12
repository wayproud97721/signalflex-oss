import asyncio
import json
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from signalflex.edit_transport import EditTransport
from signalflex.delivery import DeliveryOutcomeUnknown
from signalflex.media import IncompleteFailure,media_reference


def setup(monkeypatch,**changes):
    row={'revision':2,'latest_revision':2,'synced_revision':1,'sender_type':'bot','sender_id':42,
        'original_sender_type':None,'original_destination_message_ids':None,'destination_message_id':101,'destination_thread_id':None,'destination_peer_id':-2,'destination_message_ids':[101],'source_id':1,'telegram_peer_id':-1,
        'telegram_message_id':1,'title':'Source','posted_at':datetime.now(timezone.utc),
        'text':'Updated SL 2645','entities_json':[],'media_reference':None,'previous_media_reference':None}
    row.update(changes)
    pool=SimpleNamespace(fetchrow=AsyncMock(return_value=row),fetchval=AsyncMock(side_effect=lambda sql: (str(row['destination_thread_id']) if row['destination_thread_id'] is not None else None) if "key='destination_thread_id'" in sql else '-2'),
        fetch=AsyncMock(return_value=[{'label':'reader'}]),execute=AsyncMock())
    bot=SimpleNamespace(expected_id=42,edit_message=AsyncMock(),edit_caption=AsyncMock(),edit_media=AsyncMock(),
        send_message=AsyncMock(return_value=SimpleNamespace(id=201)),send_file=AsyncMock())
    monkeypatch.setattr('signalflex.edit_transport.verified_bot',AsyncMock(return_value=bot))
    collector=SimpleNamespace(get_entity=AsyncMock(return_value=SimpleNamespace(noforwards=False)),
        get_messages=AsyncMock(return_value=SimpleNamespace(noforwards=False)))
    return EditTransport(pool,{'reader':collector}),bot,collector,row


def test_mapped_edit_uses_its_original_destination_and_receipt(monkeypatch):
    from signalflex import routing
    from signalflex.delivery import PermanentFailure
    async def run():
        transport,bot,collector,row=setup(monkeypatch,routing_id=7,destination_peer_id=-300,
            destination_thread_id=12,destination_message_ids=[901],destination_message_id=901)
        guard=AsyncMock(return_value={'full_content': False})
        monkeypatch.setattr(routing,'assert_route',guard)
        result=await transport.send({'id':1,'delivery_id':2,'message_id':3,'revision':2})
        guard.assert_awaited_once_with(transport.pool,7,-300,12,1)
        assert result['destination_message_ids']==[201]
        assert bot.send_message.await_args.args[:2]==(-300,'Updated SL 2645')
        assert bot.send_message.await_args.kwargs['reply_to']==901
        assert bot.send_message.await_args.kwargs['message_thread_id']==12
        bot.send_message.reset_mock()
        guard.side_effect=PermanentFailure('Route disabled')
        with pytest.raises(PermanentFailure,match='disabled'):
            await transport.send({'id':1,'delivery_id':2,'message_id':3,'revision':2})
        bot.send_message.assert_not_awaited()
    asyncio.run(run())


def test_latest_revision_sends_new_edited_reply_to_original_and_deduplicates(monkeypatch):
    async def run():
        transport,bot,collector,row=setup(monkeypatch)
        result=await transport.send({'id':5})
        assert result['destination_message_ids']==[201] and result['revision']==2
        assert bot.send_message.await_args.args[:2]==(-2,'Edited\n\nUpdated SL 2645\n\nFrom Source: Source')
        assert bot.send_message.await_args.kwargs['reply_to']==101
        row.update(revision=3,latest_revision=3,synced_revision=2,text='Latest SL 2650',
                   destination_message_ids=[201],original_destination_message_ids=[101],original_sender_type='bot')
        await transport.send({'id':6})
        assert bot.send_message.await_args.kwargs['reply_to']==101
        assert 'Latest SL 2650' in bot.send_message.await_args.args[1]
        row.update(revision=2,latest_revision=3)
        assert (await transport.send({'id':5}))['skipped']
        row.update(revision=3,synced_revision=3)
        assert (await transport.send({'id':6}))['skipped']
        assert bot.send_message.await_count==2
        bot.edit_message.assert_not_awaited()
        assert not hasattr(collector,'send_message')
    asyncio.run(run())


def test_legacy_sender_gets_explicit_bot_correction_and_mapping(monkeypatch):
    async def run():
        transport,bot,_,_=setup(monkeypatch,sender_type='legacy_unknown',sender_id=None)
        result=await transport.send({'id':5})
        assert result['destination_message_ids']==[201] and result['correction_reason']
        assert bot.send_message.await_args.args[1].startswith('Edited\n\n')
        bot.edit_message.assert_not_awaited()
        transport.pool.execute.assert_any_await('UPDATE edit_jobs SET destination_message_ids=$2 WHERE id=$1',5,[201])
    asyncio.run(run())


def test_media_replacement_uploads_unchanged_bytes_and_cleans_up(monkeypatch):
    async def run():
        original=SimpleNamespace(id=1,photo=SimpleNamespace(id=90),document=None,media=SimpleNamespace(),grouped_id=None,noforwards=False)
        reference=media_reference(original)
        transport,bot,collector,_=setup(monkeypatch,media_reference=reference,previous_media_reference=reference.replace('90','80'))
        collector.get_messages.return_value=original
        raw=b'unchanged-chart-bytes\x00\xff'; paths=[]
        async def download(message,*,file,progress_callback):
            path=Path(file)/'chart.png';path.write_bytes(raw);paths.append(path);return str(path)
        collector.download_media=download
        async def send(destination,paths,**kwargs):
            assert Path(paths[0]).read_bytes()==raw
            assert kwargs['reply_to']==101
            return [SimpleNamespace(id=201)]
        bot.send_file.side_effect=send
        result=await transport.send({'id':5})
        assert result['destination_message_ids']==[201]
        bot.edit_media.assert_not_awaited()
        assert all(not p.exists() for p in paths)
        bot.send_file.assert_awaited_once()
    asyncio.run(run())


def test_caption_only_edit_preserves_existing_media_message(monkeypatch):
    async def run():
        original=SimpleNamespace(id=1,photo=SimpleNamespace(id=90),document=None,media=SimpleNamespace(),grouped_id=None,noforwards=False)
        reference=media_reference(original)
        transport,bot,collector,_=setup(monkeypatch,media_reference=reference,previous_media_reference=reference)
        collector.get_messages.return_value=original
        async def download(message,*,file,progress_callback):
            path=Path(file)/'chart.png';path.write_bytes(b'chart');return str(path)
        collector.download_media=download
        bot.send_file.return_value=[SimpleNamespace(id=201)]
        await transport.send({'id':5})
        bot.edit_caption.assert_not_awaited()
        bot.edit_media.assert_not_awaited()
        bot.send_file.assert_awaited_once()
    asyncio.run(run())


def test_restricted_edit_is_incomplete_without_text_fallback(monkeypatch):
    async def run():
        transport,bot,collector,_=setup(monkeypatch)
        collector.get_entity.return_value.noforwards=True
        with pytest.raises(IncompleteFailure): await transport.send({'id':5})
        bot.edit_message.assert_not_awaited();bot.send_message.assert_not_awaited()
    asyncio.run(run())


def test_correction_timeout_is_uncertain_not_blindly_retried(monkeypatch):
    async def run():
        transport,bot,_,_=setup(monkeypatch,sender_type='legacy_unknown')
        bot.send_message.side_effect=DeliveryOutcomeUnknown()
        with pytest.raises(DeliveryOutcomeUnknown): await transport.send({'id':5})
        assert bot.send_message.await_count==1
        assert 'correction_reason' in transport.pool.execute.await_args.args[0]
    asyncio.run(run())


def test_multipart_revision_sends_new_receipts_all_replying_to_original(monkeypatch):
    async def run():
        transport,bot,_,_=setup(monkeypatch,text='a'*4100,destination_message_ids=[101,102])
        bot.send_message.side_effect=[SimpleNamespace(id=201),SimpleNamespace(id=202)]
        result=await transport.send({'id':5})
        assert result['destination_message_ids']==[201,202]
        calls=bot.send_message.await_args_list
        assert all(c.kwargs['reply_to']==101 for c in calls)
        assert ''.join(c.args[1] for c in calls)=='Edited\n\n'+'a'*4100+'\n\nFrom Source: Source'
        bot.edit_message.assert_not_awaited()
    asyncio.run(run())


def test_album_edit_keeps_order_and_mapped_message_ids(monkeypatch):
    async def run():
        originals=[SimpleNamespace(id=i,photo=SimpleNamespace(id=90+i),document=None,media=SimpleNamespace(),grouped_id=700,noforwards=False) for i in (1,2)]
        members=[{'message_id':m.id,'text':'caption '+str(m.id),'entities_json':[],
            'posted_at':datetime.now(timezone.utc).isoformat(),'reference':media_reference(m)} for m in originals]
        reference=json.dumps({'kind':'album','members':members})
        transport,bot,collector,_=setup(monkeypatch,media_reference=reference,previous_media_reference=reference,destination_message_ids=[101,102])
        collector.get_messages.side_effect=originals
        async def download(message,*,file,progress_callback):
            path=Path(file)/str(message.id);path.write_bytes(b'chart');return str(path)
        collector.download_media=download
        bot.send_file.return_value=[SimpleNamespace(id=201),SimpleNamespace(id=202)]
        result=await transport.send({'id':5})
        assert result['destination_message_ids']==[201,202]
        assert bot.send_file.await_args.kwargs['reply_to']==101
        assert bot.send_file.await_args.kwargs['caption'][0].startswith('Edited\n\ncaption 1')
        bot.edit_caption.assert_not_awaited()
        bot.send_file.assert_awaited_once()
    asyncio.run(run())

def test_new_reply_plan_persisted_before_side_effect(monkeypatch):
    async def run():
        transport,bot,_,_=setup(monkeypatch)
        async def send(*args,**kwargs):
            plans=[c for c in transport.pool.execute.await_args_list if 'expected_message_count' in c.args[0]]
            assert len(plans)==1 and plans[0].args[1:]==(5,1,42,-2,'correction',[],None)
            assert kwargs['reply_to']==101
            return SimpleNamespace(id=201)
        bot.send_message.side_effect=send
        await transport.send({'id':5})
        bot.edit_message.assert_not_awaited()
    asyncio.run(run())


def test_missing_original_receipt_never_sends(monkeypatch):
    async def run():
        transport,bot,_,_=setup(monkeypatch,destination_message_ids=[],destination_message_id=None)
        with pytest.raises(IncompleteFailure):await transport.send({'id':5})
        bot.send_message.assert_not_awaited()
    asyncio.run(run())


def test_failed_plan_write_never_sends(monkeypatch):
    async def run():
        transport,bot,_,_=setup(monkeypatch)
        transport.pool.execute.side_effect=OSError('database unavailable')
        with pytest.raises(OSError):await transport.send({'id':5})
        bot.edit_message.assert_not_awaited()
        bot.send_message.assert_not_awaited()
    asyncio.run(run())


def test_partial_correction_receipts_remain_attached_for_worker(monkeypatch):
    async def run():
        transport,bot,_,_=setup(monkeypatch)
        bot.send_file.side_effect=DeliveryOutcomeUnknown([301])
        with pytest.raises(DeliveryOutcomeUnknown) as caught:
            await transport.correction({'id':5},bot,-2,[{'kind':'media','path':'first','text':'','entities':[]},{'kind':'media','path':'second','text':'','entities':[]}],'replacement',reply_to=101)
        assert caught.value.destination_message_ids==(301,)
        plan=next(c for c in transport.pool.execute.await_args_list if 'expected_message_count' in c.args[0])
        assert plan.args[1:]==(5,2,42,-2,'correction',[],None)
    asyncio.run(run())


def test_edited_prefix_shifts_utf16_entities(monkeypatch):
    async def run():
        transport,bot,_,_=setup(monkeypatch,text='😀 bold',entities_json=[{'_':'MessageEntityBold','offset':3,'length':4}])
        await transport.send({'id':5})
        entity=bot.send_message.await_args.kwargs['formatting_entities'][0]
        assert entity.offset==11 and entity.length==4
        assert bot.send_message.await_args.args[1].startswith('Edited\n\n😀 bold')
    asyncio.run(run())


def test_edited_reply_keeps_original_topic_and_rejects_changed_topic(monkeypatch):
    async def run():
        from signalflex.delivery import PermanentFailure
        transport,bot,_,_=setup(monkeypatch,destination_thread_id=77)
        await transport.send({'id':5})
        assert bot.send_message.await_args.kwargs['message_thread_id']==77
        plan=next(c for c in transport.pool.execute.await_args_list if 'expected_message_count' in c.args[0])
        assert plan.args[-1]==77
        transport.pool.fetchval.side_effect=lambda sql:'88' if "key='destination_thread_id'" in sql else '-2'
        with pytest.raises(PermanentFailure):await transport.send({'id':6})
        assert bot.send_message.await_count==1
    asyncio.run(run())
