# Fast retries only for healthy standby. Failures keep their existing backoff.
STANDBY_RETRY_SECONDS = 0.25


class RuntimeNotOwner(RuntimeError):
    """This process is starting or standing by without the runtime lock."""
