"""Durable original-first delivery for the opt-in standardized AI route."""
import json
import logging
import tempfile
from pathlib import Path


async def original_next(pool, sender_factory=None):
    from signalflex import ai_engine
    from signalflex.bot_delivery import BotSender
    from signalflex.delivery import RetryBeforeSend, PermanentFailure
    target = await ai_engine.destination(pool)
    if not target:
        return False
    job = await pool.fetchrow("""UPDATE ai_jobs SET original_status='sending',updated_at=now()
        WHERE id=(SELECT id FROM ai_jobs WHERE standardized_output AND origin='owner_upload' AND source_id IS NULL
            AND cardinality(source_message_ids)=0 AND telegram_message_id IS NULL AND original_status='pending' AND status IN ('queued','processing','approved')
        AND next_attempt_at<=now() ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *""")
    if not job:
        return False
    bot, peer, thread = target
    sender = (sender_factory or (lambda b: BotSender(b['token'], int(b['id']))))(bot)
    ids = []
    try:
        await sender.verify()
        parent = None
        if job['revision'] > 1 and job['root_job_id']:
            root = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job['root_job_id'])
            if root and root['original_message_ids'] and root['original_peer_id'] == peer and root['original_thread_id'] == thread:
                parent = root['original_message_ids'][0]
            elif root and root['destination_message_ids'] and root['destination_peer_id'] == peer and root['destination_thread_id'] == thread:
                parent = root['destination_message_ids'][0]
            else:
                raise ValueError('Original revision receipt is unavailable in this destination/topic')
        text = job['input_text'] or ''
        if job['revision'] > 1:
            text = 'Edited\n' + text
        for start in range(0, len(text), 2000):
            options = {'reply_to': parent or ids[0], 'allow_missing_reply': False} if parent or ids else {}
            receipt = await sender.send_message(peer, text[start:start + 2000], formatting_entities=[],
                message_thread_id=thread, **options)
            ids.append(receipt.id)
            await _save_receipts(pool, job['id'], ids, peer, thread)
        if job['image'] is not None:
            suffix = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp'}[job['image_mime']]
            with tempfile.TemporaryDirectory(prefix='signalflex-') as folder:
                path = Path(folder) / ('original' + suffix)
                path.write_bytes(bytes(job['image']))
                options = {'reply_to': parent or ids[0], 'allow_missing_reply': False} if parent or ids else {}
                receipt = await sender.send_file(peer, str(path), caption='', formatting_entities=[],
                    message_thread_id=thread, as_photo=True, **options)
            ids.append(receipt.id)
            await _save_receipts(pool, job['id'], ids, peer, thread)
        if not ids:
            raise ValueError('Original input is no longer available')
    except RetryBeforeSend as error:
        if not ids:
            await pool.execute("""UPDATE ai_jobs SET original_status='pending',original_last_error=$2,
                next_attempt_at=now()+$3*interval '1 second' WHERE id=$1""", job['id'],
                'Telegram asked to retry before sending', float(error.delay_seconds or 60))
            return True
        await _uncertain(pool, job['id'], ids, peer, thread)
        return True
    except PermanentFailure as error:
        from signalflex.error_location import error_location
        logging.getLogger(__name__).error('AI original %s rejected: %s at %s', job['id'], type(error).__name__, error_location(error))
        if ids:
            await _uncertain(pool, job['id'], ids, peer, thread)
        else:
            await pool.execute("UPDATE ai_jobs SET original_status='failed',status='failed',original_last_error='Telegram rejected the original delivery; verify destination and reply target',last_error='Original delivery rejected',updated_at=now() WHERE id=$1", job['id'])
        return True
    except ValueError:
        if ids:
            await _uncertain(pool, job['id'], ids, peer, thread)
            return True
        await pool.execute("UPDATE ai_jobs SET original_status='failed',status='failed',last_error='Original input or revision receipt unavailable' WHERE id=$1", job['id'])
        return True
    except Exception as error:
        from signalflex.error_location import error_location
        logging.getLogger(__name__).error('AI original %s failed: %s at %s', job['id'], type(error).__name__, error_location(error))
        # Even a missing acknowledgement on the first part may have sent it.
        await _uncertain(pool, job['id'], ids, peer, thread)
        return True
    await pool.execute("""UPDATE ai_jobs SET original_status='delivered',original_delivered_at=now(),
        original_last_error=NULL,updated_at=now() WHERE id=$1""", job['id'])
    return True


