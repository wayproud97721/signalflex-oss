"""Separate AI replica engine for owner-supplied, authorized inputs.

Isolation from the regular bot pipeline:
- It reads only `ai_jobs`, written by the owner's upload endpoint and by the
  restricted-source watcher (ai_analysis.py) for copy-restricted channels the owner
  opted in. Messages the regular bot collects are never queued here, so AI never
  sees unrestricted signals.
- It runs as its own task with its own error handling. A disabled engine, a bad
  key, an exhausted quota or a crash here never touches the delivery worker.
- It sends through the SignalFlex delivery bot with its own state machine; a send
  whose outcome is unknown is marked uncertain and never retried automatically.
"""
import asyncio
import hashlib
import json
import logging
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from signalflex.secrets import decrypt, encrypt
from signalflex import ai_extract, ai_analysis, ai_connections, signal_format, restricted_posts
from signalflex.error_location import error_location
from signalflex.runtime_ownership import RuntimeNotOwner, STANDBY_RETRY_SECONDS
from signalflex.ai_provider import (DEFAULT_MODEL, KeyRejected, ProviderError, ProviderRejected,
    ProviderUnavailable, QuotaExhausted)
from signalflex.ai_render import render_levels_chart

log = logging.getLogger('signalflex.ai')
MAX_ATTEMPTS = 6
CAPTION_LIMIT = 1024
RECONSTRUCTED_NOTE = 'Reconstructed chart from verified levels. Not the original chart.'
DEFAULTS = {'enabled': False, 'model': DEFAULT_MODEL, 'standardized_output': False, 'standardized_free_only': True, 'standardized_connection_id': None,
    'rule_parser_first': True, 'double_check_images': True, 'auto_send_verified': False,
    # Restricted-source analysis: posts older than this are not sent (a stale signal is worse than none).
    'analysis_max_age_minutes': 60, 'analysis_hold_uncertain': False,
    # Prefer the stored original image with analysis; retain the legacy config key.
    'analysis_attach_own_image': True, 'analysis_attach_chart': True}


async def ai_settings(pool):
    value = await pool.fetchval("SELECT value FROM app_settings WHERE key='ai_config'")
    return {**DEFAULTS, **(json.loads(decrypt(value)) if value else {})}


async def save_ai_settings(conn, config):
    await conn.execute("INSERT INTO app_settings(key,value) VALUES('ai_config',$1) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",
        encrypt(json.dumps(config)))


async def runtime_state(pool):
    value = await pool.fetchval("SELECT value FROM app_settings WHERE key='ai_runtime'")
    try:
        return json.loads(value) if value else {}
    except ValueError:
        return {}


async def update_state(pool, **changes):
    state = {**await runtime_state(pool), **changes}
    await pool.execute("INSERT INTO app_settings(key,value) VALUES('ai_runtime',$1) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",
        json.dumps(state, default=str))
    return state


async def raise_alert(pool, kind, **details):
    await pool.execute("""INSERT INTO alerts(kind,details) SELECT $1,$2::jsonb
        WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE kind=$1 AND resolved_at IS NULL)""", kind, json.dumps(details))


async def resolve_alert(pool, kind):
    await pool.execute('UPDATE alerts SET resolved_at=now() WHERE kind=$1 AND resolved_at IS NULL', kind)


async def record_usage(pool, model, *, ok=False, failed=False, quota=False, usage=None):
    usage = usage or {}
    await pool.execute("""INSERT INTO ai_usage(day,model,requests,succeeded,failed,quota_hits,input_tokens,output_tokens)
        VALUES((now() AT TIME ZONE 'America/Los_Angeles')::date,$1,1,$2,$3,$4,$5,$6)
        ON CONFLICT(day,model) DO UPDATE SET requests=ai_usage.requests+1,succeeded=ai_usage.succeeded+EXCLUDED.succeeded,
        failed=ai_usage.failed+EXCLUDED.failed,quota_hits=ai_usage.quota_hits+EXCLUDED.quota_hits,
        input_tokens=ai_usage.input_tokens+EXCLUDED.input_tokens,output_tokens=ai_usage.output_tokens+EXCLUDED.output_tokens""",
        model, int(ok), int(failed), int(quota), usage.get('input_tokens', 0), usage.get('output_tokens', 0))


AI_IMAGE_SIDE = 1600
AI_IMAGE_BYTES = 1_500_000


