# Pipeline

A multi-tenant CRM backend for small agencies — FastAPI + SQLAlchemy + Postgres
(SQLite locally), built as an interview-grade portfolio project. Spec and rationale:
[`docs/SPEC.md`](docs/SPEC.md).

## Live

- **API:** https://pipeline-crm-9fdy.onrender.com — `/health`, Swagger at `/docs`
- Hosted on Render (Docker web service + Postgres 16). Free-tier caveats: the service
  spins down when idle (first request after idle can take ~30-60s), and the free
  Postgres expires **2027-01-04** — upgrade or renew before then or data is lost.
- Push-triggered auto-deploy via the Render GitHub App (installed on this repo;
  verified with the M3 push).

## Status
- [x] **M1** Auth (register/login/refresh), multi-tenancy + RBAC, contacts, deals
      (optimistic locking), members list/role-change, tests — **deployed** (above)
- [x] **M2** Follow-up jobs (Postgres-backed queue: idempotency, retry taxonomy,
      dead-letter, business-hours gate, needs-review resolution)
- [x] **M3** Booking (timezone-aware slots, DB-level double-booking guard,
      availability, M2 reminder jobs)
- [x] **M4** Signed webhooks with delivery log (outbox, HMAC, retry/replay)
- [x] **M5** AI plug-in: explainable lead scoring + inbox triage (human-review thresholds)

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

## Bookings (M3)

Hosts are tenant members; times are sent with offsets (or `Z`) and stored in UTC —
`timezone` records the host's display zone. Double-booking is prevented **by the
database**, not by check-then-insert in the app: Postgres gets an
`EXCLUDE USING gist (host_user_id WITH =, tstzrange(start_at, end_at, '[)') WITH &&)
WHERE status='booked'` constraint (installed by `install_booking_guards` in
`app/db.py` at startup — same dev-convenience slot as `create_all`), SQLite gets an
equivalent trigger. The router's overlap pre-check is only a fast path for a
friendly 409; a lost race surfaces as `IntegrityError` → 409.

```bash
curl -s -X POST localhost:8000/bookings -H "Authorization: Bearer <t>" -H "X-Tenant-ID: <tenant>" \
  -H 'Content-Type: application/json' \
  -d '{"title":"Discovery call","host_user_id":"<member_id>","start_at":"2026-12-07T09:00:00Z","end_at":"2026-12-07T09:30:00Z","timezone":"Asia/Kolkata"}'
curl -s "localhost:8000/bookings/availability?host_user_id=<member_id>&date=2026-12-07&timezone=Asia/Kolkata" \
  -H "Authorization: Bearer <t>" -H "X-Tenant-ID: <tenant>"
```

Creating a booking also creates an M2 reminder job (`booking_reminder`, 30 min
before by default) that resyncs on reschedule and is deleted on cancel.

## Webhooks (M4)

Register an endpoint (admin), subscribe it to events, and Pipeline POSTs signed
JSON deliveries. Delivery rows are written in the **same transaction** as the
domain change (transactional outbox), then sent by the worker (or
`POST /webhooks/deliveries/run-due`) with the M2 retry taxonomy. Every attempt's
outcome is logged on the delivery row (`status`, `attempts`, `response_code`,
`last_error`); dead-letter/needs-review deliveries can be replayed by an admin.

Headers on every delivery: `X-Pipeline-Signature: t=<ts>,v1=<hmac>`,
`X-Pipeline-Event-Type`, `X-Pipeline-Delivery-Id`, and `Idempotency-Key`
(= delivery id, stable across retries — dedupe on it). The signing secret is
returned **once** at endpoint creation.

Receiver verification (Python):

```python
import hashlib, hmac, time

def valid(secret: str, body: bytes, header: str, tolerance: int = 300) -> bool:
    parts = dict(p.strip().split("=", 1) for p in header.split(","))
    ts = int(parts["t"])
    if abs(time.time() - ts) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts["v1"])
```

## Lead scoring + inbox triage (M5)

Rules-first, fully explainable (every point/keyword is stored on the row):

- **Lead scoring** — `POST /lead-scores {contact_id}` runs the rubric (corporate
  email, company, phone, budget/urgency/intent keywords in notes, deal history/value)
  → 0-100 → `hot`/`warm`/`cold`, with itemised `reasons` + raw `signals`. Scores
  within 5 points of a band boundary are flagged `needs_review` for a human
  sign-off (`POST /lead-scores/{id}/review`). **Hot** leads automatically create an
  M2 follow-up job.
- **Inbox triage** — `POST /inbox/messages` classifies into
  `sales_inquiry`/`support`/`billing`/`spam`/`other` with a confidence score.
  Below **0.60** confidence the message goes to human review instead of being
  auto-sorted (`POST /inbox/messages/{id}/review` can reclassify). Confident
  sales inquiries auto-create an M2 follow-up job.

Both sit behind provider interfaces (`LeadScorer` / `TriageClassifier` in
`app/scoring.py` / `app/triage.py`) — an LLM implementation can replace the rules
without touching call sites.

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
