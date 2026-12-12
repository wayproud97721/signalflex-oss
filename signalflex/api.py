import os
import asyncio
import time
from signalflex.runtime import Runtime
from signalflex.watchdog import DatabaseWatchdog
from signalflex.infra_health import InfrastructureSampler
from signalflex import host_health, infra_history
from signalflex.onboarding import Onboarding, router as onboarding_router
from contextlib import asynccontextmanager
import asyncpg
from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from signalflex.overview_metrics import overview_metrics, report_metrics
from signalflex.daily_summary_api import router as daily_summary_router
from datetime import date
from signalflex.auth import authorize, owner_authorize, capabilities, visible_account_ids
from signalflex.team import router as team_router
from signalflex.history import router as history_router
from signalflex.delivery_cleanup import router as delivery_cleanup_router
from signalflex.settings import router as settings_router
from signalflex.bot_control import router as bot_router
from signalflex.edits_api import router as edits_router
from signalflex.delivery_bot_management import router as delivery_bot_management_router
from signalflex.delivery_bot import delivery_bot_configuration,metadata as bot_metadata
from signalflex.ai_api import router as ai_router
from signalflex.ai_connections_api import router as ai_connections_router
from signalflex.ai_engine import run_ai_worker
from signalflex.ai_provider import close_shared_http_client
from signalflex.routing_api import router as routing_router
from signalflex.password_auth import router as password_router, auth_mode as current_auth_mode

@asynccontextmanager
async def lifespan(app):
    app.state.pool = await asyncpg.create_pool(os.environ['DATABASE_URL'], min_size=1, max_size=10, command_timeout=5)
    app.state.runtime = Runtime(app.state.pool)
    app.state.onboarding = Onboarding(app.state.pool)
    app.state.started_at = time.monotonic()
    host_sampler, coolify_monitor, docker_stats = host_health.from_environment()
    app.state.infrastructure = InfrastructureSampler(host=host_sampler, coolify=coolify_monitor, docker=docker_stats)
    app.state.history_recorder = asyncio.create_task(infra_history.record(app.state.pool, app.state.infrastructure.snapshot))
    app.state.watchdog = asyncio.create_task(DatabaseWatchdog(app.state.pool, lambda: app.state.runtime.lock is not None).run())
    # AI work is isolated, but only the runtime owner may recover or process jobs.
    app.state.ai_wake = asyncio.Event()
    app.state.ai_worker = asyncio.create_task(run_ai_worker(app.state.pool, app.state.ai_wake,
        ownership_check=app.state.runtime.verify_ownership))
    app.state.runtime.ai_wake = app.state.ai_wake.set
    try:
        await app.state.runtime.start()
        if app.state.runtime.supervisor or app.state.runtime.status == 'standby':
            app.state.runtime.watcher = asyncio.create_task(app.state.runtime.watch())
        yield
    finally:
        app.state.history_recorder.cancel()
        app.state.watchdog.cancel()
        app.state.ai_worker.cancel()
        await asyncio.gather(app.state.history_recorder, app.state.watchdog, app.state.ai_worker, return_exceptions=True)
        await app.state.onboarding.close()
        await app.state.runtime.close()
        await close_shared_http_client()
        await app.state.pool.close()
        app.state.pool = None