def for_ai(image, mime, *, enlarge=False):
    """A smaller copy of a large image for the AI call only (faster upload and reading).
    Prices stay legible at 1600 px; the stored original is never changed."""
    if image is None:
        return None, None
    try:
        from PIL import Image
        import io
        picture = Image.open(io.BytesIO(image))
        if enlarge and max(picture.size) < 1000:
            # Deterministic resampling only: preserve all labels and full context.
            # Do not synthesize detail or alter the stored/delivered original.
            picture = picture.convert('RGB').resize((picture.width * 2, picture.height * 2), Image.Resampling.LANCZOS)
            picture.thumbnail((AI_IMAGE_SIDE, AI_IMAGE_SIDE))
            out = io.BytesIO()
            picture.save(out, 'PNG')
            return out.getvalue(), 'image/png'
        if max(picture.size) <= AI_IMAGE_SIDE and len(image) <= AI_IMAGE_BYTES:
            return image, mime
        picture.thumbnail((AI_IMAGE_SIDE, AI_IMAGE_SIDE))
        out = io.BytesIO()
        picture.convert('RGB').save(out, 'JPEG', quality=90)
        return out.getvalue(), 'image/jpeg'
    except Exception:  # unreadable by Pillow: send as it is
        return image, mime


UPSCALE_BELOW = 1280


def upscaled(image):
    """The stored original image, enlarged 2x (sharp Lanczos) when it is small, so
    the chart reads clearly in the group. Larger images are sent unchanged."""
    try:
        from PIL import Image
        import io
        picture = Image.open(io.BytesIO(image))
        if max(picture.size) >= UPSCALE_BELOW:
            out = io.BytesIO()
            picture.convert('RGB').save(out, 'PNG', optimize=True)
            return out.getvalue()
        picture = picture.convert('RGB').resize((picture.width * 2, picture.height * 2), Image.LANCZOS)
        out = io.BytesIO()
        picture.save(out, 'PNG', optimize=True)
        return out.getvalue()
    except Exception:  # not an image Pillow can read: send the original bytes
        return image


def input_hash(text, image):
    digest = hashlib.sha256()
    digest.update((text or '').strip().encode())
    digest.update(b'\0')
    digest.update(image or b'')
    return digest.hexdigest()


async def call(pool, provider, model, prompt, image=None, mime=None, schema=None):
    try:
        data, usage = await provider.generate_json(model, prompt, schema or ai_extract.SCHEMA, image, mime)
    except QuotaExhausted:
        await record_usage(pool, model, quota=True)
        raise
    except ProviderError:
        await record_usage(pool, model, failed=True)
        raise
    await record_usage(pool, usage.get('model') or model, ok=True, usage=usage)
    return data if schema else ai_extract.clean(data)


async def extract(pool, job, config, provider):
    """Return (method, extraction, issues). Text that the rule parser reads
    completely needs no AI call at all."""
    text, image = job['input_text'], job['image']
    rule, complete = ai_extract.rule_parse(text) if text else (None, False)
    if image is None and complete and config['rule_parser_first']:
        return 'rule_parser', rule, ai_extract.verify(rule, source_text=text)
    if provider is None:
        raise KeyRejected('AI is disabled or has no API key')
    model = config['model']
    small, mime = for_ai(image, job['image_mime'])
    prompt = ai_extract.ai_prompt(text)
    check, method = None, 'ai'
    if image is not None and (config['double_check_images'] or isinstance(provider, restricted_posts.FreeRouter)):
        # Both readings run at the same time: the check costs no extra waiting.
        first, check = await asyncio.gather(call(pool, provider, model, prompt, small, mime),
            call(pool, provider, model, prompt, small, mime))
        method = 'ai_double_check'
    else:
        first = await call(pool, provider, model, prompt, small, mime)
    issues = ai_extract.verify(first, source_text=text, check=check, rule=rule if complete else None, image=image is not None)
    return method, first, issues


def plan_output(job, signal, issues=()):
    """Prefer the original authorized material. Returns (kind, text)."""
    text = (job['input_text'] or '').strip()
    if job['image'] is not None:
        return 'original_image', text if text and len(text) <= CAPTION_LIMIT else ai_extract.summary(signal)
    if issues and (not signal.get('is_trading_signal') or not job['reconstruct_chart']):
        return 'text', text
    layout = signal_format.render(dict(signal, kind='signal'), [], job.get('source_label'),
        job.get('posted_at'), delivery=True, source_text=text)
    draft = layout + '\n\nOriginal text\n' + text
    if job['reconstruct_chart']:
        return 'reconstructed_chart', ai_extract.summary(signal) + '\n\n' + RECONSTRUCTED_NOTE
    return 'text', draft