async def _save_receipts(pool, job_id, ids, peer, thread):
    await pool.execute("""UPDATE ai_jobs SET original_message_ids=$2::bigint[],original_peer_id=$3,
        original_thread_id=$4 WHERE id=$1""", job_id, ids, peer, thread)


async def _uncertain(pool, job_id, ids, peer, thread):
    from signalflex.ai_engine import raise_alert
    await _save_receipts(pool, job_id, ids, peer, thread)
    await pool.execute("""UPDATE ai_jobs SET original_status='uncertain',status='uncertain',
        original_last_error='Original delivery not fully confirmed; check topic before retry',
        last_error='Original delivery requires reconciliation',updated_at=now() WHERE id=$1""", job_id)
    await raise_alert(pool, 'ai_delivery_uncertain', job_id=job_id)


async def send_analysis(job, sender, peer, thread, pool=None):
    from signalflex.ai_engine import PartialSend
    if (job['original_status'] != 'delivered' or not job['original_message_ids'] or
            job['original_peer_id'] != peer or job['original_thread_id'] != thread):
        from signalflex.delivery import PermanentFailure
        raise PermanentFailure('Original receipt must match the current destination and topic')
    # The last original receipt is the image (or final text part for text-only input).
    parent = job['original_message_ids'][-1]
    if job.get('root_job_id') and pool is not None:
        root = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job['root_job_id'])
        if root and root['original_message_ids'] and root['original_peer_id'] == peer and root['original_thread_id'] == thread:
            parent = root['original_message_ids'][-1]
        elif root and root['destination_message_ids'] and root['destination_peer_id'] == peer and root['destination_thread_id'] == thread:
            parent = root['destination_message_ids'][0]
        else:
            from signalflex.delivery import PermanentFailure
            raise PermanentFailure('Original revision receipt is unavailable')
    ids = []
    text = job['output_text'] or ''
    if job['revision'] > 1:
        text = 'Edited\n' + text
    # Original delivery already sent the image. Analysis is a text-only reply.
    for start in range(0, len(text), 2000):
        try:
            result = await sender.send_message(peer, text[start:start + 2000], formatting_entities=[],
                message_thread_id=thread, reply_to=ids[0] if ids else parent, allow_missing_reply=job['revision'] == 1)
            ids.append(result.id)
        except Exception:
            if ids:
                raise PartialSend(ids) from None
            raise
    return ids


def machine_data(item, issues, job):
    from signalflex.signal_format import classify
    return {'version': 1, 'source_channel_id': job.get('source_id'),
        'source_message_id': job.get('telegram_message_id') or next(iter(job.get('source_message_ids') or []), None), 'symbol': item.get('symbol'),
        'direction': item.get('direction'), 'order_type': item.get('order_type'),
        **{key: item[key] for key in ('entry_prices', 'entry_numbers', 'take_profit_numbers') if item.get(key)},
        'entry_minimum': item.get('entry_zone_low') or item.get('entry_price'),
        'entry_maximum': item.get('entry_zone_high') or item.get('entry_price'),
        'stop_loss': item.get('stop_loss'), 'take_profits': item.get('take_profits') or [],
        'validation_status': 'PARTIAL' if item.get('_verified_partial') else 'UNVERIFIED' if issues else 'VALIDATED',
        'verified_fields': item.get('partial_fields') or [],
        'missing_fields': item.get('missing_fields') or [],
        'classification': classify(item, issues), 'revision_id': job.get('revision', 1),
        'original_posted_at': job['posted_at'].isoformat() if job.get('posted_at') else None}
