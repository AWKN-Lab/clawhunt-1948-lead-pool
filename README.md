# clawhunt-1948-lead-pool

ClawHunt #1948 (S6-ACAD-023) sample repository: non-member academy
signup writes into the recruitment lead pool.

Consumer `academy_lead_sync` listens to `academy.enrollment.created`
and `academy.application.submitted`. When `member_flag` is false it
calls the lead API `POST /api/internal/leads` to create or merge a
lead: `source=academy`, `source_detail` carries the course number,
term id and course category; industry direction comes from the course
track tags; the demand field reads `参加学院课程：{course_name}`.
A second signup with the same phone digest never creates a second
lead: it only appends one follow-up record (interaction type 活动).
On success the enrollment or application record is backfilled with
`lead_id`, including the existing-lead branch: a second signup that
only adds a follow-up also backfills the new record's `lead_id`. A
backfill failure is recorded as one `lead_backfill_failed` ops alert
and never loses the lead. Every event carries an idempotency key
(event type plus event id): a repeated delivery is ignored, one store
lock serializes concurrent signups with the same digest so only one
lead is created, and before each retry the consumer asks the CRM for
the digest, so a lead the CRM already accepted but whose response was
lost is recovered, never created twice -- including after the last
attempt, and a redelivery after a dead letter recovers the same way;
a lead that predates the run is never mistaken for this run's create.
The create payload carries the event idempotency key and the CRM
records it on the lead, so recovery only ever trusts a lead created
by the event being handled: a historical closed lead for the same
digest is never revived as the current event's outcome. A dead letter
releases the
claim so the same event can be redelivered. `member_flag` is strictly
boolean: a missing or non-boolean flag raises and the event is not
processed, and a member event is skipped before any phone digest is
computed, so it needs no phone and no HMAC key. The record id is
chosen by event type, so an enrollment event backfills only the
enrollment record and an application event only the application
record. Phones are strictly validated (mainland 11-digit mobile,
optional +86, single spaces or dashes) and digested with HMAC-SHA256
(key only from `LEAD_PHONE_HMAC_KEY`); dead letters keep only the
event id, the event type, the phone digest, the attempt count and a
fixed error code (`lead_create_failed`), never the raw phone, the raw
event or exception text; backfill alerts store only the fixed code
`backfill_failed`. On failure the call is retried up to 5 times with
exponential backoff (1s, 2s, 4s, 8s); after 5 consecutive failures
the message goes to the dead-letter queue and one record appears in
the ops-backend alert list. Only the phone digest is sent to the lead
API for matching.

## Run

```bash
bash setup.sh   # pytest + mutation self-proof + dead-letter guard + MANIFEST
```

Expected output ends with `SELFTEST: PASS`.

Individual steps:

```bash
python3 -m pytest -q tests/            # 84 tests
python3 scripts/mutation_check.py      # MUTATION CHECK: PASS 9/9
python3 scripts/check_deadletter.py    # DEADLETTER CHECK: PASS 8/8
python3 scripts/generate_samples.py   # regenerate data/sample_outputs/
```

## Layout

- `src/lead_pool.py` — consumer: event handling, payload, retry, backfill
- `src/guard.py` — load-bearing guards (strict boolean member check,
  dedup, retry cap, backoff, dead-letter, alert, strict phone
  validation, HMAC-SHA256 digest, event idempotency key)
- `src/store.py` — in-memory lead / follow-up / dead-letter / alert
  store, plus the idempotency claim table and the store lock
- `src/mock_lead_api.py` — mock of `POST /api/internal/leads` with a
  configurable failure count, a call counter and a CRM-side
  `find_by_digest` lookup for lost-response recovery
- `tests/test_lead_pool.py` — 84 tests, including the 3 AC tests
  (`test_ac1_*`, `test_ac2_*`, `test_ac3_*`), boundary tests and the
  M1–M4 rework tests (`test_m1_*`, `test_m2_*`, `test_m3_*`,
  `test_m4_*`) plus the M13–M15 rework tests (`test_m13_*`,
  `test_m14_*`, `test_m15_*`) and the M20 rework tests (`test_m20_*`)
- `tests/conftest.py` — fictional fixtures and a one-call test runner
- `scripts/mutation_check.py` — mutation self-proof, 9 mutations
- `scripts/check_deadletter.py` — retry / dead-letter boundary guard
- `scripts/generate_samples.py` — regenerates `data/sample_outputs/`
- `data/fixtures.json` — 6 fictional enrollments/applications
- `data/sample_outputs/` — 5 scenario run outputs (JSON)
- `data/fictional_samples.md` — what the test data is
- `evidence/` — original run logs for pytest, mutation check,
  dead-letter check and setup.sh

## Production handover points

- Replace `src/mock_lead_api.py` with the real S2-CRM endpoint
  `POST /api/internal/leads`. The consumer only depends on a
  `create_lead(payload)` call that returns `{"lead_id": ...}` or
  raises on failure; keep that interface.
- Replace the in-memory `LeadStore` with the real lead, follow-up,
  dead-letter and alert tables. The dedup lookup must stay keyed by
  phone digest, and the "open lead" check must exclude closed leads.
- The dead-letter queue and the ops-backend alert list are the real
  ones in production; this sample records both in memory so the
  behaviour is observable in tests.
- Member determination stays on `member_flag` from the event, and the
  flag must be a real boolean. If the membership source changes,
  change `guard.is_member` only.
- The phone digest is HMAC-SHA256 with the key read only from the
  `LEAD_PHONE_HMAC_KEY` environment variable. Production must supply
  the key from its secrets manager (never committed, never in code,
  rotated on the secrets manager's schedule); a missing key fails
  loudly at digest time instead of silently falling back to a bare
  hash. The sample and tests use a test-only key set in
  `tests/conftest.py`.
- Idempotency keys are event type plus event id; production must keep
  the processed-event table durable (not in memory) with a retention
  window agreed with the core team, and must keep the CRM-side
  `find_by_digest` lookup, bound to the event idempotency key, so a
  lost response is recovered and a historical lead is never revived. Recovery
  here covers a response lost inside one handling; a crash between a
  CRM success and the local save across restarts needs a CRM lookup
  keyed by event id, not only by digest.
- Backfill failures raise one `lead_backfill_failed` ops alert; the
  lead itself is kept. Production must wire that alert to the same
  ops-backend alert list as the dead-letter alert.
- The dead-letter queue stores only the event id, the event type,
  the phone digest, the attempt count and a fixed error code
  (`lead_create_failed`). Replay fetches the original event from the
  event source by event id; the raw phone is never written to a dead
  letter, a log or an alert, and no exception text is either.
- Backoff sleeps are injectable (`sleep` argument); production passes
  `time.sleep`. The schedule is 1s, 2s, 4s, 8s between the 5 attempts.
- Only the phone digest is transmitted for matching. The plain number
  is kept by the lead object under CRM encryption rules; this sample
  never stores or logs a plain phone number beyond the fictional
  fixtures.

## Test evidence

- pytest: 84 passed (see `evidence/pytest-20261129.log`)
- mutation self-proof: `MUTATION CHECK: PASS 9/9`
  (see `evidence/mutation-check-20261129.log`)
- dead-letter guard: `DEADLETTER CHECK: PASS 8/8`
  (see `evidence/deadletter-check-20261129.log`)
- one-command rerun: `SELFTEST: PASS`
  (see `evidence/setup-20261129.log`)

All data is fictional. No real personal data, no real company data,
no client names.