def analysis_output_kind(job, item, config):
    """Restricted originals never accompany analysis, even on retry."""
    if restricted_posts.restricted(job):
        return 'analysis'
    if job['image'] is not None and config['analysis_attach_own_image']:
        return 'analysis_image'
    if config['analysis_attach_chart'] and item['kind'] in ('signal', 'analysis'):
        try:
            render_levels_chart(item)
            return 'analysis_chart'
        except ValueError:
            pass
    return 'analysis'


async def analyze_input(pool, provider, model, text, small, mime, image):
    from signalflex.ai_review_route import interpret, resolve_levels
    if isinstance(provider, ai_connections.GatewayProvider):
        return await interpret(pool, provider, text, small, mime, image)

    # Injected providers use the same field checks as the production gateway.
    async def read():
        raw = await call(pool, provider, model, ai_analysis.prompt(text), small, mime, ai_analysis.SCHEMA)
        item = ai_analysis.clean(raw, source_text=text)
        issues = ai_analysis.verify(item, source_text=text, image=image is not None, standardized=True)
        return 'injected', item, issues

    readings = await asyncio.gather(read(), read()) if image is not None else [await read()]
    _, item, issues = readings[0]
    return resolve_levels(item, issues, text, readings=readings if image is not None else ())


async def process_analysis(pool, job, config, provider):
    """A post from an opted-in restricted source: the AI writes its own analysis."""
    if ai_analysis.is_stale(job['posted_at'], config['analysis_max_age_minutes']):
        await pool.execute("""UPDATE ai_jobs SET status='failed',last_error=$2,updated_at=now() WHERE id=$1 AND status='processing'""",
            job['id'], f"Not sent: the post is older than {config['analysis_max_age_minutes']} minutes")
        return 'failed'
    if job['input_text'] is None and job['image'] is None:
        await pool.execute("""UPDATE ai_jobs SET status='failed',last_error=$2,updated_at=now() WHERE id=$1 AND status='processing'""",
            job['id'], 'The original input is no longer available')
        return 'failed'
    if provider is None:
        raise KeyRejected('AI is disabled or has no API key')
    text, image, model = job['input_text'], job['image'], config['model']
    small, mime = for_ai(image, job['image_mime'])
    item, issues = await analyze_input(pool, provider, model, text, small, mime, image)
    if await restricted_posts.reject_chat(pool, job, item, issues):
        return 'rejected'
    from signalflex.ai_review_route import safe_reading
    safe = safe_reading(item, issues)
    output = signal_format.render(safe, issues, job['source_label'], job['posted_at'],
                                  delivery=True, source_text=text, image=bool(image))
    kind = analysis_output_kind(job, item, config)
    if item['kind'] == 'other' and not job.get('sender_trusted'):
        status, error = 'rejected', 'Not trading content; not sent'
    else:
        status, error = ('needs_review' if issues and config['analysis_hold_uncertain'] else 'approved'), None
    await pool.execute("""UPDATE ai_jobs SET status=$2,method='ai_analysis',model=$3,extraction=$4::jsonb,issues=$5::jsonb,
        output_text=$6,output_kind=$8,last_error=$7,processing_completed_at=now(),updated_at=now() WHERE id=$1 AND status='processing'""",
        job['id'], status, model, json.dumps(item), json.dumps(issues), output, error, kind)
    if status == 'needs_review':
        await raise_alert(pool, 'ai_review_needed', job_id=job['id'])
    return status


async def process_standardized(pool, job, config, provider):
    from signalflex import ai_standardized
    if provider is None:
        raise KeyRejected('The selected AI connection is unavailable')
    text, image = job['input_text'], job['image']
    small, mime = await asyncio.to_thread(for_ai, image, job['image_mime'], enlarge=True)
    from signalflex.ai_review_route import safe_reading
    item, issues = await analyze_input(pool, provider, config['model'], text, small, mime, image)
    if await restricted_posts.reject_chat(pool, job, item, issues):
        return 'rejected'
    safe = safe_reading(item, issues)
    output = signal_format.render(safe, issues, job['source_label'], job['posted_at'],
                                  delivery=True, source_text=text, image=image is not None)
    data = ai_standardized.machine_data(safe, issues, dict(job))
    status = 'approved'
    await pool.execute("""UPDATE ai_jobs SET status=$2,method='ai_analysis',model=$3,extraction=$4::jsonb,
        issues=$5::jsonb,output_text=$6,output_kind='analysis',signal_data=$7::jsonb,
        processing_completed_at=now(),updated_at=now() WHERE id=$1 AND status='processing'""",
        job['id'], status, config['model'], json.dumps(item), json.dumps(issues), output, json.dumps(data))
    return status


