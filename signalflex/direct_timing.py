"""Allowlisted phase timings for Direct media. Never retain HTTP trace details."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
from time import monotonic

# Use the existing application server's INFO handler. HTTP debug logging would
# expose the Bot API token in the request URL.
log = logging.getLogger('uvicorn.error.signalflex.direct')
current = ContextVar('direct_media_timing', default=None)


class MediaTiming:
    def __init__(self):
        self.started = monotonic()
        self.download = self.setup = self.upload = self.response = None
        self.attempts = self.connections = 0

    def downloaded(self):
        self.download = monotonic() - self.started

    def begin_request(self):
        self.attempts += 1
        self.phase = monotonic()

    async def trace(self, event, _info):
        # Only consume event names. Never inspect or log request, URL, body,
        # exception or metadata. Accumulate across explicit emoji fallback.
        if event == 'connection.connect_tcp.started':
            self.connections += 1
        elif event.endswith('.send_request_headers.started'):
            now = monotonic()
            self.setup = (self.setup or 0) + now - self.phase
            self.phase = now
        elif event.endswith('.send_request_body.complete'):
            now = monotonic()
            self.upload = (self.upload or 0) + now - self.phase
            self.phase = now
        elif event.endswith('.receive_response_body.complete') and self.upload is not None:
            self.response = (self.response or 0) + monotonic() - self.phase


def ms(value):
    return 'na' if value is None else round(1000 * value)


@contextmanager
def measure_media(files, identity_age):
    timing = MediaTiming()
    token = current.set(timing)
    try:
        yield timing
    finally:
        current.reset(token)
        try:
            log.info('direct_media files=%d getme_age_s=%s download_ms=%s http_setup_ms=%s '
                     'upload_ms=%s telegram_response_ms=%s attempts=%d tcp_opens=%d',
                     files, identity_age, ms(timing.download), ms(timing.setup), ms(timing.upload),
                     ms(timing.response), timing.attempts, timing.connections)
        except Exception:
            # A logging failure must never change how a send is reconciled.
            pass
