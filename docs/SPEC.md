# Pipeline — Spec (1 page)

**One-liner:** Multi-tenant CRM backend for small agencies (marketing / coaching / clinic
agencies that run many client accounts from one login). Built to be walked through in an
SDE-1 / AI-Engineer interview for 45 minutes — not another tutorial clone.

## Users & tenancy
- **Tenant** = one agency/workspace. Every business row (`contacts`, `deals`) carries
  `tenant_id`; no query may run without it (see `app/deps.py:get_tenant_context`).
- **User** belongs to tenants via **Memberships** with a role: `owner > admin > member`.
- Registering creates tenant + user + owner membership **atomically** (one transaction).

## Milestone 1 (this repo state)
- Auth: register / login / refresh (short-lived access JWT + longer refresh JWT,
  `type` claim separates them) / `GET /auth/me`. Passwords: bcrypt. Tokens: HS256,
  stdlib HMAC implementation in `app/security.py` (no `jose` dep; swap-in point marked).
- Tenant selection: `X-Tenant-ID` header, verified against memberships → 403 if not a
  member. If the user has exactly one membership the header may be omitted.
- Contacts: CRUD, per-tenant unique email, search (name/email/company), pagination.
- Deals: CRUD, pipeline stages (`lead → qualified → proposal → negotiation → won/lost`),
  stage/contact filters, **optimistic locking** (`version` increments; stale write → 409).
- Members: list a tenant's members; owner/admin can change roles (last-owner protection).
- Tests: auth, cross-tenant isolation, contacts, deals. `pytest` green required.

## Later milestones (designed for, not built)
- M2: background follow-up jobs (Redis queue) — retry only what provably never landed
  (connect/DNS/429/5xx-class), dead-letter on exhaustion, idempotency keys, write-ahead
  intent so a crash never double-sends. Business-hours + timezone gate.
- M3: booking follow-up calls — timezone-aware slots, double-booking prevention via a
  DB exclusion/unique constraint, not app-level check-then-insert.
- M4: outbound webhooks — HMAC-signed, delivery log, retry with backoff, replay.
- M5 (AI plug-in): lead scoring rubric + inbox triage classifier with a human-review
  threshold — explainable rules first, LLM only behind the same interface.
- Frontend: minimal pipeline (kanban) view over this API. The backend is the deliverable.

## Non-goals
Email/SMS sending in M1 (adapter interface only), payments, a public signup funnel,
perfect UI. SQLite for local/tests; Postgres in `docker-compose.yml` for real deploys.

## Interview map (why each piece exists)
| Piece | Topics it exercises |
|---|---|
| Tenant isolation everywhere | multi-tenancy, authz, leaking data across tenants |
| Password/token handling | hashing, token expiry/type confusion, refresh rotation |
| Search + pagination | SQL filters, indexes, N+1, stable ordering (`created_at, id`) |
| Optimistic locking on deals | concurrency, lost updates, 409 semantics |
| Jobs/webhooks (M2/M4) | retries, idempotency, at-most-once, dead letters |
| Booking (M3) | timezones, race conditions, DB constraints as the real guard |

## Run it
See `README.md`. Health check: `GET /health`.