async def process(pool, job, config, provider):
    if (job.get('sender_trusted') and not job.get('image') and restricted_posts.restricted(job)
            and restricted_posts.drop_reason(job.get('input_text'), False, False)):
        # A trusted greeting/sticker does not require an AI request.
        item = ai_analysis.clean({'kind': 'other'})
        text = signal_format.render(item, [], job['source_label'], job['posted_at'], delivery=True)
        await pool.execute("""UPDATE ai_jobs SET status='approved',method='rule_parser',output_kind='analysis',
            extraction=$2::jsonb,output_text=$3,processing_completed_at=now(),updated_at=now()
            WHERE id=$1 AND status='processing'""", job['id'], json.dumps(item), text)
        return 'approved'
    if job.get('standardized_output', False):
        return await process_standardized(pool, job, config, provider)
    if job['origin'] == 'restricted_source':
        return await process_analysis(pool, job, config, provider)
    method, signal, issues = await extract(pool, job, config, provider)
    kind, output = plan_output(job, signal, issues)
    if kind == 'reconstructed_chart':
        try:
            render_levels_chart(signal)
        except ValueError:
            issues.append('No verified levels to reconstruct a chart from.')
    status = 'approved' if not issues and config['auto_send_verified'] else 'needs_review'
    await pool.execute("""UPDATE ai_jobs SET status=$2,method=$3,model=$4,extraction=$5::jsonb,issues=$6::jsonb,
        output_text=$7,output_kind=$8,last_error=NULL,processing_completed_at=now(),updated_at=now() WHERE id=$1 AND status='processing'""",
        job['id'], status, method, None if method == 'rule_parser' else config['model'], json.dumps(signal),
        json.dumps(issues), output, kind)
    if issues:
        await raise_alert(pool, 'ai_review_needed', job_id=job['id'])
    return status


async def claim(pool, statuses_from, status_to):
    return await pool.fetchrow(f"""UPDATE ai_jobs SET status=$2,processing_completed_at=CASE WHEN $2='processing' THEN NULL ELSE processing_completed_at END,processing_started_at=CASE WHEN $2='processing' THEN now() ELSE processing_started_at END,attempts=attempts+{1 if status_to == 'processing' else 0},updated_at=now()
        WHERE id=(SELECT id FROM ai_jobs WHERE status=$1 AND ($1<>'needs_review' OR standardized_output) AND next_attempt_at<=now() AND (NOT standardized_output OR $2<>'processing' OR original_status IN ('pending','sending','delivered'))
            AND (NOT standardized_output OR $2<>'sending' OR original_status='delivered' OR origin='restricted_source' OR source_id IS NOT NULL) ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING *""", statuses_from, status_to)


