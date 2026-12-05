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
- M2 (done): background follow-up jobs on a **Postgres-backed queue** (atomic
  conditional-UPDATE claim; chosen over Redis/Celery because the free-tier host has
  no worker dyno — the worker is an in-process thread, race-safe via the claim, and
  the adapter/engine split leaves a broker swap possible). Retry only what provably
  never landed (connect/DNS/429/503); read-timeouts/5xx = outcome unknown →
  `needs_review`, never auto-resent; definitive rejections and exhausted retries →
  dead-letter. Write-ahead intent (attempt recorded before send) so a crash lands in
  `needs_review` via the visibility-timeout sweep, never a silent duplicate.
  Idempotency-Key on create replays the original job. Business-hours gate
  (Mon-Fri 09:00-17:00 recipient-local; IANA or fixed-offset tz) defers without
  burning an attempt. Human resolution endpoint for `needs_review` jobs.
- M3 (done): booking follow-up calls — timezone-aware slots (IANA or fixed-offset tz,
  all instants stored normalized to UTC), availability listing over the Mon-Fri
  09:00-17:00 window, and double-booking prevention at the **database** level
  (Postgres `EXCLUDE USING gist` on `(host, tstzrange)` for booked rows; equivalent
  trigger on SQLite) with the app-level overlap check only as a fast-path 409.
  Reschedule via PATCH with optimistic locking; cancel frees the slot. Each booking
  creates an M2 reminder job (`booking_reminder`, start − `remind_before_minutes`)
  that resyncs on reschedule and is deleted on cancel while still pending.
- M4 (done): outbound webhooks — tenant endpoints subscribed to an event catalog
  (`deal.created`, `deal.stage_changed`, `contact.created`, `booking.created`,
  `booking.cancelled`, or `*`); deliveries are a transactional outbox (rows written
  in the domain transaction) + delivery log in one; HMAC-SHA256 signature header
  `t=...,v1=...` over `timestamp.body` with a receiver-side verifier; M2 retry
  taxonomy (429/503/connect failures retry with backoff, read-timeouts/5xx →
  `needs_review`, 4xx → dead-letter); stable `Idempotency-Key`/delivery-id headers
  for receiver dedupe; admin replay for dead-letter/needs-review deliveries.
  Signing secret returned once at endpoint creation, never serialized afterwards.
- M5 (done, rules-first): lead scoring rubric (itemised points → hot/warm/cold bands,
  near-boundary scores flagged `needs_review`; hot leads auto-create an M2 follow-up
  job) and inbox triage classifier (weighted keywords + structural spam signals →
  category + confidence; below 0.60 confidence goes to human review with a
  reclassify endpoint; confident sales inquiries auto-create an M2 follow-up).
  Both sit behind provider interfaces (`LeadScorer`/`TriageClassifier`) so an LLM
  implementation can replace the rules without call-site changes; no LLM is faked —
  there is no keyless LLM to call honestly in this deployment.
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
