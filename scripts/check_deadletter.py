"""Dead-letter guard check for S6-ACAD-023.

Verifies the retry / dead-letter boundary against fictional fixtures:
0 failures -> created on attempt 1, no dead letter; 4 failures ->
created on attempt 5, no dead letter, no alert; exactly 5 failures ->
dead letter with 5 attempts, one ops alert, no lead; member signup ->
0 lead API calls; second signup with the same digest -> one follow-up,
still one lead; dead letter keeps only the event id, the event type
and the phone digest, never the raw phone; the same event delivered
twice -> the second delivery is ignored as a duplicate.

Run: python3 scripts/check_deadletter.py
Exit 0 only if all cases behave as expected.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import make_event, run  # noqa: E402
from src import guard  # noqa: E402


def main() -> int:
    results = []

    def case(label, ok):
        print("%s: %s" % (label, "OK" if ok else "FAIL"))
        results.append(ok)

    result, api, store, _ = run(make_event(), fail_times=0)
    case("0 failures: created on attempt 1, no dead letter",
         result["action"] == "created" and result["attempts"] == 1
         and store.dead_letters == [])

    result, api, store, _ = run(make_event(), fail_times=4)
    case("4 failures: created on attempt 5, no dead letter, no alert",
         result["action"] == "created" and result["attempts"] == 5
         and api.calls == 5 and store.dead_letters == []
         and store.alerts == [])

    result, api, store, _ = run(make_event(), fail_times=5)
    case("5 failures: dead letter, 5 attempts, 1 alert, no lead",
         result["action"] == "dead_letter" and result["attempts"] == 5
         and api.calls == 5 and len(store.dead_letters) == 1
         and len(store.alerts) == 1 and store.leads == [])

    result, api, store, _ = run(make_event(member_flag=True))
    case("member signup: 0 lead API calls, no lead",
         api.calls == 0 and store.leads == [])

    _, api, store, _ = run(make_event())
    result, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                          store=store, api=api)
    case("second signup same digest: 1 lead, 1 follow-up, 1 API call",
         result["action"] == "followup_added" and len(store.leads) == 1
         and len(store.followups) == 1
         and store.followups[0]["interaction_type"] == "活动"
         and api.calls == 1)

    result, api, store, _ = run(make_event(), fail_times=5)
    record = store.dead_letters[0]
    case("dead letter: event id + digest only, no raw phone",
         record["event_id"] == "ENR-0001"
         and record["phone_digest"] == guard.phone_digest("13800000001")
         and "phone" not in record and "event" not in record
         and "13800000001" not in json.dumps(record, ensure_ascii=False))

    result, api, store, _ = run(make_event(), fail_times=5)
    record = store.dead_letters[0]
    case("dead letter error is a fixed code, no exception text",
         record["error"] == "lead_create_failed"
         and "mock lead API failure" not in json.dumps(
             record, ensure_ascii=False)
         and "13800000001" not in json.dumps(record, ensure_ascii=False))

    result, api, store, _ = run(make_event())
    result2, _, _, _ = run(make_event(), store=store, api=api)
    case("duplicate delivery: second ignored, 1 lead, 1 API call",
         result["action"] == "created"
         and result2["action"] == "duplicate_ignored"
         and len(store.leads) == 1 and len(store.followups) == 0
         and api.calls == 1)

    passed = sum(1 for ok in results if ok)
    print("DEADLETTER CHECK: %s %d/%d" % ("PASS" if passed == len(results) else "FAIL",
                                          passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