async def process_next(pool, config, provider_factory=None):
    state = await runtime_state(pool)
    paused = state.get('paused_until')
    if paused and datetime.fromisoformat(paused) > datetime.now(timezone.utc):
        return False
    job = await claim(pool, 'queued', 'processing')
    if not job:
        job = await claim(pool, 'needs_review', 'processing')
    if not job:
        return False
    # Default: the saved AI connections (primary, then fallbacks). Tests pass their own factory.
    if job.get('source_id') and not await pool.fetchval('''SELECT EXISTS(SELECT FROM sources
            WHERE id=$1 AND copying_restricted AND ai_analysis AND archived_at IS NULL)''', job['source_id']):
        await pool.execute("UPDATE ai_jobs SET status='rejected',last_error='Source no longer eligible' WHERE id=$1",
                           job['id'])
        return True
    if provider_factory is None:
        provider = restricted_posts.FreeRouter(pool, connection_id=job.get('standardized_connection_id'))
    else:
        provider = provider_factory(config)
    try:
        from signalflex.ai_examples import select_examples, use_examples
        pairs = await select_examples(pool, job.get('source_id')) if isinstance(provider, ai_connections.GatewayProvider) else ()
        token = ai_connections.current_job.set(job['id'])
        try:
            with use_examples(pairs):
                await process(pool, job, config, provider)
        finally:
            ai_connections.current_job.reset(token)
        info = getattr(provider, 'last_info', None)
        if info:  # record which connection and model actually answered
            await pool.execute('UPDATE ai_jobs SET model=$2 WHERE id=$1 AND model IS NOT NULL', job['id'],
                f"{info['model']} via {info['connection_name']}"[:200])
        if job['image'] is not None or provider is not None:
            await update_state(pool, paused_until=None, pause_reason=None, last_success_at=datetime.now(timezone.utc).isoformat())
            await resolve_alert(pool, 'ai_quota_exhausted')
            # The AI answers again: an earlier failure alert is over.
            await resolve_alert(pool, 'ai_processing_failed')
    except QuotaExhausted as error:
        await pool.execute("UPDATE ai_jobs SET status='queued',attempts=greatest(attempts-1,0),last_error=$2,updated_at=now() WHERE id=$1",
            job['id'], str(error))
        await update_state(pool, paused_until=error.resume_at.isoformat(), pause_reason='quota', quota_scope=error.scope,
            quota_tier=error.tier, last_error=str(error), last_error_at=datetime.now(timezone.utc).isoformat())
        await raise_alert(pool, 'ai_quota_exhausted', scope=error.scope, resume_at=error.resume_at.isoformat())
    except KeyRejected as error:
        await pool.execute("UPDATE ai_jobs SET status='queued',attempts=greatest(attempts-1,0),last_error=$2,updated_at=now() WHERE id=$1",
            job['id'], str(error))
        await update_state(pool, paused_until='9999-12-31T00:00:00+00:00', pause_reason='api_key', last_error=str(error),
            last_error_at=datetime.now(timezone.utc).isoformat())
        await raise_alert(pool, 'ai_processing_failed', reason='api_key')
    except ProviderUnavailable as error:
        failed = job['attempts'] >= MAX_ATTEMPTS
        await pool.execute(f"""UPDATE ai_jobs SET status=$2,last_error=$3,updated_at=now(),
            next_attempt_at=now()+least(600,10*power(2,attempts))*interval '1 second' WHERE id=$1""",
            job['id'], 'failed' if failed else 'queued', str(error))
        await update_state(pool, last_error=str(error), last_error_at=datetime.now(timezone.utc).isoformat())
        if failed:
            await raise_alert(pool, 'ai_processing_failed', job_id=job['id'])
    except (ProviderRejected, ProviderError, ValueError) as error:
        await pool.execute("UPDATE ai_jobs SET status='failed',last_error=$2,updated_at=now() WHERE id=$1", job['id'], str(error)[:300])
        await update_state(pool, last_error=str(error)[:300], last_error_at=datetime.now(timezone.utc).isoformat())
        await raise_alert(pool, 'ai_processing_failed', job_id=job['id'])
    return True


async def destination(pool):
    """The verified SignalFlex destination group and topic, or None."""
    from signalflex.delivery_bot import delivery_bot_configuration
    rows = {r['key']: r['value'] for r in await pool.fetch(
        "SELECT key,value FROM app_settings WHERE key IN ('destination','destination_thread_id','delivery_bot_destination_verified')")}
    try:
        bot = await delivery_bot_configuration(pool)
    except Exception:  # unreadable credentials (e.g. key rotated): treat as not configured
        bot = None
    if not bot or not rows.get('destination') or not rows.get('delivery_bot_destination_verified'):
        return None
    peer = int(rows['destination'])
    thread = int(rows['destination_thread_id']) if rows.get('destination_thread_id') else None
    expected = {'bot_id': bot['id'], 'peer_id': peer, **({'thread_id': thread} if thread else {})}
    try:
        if json.loads(rows['delivery_bot_destination_verified']) != expected:
            return None
    except ValueError:
        return None
    # Fail closed even if a stale extra route points at the same chat as Main.
    if await pool.fetchval('SELECT EXISTS(SELECT FROM destination_routes WHERE peer_id=$1)', peer):
        return None
    return bot, peer, thread


class PartialSend(Exception):
    def __init__(self, partial_ids):
        super().__init__('Only part of the message was confirmed')
        self.partial_ids = partial_ids


def extraction_of(job):
    value = job['extraction']
    return (value if isinstance(value, dict) else json.loads(value)) if value else {}


