# Testing

Use a fresh virtual environment with Python 3.12, Node.js 22 and a disposable PostgreSQL 17 instance. Install dependencies from the repository root.

```sh
python -m pip install -c constraints-tested.txt -e '.[test]'
npm --prefix dashboard ci --no-audit --no-fund
```

## Isolate the database

Create an empty database called `signalflex_test` and a dedicated test role on a disposable cluster. Supply these variables through the test environment.

| Variable | Scope |
| --- | --- |
| `TEST_DATABASE_URL` | The empty test database. Its name must end in `_test` for exporter verification. |
| `TEST_BACKUP_ADMIN_DSN` | The isolated cluster's administrative database with privileges to create and remove temporary test databases. |

Never provide a development, shared or production database to these tests. Use fresh databases for repeat runs. Remove unrelated runtime credentials from the test environment. PostgreSQL tests can skip if the variables are missing. Check the reported counts.

```sh
python -m pytest -q
python -m scripts.verify_pilotx_export
npm --prefix dashboard test
npm --prefix dashboard run build
```

The exporter check uses mocked HTTP. A build verifies compilation. Neither check proves delivery to an external service.

## Security and CI

Review the [workflow](../.github/workflows/test.yml). Use an isolated runner, read-only repository permissions, test-only credentials and no production secrets. Do not run untrusted pull request code on a privileged machine. Audit lock changes, pinned actions and generated output before distribution.

For local parity use Gitleaks and pip-audit versions matching the workflow. Run the history scan on a complete checkout containing all relevant branches and tags. Keep findings private and redact output.

```sh
gitleaks git --no-banner --redact=100 --log-opts="--all" .
gitleaks dir --no-banner --redact=100 dashboard/dist
python -m pip_audit -r constraints-tested.txt --no-deps --disable-pip --strict
npm --prefix dashboard audit --package-lock-only --include=dev --audit-level=low
```

Review unresolved advisories, incomplete scans, skipped checks and service failures before release. Check screenshots and untracked files separately. Automated scanning cannot establish that every document or image is safe.

## Browser checks

Use synthetic accounts and stubbed integrations. Cover owner, pending, member and denied states, keyboard navigation, mobile and desktop widths and both themes. Exercise a direct source with separate main and extra group filters. Confirm blocking, cancellation, status refresh and reset. Check that AI-only sources have no direct filter.
