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
`lead_id`. On failure the call is retried up to 5 times with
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
python3 -m pytest -q tests/            # 33 tests
python3 scripts/mutation_check.py      # MUTATION CHECK: PASS 8/8
python3 scripts/check_deadletter.py    # DEADLETTER CHECK: PASS 5/5
python3 scripts/generate_samples.py   # regenerate data/sample_outputs/
```

## Layout

- `src/lead_pool.py` — consumer: event handling, payload, retry, backfill
- `src/guard.py` — load-bearing guards (member check, dedup, retry cap,
  backoff, dead-letter, alert, phone validation)
- `src/store.py` — in-memory lead / follow-up / dead-letter / alert store
- `src/mock_lead_api.py` — mock of `POST /api/internal/leads` with a
  configurable failure count and a call counter
- `tests/test_lead_pool.py` — 33 tests, including the 3 AC tests
  (`test_ac1_*`, `test_ac2_*`, `test_ac3_*`) and boundary tests
- `tests/conftest.py` — fictional fixtures and a one-call test runner
- `scripts/mutation_check.py` — mutation self-proof, 8 mutations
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
- Member determination stays on `member_flag` from the event. If the
  membership source changes, change `guard.is_member` only.
- Backoff sleeps are injectable (`sleep` argument); production passes
  `time.sleep`. The schedule is 1s, 2s, 4s, 8s between the 5 attempts.
- Only the phone digest is transmitted for matching. The plain number
  is kept by the lead object under CRM encryption rules; this sample
  never stores or logs a plain phone number beyond the fictional
  fixtures.

## Test evidence

- pytest: 33 passed (see `evidence/pytest-20261129.log`)
- mutation self-proof: `MUTATION CHECK: PASS 8/8`
  (see `evidence/mutation-check-20261129.log`)
- dead-letter guard: `DEADLETTER CHECK: PASS 5/5`
  (see `evidence/deadletter-check-20261129.log`)
- one-command rerun: `SELFTEST: PASS`
  (see `evidence/setup-20261129.log`)

All data is fictional. No real personal data, no real company data,
no client names.