async def send_job(job, bot, peer, thread, sender_factory=None, config=None, pool=None):
    """Send one approved job. Returns the destination message IDs."""
    from signalflex.bot_delivery import BotSender
    sender = (sender_factory or (lambda b: BotSender(b['token'], int(b['id']))))(bot)
    await sender.verify()
    if restricted_posts.restricted(job):
        text = job['output_text'] or ''
        if not text.strip() or restricted_posts.reproduces_input(job, text):
            from signalflex.delivery import PermanentFailure
            raise PermanentFailure('A distinct analysis is required')
        if job.get('revision', 1) > 1:
            text = 'Edited\n' + text
        return await send_text_parts(sender, peer, thread, text)
    if job.get('standardized_output', False):
        from signalflex.ai_standardized import send_analysis
        return await send_analysis(job, sender, peer, thread, pool=pool)
    text = job['output_text'] or ''
    kind = job['output_kind']
    if kind == 'analysis_image' and job['image'] is None:
        from signalflex.delivery import PermanentFailure
        raise PermanentFailure('Original image expired; not replaced with a generated chart')
    if kind == 'analysis_chart':
        try:
            render_levels_chart(extraction_of(job))
        except ValueError:
            kind = 'analysis'
    if kind in ('text', 'analysis'):
        return await send_text_parts(sender, peer, thread, text)
    if kind == 'analysis_image':
        data, suffix = upscaled(job['image']), '.png'
    elif kind == 'original_image':
        data, suffix = job['image'], {'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp'}[job['image_mime']]
    else:
        data, suffix = render_levels_chart(extraction_of(job)), '.png'
    with tempfile.TemporaryDirectory(prefix='signalflex-') as folder:
        path = Path(folder) / ('signal' + suffix)
        path.write_bytes(data)
        fits_caption = len(text.encode('utf-16-le')) // 2 <= CAPTION_LIMIT
        caption = text if fits_caption else ''
        receipt = await sender.send_file(peer, str(path), caption=caption, formatting_entities=[], message_thread_id=thread, as_photo=True)
    ids = [receipt.id]
    if not fits_caption:
        try:
            ids = await send_text_parts(sender, peer, thread, text, ids)
        except PartialSend:
            raise
        except Exception:
            # The photo is already posted: never let a retry resend it.
            raise PartialSend(ids) from None
    return ids


async def send_text_parts(sender, peer, thread, text, receipts=None):
    """Preserve full text, including astral Unicode, and never replay a partial send."""
    ids = list(receipts or [])
    if not text:
        from signalflex.delivery import PermanentFailure
        raise PermanentFailure('No message text available')
    # Telegram counts UTF-16 units: 2,000 code points use at most 4,000 units.
    for start in range(0, len(text), 2000):
        try:
            options = {'reply_to': ids[0], 'allow_missing_reply': True} if ids else {}
            result = await sender.send_message(peer, text[start:start + 2000],
                formatting_entities=[], message_thread_id=thread, **options)
            ids.append(result.id)
        except Exception:
            if ids:
                raise PartialSend(ids) from None
            raise
    return ids


