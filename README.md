# Django Wallet-Based Per-Minute Session Billing

A small backend for a paid 1:1 consultation session: a prepaid wallet, a mock
recharge flow, a session state machine, and per-minute billing that stops the
moment the wallet can't cover the next minute.

**Stack:** Django 5.2 + Django REST Framework, SQLite (for local dev/tests —
swapping `DATABASES` for PostgreSQL is a config-only change, nothing in the
app assumes SQLite).

## Setup

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS/Linux
source .venv/bin/activate

pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

The API is served under `http://127.0.0.1:8000/api/`. Django admin is at
`/admin/` (create a superuser with `python manage.py createsuperuser` if you
want to browse the data there).

## Running the tests

```bash
python manage.py test billing -v 2
```

19 tests, all passing — see [Tests](#tests) below for what each one covers.

## Authentication & roles

Simple DRF token authentication. Register a user, get a token back, send it
as `Authorization: Token <token>` on every other request.

```
POST /api/auth/register/   {"username": "...", "password": "...", "role": "USER" | "PROVIDER", "per_minute_rate": "50.00"}
POST /api/auth/token/      {"username": "...", "password": "..."}   -> {"token": "..."}
```

`role` distinguishes the two kinds of account the assignment asks for.
`per_minute_rate` only matters for `PROVIDER` accounts — it's what gets
copied onto a session's `per_minute_cost` the moment that session starts.

## API reference

| Method & path                          | Who                  | What it does |
|-----------------------------------------|----------------------|---------------|
| `GET  /api/wallet/`                      | the user              | current balance |
| `POST /api/wallet/recharge/`             | the user              | start a mock recharge, body `{"amount": "500.00"}` → returns a `reference` |
| `POST /api/wallet/recharge/callback/`    | unauthenticated       | mock payment-gateway webhook, body `{"reference": "...", "status": "success"\|"failed"}` |
| `POST /api/sessions/`                    | the user              | create a session, optional `{"provider_id": N}` |
| `GET  /api/sessions/`                    | the user/provider     | list your own sessions |
| `GET  /api/sessions/{id}/`               | a participant         | session detail |
| `POST /api/sessions/{id}/assign/`        | the session's user    | `{"provider_id": N}` |
| `POST /api/sessions/{id}/accept/`        | the assigned provider | accept the session |
| `POST /api/sessions/{id}/start/`         | the session's user    | start it (checks the 5-minute minimum balance) |
| `POST /api/sessions/{id}/bill/`          | a participant         | run a billing pass for whatever full minutes have elapsed |
| `POST /api/sessions/{id}/end/`           | user or provider      | end the session (`ended_by` is whichever one called it) |

Any illegal move (e.g. `end` before `start`, `accept` twice) returns
**HTTP 400** with `{"detail": "..."}`. Acting on someone else's session
returns 403 or 404 depending on whether you can even see it exists.

## Session state machine

```
unassigned → assigned → accepted_by_provider → in_progress → completed
     │            │               │
     └────────────┴───────────────┴──────────→ cancelled
```

- **unassigned → assigned**: `POST /sessions/` with no `provider_id` creates
  it unassigned; `POST /sessions/{id}/assign/` (or creating it *with* a
  `provider_id` in the first place) moves it to `assigned`.
- **assigned → accepted_by_provider**: only the named provider can accept.
- **accepted_by_provider → in_progress**: only the session's user can start
  it. This is where `per_minute_cost` is fixed (copied from the provider's
  current rate) and where the 5-minutes-of-balance check happens.
- **in_progress → completed**: by the user, by the provider, or
  automatically by the system when the wallet can't cover the next minute
  (`ended_by="system"`, `end_reason="Insufficient Balance"`).
- Every transition not drawn above is rejected with HTTP 400.
- A user can have at most one `in_progress` session at a time — enforced
  both in the view logic and by a database constraint (see
  [DECISIONS.md](DECISIONS.md)).

## ER diagram

```
User (Django auth) 1───1 Profile            { role: USER|PROVIDER, per_minute_rate }
User               1───1 Wallet             { balance }
User               1───* RechargeTransaction{ amount, reference (unique), status }
User (as user)     1───* ConsultationSession
User (as provider) 1───* ConsultationSession{ status, per_minute_cost, started_at,
                                               ended_at, billed_minutes, billed_amount,
                                               ended_by, end_reason }
ConsultationSession 1───* SessionBillingRecord{ minute_number, amount }
                                               unique (session, minute_number)
```

## Tests

`billing/tests/` — one file per concern, all required scenarios covered plus
a few edges:

- **`test_wallet.py`** — recharge → callback credits the wallet;
  **the same successful callback replayed 3×** still credits it exactly
  once; a failed callback credits nothing; a callback for an unknown
  reference is a 400.
- **`test_session_state.py`** — the full legal transition path end to end;
  creating a session with a provider already attached; **ending a session
  before it has started is a 400**; starting before being accepted is a 400;
  accepting twice is a 400; only the assigned provider can accept; a user
  can't have two sessions `in_progress` at once.
- **`test_billing.py`** — **a user under the 5-minute minimum can't start a
  session**; the full happy path (recharge → create → accept → start → bill
  2 minutes → end) debits the wallet by exactly `2 × rate`; a session whose
  wallet **runs out mid-session auto-completes**, never goes negative, and
  records `ended_by="system"` / `end_reason="Insufficient Balance"`; **billing
  the same minute twice doesn't double-charge**; billing a session that
  isn't in progress is a 400.
- **`test_concurrency.py`** — the `one_in_progress_session_per_user`
  database constraint actually rejects a second `in_progress` row, and
  `services.start_session` turns that DB conflict into the same ordinary
  400 a ordinary double-start would get, rather than a 500.

Time-dependent tests (billing, balance running out) rewind a session's
`started_at` directly rather than sleeping for real minutes — see
[DECISIONS.md](DECISIONS.md) for why that's a legitimate substitute for
mocking the clock here.

End-to-end note: beyond `manage.py test`, every scenario above — register →
recharge → duplicate callback → create → accept → start → bill → duplicate
bill → user-ends → provider-ends → insufficient-balance-at-start →
balance-runs-out-mid-session → the 403/404 permission rejections (wrong
provider accepting, a non-participant viewing/billing/ending someone else's
session) → one-in-progress-session-per-user rejection — was also run
against a live `runserver` instance over real HTTP with `curl`, not just the
Django test client. The one thing *not* re-verified over live HTTP is the
true concurrent race on the `one_in_progress_session_per_user` constraint
(see `test_concurrency.py` and DECISIONS.md for why a real multi-threaded
version of that test isn't meaningful against SQLite); it's covered by
sequential HTTP calls and by the DB-constraint test instead.

## AI tool disclosure

Built with Claude (Claude Code). It was used to help design the models,
service-layer business logic, and views; write the test suite; and run the
end-to-end `curl` verification against the live server. All code was
reviewed, run, and the resulting bug (see "wallet balance not persisted on
auto-end" in [DECISIONS.md](DECISIONS.md)) was found and fixed by actually
executing the tests — not accepted on inspection alone.

## Out of scope (per the assignment)

Real payment gateway integration, real-time chat/WebRTC, a frontend, an
admin UI beyond Django's built-in one, production-grade background workers,
multi-currency support.
