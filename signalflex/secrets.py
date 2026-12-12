"""Application encryption key is supplied separately from database backups."""
import os
import json
from cryptography.fernet import Fernet


def cipher():
    return Fernet(os.environ['SESSION_ENCRYPTION_KEY'].encode())


def encrypt(value):
    return cipher().encrypt(value.encode()).decode()


def decrypt(value):
    return cipher().decrypt(value.encode()).decode()


async def configuration(pool):
    rows = await pool.fetch('SELECT key,value FROM app_settings')
    values = {r['key']:r['value'] for r in rows}
    api = json.loads(decrypt(values['telegram_api'])) if values.get('telegram_api') else None
    return api, int(values['destination']) if values.get('destination') else None, values.get('enabled') == 'true'


async def set_setting(pool, key, value):
    await pool.execute('INSERT INTO app_settings(key,value) VALUES($1,$2) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value', key, value)
