# Installation

## Compose

Use Docker with Compose v2 on a trusted machine. The following commands assume a POSIX shell and a fresh checkout. Never overwrite an existing environment file.

```sh
git clone https://github.com/wayproud97721/signalflex-oss.git
cd signalflex-oss
umask 077
cp .env.example .env
```

Fill the required values in [configuration](CONFIGURATION.md). Compose builds the dashboard and Python application. Its database service initializes a named PostgreSQL volume on first start. The application runs migrations before starting Uvicorn.

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose exec -T app python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8000/health/ready', timeout=5).status)"
```

Wait for the services to become healthy before the readiness check. Use `config --quiet` to avoid printing interpolated secrets.

## Reach the application

Use a trusted HTTPS reverse proxy on the same network with upstream `http://app:8000`. For a proxy running on the host, put this in an untracked local `compose.override.yaml` before starting the stack.

```yaml
services:
  app:
    ports:
      - "127.0.0.1:8000:8000"
```

Compose loads the override automatically. Use `http://127.0.0.1:8000` as the host proxy upstream. Set `PUBLIC_ORIGIN` to the browser-facing HTTPS origin. Keep PostgreSQL private. Confirm the route to `/health/ready` through the proxy before [creating the workspace](GETTING_STARTED.md).

For a local smoke check, the loopback binding also lets you inspect the landing page and health endpoints. Use HTTPS for sign-in because session cookies are secure by default.

## Run from source

Use Python 3.12, Node.js 22 and a separate PostgreSQL 17 database. In a fresh virtual environment install the dependencies and build the client.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -c constraints-tested.txt -e '.[test]'
npm --prefix dashboard ci
npm --prefix dashboard run build
```

Supply the required runtime variables through a private environment manager, including `DATABASE_URL` for this database. The Python process reads environment variables directly. Run these commands from the repository root.

```sh
export DASHBOARD_DIR="$PWD/dashboard/dist"
python -m signalflex.migrate
python -m uvicorn signalflex.api:app --host 127.0.0.1 --port 8000
```

For UI development, `npm --prefix dashboard run dev` starts Vite with a local `/api` proxy. Match `PUBLIC_ORIGIN` to the browser origin and use synthetic data. See [testing](TESTING.md).