async def deliver_next(pool, sender_factory=None):
    from signalflex.delivery import RetryBeforeSend, PermanentFailure
    target = await destination(pool)
    if target is None:
        waiting = await pool.fetchval("SELECT count(*) FROM ai_jobs WHERE status='approved'")
        if waiting:
            await pool.execute("""UPDATE ai_jobs SET last_error='Delivery bot or destination is not verified',
                next_attempt_at=now()+interval '60 seconds' WHERE status='approved' AND next_attempt_at<=now()""")
        return False
    job = await claim(pool, 'approved', 'sending')
    if not job:
        return False
    if job.get('source_id') and not await pool.fetchval('''SELECT EXISTS(SELECT FROM sources
            WHERE id=$1 AND copying_restricted AND ai_analysis AND archived_at IS NULL)''', job['source_id']):
        await pool.execute("UPDATE ai_jobs SET status='rejected',last_error='Source no longer eligible' WHERE id=$1",
                           job['id'])
        return True
    if job['origin'] == 'restricted_source' and job['reviewed_at'] is None and not job.get('standardized_output', False):  # the owner may resend an old one on purpose
        limit = (await ai_settings(pool))['analysis_max_age_minutes']
        if ai_analysis.is_stale(job['posted_at'], limit and limit * 2):
            await pool.execute("""UPDATE ai_jobs SET status='failed',last_error=$2,updated_at=now() WHERE id=$1""",
                job['id'], 'Not sent: the post became too old while waiting for delivery')
            return True
    bot, peer, thread = target
    try:
        with restricted_posts.measure('send'):
            ids = await send_job(job, bot, peer, thread, sender_factory, await ai_settings(pool), pool=pool)
    except RetryBeforeSend as error:
        # Raised only before Telegram accepted anything, so a later retry cannot duplicate.
        await pool.execute("""UPDATE ai_jobs SET status='approved',last_error=$2,updated_at=now(),
            next_attempt_at=now()+$3*interval '1 second' WHERE id=$1""", job['id'],
            getattr(error, 'reason', None) or 'Telegram asked to retry later', float(getattr(error, 'delay_seconds', 60) or 60))
        return True
    except PermanentFailure as error:
        if not getattr(error, 'partial_ids', None):
            # Telegram refused the request, so nothing was posted.
            await pool.execute("UPDATE ai_jobs SET status='failed',last_error=$2,updated_at=now() WHERE id=$1",
                job['id'], 'Telegram refused this message: ' + str(error)[:200])
            await raise_alert(pool, 'ai_processing_failed', job_id=job['id'])
            return True
        partial = error.partial_ids
        await mark_uncertain(pool, job, peer, thread, partial)
        return True
    except Exception as error:
        await mark_uncertain(pool, job, peer, thread, getattr(error, 'partial_ids', []))
        return True
    await pool.execute("""UPDATE ai_jobs SET status='delivered',delivered_at=now(),destination_peer_id=$2,destination_thread_id=$3,
        destination_message_ids=$4::bigint[],last_error=NULL,updated_at=now() WHERE id=$1""", job['id'], peer, thread, ids)
    # The committed delivery receipt is authoritative. Ledger recovery must
    # never cause another Telegram attempt if this secondary step fails.
    try:
        from signalflex.signal_ledger import record_receipt
        await record_receipt(pool, 'ai', job['id'])
    except Exception as error:
        log.warning('AI ledger pending recovery: %s', type(error).__name__)
    return True


async def mark_uncertain(pool, job, peer, thread, partial):
    partial = [i for i in partial or [] if isinstance(i, int) and i > 0]
    await pool.execute("""UPDATE ai_jobs SET status='uncertain',last_error=$2,destination_peer_id=$3,destination_thread_id=$4,
            destination_message_ids=$5::bigint[],updated_at=now() WHERE id=$1""", job['id'],
        'Telegram did not confirm the send; check the group before resending', peer, thread, partial)
    await raise_alert(pool, 'ai_delivery_uncertain', job_id=job['id'])


async def recover(pool):
    """After a restart: unfinished extraction is safe to redo; an interrupted send is not."""
    await pool.execute("UPDATE ai_jobs SET original_status='uncertain',status='uncertain',last_error='Original delivery interrupted; inspect topic' WHERE original_status='sending'")
    await pool.execute("UPDATE ai_jobs SET status='queued',updated_at=now() WHERE status='processing'")
    stuck = await pool.fetch("""UPDATE ai_jobs SET status='uncertain',last_error='Interrupted while sending; check the group before resending',
        updated_at=now() WHERE status='sending' RETURNING id""")
    if stuck:
        await raise_alert(pool, 'ai_delivery_uncertain', job_id=stuck[0]['id'])


async def prune(pool):
    # Compatibility entry point. The central server cleanup owns retention.
    return 0


async def step(pool, provider_factory=None, sender_factory=None, *, delivery=True):
    if await pool.fetchval("SELECT value FROM app_settings WHERE key='external_effects_suspended'") == 'true':
        return False
    worked = await deliver_next(pool, sender_factory) if delivery else False
    config = await ai_settings(pool)
    if config['enabled']:
        worked = await process_next(pool, config, provider_factory) or worked
    return worked


AI_WORKER_LOCK = 78241033


async def _ai_delivery_loop(pool, ownership_check):
    from signalflex.ai_standardized import original_next
    while True:
        try:
            if ownership_check is not None:
                await ownership_check()
            if await pool.fetchval("SELECT value FROM app_settings WHERE key='external_effects_suspended'") != 'true':
                config = await ai_settings(pool)
                worked = await deliver_next(pool)
                if config['enabled']:
                    worked = await original_next(pool) or worked
                if worked:
                    continue
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning('AI delivery loop failed: %s', type(error).__name__)
        await asyncio.sleep(.25)


