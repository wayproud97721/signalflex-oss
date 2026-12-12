"""Review legacy PilotX numbering; --apply explicitly upgrades without deleting exporter data."""
import argparse
import asyncio
import json
import os
import sys

import asyncpg

from scripts.backup_common import local_migrations
from signalflex.migration_compat import upgrade_numbering


async def run(apply):
    conn = await asyncpg.connect(os.environ['DATABASE_URL'])
    try:
        return await upgrade_numbering(conn,local_migrations(),apply=apply)
    finally:
        await conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true',help='Apply reviewed numbering plan atomically')
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args.apply))
    except Exception:
        print('PilotX numbering upgrade refused; no payloads or credentials logged.',file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
