import pytest


@pytest.fixture(autouse=True)
def reset_bot_process_state():
    """Bot flood pauses, identity checks and the keep-alive client are per process."""
    from signalflex import bot_delivery
    bot_delivery._flood.clear()
    bot_delivery._verified.clear()
    bot_delivery._shared_http.clear()
    yield
    bot_delivery._flood.clear()
    bot_delivery._verified.clear()
    bot_delivery._shared_http.clear()


@pytest.fixture(autouse=True)
def no_busy_retry_pause(monkeypatch):
    """Busy-provider retries keep their count in tests but do not sleep."""
    from signalflex import ai_connections
    monkeypatch.setattr(ai_connections, 'BUSY_RETRY_DELAYS', (0, 0))
