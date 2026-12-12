"""Owner examples are guidance, never autonomous training or Telegram sends."""
import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi import HTTPException
import pytest

from signalflex import ai_analysis, ai_connections, ai_examples, ai_extract
from signalflex.ai_examples_api import ExampleInput, encode
from signalflex.ai_provider import ProviderRejected
from signalflex.api import app
from test_z_api_privacy import workspace


def test_restricted_draft_retains_only_labels_and_synthetic_price_roles():
    job = dict(status='delivered', origin='restricted_source', source_id=11,
        input_text='Hidden group @account BUY XAUUSD 2361 SL 2355 TP 2369',
        output_text='XAUUSD BUY\nEntry 2361\nStop loss 2355\nTP1 2369 | RR 1:1.3\nFrom Source: Private\nPosted: 2026',
        image=b'never stored')
    pair = ai_examples.draft(job)
    assert pair == {'source_id': 11, 'input_text': 'BUY XAUUSD P1 SL P2 TP P3',
                    'approved_output': 'XAUUSD BUY\nENTRY P1\nSTOP LOSS P2\nTP1 P3', 'notes': ''}
    data = ExampleInput(input_text=pair['input_text'], approved_output=pair['approved_output'], approved=True)
    ai_examples.validate_pair(data, True)
    for unsafe in ('BUY 2361', 'UNRELATED TEXT', 'https://example.org', 'private@example.org'):
        with pytest.raises(ValueError):
            ai_examples.validate_pair(data.model_copy(update={'input_text': unsafe}), True)
    assert ai_examples.draft({**job, 'source_id': None}) is None
    assert ai_examples.draft({**job, 'origin': 'owner_upload', 'source_message_ids': [1]}) == pair
    assert ai_examples.draft({**job, 'origin': 'owner_upload', 'source_message_ids': [1], 'source_id': None}) is None
    assert ai_examples.draft({**job, 'status': 'queued'}) is None


def test_explicit_approval_and_encryption_are_required(monkeypatch):
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY', Fernet.generate_key().decode())
    data = ExampleInput(input_text='Synthetic BUY', approved_output='Example result', approved=False)
    with pytest.raises(HTTPException):
        encode(data, False)
    values = encode(data.model_copy(update={'approved': True}), False)
    assert 'Synthetic' not in values[0] and 'Example' not in values[1]
    assert ai_examples.decode(dict(zip(('input_text', 'approved_output', 'notes'), values)))['input_text'] == data.input_text
    for unsafe in ['https://example.org/path', 'private@example.org', 'api_key=placeholder', '@contact']:
        with pytest.raises(ValueError):
            ai_examples.validate_pair(data.model_copy(update={'notes': unsafe}), False)


def test_examples_do_not_cross_tasks_or_affect_blind_checks():
    async def read(index):
        with ai_examples.use_examples(((index, {'input_text': f'pair-{index}'}),)):
            await asyncio.sleep(0)
            for schema in (ai_analysis.SCHEMA, ai_extract.SCHEMA):
                prompt, ids = ai_examples.prepare_prompt('new post', schema, 'extraction', False)
                assert ids == [index] and f'pair-{index}' in prompt and prompt.endswith('new post')
            for schema, purpose, test in [({}, 'extraction', False), (ai_analysis.SCHEMA, 'test', True)]:
                assert ai_examples.prepare_prompt('blind', schema, purpose, test) == ('blind', [])
        assert ai_examples.prepare_prompt('new', ai_analysis.SCHEMA, 'extraction', False) == ('new', [])

    async def run():
        await asyncio.gather(read(7), read(9))
    asyncio.run(run())