app = FastAPI(title='SignalFlex', docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

@app.exception_handler(404)
async def missing_page(request, exc):
    from fastapi.exception_handlers import http_exception_handler
    from fastapi.responses import HTMLResponse

    path = request.url.path
    if (request.method != 'GET' or 'text/html' not in request.headers.get('accept', '')
            or path in ('/api', '/health') or path.startswith(('/api/', '/health/', '/assets/'))):
        return await http_exception_handler(request, exc)
    return HTMLResponse('''<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Page not found · SignalFlex</title>
<style>
:root{color-scheme:light dark;font:1rem/1.6 system-ui;background:#f1f5f9;color:#0f172a}
main{margin:15vh auto;max-width:28rem;padding:1.5rem}h1{line-height:1.2}
a{display:inline-block;background:#2563eb;color:white;padding:.65rem 1rem;border-radius:.6rem}
@media(prefers-color-scheme:dark){:root{background:#0b1120;color:#f1f5f9}}
</style>
<main><strong>SignalFlex · 404</strong><h1>Page not found</h1>
<p>Check the address or return to the home page to find your workspace.</p>
<a href="/">Go home</a></main></html>''', status_code=404)


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    return JSONResponse({'detail':'Invalid request fields','errors':[
        {'loc':e['loc'],'type':e['type']} for e in exc.errors()]},status_code=422)

def same_origin(origin, request):
    """PUBLIC_ORIGIN when configured, otherwise the host this request was sent to."""
    configured = os.environ.get('PUBLIC_ORIGIN', '').rstrip('/')
    if configured:
        return origin == configured
    from urllib.parse import urlsplit
    return urlsplit(origin).netloc.lower() == request.headers.get('host', '').lower()

@app.middleware('http')
async def secure_responses(request, call_next):
    origin = request.headers.get('origin')
    if request.method not in ('GET','HEAD','OPTIONS') and origin and not same_origin(origin, request):
        return JSONResponse({'detail':'Cross-origin write rejected'},status_code=403)
    runtime=getattr(request.app.state,'runtime',None)
    standby=runtime and runtime.status in ('standby','failed','stopped')
    if standby and request.url.path.startswith('/api/') and (
            request.method not in ('GET','HEAD','OPTIONS') or request.url.path.endswith('/dialogs')):
        return JSONResponse({'detail':'Runtime is waiting for exclusive ownership; retry shortly','runtime':runtime.status},
            status_code=503,headers={'Retry-After':'2','Cache-Control':'no-store'})
    response = await call_next(request)
    if request.url.path.startswith('/api/') or response.status_code >= 400 or request.url.path in ('/', '/index.html') or request.url.path.startswith(SPA_ROUTES):
        response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response

app.include_router(onboarding_router,prefix='/api',dependencies=[Depends(authorize)])
app.include_router(settings_router,prefix='/api',dependencies=[Depends(owner_authorize)])
app.include_router(bot_router,prefix='/api',dependencies=[Depends(owner_authorize)])
app.include_router(daily_summary_router,prefix='/api',dependencies=[Depends(owner_authorize)])
app.include_router(ai_router,prefix='/api',dependencies=[Depends(owner_authorize)])
app.include_router(ai_connections_router,prefix='/api',dependencies=[Depends(owner_authorize)])
app.include_router(team_router,prefix='/api')
app.include_router(password_router,prefix='/api')
app.include_router(history_router,prefix='/api',dependencies=[Depends(owner_authorize)])
app.include_router(delivery_cleanup_router,prefix='/api',dependencies=[Depends(owner_authorize)])
app.include_router(edits_router,prefix='/api',dependencies=[Depends(authorize)])
app.include_router(delivery_bot_management_router,prefix='/api')
app.include_router(routing_router,prefix='/api')
@app.get('/api/session', dependencies=[Depends(authorize)])
async def session(request:Request):
    principal=request.state.principal
    return {'authenticated':True,'principal':principal,'capabilities':capabilities(principal)}

@app.get('/api/auth-mode')
async def auth_mode_info(request:Request):
    mode=current_auth_mode()
    result={'mode':mode}
    if mode=='password':
        pool=getattr(request.app.state,'pool',None)
        owner_ready=bool(pool and await pool.fetchval("SELECT 1 FROM team_users WHERE role='owner' AND password_hash IS NOT NULL"))
        result['owner_setup']=not owner_ready
    return result

@app.get('/api/infrastructure', dependencies=[Depends(authorize)])
async def infrastructure(request: Request):
    if request.state.principal['role'] not in ('owner','manager'):
        raise HTTPException(403,'Infrastructure access requires owner or manager role')
    snapshot = await asyncio.to_thread(request.app.state.infrastructure.snapshot)
    runtime = request.app.state.runtime
    database = {'status':'down','latency_ms':None}
    try:
        started = time.perf_counter()
        await asyncio.wait_for(request.app.state.pool.fetchval('SELECT 1'), 3)
        database = {'status':'up','latency_ms':round((time.perf_counter()-started)*1000,1)}
    except Exception:
        pass
    snapshot['service'] = {'runtime':runtime.status,'worker_ready':runtime.lock is not None and runtime.status in ('running','configuration_ready'),
        'database':database}
    snapshot['overall'] = host_health.overall(snapshot)
    return snapshot

@app.get('/api/infrastructure/history', dependencies=[Depends(authorize)])
async def infrastructure_history(request: Request, range: str = '24h'):
    if request.state.principal['role'] not in ('owner','manager'):
        raise HTTPException(403,'Infrastructure access requires owner or manager role')
    if range not in infra_history.RANGES:
        raise HTTPException(422,'Unsupported range')
    return await infra_history.history(request.app.state.pool, range)

@app.get('/health/live')
async def live():
    return {'status':'alive'}

@app.get('/health/ready')
async def ready(request: Request):
    try:
        await request.app.state.pool.fetchval('SELECT 1 FROM schema_migrations LIMIT 1')
    except Exception:
        return JSONResponse({'status':'not_ready'}, status_code=503)
    status = request.app.state.runtime.status
    return JSONResponse({'status':status,'singleton_owner':request.app.state.runtime.lock is not None,
        'worker_ready':request.app.state.runtime.lock is not None and status in ('running','configuration_ready')},
        status_code=503 if status in ('failed','stopped') else 200)

@app.get('/health/worker')
async def worker_ready(request:Request):
    runtime=request.app.state.runtime
    ready=runtime.lock is not None and runtime.status in ('running','configuration_ready')
    return JSONResponse({'status':runtime.status,'worker_ready':ready},status_code=200 if ready else 503)

@app.get('/api/overview/metrics', dependencies=[Depends(owner_authorize)])
async def owner_metrics(request: Request, period: str | None = None, start: date | None = None, end: date | None = None):
    if period:
        data = await report_metrics(request.app.state.pool, period, start, end)
        return JSONResponse(data, headers={'Cache-Control':'no-store'})
    return JSONResponse(await overview_metrics(request.app.state.pool), headers={'Cache-Control':'no-store'})


@app.get('/api/overview', dependencies=[Depends(authorize)])
async def overview(request: Request):
    pool = request.app.state.pool
    scope=await visible_account_ids(request)
    edit_rows=await pool.fetch('''SELECT j.status,count(*) total FROM metric_edit_jobs j JOIN main_deliveries md ON md.id=j.delivery_id JOIN metric_messages m ON m.id=j.message_id
        WHERE ($1::bigint[] IS NULL OR m.captured_by_account_id=ANY($1)) GROUP BY j.status''',scope)
    media_rows=await pool.fetch('''SELECT d.status,count(*) total FROM main_deliveries d JOIN metric_messages m ON m.id=d.message_id
        WHERE m.has_media AND ($1::bigint[] IS NULL OR m.captured_by_account_id=ANY($1)) GROUP BY d.status''',scope)
    extra={'edit_counts':{r['status']:r['total'] for r in edit_rows},'media_counts':{r['status']:r['total'] for r in media_rows},'activity':[]}
    if scope is not None:
        counts=await pool.fetchrow('''SELECT
            (SELECT count(*) FROM accounts WHERE id=ANY($1::bigint[]) AND enabled) AS enabled_accounts,
            (SELECT count(DISTINCT s.id) FROM sources s JOIN account_sources x ON x.source_id=s.id WHERE x.account_id=ANY($1::bigint[]) AND s.enabled) AS enabled_sources,
            (SELECT count(*) FROM metric_messages WHERE captured_by_account_id=ANY($1::bigint[])) AS messages''',scope)
        states=await pool.fetch('''SELECT d.status,count(*) AS total FROM main_deliveries d JOIN metric_messages m ON m.id=d.message_id
            WHERE m.captured_by_account_id=ANY($1::bigint[]) GROUP BY d.status''',scope)
        return {**dict(counts),**extra,'runtime':'scoped','unresolved_alerts':0,'health':{'accounts':{}},
            'deliveries':{r['status']:r['total'] for r in states},'latency':{'average':None,'p50':None,'p95':None}}
    row = await pool.fetchrow('''SELECT (SELECT count(*) FROM accounts WHERE enabled) AS enabled_accounts,
        (SELECT count(*) FROM sources WHERE enabled) AS enabled_sources,
        (SELECT count(*) FROM metric_messages) AS messages,
        (SELECT count(*) FROM alerts WHERE resolved_at IS NULL) AS unresolved_alerts''')
    states = await pool.fetch('SELECT status,count(*) AS total FROM main_deliveries GROUP BY status')
    metrics = await pool.fetchrow('''SELECT avg(extract(epoch FROM delivered_at-m.posted_at)) AS average,
        percentile_cont(0.5) WITHIN GROUP(ORDER BY extract(epoch FROM delivered_at-m.posted_at)) AS p50,
        percentile_cont(0.95) WITHIN GROUP(ORDER BY extract(epoch FROM delivered_at-m.posted_at)) AS p95
        FROM main_deliveries d JOIN metric_messages m ON m.id=d.message_id WHERE d.status='delivered' AND d.delivered_at>now()-interval '24 hours' ''')
    today = await pool.fetchval("SELECT count(*) FROM metric_messages WHERE captured_at >= date_trunc('day',now() AT TIME ZONE 'Asia/Dhaka') AT TIME ZONE 'Asia/Dhaka'")
    extra['bot']=bot_metadata(await delivery_bot_configuration(pool))
    extra['activity']=[{'actor':r['actor'],'action':r['action'],'created_at':r['created_at'].isoformat()} for r in await pool.fetch('SELECT actor,action,created_at FROM audit_events ORDER BY id DESC LIMIT 15')]
    return JSONResponse({**dict(row),**extra, 'runtime':request.app.state.runtime.status,
        'uptime_seconds':int(time.monotonic()-request.app.state.started_at), 'today_messages':today,
        'latency':{k:float(v) if v is not None else None for k,v in dict(metrics).items()},
        'health':request.app.state.runtime.health(), 'deliveries':{r['status']:r['total'] for r in states}}, headers={'Cache-Control':'no-store'})

from signalflex.management import router as management_router
app.include_router(management_router, prefix='/api', dependencies=[Depends(authorize)])

from pathlib import Path
from fastapi.staticfiles import StaticFiles
static_dir = Path(os.environ.get('DASHBOARD_DIR','/app/dashboard_dist'))
SPA_ROUTES = ('/login', '/signup', '/dashboard')

@app.get('/login', include_in_schema=False)
@app.get('/signup', include_in_schema=False)
@app.get('/dashboard', include_in_schema=False)
@app.get('/dashboard/{rest:path}', include_in_schema=False)
async def spa_route(request: Request, rest: str = ''):
    """Client-side pages share the built index.html."""
    from fastapi.responses import FileResponse
    index = static_dir / 'index.html'
    if not index.is_file():
        raise HTTPException(404, 'Not found')
    return FileResponse(index, headers={'Cache-Control': 'no-store'})

if static_dir.is_dir():
    app.mount('/', StaticFiles(directory=static_dir, html=True), name='dashboard')
