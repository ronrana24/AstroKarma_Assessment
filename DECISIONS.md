# Implementation decisions

## Roles and rate

Kept Django's built-in `User`/auth as-is and added a side `Profile` (role +
`per_minute_rate`) rather than a custom user model — simplest option for an
assignment this size, and DRF's token auth drops straight in.

`per_minute_cost` is **not** set at session creation. It's copied from the
provider's current `per_minute_rate` only when the session transitions to
`in_progress`. That matches the spec's "per-minute cost should be fixed for
the session once it starts" literally: it implies the cost *isn't*
necessarily fixed before start (a provider could still be adjusting their
rate while a session sits in `assigned`/`accepted_by_provider`), and the
5-minute minimum-balance check needs the real rate anyway, which is only
knowable right before start.

## Idempotent recharge callback

A `RechargeTransaction` starts `pending`. `complete_recharge_callback` locks
the row (`select_for_update`) and only credits the wallet + flips it to
`success` if it's still `pending`; any replay of the same callback finds it
already `success` and is a no-op. The `reference` field is also DB-unique,
so two different recharges can never collide on the same idempotency key.

## Per-minute billing: charge one minute at a time, never bulk

`services._charge_elapsed_minutes_locked` recomputes `elapsed_minutes` from
`started_at` on every call and only ever charges
`(session.billed_minutes + 1) .. elapsed_minutes`. Calling `/bill/` twice
with no new time elapsed is naturally a no-op — there's nothing new to
charge — which is what makes "duplicate billing" safe without special-casing
it. `SessionBillingRecord` also carries a `unique(session, minute_number)`
constraint as a hard backstop in case two billing calls ever race each
other concurrently.

## Insufficient balance stops billing one minute at a time, not all-or-nothing

The loop charges minute 1, minute 2, ... and only when it reaches a minute
the wallet can't cover does it stop and auto-complete the session. It does
**not** check "can this session afford all elapsed minutes" up front — a
session that ran 6 minutes on a 5-minute budget still gets billed for the 5
it *could* afford before ending, matching the assignment's example exactly
(wallet right at the minimum, runs one minute over, ends with the wallet at
the floor it could still support).

## A real bug this surfaced, and how it was found

Early version of the insufficient-balance branch returned immediately after
setting `session.status = completed`, saving only
`["status", "ended_by", "end_reason", "ended_at"]` — leaving
`billed_minutes`/`billed_amount` on the session, and the wallet deduction
itself, **unsaved**. The Python object in memory looked right
(`billed_minutes == 5`) but nothing had hit the database: a fresh query
showed `billed_minutes == 0` and the wallet balance unchanged.

This was not caught by inspection — it was caught by writing
`test_balance_runs_out_mid_session_ends_automatically`, running it, and
getting an actual, unambiguous failure (`0 != 5`). It's also why the
end-to-end HTTP pass (`README.md`) re-queries the wallet and session after
each step instead of trusting the response body of the call that changed
them — the response body was exactly what the first, buggy version got
right and the database got wrong.

Fix: persist the wallet and the already-billed minutes *before* marking the
session completed, in the early-exit path as well as the normal one.

## One `in_progress` session per user: two layers, not one

`services.start_session` checks "does this user already have an
`in_progress` session" under `select_for_update()` before starting — but on
SQLite (and in general, without serializable isolation) two concurrent
`start()` calls for two different sessions belonging to the same user could
both pass that check before either commits, since there's no existing
`in_progress` row yet for either to lock against. The actual backstop is a
partial `UniqueConstraint` on `ConsultationSession(user)` where
`status='in_progress'`; `start_session` catches the `IntegrityError` it
would raise and turns it into the same `InvalidTransition` → HTTP 400 a
client sees from an ordinary double-start, instead of a 500.

`test_concurrency.py` tests the constraint directly (bypassing the app-level
check to force the exact race) rather than spinning up real threads against
SQLite — SQLite has no real row-level locking, so a genuine multi-threaded
test here is flaky (`database is locked`) and wouldn't be exercising
anything Postgres-specific that matters for the assignment.

## Simulating elapsed time in tests, instead of sleeping or mocking `timezone.now()`

Tests that need "2 minutes have passed" rewind the session's `started_at`
directly (`ConsultationSession.objects.filter(pk=...).update(started_at=...)`)
rather than calling `time.sleep(120)` or patching `django.utils.timezone.now`.
Billing only ever reads `started_at` and the real current time to compute
elapsed minutes, so moving the one fixed point (`started_at`) into the past
has the identical effect to waiting, is exact to the second, and doesn't
slow the suite down. The same technique was used manually (via
`manage.py shell`) during the end-to-end HTTP pass against the live dev
server, to avoid actually waiting on a wall clock there either.

## What's deliberately not here

- **Real JWT.** DRF's `TokenAuthentication` satisfies "JWT or simple token
  authentication" with far less code, and the assignment explicitly allows
  it.
- **Cancellation flows beyond the constraint allowing them.** The state
  machine *permits* `unassigned/assigned/accepted_by_provider → cancelled`
  (`ConsultationSession.ALLOWED_TRANSITIONS`) since the spec says
  cancellation paths "may be implemented where appropriate," but no
  `/cancel/` endpoint is wired up — it wasn't in the required transitions
  list and the six required test scenarios don't exercise it. Easy to add a
  thin view over `services.cancel_session` if it turns out to be needed.
- **Partial-minute billing.** Only full elapsed minutes are ever charged;
  a session ended mid-minute doesn't bill that partial minute. The spec's
  own example (3 full minutes → exactly 3× cost) is consistent with this
  and never asks for proration.
