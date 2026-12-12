# API reference

SignalFlex serves JSON under `/api` on the same origin as the dashboard. This is the application API. The interactive schema and Swagger pages are disabled. See the [router registration](../signalflex/api.py) for access dependencies.

## Authentication and scope

Use `Content-Type: application/json` for JSON bodies. Browser clients send the session cookie automatically on same-origin requests. Do not put credentials in URLs. The service checks the browser origin on writes. Access installations use an upstream signed identity instead. See [authentication](AUTH.md).

| Method and path | Purpose |
| --- | --- |
| `GET /api/auth-mode` | Read sign-in mode and, in password mode, whether owner setup is pending. |
| `POST /api/auth/signup` | Register with `email`, `phone` in international format, `password`, `confirm_password` and optional `display_name`. Owner registration also requires `setup_code`. Returns 201 and the approval state. |
| `POST /api/auth/login` | Send `email` and `password` to start a password session. |
| `GET /api/auth/me` | Read the current password user's principal, including approval status. |
| `GET /api/session` | Read the authorized workspace principal and capabilities. Pending users cannot access this endpoint. |
| `POST /api/auth/logout` | End the application session. |
| `POST /api/auth/password` | Change a password using `current_password`, `new_password` and `confirm_password`. |

## Workspace

| Method and path | Result or action |
| --- | --- |
| `GET /api/overview` | Delivery counts, runtime indicators and latency summary. |
| `GET /api/accounts`, `GET /api/sources`, `GET /api/mappings` | Visible collector accounts, sources and their assignments. |
| `GET /api/history` | Delivery metadata ordered by descending message ID. |
| `GET /api/deliveries`, `GET /api/edits` | Delivery and revision queues. |
| `GET /api/recovery`, `GET /api/recovery/events` | Source checkpoints and recovery activity. |
| `GET /api/alerts`, `GET /api/archive` | Accessible incidents and archived records. |
| `GET /api/team` | Team information subject to role checks. |

For history, filter by `source`, `account`, `destination`, `status`, `edit_status`, `media` or `media_kind`. Use timezone-aware timestamps for `posted_from` (inclusive) and `posted_before` (exclusive). Results include ties at the 100-row boundary. Pass the smallest returned message ID as `before` to request older results.

```http
GET /api/history?status=delivered&media_kind=photo
```

## Owner routing

`GET /api/routing` returns bot metadata, routes, accounts, sources and `media_policies`. For `PUT /api/routing/destinations` supply an account ID, destination peer ID, optional topic, display label, enabled state, source selection and default content mode. Verification requires membership and bot permissions. Disable an extra destination with `POST /api/routing/destinations/{route_id}/disable` before using `DELETE /api/routing/destinations/{route_id}`.

Use `PUT /api/routing/media-policy` to set one direct source's filter. The following synthetic example allows only text, captions and images for source 1 in the main group.

```json
{"source_id": 1, "route_id": null, "allowed": ["text", "photo"]}
```

For an extra group use its route ID. Allowed keys are `text`, `photo`, `gif`, `sticker`, `video`, `document`, `audio`, `poll` and `other`. An empty array blocks all copies for this pair. A null `allowed` restores the destination default. A successful request returns the saved selection. Restricted sources cannot use direct policies. See [route validation](../signalflex/routing_api.py).

## AI and operational actions

Owners can inspect `GET /api/ai/settings`, `GET /api/ai/connections`, `GET /api/ai/sources`, `GET /api/ai/jobs` and `GET /api/ai/calls`. Calls and job details can contain sensitive data. A connection test can contact an external provider and incur charges.

Approvals, retries, reconciliation, deletion and bot tests can have external effects. Review the handlers for [delivery](../signalflex/management.py), [AI](../signalflex/ai_api.py) and [team access](../signalflex/team.py) before automating writes. Never blindly retry a request with an uncertain result.

## Errors and health

Expect `401` for missing authentication, `403` for denied access, `409` for conflicting state, `422` for invalid fields, `429` for rate limits and `503` during ownership changes. Honor `Retry-After` when provided. See [health probes](DEPLOYMENT_GUIDE.md).
