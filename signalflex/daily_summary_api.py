"""Owner settings and a read-only daily report preview."""
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from signalflex import ai_engine, daily_summary
from signalflex.auth import require_owner
from signalflex.signal_format import BDT

router = APIRouter()


class DailySummarySettings(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    enabled: bool


@router.get('/daily-summary')
async def settings(request: Request):
    require_owner(request)
    pool = request.app.state.pool
    latest = await pool.fetchrow("""SELECT report_date,status,part_count,
        cardinality(destination_message_ids) AS receipts
        FROM daily_summary_runs ORDER BY report_date DESC LIMIT 1""")
    return {'enabled': await daily_summary.enabled(pool), 'latest': dict(latest) if latest else None}


@router.put('/daily-summary')
async def save(body: DailySummarySettings, request: Request):
    require_owner(request)
    pool = request.app.state.pool
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("""INSERT INTO app_settings(key,value) VALUES($1,$2)
            ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value""",
            daily_summary.SETTING, 'true' if body.enabled else 'false')
        await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)",
                           'daily_summary_enabled' if body.enabled else 'daily_summary_disabled')
    return {'enabled': body.enabled}


@router.get('/daily-summary/preview')
async def preview(request: Request):
    require_owner(request)
    pool = request.app.state.pool
    target = await ai_engine.destination(pool)
    if not target:
        raise HTTPException(409, 'Verify the main destination before previewing a report.')
    _, peer, thread = target
    day = datetime.now(BDT).date()
    return {'date': day, 'parts': await daily_summary.preview(pool, day, peer, thread)}
