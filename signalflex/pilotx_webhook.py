"""Opt-in standalone PilotX exporter. Does not touch Telegram delivery state."""
import asyncio
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import logging
import os
import uuid

import httpx

from signalflex.ai_extract import rule_parse


def normalized_levels(data):
    if not isinstance(data, dict):
        return None
    symbol = data.get('symbol')
    aliases = {'GOLD': 'XAUUSD', 'SILVER': 'XAGUSD', 'BTC': 'BTCUSDT',
               'ETH': 'ETHUSDT', 'SOL': 'SOLUSDT', 'RUNE': 'RUNEUSDT'}
    symbol = aliases.get(symbol, symbol)
    entry = ([data['entry_price']] if data.get('entry_price') is not None else
             [data['entry_zone_low'], data['entry_zone_high']]
             if data.get('entry_zone_low') is not None and data.get('entry_zone_high') is not None else [])
    if len(entry) == 2:
        try:
            numbers = [Decimal(str(value)) for value in entry]
            if any(not value.is_finite() or value <= 0 for value in numbers):
                raise ValueError('invalid_entry_zone')
            entry = [str(value) for value in sorted(numbers)]
        except InvalidOperation:
            raise ValueError('invalid_entry_zone') from None
    return {'symbol': symbol, 'side': data.get('direction'), 'entry': entry,
            'sl': data.get('stop_loss'), 'tps': data.get('take_profits') or []}


def rule_fields(text):
    parsed, complete = rule_parse(text)
    market = (parsed.get('order_type') == 'market' and parsed.get('symbol')
              and parsed.get('direction') and not parsed.get('uncertain_fields'))
    return normalized_levels(parsed) if (complete or market) and parsed.get('stop_loss') and parsed.get('take_profits') else None


def enabled() -> bool:
    return os.environ.get('PILOTX_WEBHOOK_ENABLED', '').lower() == 'true'


# Auth failures (401/403) are not transient: the shared secret is wrong or
# revoked, so retrying with it can never succeed. A durable counter in
# app_settings tracks consecutive auth failures across restarts; reaching the
# threshold raises exactly one owner alert per streak (a success resets it).
AUTH_FAILURE_SETTING = 'pilotx_export_consecutive_auth_failures'


def auth_alert_threshold() -> int:
    try:
        return max(1, int(os.environ.get('PILOTX_WEBHOOK_AUTH_ALERT_THRESHOLD', '5')))
    except ValueError:
        return 5


def max_delivery_attempts() -> int:
    try:
        return max(1, int(os.environ.get('PILOTX_WEBHOOK_MAX_ATTEMPTS', '10')))
    except ValueError:
        return 10


async def _current_attempts(conn, table, restricted, args) -> int:
    where = 'job_id=$1' if restricted else 'message_id=$1 AND revision=$2'
    raw = await conn.fetchval(f'SELECT attempt_count FROM {table} WHERE {where}', *args)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


async def _record_auth_failure(conn) -> int:
    raw = await conn.fetchval("""INSERT INTO app_settings(key,value) VALUES($1,'1')
        ON CONFLICT(key) DO UPDATE SET value=(app_settings.value::int+1)::text
        RETURNING value::int""", AUTH_FAILURE_SETTING)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def encode_signal(row, now: datetime) -> bytes:
    # Local rule fields corroborate; receiver still independently parses untouched text.
    return json.dumps({
        'schema': 'signalflex.signal.v1', 'source_id': f"sf-src-{row['source_id']}",
        'source_name': row['title'], 'message_id': row.get('wire_message_id') or f"sf-message-{row['message_id']}",
        'version': row['revision'], 'posted_at': row['posted_at'].isoformat(),
        'delivered_at': now.isoformat(), 'original_text': row['text'],
        'has_image': bool(row['media_reference']), 'rule_parse': rule_fields(row['text']), 'ai_extract': None,
    }, ensure_ascii=False, separators=(',', ':')).encode()


def signed_headers(body: bytes, secret: bytes, now: datetime) -> dict[str, str]:
    timestamp, nonce = str(int(now.timestamp())), str(uuid.uuid4())
    digest = hmac.new(secret, f'{timestamp}.{nonce}.'.encode() + body, hashlib.sha256).hexdigest()
    return {'Content-Type': 'application/json', 'X-SF-Timestamp': timestamp,
            'X-SF-Nonce': nonce, 'X-SF-Signature': digest}


