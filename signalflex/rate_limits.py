"""Per-process abuse limits, keyed only by authenticated identities.

State is bounded; an exhausted key budget fails closed until a window expires.
These limits are not shared between workers or retained across restarts.
"""
import hashlib
import math
import threading
import time
from fastapi import HTTPException


class WindowLimiter:
    def __init__(self, max_keys=4096, clock=time.monotonic):
        self.max_keys = max_keys
        self.clock = clock
        self.entries = {}
        self.lock = threading.Lock()

    def check(self, identity, operation, limit, window=60):
        key = (operation, hashlib.sha256(str(identity).encode()).digest())
        with self.lock:
            now = self.clock()
            for expired in [k for k, (_, end) in self.entries.items() if end <= now]:
                del self.entries[expired]
            count, end = self.entries.get(key, (0, now + window))
            if key not in self.entries and len(self.entries) >= self.max_keys:
                retry = min(end for _, end in self.entries.values()) - now
            elif count >= limit:
                retry = end - now
            else:
                self.entries[key] = (count + 1, end)
                return
        raise HTTPException(429, 'Too many requests; try again later',
                            headers={'Retry-After': str(max(1, math.ceil(retry)))})


limiter = WindowLimiter()


def enforce(identity, operation, limit):
    limiter.check(identity, operation, limit)
