# Pipeline

A multi-tenant CRM backend for small agencies — FastAPI + SQLAlchemy + Postgres
(SQLite locally), built as an interview-grade portfolio project. Spec and rationale:
[`docs/SPEC.md`](docs/SPEC.md).

## Live

- **API:** https://pipeline-crm-9fdy.onrender.com — `/health`, Swagger at `/docs`
- Hosted on Render (Docker web service + Postgres 16). Free-tier caveats: the service
  spins down when idle (first request after idle can take ~30-60s), and the free
  Postgres expires **2027-01-04** — upgrade or renew before then or data is lost.

## Status
- [x] **M1** Auth (register/login/refresh), multi-tenancy + RBAC, contacts, deals
      (optimistic locking), members list/role-change, tests — **deployed** (above)
- [ ] M2 Follow-up jobs (Redis queue, idempotency, dead-letter)
- [ ] M3 Booking (timezone-aware, no double-booking)
- [ ] M4 Signed webhooks with delivery log
- [ ] M5 AI plug-in: lead scoring + inbox triage with human-review threshold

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