async def export_once(conn, client: httpx.AsyncClient, url: str, secret: bytes) -> int:
    if not enabled():
        return 0
    if not url.startswith('https://') or not secret:
        raise ValueError('PilotX exporter requires HTTPS and configured secret')
    suspended = await conn.fetchval(
        "SELECT value FROM app_settings WHERE key='external_effects_suspended'")
    if suspended == 'true':
        return 0
    # First activation establishes a durable boundary: never backfill historical signals.
    await conn.execute("""INSERT INTO pilotx_export_activation(singleton,started_at)
        VALUES(true,now()) ON CONFLICT DO NOTHING""")
    rows = await conn.fetch("""SELECT r.message_id,r.revision,r.text,r.media_reference,
        m.source_id,m.telegram_message_id,m.posted_at,s.title FROM message_revisions r
        JOIN messages m ON m.id=r.message_id JOIN sources s ON s.id=m.source_id
        CROSS JOIN pilotx_export_activation a
        WHERE r.created_at>=a.started_at AND s.enabled AND NOT s.copying_restricted AND s.archived_at IS NULL
        AND NOT EXISTS(SELECT 1 FROM pilotx_export_receipts p
        WHERE p.message_id=r.message_id AND p.revision=r.revision
        AND (p.status IN ('accepted','failed') OR p.retry_after>now()))
        ORDER BY r.created_at,r.message_id,r.revision LIMIT 100""")
    count = 0
    for row in rows:
        row = dict(row)
        if 'telegram_message_id' in row:
            row['wire_message_id'] = await wire_identity(conn, row['source_id'],
                row['telegram_message_id'], f"sf-message-{row['message_id']}")
        if await deliver(conn, client, url, secret, row, restricted=False):
            count += 1
    return count


async def wire_identity(conn, source_id, message_id, proposed):
    row = await conn.fetchrow('''INSERT INTO pilotx_export_identities
        (source_id,telegram_message_id,wire_message_id) VALUES($1,$2,$3)
        ON CONFLICT(source_id,telegram_message_id) DO UPDATE
        SET wire_message_id=pilotx_export_identities.wire_message_id RETURNING wire_message_id''',
        source_id, message_id, proposed)
    return row['wire_message_id']


def encode_restricted(row, now):
    # Restricted raw inputs may already have been erased. Never substitute generated prose.
    original = row.get('input_text') or ''
    extraction = row.get('extraction')
    if isinstance(extraction, str):
        extraction = json.loads(extraction)
    levels = normalized_levels(extraction)
    return json.dumps({
        'schema': 'signalflex.signal.v1', 'source_id': f"sf-src-{row['source_id']}",
        'source_name': row['source_label'], 'message_id': row['wire_message_id'],
        'version': row['revision'], 'posted_at': row['posted_at'].isoformat(),
        'delivered_at': now.isoformat(), 'original_text': original,
        'has_image': bool(row.get('image_sha256')), 'rule_parse': rule_fields(original),
        'ai_extract': dict(levels, verified=False) if levels is not None else None,
    }, ensure_ascii=False, separators=(',', ':')).encode()


async def export_restricted_once(conn, client, url, secret):
    if not enabled():
        return 0
    if not url.startswith('https://') or not secret:
        raise ValueError('PilotX exporter requires HTTPS and configured secret')
    if await conn.fetchval("SELECT value FROM app_settings WHERE key='external_effects_suspended'") == 'true':
        return 0
    await conn.execute('''INSERT INTO pilotx_export_activation(singleton,started_at)
        VALUES(true,now()) ON CONFLICT DO NOTHING''')
    rows = await conn.fetch('''SELECT j.* FROM ai_jobs j JOIN sources s ON s.id=j.source_id
        CROSS JOIN pilotx_export_activation a
        WHERE j.origin='restricted_source' AND j.authorized_confirmed AND s.enabled
        AND s.archived_at IS NULL AND s.ai_analysis AND j.created_at>=a.started_at
        AND j.posted_at IS NOT NULL AND j.telegram_message_id IS NOT NULL
        AND j.status IN ('approved','delivered') AND j.extraction IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM pilotx_ai_export_receipts p WHERE p.job_id=j.id
        AND (p.status IN ('accepted','failed') OR p.retry_after>now()))
        ORDER BY j.created_at,j.id LIMIT 100''')
    count = 0
    for raw in rows:
        row = dict(raw)
        proposed = 'sf-ai-' + hashlib.sha256(
            f"{row['source_id']}:{row['telegram_message_id']}".encode()).hexdigest()
        row['wire_message_id'] = await wire_identity(conn, row['source_id'], row['telegram_message_id'], proposed)
        if await deliver(conn, client, url, secret, row, restricted=True):
            count += 1
    return count