@pytest.mark.parametrize('fail', [True, False])
def test_each_attempt_logs_ids_without_example_contents(fail, monkeypatch):
    monkeypatch.setattr(ai_connections, 'with_secret', lambda x: x)
    pool = SimpleNamespace(execute=AsyncMock())
    row = dict(name='test', id=1, provider='custom', model='mock', status='ok')

    async def generate(model, prompt, *args):
        assert 'synthetic pair' in prompt
        if fail:
            raise ProviderRejected('provider echoed synthetic pair')
        return {'ok': True}, {'cost_usd': 0}

    async def run():
        with ai_examples.use_examples(((17, {'input_text': 'synthetic pair'}),)):
            call = ai_connections.attempt_once(pool, row, 'actual', ai_analysis.SCHEMA, None, None,
                purpose='extraction', fallback=True, provider_factory=lambda r: SimpleNamespace(generate_json=generate))
            if fail:
                with pytest.raises(ProviderRejected, match='while reading a post'):
                    await call
            else:
                await call
        insert = pool.execute.await_args_list[0].args
        assert 'example_ids' in insert[0] and insert[-2] == [17] and insert[-1] is None and 'job_id' in insert[0]
        assert 'synthetic pair' not in str(pool.execute.await_args_list)
    asyncio.run(run())


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_owner_only_approval_scope_recency_and_deletion(workspace):
    c, owner, people, _ = workspace

    async def seed():
        pool = app.state.pool
        source = await pool.fetchval("""INSERT INTO sources(telegram_peer_id,title,enabled,copying_restricted)
            VALUES($1,'Synthetic',false,true) RETURNING id""", -int(uuid4().int % 10**12 + 1))
        jobs = []
        for sid in (None, source):
            jobs.append(await pool.fetchval("""INSERT INTO ai_jobs(source_id,origin,source_label,authorized_confirmed,
                input_text,output_text,status,input_sha256)
                VALUES($1,$2,'Example',true,'BUY 120','ENTRY 120','delivered',$3) RETURNING id""",
                sid, 'restricted_source' if sid else 'owner_upload', uuid4().hex))
        return source, jobs

    source, (upload, scoped) = c.portal.call(seed)
    path = '/api/ai/examples'
    data = {'input_text': 'BUY P1', 'approved_output': 'ENTRY P1', 'approved': True}

    def save(job):
        response = c.post(f'/api/ai/jobs/{job}/examples', headers=owner, json=data)
        assert response.status_code == 201
        return response.json()['id']

    def selected(sid):
        return [i for i, _ in c.portal.call(ai_examples.select_examples, app.state.pool, sid)]

    for role in ('manager', 'member'):
        headers = people[role][0]
        assert c.get(path, headers=headers).status_code == 403
        for method, url, payload in [('POST', f'/api/ai/jobs/{upload}/examples', data),
                                     ('PUT', path + '/1', data), ('PATCH', path + '/1', {'enabled': True}),
                                     ('DELETE', path + '/1', None)]:
            assert c.request(method, url, json=payload, headers=headers).status_code == 403
    create_url = f'/api/ai/jobs/{scoped}/examples'
    for change in ({'approved': False}, {'source_id': None}, {'input_text': 'Original price 120'}):
        assert c.post(create_url, headers=owner, json={**data, **change}).status_code == 422
    scoped_id = save(scoped)
    globals_ = [save(upload) for _ in range(3)]
    assert selected(source) == [scoped_id, globals_[2], globals_[1]]
    assert selected(None) == globals_[::-1]
    filtered = c.get(path, headers=owner, params={'source_id': source}).json()['examples']
    assert [x['id'] for x in filtered] == [scoped_id]
    item = f'{path}/{scoped_id}'
    assert c.patch(item, headers=owner, json={'enabled': False}).status_code == 200
    assert c.put(item, headers=owner, json={**data, 'approved_output': 'BUY ENTRY P1'}).status_code == 200
    assert selected(source) == globals_[::-1]
    assert c.patch(item, headers=owner, json={'enabled': True}).status_code == 200
    assert selected(source)[0] == scoped_id
    for i in [scoped_id, *globals_]:
        assert c.delete(f'{path}/{i}', headers=owner).status_code == 200
    assert c.delete(item, headers=owner).status_code == 404
