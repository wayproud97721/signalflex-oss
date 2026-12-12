import asyncio
from types import SimpleNamespace
from starlette.requests import Request
from starlette.responses import Response
from signalflex.api import secure_responses


def test_shell_and_missing_assets_are_not_cached_during_rollout():
    async def run():
        for path,status in [('/',200),('/index.html',200),('/assets/new.js',404),('/api/routing',200)]:
            request=Request({'type':'http','method':'GET','path':path,'headers':[],
                'app':SimpleNamespace(state=SimpleNamespace(runtime=None))})
            async def respond(_): return Response(status_code=status)
            response=await secure_responses(request,respond)
            assert response.headers['cache-control']=='no-store'
        request=Request({'type':'http','method':'GET','path':'/assets/existing.js','headers':[],
            'app':SimpleNamespace(state=SimpleNamespace(runtime=None))})
        async def asset(_): return Response(headers={'Cache-Control':'public,max-age=31536000'})
        assert (await secure_responses(request,asset)).headers['cache-control']=='public,max-age=31536000'
    asyncio.run(run())


def test_missing_browser_page_has_home_link_but_api_and_assets_stay_json():
    from fastapi.testclient import TestClient
    from signalflex.api import app

    client = TestClient(app, headers={"Accept": "text/html"})
    page = client.get("/overview")
    assert page.status_code == 404
    assert page.headers["cache-control"] == "no-store"
    assert "Page not found" in page.text and 'href="/"' in page.text
    for path in ("/api", "/api/missing", "/assets/missing.js", "/health/missing"):
        response = client.get(path)
        assert response.status_code == 404
        assert response.json()["detail"]
    assert client.get("/overview", headers={"Accept": "application/json"}).json()["detail"]