async def deliver(conn, client, url, secret, row, *, restricted):
    # Table and column identifiers below are fixed internal constants, never input.
    table = 'pilotx_ai_export_receipts' if restricted else 'pilotx_export_receipts'
    columns = 'job_id' if restricted else 'message_id,revision'
    values = '$1' if restricted else '$1,$2'
    args = (row['id'],) if restricted else (row['message_id'], row['revision'])
    status, reason = 'failed', 'payload_invalid'
    try:
        now = datetime.now(UTC)
        body = encode_restricted(row, now) if restricted else encode_signal(row, now)
        response = await client.post(url, content=body, headers=signed_headers(body, secret, now),
                                     timeout=5, follow_redirects=False)
        duplicate = False
        if response.status_code == 409:
            try:
                data = response.json()
                duplicate = isinstance(data, dict) and data.get('reason') == 'duplicate'
            except ValueError:
                pass
        if response.status_code == 202 or duplicate:
            status, reason = 'accepted', 'acknowledged'
        elif response.status_code in (401, 403):
            status, reason = 'auth_failed', 'receiver_auth_failed'
        elif response.status_code == 429 or response.status_code >= 500:
            status, reason = 'retry', 'receiver_temporarily_unavailable'
        else:
            reason = 'receiver_rejected'
    except httpx.HTTPError:
        status, reason = 'retry', 'transport_unknown'
    except (ValueError, TypeError, KeyError):
        pass
    if status == 'accepted':
        # A success also clears the consecutive-auth-failure streak.
        await conn.execute(f"""WITH receipt AS (
            INSERT INTO {table}({columns}) VALUES({values})
            ON CONFLICT({columns}) DO UPDATE SET status='accepted',accepted_at=now(),
            reason_code='acknowledged',retry_after=NULL RETURNING 1),
            streak AS (
            INSERT INTO app_settings(key,value) VALUES('{AUTH_FAILURE_SETTING}','0')
            ON CONFLICT(key) DO UPDATE SET value='0'
            WHERE app_settings.value<>'0' RETURNING 1)
            SELECT 1 FROM receipt""", *args)
        return True
    if status == 'auth_failed':
        # Terminal: no retry, and no per-message owner alert. The alert fires
        # once per streak via the durable counter; neither record contains
        # message text or secrets.
        await conn.execute(f"""INSERT INTO {table}({columns},status,reason_code)
            VALUES({values},'failed','{reason}')
            ON CONFLICT({columns}) DO UPDATE SET status='failed',
            reason_code=EXCLUDED.reason_code,retry_after=NULL
            WHERE {table}.status='retry'""", *args)
        if await _record_auth_failure(conn) == auth_alert_threshold():
            await conn.execute("""INSERT INTO alerts(kind,details)
                VALUES('pilotx_export_auth_failed',
                jsonb_build_object('error_type','receiver_auth_failed',
                'consecutive_failures',$1))""", auth_alert_threshold())
        return False
    if status == 'retry':
        if await _current_attempts(conn, table, restricted, args) + 1 >= max_delivery_attempts():
            status, reason = 'failed', 'retry_exhausted'
    if status == 'retry':
        await conn.execute(f"""INSERT INTO {table}({columns},status,reason_code,attempt_count,retry_after)
            VALUES({values},'retry','{reason}',1,now()+interval '5 seconds')
            ON CONFLICT({columns}) DO UPDATE SET status='retry',reason_code=EXCLUDED.reason_code,
            attempt_count={table}.attempt_count+1,
            retry_after=now()+least(300,5*power(2,least({table}.attempt_count,6))) * interval '1 second'
            WHERE {table}.status='retry'""", *args)
        return False
    # The receipt and owner alert commit atomically; neither contains message text or secrets.
    await conn.execute(f"""WITH failed AS (
        INSERT INTO {table}({columns},status,reason_code) VALUES({values},'failed','{reason}')
        ON CONFLICT({columns}) DO UPDATE SET status='failed',reason_code=EXCLUDED.reason_code,
        retry_after=NULL WHERE {table}.status='retry' RETURNING 1)
        INSERT INTO alerts(kind,details) SELECT 'pilotx_export_failed',
        jsonb_build_object('error_type','{reason}') FROM failed""", *args)
    return False


async def main() -> None:
    if not enabled():
        return
    import asyncpg
    conn = None
    failures = 0
    try:
        async with httpx.AsyncClient() as client:
            while True:
                try:
                    if conn is None:
                        conn = await asyncpg.connect(os.environ['DATABASE_URL'])
                    await export_once(conn, client, os.environ['PILOTX_WEBHOOK_URL'],
                                      os.environ['PILOTX_WEBHOOK_SECRET'].encode())
                    await export_restricted_once(conn, client, os.environ['PILOTX_WEBHOOK_URL'],
                                                 os.environ['PILOTX_WEBHOOK_SECRET'].encode())
                    failures = 0
                except Exception:
                    # Includes database/configuration failures, but never cancellation.
                    logging.getLogger(__name__).warning('pilotx_export_iteration_failed')
                    if conn is not None:
                        try:
                            await conn.close()
                        except Exception:
                            pass
                        conn = None
                    await asyncio.sleep(min(300, 5 * 2 ** min(failures, 6)))
                    failures += 1
                await asyncio.sleep(0.25)
    finally:
        if conn is not None:
            await conn.close()


if __name__ == '__main__':
    asyncio.run(main())
