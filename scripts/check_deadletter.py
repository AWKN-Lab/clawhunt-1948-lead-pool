"""Dead-letter guard check for S6-ACAD-023.

Verifies the retry / dead-letter boundary against fictional fixtures:
0 failures -> created on attempt 1, no dead letter; 4 failures ->
created on attempt 5, no dead letter, no alert; exactly 5 failures ->
dead letter with 5 attempts, one ops alert, no lead; member signup ->
0 lead API calls; second signup with the same digest -> one follow-up,
still one lead.

Run: python3 scripts/check_deadletter.py
Exit 0 only if all cases behave as expected.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import make_event, run  # noqa: E402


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

    passed = sum(1 for ok in results if ok)
    print("DEADLETTER CHECK: %s %d/%d" % ("PASS" if passed == len(results) else "FAIL",
                                          passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
