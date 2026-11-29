"""Mutation self-proof for S6-ACAD-023: each mutation must be caught.

For every guard, two facts are proven:
  (a) with the guard disabled (monkeypatched to a no-op / wrong value),
      the bad input slips through -- the guard is load-bearing, not
      decorative;
  (b) with the guard restored, the same bad input is handled correctly.

A mutation is CAUGHT only when both hold.

M1: dedup removed -> second signup with the same digest creates a
    second lead; real code must add only a follow-up record.
M2: member check removed -> member signup calls the lead API; real
    code must make 0 calls.
M3: retry cap removed (max 1) -> 5 failures dead-letter after 1
    attempt; real code must attempt exactly 5 times.
M4: dead-letter recording removed -> 5 failures leave no dead letter;
    real code must record exactly 1.
M5: ops alert removed -> 5 failures raise no alert; real code must
    raise exactly 1 alert.
M6: phone validation removed -> a 9-digit phone is accepted; real
    code must raise ValueError.
M7: backoff removed (always 0) -> retries wait 0s; real code must
    wait [1, 2, 4, 8].
M8: follow-up type changed -> follow-up record carries the wrong
    interaction type; real code must record interaction type "活动".
M9: event-key check removed -> a dead-letter replay recovers a
    historical closed lead created by another event; real code must
    refuse it and create the current event's own lead instead.

Run: python3 scripts/mutation_check.py
Exit 0 only if all 9 mutations are caught.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import make_event, run  # noqa: E402
from src import guard  # noqa: E402


def _noop(*args, **kwargs):
    return None


def _false(*args, **kwargs):
    return False


def _none_lead(*args, **kwargs):
    return None


def _one(*args, **kwargs):
    return 1


def _zero(*args, **kwargs):
    return 0


def _raw_phone(phone):
    return "".join(ch for ch in str(phone) if ch.isdigit())


def _wrong_type(*args, **kwargs):
    return "电话"


def _raw_digest(phone):
    import hashlib
    return hashlib.sha256(_raw_phone(phone).encode()).hexdigest()


def check(name, patch_attr, patch_value, bad_fn, good_fn):
    """Return True when the mutation is CAUGHT."""
    original = getattr(guard, patch_attr)
    setattr(guard, patch_attr, patch_value)
    try:
        try:
            slipped = bad_fn()
        except Exception:
            slipped = False
    finally:
        setattr(guard, patch_attr, original)
    if not slipped:
        print("%s: MISSED (bad behaviour did not appear with guard disabled)"
              % name)
        return False
    try:
        ok = good_fn()
    except Exception as exc:  # noqa: BLE001 - report, do not crash the run
        print("%s: MISSED (guard-on run raised %r)" % (name, exc))
        return False
    if ok:
        print("%s: CAUGHT (guard disabled -> bad behaviour; guard on -> correct)"
              % name)
        return True
    print("%s: MISSED (guard on, still wrong)" % name)
    return False


def main() -> int:
    caught = 0
    total = 0

    def run_check(*args, **kwargs):
        nonlocal caught, total
        total += 1
        if check(*args, **kwargs):
            caught += 1

    # M1: dedup removed -> second signup creates a second lead.
    def m1_bad_pair():
        from src.mock_lead_api import MockLeadApi
        from src.store import LeadStore
        store = LeadStore()
        api = MockLeadApi()
        run(make_event(), store=store, api=api)
        result, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                              store=store, api=api)
        return result["action"] == "created" and len(store.leads) == 2

    def m1_good():
        from src.mock_lead_api import MockLeadApi
        from src.store import LeadStore
        store = LeadStore()
        api = MockLeadApi()
        run(make_event(), store=store, api=api)
        result, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                              store=store, api=api)
        return (result["action"] == "followup_added"
                and len(store.leads) == 1 and len(store.followups) == 1)

    run_check("M1", "find_existing_lead", _none_lead, m1_bad_pair, m1_good)

    # M2: member check removed -> member signup calls the lead API.
    def m2_bad():
        _, api, _, _ = run(make_event(member_flag=True))
        return api.calls == 1

    def m2_good():
        _, api, store, _ = run(make_event(member_flag=True))
        return api.calls == 0 and store.leads == []

    run_check("M2", "is_member", _false, m2_bad, m2_good)

    # M3: retry cap removed (max 1) -> dead letter after 1 attempt.
    def m3_bad():
        result, api, store, _ = run(make_event(), fail_times=5)
        return (result["action"] == "dead_letter"
                and result["attempts"] == 1 and api.calls == 1)

    def m3_good():
        result, api, store, _ = run(make_event(), fail_times=5)
        return (result["action"] == "dead_letter"
                and result["attempts"] == 5 and api.calls == 5)

    run_check("M3", "max_retries", _one, m3_bad, m3_good)

    # M4: dead-letter recording removed -> no dead letter after 5 fails.
    def m4_bad():
        _, _, store, _ = run(make_event(), fail_times=5)
        return len(store.dead_letters) == 0

    def m4_good():
        _, _, store, _ = run(make_event(), fail_times=5)
        return len(store.dead_letters) == 1

    run_check("M4", "record_dead_letter", _noop, m4_bad, m4_good)

    # M5: ops alert removed -> no alert after 5 fails.
    def m5_bad():
        _, _, store, _ = run(make_event(), fail_times=5)
        return len(store.alerts) == 0

    def m5_good():
        _, _, store, _ = run(make_event(), fail_times=5)
        return (len(store.alerts) == 1
                and store.alerts[0]["kind"] == "lead_sync_dead_letter")

    run_check("M5", "record_alert", _noop, m5_bad, m5_good)

    # M6: phone validation removed -> 9-digit phone accepted.
    def m6_bad():
        try:
            guard.phone_digest("138000001")
            return True
        except ValueError:
            return False

    def m6_good():
        try:
            guard.phone_digest("138000001")
            return False
        except ValueError:
            return True

    run_check("M6", "normalize_phone", _raw_phone, m6_bad, m6_good)

    # M7: backoff removed -> all retry delays are 0.
    def m7_bad():
        _, _, _, delays = run(make_event(), fail_times=4)
        return delays == [0, 0, 0, 0]

    def m7_good():
        _, _, _, delays = run(make_event(), fail_times=4)
        return delays == [1, 2, 4, 8]

    run_check("M7", "backoff_seconds", _zero, m7_bad, m7_good)

    # M8: follow-up type changed -> wrong interaction type recorded.
    def m8_bad():
        _, api, store, _ = run(make_event())
        run(make_event(enrollment_id="ENR-0002"), store=store, api=api)
        return store.followups[0]["interaction_type"] == "电话"

    def m8_good():
        _, api, store, _ = run(make_event())
        run(make_event(enrollment_id="ENR-0002"), store=store, api=api)
        return store.followups[0]["interaction_type"] == "活动"

    run_check("M8", "followup_interaction_type", _wrong_type, m8_bad, m8_good)

    # M9: event-key check removed -> a dead-letter replay recovers a
    # historical closed lead created by another event. The bad/good
    # pair both use a digest-only CRM lookup (no key filtering), so
    # the run isolates the consumer-side key check: with the check
    # disabled the replay revives the historical lead; with it on,
    # the replay refuses the foreign lead and creates the current
    # event's own lead instead.
    from src.mock_lead_api import MockLeadApi

    class UnboundDigestApi(MockLeadApi):
        def find_by_digest(self, digest, event_key=None):
            for lead in reversed(self.server_leads):
                if lead["phone_digest"] == digest:
                    return dict(lead)
            return None

    def m9_scenario():
        from src.store import LeadStore
        store = LeadStore()
        api = UnboundDigestApi()
        result, _, _, _ = run(make_event(enrollment_id="ENR-0001"),
                              store=store, api=api)
        history_id = result["lead_id"]
        store.leads[0]["status"] = "closed"
        api.fail_times = 6  # calls 2-6 fail: 5 failures on this run
        result2, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                               store=store, api=api)
        api2 = UnboundDigestApi()
        api2.server_leads = list(api.server_leads)
        api2._seq = api._seq
        result3, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                               store=store, api=api2)
        return history_id, result2, result3, store

    def m9_bad():
        _, result2, result3, _ = m9_scenario()
        return (result2["action"] == "dead_letter"
                and result3["action"] == "recovered"
                and result3["lead_id"] == "L-0001")

    def m9_good():
        history_id, result2, result3, store = m9_scenario()
        return (result2["action"] == "dead_letter"
                and result3["action"] == "created"
                and result3["lead_id"] != history_id
                and len(store.leads) == 2
                and store.leads[0]["status"] == "closed")

    run_check("M9", "lead_belongs_to_event_key",
              lambda lead, key: True, m9_bad, m9_good)

    print("MUTATION CHECK: %s %d/%d" % ("PASS" if caught == total else "FAIL",
                                         caught, total))
    return 0 if caught == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
