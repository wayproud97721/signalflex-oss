"""Durable alert notifications. Content contains IDs/kinds, never message bodies."""
import asyncio
import json
import os
import time
from datetime import datetime, timezone
import smtplib
import ssl
import socket
import ipaddress
from email.message import EmailMessage
import httpx
from urllib.parse import urlparse
from signalflex.settings import operational_settings


class NotificationFloodWait(Exception):
    def __init__(self, seconds):
        self.seconds = seconds


def send_email(text, config, subject='SignalFlex operational alert'):
    msg = EmailMessage()
    msg['From'] = config['from_address']
    msg['To'] = os.environ['OWNER_EMAIL']
    msg['Subject'] = subject
    msg.set_content(text)
    context = ssl.create_default_context()
    if config['port'] == 465:
        with smtplib.SMTP_SSL(config['host'],config['port'],timeout=15,context=context) as smtp:
            smtp.login(config['username'],config['password'])
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(config['host'],config['port'],timeout=15) as smtp:
            smtp.starttls(context=context)
            smtp.login(config['username'],config['password'])
            smtp.send_message(msg)


# Plain-language titles for each alert kind (Bangla first, English kind kept for search).
TITLES = {
    'pilotx_export_failed': 'পাইলটএক্স বার্তা গ্রহণ করেনি; কারণ যাচাই করুন',
    'pilotx_export_auth_failed': 'পাইলটএক্স ওয়েবহুক সিক্রেট মিলছে না (401); দুই দিকের সিক্রেট যাচাই করুন / Webhook secret mismatch',
    'collector_error': 'অ্যাকাউন্ট সংযোগ বিচ্ছিন্ন / Account disconnected',
    'source_recovery_error': 'সোর্স পড়া যাচ্ছে না / Source read failed',
    'bot_unavailable': 'ডেলিভারি বট কাজ করছে না / Delivery bot unavailable',
    'delivery_failed': 'মেসেজ পাঠানো ব্যর্থ / Delivery failed',
    'delivery_uncertain': 'মেসেজ গেছে কিনা নিশ্চিত না / Delivery uncertain',
    'delivery_incomplete': 'মেসেজ আংশিক গেছে / Delivery incomplete',
    'media_incomplete': 'ছবি/মিডিয়া যায়নি / Media failed',
    'edit_failed': 'এডিট সিঙ্ক ব্যর্থ / Edit failed',
    'edit_incomplete': 'এডিট আংশিক / Edit incomplete',
    'edit_uncertain': 'এডিট গেছে কিনা নিশ্চিত না / Edit uncertain',
    'delivery_backlog': 'ডেলিভারি সারি জমে আছে / Delivery queue backlog',
    'edit_backlog': 'এডিট সারি জমে আছে / Edit queue backlog',
    'delivery_slow': 'মেসেজ যেতে বেশি দেরি হচ্ছে / Excessive delivery delay',
    'runtime_failure': 'ওয়ার্কার বন্ধ হয়ে গেছে / Worker stopped',
    'heartbeat_failed': 'বাইরের মনিটরে পিং যাচ্ছে না / Heartbeat failed',
    'backup_failed': 'ব্যাকআপ ব্যর্থ / Backup failed',
    'database_unreachable': 'ডাটাবেস বন্ধ / Database unreachable',
    'ai_quota_exhausted': 'AI কোটা শেষ / AI quota exhausted',
    'ai_processing_failed': 'AI প্রসেসিং ব্যর্থ / AI processing failed',
    'ai_review_needed': 'AI রিভিউ দরকার / AI review needed',
    'ai_delivery_uncertain': 'AI মেসেজ গেছে কিনা নিশ্চিত না / AI delivery uncertain',
    'ai_source_error': 'রেস্ট্রিক্টেড চ্যানেল পড়া যাচ্ছে না / AI source read failed',
}
# Only these detail keys may leave the server; they never hold message text.
SAFE_DETAILS = ('account','peer','delivery_id','edit_job_id','threshold_seconds','p95_seconds','down_seconds','error_type')
ICONS = {'critical':'🔴','warning':'🟠','info':'🔵','recovery':'✅'}
RECOVERY_SETTLE_SECONDS = 120   # a "resolved" notice waits this long, so a flapping alert is not reported twice
FLAP_WINDOW_SECONDS = 900       # same problem returning within this window continues the earlier notice
MIN_INTERVAL_SECONDS = 20       # at most one message per channel per interval; the rest are grouped
DIGEST_LIMIT = 25
# Alerts with the same kind and key describe the same ongoing problem.
DEDUPE_KEY = """{a}.kind||':'||COALESCE({a}.details->>'account','')||':'||COALESCE({a}.details->>'peer','')
    ||':'||COALESCE({a}.details->>'bot_id','')||':'||COALESCE({a}.details->>'destination_peer_id','')"""


