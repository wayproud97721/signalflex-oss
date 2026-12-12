import asyncio
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from signalflex import ai_engine
from signalflex.delivery import PermanentFailure


def test_stored_image_selected_without_channel_ownership():
    job = {'image': b'image', 'own_channel': False}
    assert ai_engine.analysis_output_kind(job, {'kind': 'signal'}, ai_engine.DEFAULTS) == 'analysis_image'


@pytest.mark.parametrize('stored_kind', ['analysis_image', 'analysis_chart'])
def test_restricted_jobs_send_only_checked_output_even_for_legacy_image_kinds(stored_kind):
    async def run():
        original = io.BytesIO()
        Image.new('RGB', (600, 400), 'blue').save(original, 'PNG')
        sent = []
        async def message(peer, text, **options):
            assert peer == -100123 and options['message_thread_id'] == 17
            sent.append(text)
            return SimpleNamespace(id=30)
        sender = SimpleNamespace(verify=AsyncMock(), send_file=AsyncMock(), send_message=message)
        job = {'origin': 'restricted_source', 'input_text': 'BUY 3500\nTP 3510',
               'output_text': 'AI analysis: verify entry.', 'output_kind': stored_kind,
               'image': original.getvalue()}
        assert await ai_engine.send_job(job, {}, -100123, 17, lambda _: sender) == [30]
        assert sent == ['AI analysis: verify entry.']
        sender.send_file.assert_not_called()
    asyncio.run(run())


def test_long_unicode_text_preserved_with_partial_receipts():
    async def run():
        text = '🚀' * 5000
        calls = []
        async def message(peer, part, **options):
            assert len(part.encode('utf-16-le')) // 2 <= 4096
            assert options['message_thread_id'] == 17 and options['reply_to'] == 30
            calls.append(part)
            return SimpleNamespace(id=30 + len(calls))
        sender = SimpleNamespace(send_message=message)
        assert await ai_engine.send_text_parts(sender, -100123, 17, text, [30]) == [30, 31, 32, 33]
        assert ''.join(calls) == text
        async def failure(peer, part, **options):
            if len(calls) == 4:
                raise TimeoutError()
            calls.append(part)
            return SimpleNamespace(id=31)
        sender.send_message = failure
        with pytest.raises(ai_engine.PartialSend) as error:
            await ai_engine.send_text_parts(sender, -100123, 17, text, [30])
        assert error.value.partial_ids == [30, 31]
    asyncio.run(run())


def test_expired_original_is_not_silently_replaced():
    async def run():
        sender = SimpleNamespace(verify=AsyncMock(), send_file=AsyncMock(), send_message=AsyncMock())
        with pytest.raises(PermanentFailure, match='expired'):
            await ai_engine.send_job({'origin': 'owner_upload', 'input_text': None,
                'output_text': 'Analysis', 'output_kind': 'analysis_image', 'image': None},
                {}, -100123, 17, lambda _: sender)
        sender.send_file.assert_not_called()
        sender.send_message.assert_not_called()
    asyncio.run(run())
