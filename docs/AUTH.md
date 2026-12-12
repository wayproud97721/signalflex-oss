# Authentication

## Built-in passwords

Use `AUTH_MODE=password`. The owner registers through `/signup` with the configured email and setup code. Other registrations start pending. Sign-in creates a session, but workspace authorization checks approval and active membership separately. Verify identity before approving a request. See [team access](TEAM_ACCESS.md).

Passwords are hashed using scrypt. The browser receives an HttpOnly session cookie, secure by default. The server stores a hash of the session token. A password change revokes the user's sessions and establishes a replacement session for the current browser.

Set `PUBLIC_ORIGIN` to the exact browser origin for write checks. Use HTTPS and keep the API and dashboard on the same origin.

## Existing Cloudflare Access installations

The optional `cloudflare` mode expects `CF_ACCESS_ISSUER` and `CF_ACCESS_AUD`. The service verifies the signed Access assertion and checks workspace membership. This mode uses invitation-based membership, with a Gmail address required for owner bootstrap in the current implementation. Protect the origin from direct access and test membership rules before changing modes.

Development authentication is for isolated tests only. Never enable it on a shared or publicly reachable installation.

See [account authorization](../signalflex/auth.py) and [password authentication](../signalflex/password_auth.py).
