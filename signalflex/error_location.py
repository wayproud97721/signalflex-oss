"""Safe operational traceback locations without message content or credentials."""
from pathlib import Path
import traceback


def error_location(error):
    # Never serialize exception messages, source lines, arguments or locals:
    # upstream exceptions can contain provider payloads and authentication data.
    return ' > '.join(
        f'{Path(frame.filename).name}:{frame.lineno}:{frame.name}'
        for frame in traceback.extract_tb(error.__traceback__)[-8:]
    ) or 'no traceback'
