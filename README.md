# Pipeline

A multi-tenant CRM backend for small agencies — FastAPI + SQLAlchemy + Postgres
(SQLite locally), built as an interview-grade portfolio project. Spec and rationale:
[`docs/SPEC.md`](docs/SPEC.md).

## Live

- **API:** https://pipeline-crm-9fdy.onrender.com — `/health`, Swagger at `/docs`
- Hosted on Render (Docker web service + Postgres 16). Free-tier caveats: the service
  spins down when idle (first request after idle can take ~30-60s), and the free
  Postgres expires **2027-01-04** — upgrade or renew before then or data is lost.
- Push-triggered auto-deploy is not wired up yet (`autoDeploy: yes`, but the Render
  GitHub App isn't installed on this repo, so pushes don't fire deploys) — deploys
  are triggered via the Render API for now.

## Status
- [x] **M1** Auth (register/login/refresh), multi-tenancy + RBAC, contacts, deals
      (optimistic locking), members list/role-change, tests — **deployed** (above)
- [x] **M2** Follow-up jobs (Postgres-backed queue: idempotency, retry taxonomy,
      dead-letter, business-hours gate, needs-review resolution)
- [ ] M3 Booking (timezone-aware, no double-booking)
- [ ] M4 Signed webhooks with delivery log
- [ ] M5 AI plug-in: lead scoring + inbox triage with human-review threshold

## Follow-up jobs (M2)

Jobs live in Postgres (`follow_up_jobs`); an in-process worker thread claims them
with an atomic `pending -> sending` update, records write-ahead intent **before**
sending, then classifies the outcome:

- **sent** — delivered
- **pending (retry)** — provably never landed (connect refused/DNS/connect timeout,
  HTTP 429/503): exponential backoff with full jitter, up to `max_attempts`
- **needs_review** — outcome unknown (read timeout, HTTP 5xx, worker crash after
  intent): never auto-resent; a human resolves via `POST /follow-ups/{id}/resolve`
- **dead_letter** — attempts exhausted or definitively rejected (4xx/invalid URL)

Business-hours gate: jobs only send Mon-Fri 09:00-17:00 in the recipient's timezone
(IANA name or fixed offset like `+05:30`); outside hours they defer (`defer_count`)
without burning an attempt.

```bash
# create (replay-safe with Idempotency-Key)
curl -s -X POST localhost:8000/follow-ups -H "Authorization: Bearer <t>" -H "X-Tenant-ID: <tenant>" \
  -H "Idempotency-Key: lead-42-welcome" -H 'Content-Type: application/json' \
  -d '{"template_key":"welcome","recipient":"lead@example.com","recipient_timezone":"Asia/Kolkata"}'
# process due jobs now (worker also polls when JOBS_ENABLED=true, as in the Docker image)
curl -s -X POST localhost:8000/follow-ups/run-due -H "Authorization: Bearer <t>" -H "X-Tenant-ID: <tenant>" -H 'Content-Type: application/json' -d '{}'
```

## Quick start (local, no Docker needed)

```powershell
cd C:\Users\rishi\portfolio\pipeline-crm
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload   # docs at http://127.0.0.1:8000/docs, health at /health
```

SQLite is the default (`DATABASE_URL` unset → `sqlite:///./pipeline.db`, tables are
created on startup for dev). For Postgres: `docker compose up -d db` and set
`DATABASE_URL=postgresql+psycopg://pipeline:pipeline@localhost:5432/pipeline`.

> Production note (interview talking point): schema creation on startup is a dev
> convenience only — before real deploys, replace it with Alembic migrations and a
> single migration head checked in CI.

## Try it (curl)

```bash
# register -> creates tenant + owner user, returns {user, tenant, tokens}
curl -s -X POST localhost:8000/auth/register -H 'Content-Type: application/json' \
  -d '{"name":"Rishini","email":"a@example.com","password":"supersecret1","tenant_name":"Acme Agency"}'

# use the access_token; send X-Tenant-ID (the tenant_id returned above) on tenant routes
curl -s localhost:8000/auth/me -H "Authorization: Bearer <access_token>"
curl -s -X POST localhost:8000/contacts -H "Authorization: Bearer <access_token>" \
  -H "X-Tenant-ID: <tenant_id>" -H 'Content-Type: application/json' \
  -d '{"name":"Priya","email":"priya@example.com","company":"Studio North"}'
curl -s "localhost:8000/deals?stage=lead" -H "Authorization: Bearer <access_token>" -H "X-Tenant-ID: <tenant_id>"
```

## Tests

```powershell
pip install -r requirements-dev.txt
pytest            # auth, tenant isolation, contacts, deals — fresh in-memory SQLite per test
```

## Layout

```
app/
  config.py    settings (env-driven, dev defaults)
  db.py        engine/session/Base
  models.py    Tenant, User, Membership(role), Contact, Deal(+version)
  security.py  bcrypt hashing + HS256 JWT (stdlib HMAC)
  deps.py      current user, tenant context (X-Tenant-ID + membership check), RBAC
  schemas.py   request/response models, pagination envelope
  routers/     auth.py, contacts.py, deals.py, members.py
  main.py      app factory, /health
tests/         conftest + test_auth / test_tenancy / test_contacts / test_deals
docs/SPEC.md   the 1-page spec + interview map
```

## Design decisions worth defending in an interview
See `docs/SPEC.md` — tenant isolation as the default query shape, refresh/access token
separation, optimistic locking instead of last-write-wins on deals, and (M2+) at-most-once
delivery with write-ahead intent for follow-ups.