async def _run_owned_ai_worker(pool, wake, *, idle_seconds, ownership_check=None):
    await recover(pool)
    await ai_connections.import_legacy_key(pool)
    delivery = asyncio.create_task(_ai_delivery_loop(pool, ownership_check))
    try:
        await _run_owned_ai_processing(pool, wake, idle_seconds=idle_seconds, ownership_check=ownership_check)
    finally:
        delivery.cancel()
        await asyncio.gather(delivery, return_exceptions=True)


async def _run_owned_ai_processing(pool, wake, *, idle_seconds, ownership_check=None):
    # Recovery must finish successfully while this process holds ownership. A
    # standby must never reset another worker's processing/sending job.
    while True:
        # Consume the old hint before checking the queue. A commit during step
        # must survive until wait(), otherwise it can add the full idle delay.
        wake.clear()
        worked = False
        try:
            if ownership_check is not None:
                await ownership_check()
            worked = await step(pool, delivery=False)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # never propagate into the regular bot runtime
            log.warning('AI engine step failed: %s', type(error).__name__)
            await asyncio.sleep(10)
        if not worked:
            try:
                await asyncio.wait_for(wake.wait(), idle_seconds)
            except TimeoutError:
                pass


async def _watch_ai_ownership(connection, interval, ownership_check=None):
    while True:
        # Unlike queries through the pool, this verifies the exact session that
        # owns the advisory lock. Bound failures so a dead connection stops work.
        await connection.fetchval('SELECT 1', timeout=5)
        if ownership_check is not None:
            await ownership_check()
        await asyncio.sleep(interval)


async def run_ai_worker(pool, wake, *, idle_seconds=5, ownership_check=None):
    """One AI owner per database, including during rolling deployments.

    Cancel and await in-flight work before releasing ownership. If the lock
    connection dies, cancel the owner immediately; the successor quarantines an
    interrupted send through recover() rather than replaying it.
    """
    waiting_for_runtime = False
    while True:
        connection = None
        tasks = []
        terminated = None
        acquired = False
        retry_delay = idle_seconds
        try:
            # Production binds this to Runtime.verify_ownership. This also fences
            # the first rollout from older workers without the AI-specific lock:
            # API shutdown awaits the old AI task before releasing runtime ownership.
            if ownership_check is not None:
                await ownership_check()
            connection = await pool.acquire()
            acquired = await connection.fetchval('SELECT pg_try_advisory_lock($1)', AI_WORKER_LOCK)
            if not acquired and ownership_check is not None:
                retry_delay = min(idle_seconds, STANDBY_RETRY_SECONDS)
            if acquired:
                if ownership_check is not None:
                    await ownership_check()
                log.info('AI worker acquired runtime and AI ownership; starting recovery and processing')
                waiting_for_runtime = False
                owner = asyncio.create_task(_run_owned_ai_worker(pool, wake, idle_seconds=idle_seconds,
                    ownership_check=ownership_check))
                tasks.append(owner)
                def terminated(_connection):
                    owner.cancel()
                connection.add_termination_listener(terminated)
                monitor = asyncio.create_task(_watch_ai_ownership(connection, min(idle_seconds, 1), ownership_check))
                tasks.append(monitor)
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if not task.cancelled():
                        task.result()
        except asyncio.CancelledError:
            raise
        except RuntimeNotOwner:
            # Startup/rolling-deploy standby is expected. Do not acquire the AI
            # lock, recover jobs or send until the runtime owner is available.
            # Loss after acquisition is different: cancel all work below first.
            if acquired:
                log.warning('AI worker lost runtime ownership; cancelling in-flight work')
            elif not waiting_for_runtime:
                log.info('AI worker waiting for runtime ownership; processing is fenced')
            waiting_for_runtime = True
            retry_delay = min(idle_seconds, STANDBY_RETRY_SECONDS)
        except Exception as error:
            log.warning('AI engine ownership failed: %s at %s', type(error).__name__, error_location(error))
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if connection is not None:
                try:
                    if terminated is not None:
                        connection.remove_termination_listener(terminated)
                    if acquired and not connection.is_closed():
                        await connection.execute('SELECT pg_advisory_unlock($1)', AI_WORKER_LOCK)
                except Exception as error:
                    log.warning('AI engine ownership cleanup failed: %s', type(error).__name__)
                finally:
                    await pool.release(connection)
        await asyncio.sleep(retry_delay)