def _details(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def describe(row):
    phase = row['phase']
    icon = ICONS['recovery'] if phase == 'recovery' else ICONS.get(row['severity'], '🔵')
    status = 'RESOLVED' if phase == 'recovery' else str(row['severity']).upper()
    title = TITLES.get(row['kind'], row['kind'])
    extra = [f'{k}: {v}' for k, v in _details(row.get('details')).items()
             if k in SAFE_DETAILS and isinstance(v, (str, int, float)) and len(str(v)) <= 80]
    line = f"{icon} {status} #{row['alert_id']} · {title}"
    return line + (' · ' + ', '.join(extra) if extra else '')


def compose(rows):
    active = sum(1 for r in rows if r['phase'] == 'active')
    resolved = len(rows) - active
    head = []
    if active:
        head.append(f'{active} টি নতুন সমস্যা')
    if resolved:
        head.append(f'{resolved} টি ঠিক হয়েছে')
    origin = os.environ.get('PUBLIC_ORIGIN', 'http://localhost:8000')
    lines = ['SignalFlex: ' + ', '.join(head)] + [describe(r) for r in rows]
    lines.append(f'বিস্তারিত: {origin}/ (Alerts page)')
    return '\n'.join(lines)


def subject(rows):
    if any(r['phase'] == 'active' and r['severity'] == 'critical' for r in rows):
        return 'SignalFlex CRITICAL alert'
    if all(r['phase'] == 'recovery' for r in rows):
        return 'SignalFlex alert resolved'
    return 'SignalFlex operational alert'


async def send_telegram(http, telegram, text):
    response = await http.post('https://api.telegram.org/bot'+telegram['bot_token']+'/sendMessage',
        json={'chat_id':telegram['chat_id'],'text':text,'disable_web_page_preview':True})
    if response.status_code == 429:
        raise NotificationFloodWait(max(1,int(response.json().get('parameters',{}).get('retry_after',300))))
    response.raise_for_status()
    if not response.json().get('ok'):
        raise RuntimeError('Telegram rejected notification')


def enabled_channels(config):
    telegram, email = config['telegram'], config['email']
    channels = []
    if telegram['enabled'] and telegram['bot_token'] and telegram['chat_id']:
        channels.append('telegram')
    if email['enabled'] and all(email.get(k) for k in ['host','username','password','from_address']) and os.environ.get('OWNER_EMAIL'):
        channels.append('email')
    return channels


async def deliver_due(pool, http, state=None):
    """Send pending alert and recovery notices, grouped into one message per channel.

    Spam control: email carries critical alerts only; a resolved notice waits
    RECOVERY_SETTLE_SECONDS; a problem that returns within FLAP_WINDOW_SECONDS
    continues the earlier notice instead of producing a new pair; each channel
    sends at most one message per MIN_INTERVAL_SECONDS when `state` is given.
    """
    config = await operational_settings(pool)
    telegram, email = config['telegram'],config['email']
    for channel in enabled_channels(config):
        severity_filter = "AND a.severity='critical'" if channel == 'email' else ''
        await pool.execute(f'''INSERT INTO alert_notifications(alert_id,channel)
            SELECT id,$1 FROM alerts a WHERE resolved_at IS NULL {severity_filter} ON CONFLICT DO NOTHING''', channel)
        await pool.execute('''INSERT INTO alert_notifications(alert_id,channel,phase)
            SELECT a.id,$1,'recovery' FROM alerts a JOIN alert_notifications n ON n.alert_id=a.id
            WHERE a.resolved_at IS NOT NULL AND n.channel=$1 AND n.phase='active' AND n.sent_at IS NOT NULL
            ON CONFLICT DO NOTHING''',channel)
        # Flap merge: a reopened problem whose earlier "resolved" notice is still
        # waiting cancels that notice and silently continues the earlier alert.
        await pool.execute(f'''WITH pairs AS (
            SELECT DISTINCT ON (new.id) new.id AS new_id, old.id AS old_id
            FROM alerts new JOIN alerts old ON old.id<new.id AND {DEDUPE_KEY.format(a='old')}={DEDUPE_KEY.format(a='new')}
            JOIN alert_notifications r ON r.alert_id=old.id AND r.channel=$1 AND r.phase='recovery' AND r.sent_at IS NULL
            JOIN alert_notifications n ON n.alert_id=new.id AND n.channel=$1 AND n.phase='active' AND n.sent_at IS NULL
            WHERE new.resolved_at IS NULL AND old.resolved_at>now()-$2::double precision*interval '1 second'
            ORDER BY new.id, old.id DESC)
          UPDATE alert_notifications x SET sent_at=now(),last_error='merged_with_earlier_alert'
          FROM pairs p WHERE x.channel=$1 AND x.sent_at IS NULL AND
            ((x.alert_id=p.old_id AND x.phase='recovery') OR (x.alert_id=p.new_id AND x.phase='active'))''',
            channel, FLAP_WINDOW_SECONDS)
        if state is not None and time.monotonic()-state.get(channel,-1e9) < MIN_INTERVAL_SECONDS:
            continue
        rows = await pool.fetch('''SELECT n.*,a.kind,a.severity,a.details FROM alert_notifications n
            JOIN alerts a ON a.id=n.alert_id WHERE channel=$1 AND sent_at IS NULL
            AND next_attempt_at<=now() AND ((n.phase='active' AND a.resolved_at IS NULL)
                OR (n.phase='recovery' AND a.resolved_at<=now()-$2::double precision*interval '1 second'))
            ORDER BY n.phase, a.id LIMIT $3''', channel, RECOVERY_SETTLE_SECONDS, DIGEST_LIMIT)
        if not rows:
            continue
        rows = [dict(r) for r in rows]
        ids, phases = [r['alert_id'] for r in rows], [r['phase'] for r in rows]
        text = compose(rows)
        try:
            if channel == 'email':
                await asyncio.to_thread(send_email, text, email, subject(rows))
            else:
                await send_telegram(http, telegram, text)
        except Exception as exc:
            # URLs can contain bot tokens: retain exception type only.
            attempts = max(r['attempt_count'] for r in rows)
            delay = max(min(3600,30*2**min(attempts,7)),getattr(exc,'seconds',0))
            await pool.execute('''UPDATE alert_notifications SET attempt_count=attempt_count+1,
                last_error=$4,next_attempt_at=now()+$5::double precision*interval '1 second'
                WHERE channel=$1 AND (alert_id,phase) IN (SELECT * FROM unnest($2::bigint[],$3::text[]))''',
                channel,ids,phases,type(exc).__name__,delay)
        else:
            await pool.execute('''UPDATE alert_notifications SET sent_at=now(),last_error=NULL,
                attempt_count=attempt_count+1
                WHERE channel=$1 AND (alert_id,phase) IN (SELECT * FROM unnest($2::bigint[],$3::text[]))''',
                channel,ids,phases)
        if state is not None:
            state[channel] = time.monotonic()


async def run_notifications(pool):
    state = {}
    async with httpx.AsyncClient(timeout=15) as http:
        while True:
            try:
                await deliver_due(pool, http, state)
            except asyncio.CancelledError:
                raise
            except Exception:
                # A brief database error must not stop alerting; the database
                # watchdog reports a real outage independently.
                await asyncio.sleep(10)
            await asyncio.sleep(5)


# Last heartbeat outcome in this process, shown on the dashboard Alerts page.
HEARTBEAT_STATE = {'last_ok_at': None, 'last_error': None, 'last_attempt_at': None}


async def run_heartbeat(pool, healthy):
    """Ping an independently hosted dead-man monitor only while healthy.

    Credentials come from encrypted owner configuration. No monitor is
    provisioned or contacted until explicitly configured and enabled.
    """
    while True:
        config = (await operational_settings(pool))['heartbeat']
        url = config['url']
        if config['enabled'] and url and healthy():
            HEARTBEAT_STATE['last_attempt_at'] = datetime.now(timezone.utc).isoformat()
            try:
                response = await ping_monitor(url)
                response.raise_for_status()
            except Exception as exc:
                HEARTBEAT_STATE['last_error'] = type(exc).__name__
                await pool.execute("""INSERT INTO alerts(kind,details)
                    SELECT 'heartbeat_failed',jsonb_build_object('error_type',$1::text)
                    WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE kind='heartbeat_failed' AND resolved_at IS NULL)""",type(exc).__name__)
            else:
                HEARTBEAT_STATE.update(last_ok_at=datetime.now(timezone.utc).isoformat(), last_error=None)
                await pool.execute("UPDATE alerts SET resolved_at=now() WHERE kind='heartbeat_failed' AND resolved_at IS NULL")
        await asyncio.sleep(30)


async def validate_monitor_host(url):
    parsed = urlparse(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Heartbeat URL must use HTTPS')
    addresses = await asyncio.get_running_loop().getaddrinfo(
        parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError('Heartbeat host must resolve only to public addresses')

    return list(dict.fromkeys(item[4][0] for item in addresses))


async def ping_monitor(url):
    """Pin DNS once; retain the configured hostname for Host and TLS checks."""
    async with asyncio.timeout(15):
        addresses=await validate_monitor_host(url)
        original=httpx.URL(url)
        # A fresh pool avoids sharing an IP-origin TLS connection between hosts.
        # No environment proxy may resolve the original name independently.
        for index,address in enumerate(addresses):
            pinned=original.copy_with(host=address)
            try:
                async with httpx.AsyncClient(timeout=10,follow_redirects=False,trust_env=False) as http:
                    return await http.get(pinned,headers={'Host':original.netloc.decode('ascii')},
                        extensions={'sni_hostname':original.raw_host.decode('ascii')})
            except (httpx.ConnectError,httpx.ConnectTimeout):
                if index==len(addresses)-1:
                    raise
