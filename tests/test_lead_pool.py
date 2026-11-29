"""Tests for the S6-ACAD-023 lead-pool consumer.

AC tests (named test_ac1/2/3) map one-to-one to the platform acceptance
criteria. All data is fictional; no real personal or company data.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading

import pytest

from conftest import load_fixtures, make_event, run
from src import guard
from src.lead_pool import build_payload, handle_event
from src.mock_lead_api import LeadApiError, MockLeadApi
from src.store import LeadStore


# --- AC 1: same phone digest, second signup adds only a follow-up ---

def test_ac1_second_signup_same_digest_adds_followup_only():
    result, api, store, _ = run(make_event())
    assert result["action"] == "created"
    second = make_event(enrollment_id="ENR-0002", course_no="ACAD-102",
                        course_name="数字化转型训练营")
    result2, _, _, _ = run(second, store=store, api=api)
    assert result2["action"] == "followup_added"
    assert result2["lead_id"] == result["lead_id"]
    assert len(store.leads) == 1
    assert len(store.followups) == 1
    assert store.followups[0]["interaction_type"] == "活动"
    assert api.calls == 1


def test_ac1_third_signup_same_digest_still_one_lead():
    _, api, store, _ = run(make_event())
    for i in range(2, 5):
        result, _, _, _ = run(make_event(enrollment_id="ENR-000%d" % i),
                              store=store, api=api)
        assert result["action"] == "followup_added"
    assert len(store.leads) == 1
    assert len(store.followups) == 3


def test_ac1_different_phone_creates_second_lead():
    _, api, store, _ = run(make_event())
    result, _, _, _ = run(make_event(phone="13900000002",
                                     enrollment_id="ENR-0002"),
                          store=store, api=api)
    assert result["action"] == "created"
    assert len(store.leads) == 2


def test_ac1_closed_lead_does_not_block_new_lead():
    _, api, store, _ = run(make_event())
    store.leads[0]["status"] = "closed"
    result, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                          store=store, api=api)
    assert result["action"] == "created"
    assert len(store.leads) == 2
    assert len(store.followups) == 0


def test_ac1_same_digest_different_format_matches():
    _, api, store, _ = run(make_event())
    result, _, _, _ = run(make_event(phone="138 0000 0001",
                                     enrollment_id="ENR-0002"),
                          store=store, api=api)
    assert result["action"] == "followup_added"
    assert len(store.leads) == 1


def test_ac1_followup_note_names_the_rule():
    _, api, store, _ = run(make_event())
    run(make_event(enrollment_id="ENR-0002"), store=store, api=api)
    assert "不新建线索" in store.followups[0]["note"]


# --- AC 2: member signup never calls the lead API ---

def test_ac2_member_event_does_not_call_lead_api():
    result, api, store, _ = run(make_event(member_flag=True))
    assert result["action"] == "skipped_member"
    assert api.calls == 0
    assert result["lead_api_calls"] == 0
    assert store.leads == []
    assert store.followups == []


def test_ac2_member_event_with_existing_lead_still_zero_calls():
    _, api, store, _ = run(make_event())
    result, _, _, _ = run(make_event(member_flag=True,
                                     enrollment_id="ENR-0002"),
                          store=store, api=api)
    assert result["action"] == "skipped_member"
    assert api.calls == 1
    assert len(store.leads) == 1
    assert len(store.followups) == 0


def test_ac2_member_application_event_zero_calls():
    event = make_event(type="academy.application.submitted",
                       member_flag=True, application_id="APP-0001")
    event.pop("enrollment_id")
    result, api, store, _ = run(event)
    assert api.calls == 0
    assert store.leads == []


def test_ac2_non_member_application_event_calls_api_once():
    event = make_event(type="academy.application.submitted",
                       application_id="APP-0001")
    event.pop("enrollment_id")
    result, api, store, _ = run(event)
    assert result["action"] == "created"
    assert api.calls == 1
    assert store.backfills["APP-0001"] == result["lead_id"]


# --- AC 3: 5 consecutive failures -> dead-letter queue ---

def test_ac3_five_consecutive_failures_go_to_dead_letter():
    result, api, store, delays = run(make_event(), fail_times=5)
    assert result["action"] == "dead_letter"
    assert result["attempts"] == 5
    assert api.calls == 5
    assert len(store.dead_letters) == 1
    assert store.dead_letters[0]["attempts"] == 5
    assert store.leads == []


def test_ac3_dead_letter_raises_ops_alert():
    _, _, store, _ = run(make_event(), fail_times=5)
    assert len(store.alerts) == 1
    assert store.alerts[0]["kind"] == "lead_sync_dead_letter"
    assert "死信队列" in store.alerts[0]["detail"]


def test_ac3_four_failures_then_success_no_dead_letter():
    result, api, store, delays = run(make_event(), fail_times=4)
    assert result["action"] == "created"
    assert result["attempts"] == 5
    assert api.calls == 5
    assert store.dead_letters == []
    assert store.alerts == []


def test_ac3_six_failures_still_only_five_attempts():
    result, api, store, _ = run(make_event(), fail_times=99)
    assert result["attempts"] == 5
    assert api.calls == 5
    assert len(store.dead_letters) == 1


def test_ac3_dead_letter_keeps_event_id_and_digest_only():
    _, _, store, _ = run(make_event(), fail_times=5)
    kept = store.dead_letters[0]
    assert kept["event_id"] == "ENR-0001"
    assert kept["event_type"] == "academy.enrollment.created"
    assert kept["attempts"] == 5
    assert kept["phone_digest"] == guard.phone_digest("13800000001")
    assert "event" not in kept
    assert "phone" not in kept
    assert "13800000001" not in json.dumps(kept, ensure_ascii=False)


# --- Retry and backoff boundaries ---

def test_retry_first_call_success_no_delay():
    result, api, store, delays = run(make_event(), fail_times=0)
    assert result["attempts"] == 1
    assert delays == []


def test_retry_second_attempt_success_backoff_one_second():
    result, _, _, delays = run(make_event(), fail_times=1)
    assert result["action"] == "created"
    assert result["attempts"] == 2
    assert delays == [1]


def test_retry_backoff_is_exponential():
    _, _, _, delays = run(make_event(), fail_times=4)
    assert delays == [1, 2, 4, 8]


def test_retry_backoff_schedule_from_guard():
    assert [guard.backoff_seconds(n) for n in (1, 2, 3, 4)] == [1, 2, 4, 8]
    assert guard.max_retries() == 5


# --- Payload and backfill ---

def test_payload_source_and_detail_fields():
    payload = build_payload(make_event())
    assert payload["source"] == "academy"
    assert payload["source_detail"] == {"course_no": "ACAD-101",
                                        "term_id": "T-2026-11",
                                        "category": "公开课"}
    assert payload["industry_direction"] == "智能制造"
    assert payload["demand"] == "参加学院课程：智能制造公开课"


def test_payload_empty_track_tags_gives_empty_direction():
    payload = build_payload(make_event(track_tags=[]))
    assert payload["industry_direction"] == ""


def test_payload_carries_digest_not_plain_phone():
    payload = build_payload(make_event())
    assert payload["phone_digest"] != "13800000001"
    assert len(payload["phone_digest"]) == 64
    assert payload["phone_digest"] == guard.phone_digest("13800000001")


def test_backfill_enrollment_lead_id_on_success():
    result, _, store, _ = run(make_event())
    assert store.backfills["ENR-0001"] == result["lead_id"]


def test_created_lead_fields():
    _, _, store, _ = run(make_event())
    lead = store.leads[0]
    assert lead["status"] == "open"
    assert lead["source"] == "academy"
    assert lead["demand"] == "参加学院课程：智能制造公开课"


# --- Phone digest validation ---

def test_phone_digest_normalizes_dashes_and_spaces():
    assert guard.phone_digest("138-0000-0001") == guard.phone_digest("13800000001")


def test_phone_too_short_rejected():
    with pytest.raises(ValueError):
        guard.phone_digest("13800001")


def test_phone_too_long_rejected():
    with pytest.raises(ValueError):
        guard.phone_digest("138000000011")


def test_phone_missing_rejected_in_event():
    with pytest.raises(ValueError):
        run(make_event(phone=None))


def test_phone_non_mobile_prefix_rejected():
    with pytest.raises(ValueError):
        guard.phone_digest("23800000001")


# --- Event validation ---

def test_unknown_event_type_rejected():
    with pytest.raises(ValueError):
        run(make_event(type="academy.payment.paid"))


def test_missing_event_type_rejected():
    event = make_event()
    event.pop("type")
    with pytest.raises(ValueError):
        run(event)


# --- Fixtures ---

def test_fixtures_cover_all_three_acs():
    fixtures = load_fixtures()
    assert len(fixtures["enrollments"]) >= 6
    kinds = {e["scenario"] for e in fixtures["enrollments"]}
    assert {"first_signup", "second_signup_same_phone", "member_signup",
            "api_fails_five_times", "api_fails_four_times",
            "application_signup"} <= kinds


def test_fixture_second_signup_matches_first_digest():
    fixtures = load_fixtures()
    by_id = {e["enrollment_id"]: e for e in fixtures["enrollments"]}
    assert (guard.phone_digest(by_id["ENR-0001"]["phone"])
            == guard.phone_digest(by_id["ENR-0002"]["phone"]))
    assert by_id["ENR-0003"]["member_flag"] is True


# --- M1: existing-lead branch also backfills lead_id ---

def test_m1_existing_enrollment_backfills_lead_id():
    result, api, store, _ = run(make_event())
    result2, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                           store=store, api=api)
    assert result2["action"] == "followup_added"
    assert store.backfills["ENR-0001"] == result["lead_id"]
    assert store.backfills["ENR-0002"] == result["lead_id"]


def test_m1_existing_application_backfills_lead_id():
    result, api, store, _ = run(make_event())
    event = make_event(type="academy.application.submitted",
                       application_id="APP-0001")
    event.pop("enrollment_id")
    result2, _, _, _ = run(event, store=store, api=api)
    assert result2["action"] == "followup_added"
    assert result2["lead_id"] == result["lead_id"]
    assert store.backfills["APP-0001"] == result["lead_id"]


class FailingBackfillStore(LeadStore):
    def backfill(self, record_id, lead_id):
        raise RuntimeError("backfill store unavailable")


def test_m1_backfill_failure_records_alert_and_keeps_lead():
    store = FailingBackfillStore()
    result, api, _, _ = run(make_event(), store=store)
    assert result["action"] == "created"
    assert len(store.leads) == 1
    assert store.backfills == {}
    assert any(a["kind"] == "lead_backfill_failed" for a in store.alerts)
    result2, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                           store=store, api=api)
    assert result2["action"] == "followup_added"
    assert len(store.leads) == 1
    assert len(store.followups) == 1
    assert sum(1 for a in store.alerts
               if a["kind"] == "lead_backfill_failed") == 2


# --- M2: member_flag must be strictly boolean ---

@pytest.mark.parametrize("bad_flag", ["true", "false", 1, 0, None])
def test_m2_non_boolean_member_flag_rejected(bad_flag):
    with pytest.raises(ValueError):
        run(make_event(member_flag=bad_flag))


def test_m2_missing_member_flag_rejected():
    event = make_event()
    event.pop("member_flag")
    with pytest.raises(ValueError):
        run(event)


def test_m2_missing_member_flag_rejected_without_api_call():
    event = make_event()
    event.pop("member_flag")
    api = MockLeadApi()
    store = LeadStore()
    with pytest.raises(ValueError):
        handle_event(event, api, store)
    assert api.calls == 0
    assert store.leads == []


# --- M3: event idempotency ---

def test_m3_duplicate_event_id_ignored():
    result, api, store, _ = run(make_event())
    assert result["action"] == "created"
    result2, _, _, _ = run(make_event(), store=store, api=api)
    assert result2["action"] == "duplicate_ignored"
    assert result2["lead_id"] == result["lead_id"]
    assert result2["prior_action"] == "created"
    assert len(store.leads) == 1
    assert len(store.followups) == 0
    assert api.calls == 1


def test_m3_duplicate_application_event_ignored():
    event = make_event(type="academy.application.submitted",
                       application_id="APP-0001")
    event.pop("enrollment_id")
    result, api, store, _ = run(event)
    result2, _, _, _ = run(event, store=store, api=api)
    assert result2["action"] == "duplicate_ignored"
    assert len(store.leads) == 1
    assert api.calls == 1


def test_m3_concurrent_same_digest_creates_one_lead():
    store = LeadStore()
    api = MockLeadApi()
    results = []
    barrier = threading.Barrier(2)

    def worker(enrollment_id):
        barrier.wait()
        result, _, _, _ = run(make_event(enrollment_id=enrollment_id),
                              store=store, api=api)
        results.append(result)

    threads = [threading.Thread(target=worker, args=(eid,))
               for eid in ("ENR-0001", "ENR-0002")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(store.leads) == 1
    assert len(store.followups) == 1
    assert api.calls == 1
    assert {r["action"] for r in results} == {"created", "followup_added"}
    assert store.backfills["ENR-0001"] == store.leads[0]["id"]
    assert store.backfills["ENR-0002"] == store.leads[0]["id"]


class LostResponseApi(MockLeadApi):
    """CRM accepts the lead but the response is lost: the first call
    records the lead server-side and then raises."""

    def create_lead(self, payload):
        if self.calls == 0:
            self.calls += 1
            self._seq += 1
            lead = {"lead_id": "L-%04d" % self._seq}
            self.created.append(dict(payload))
            self.server_leads.append(
                {"lead_id": lead["lead_id"],
                 "phone_digest": payload["phone_digest"],
                 "event_key": payload.get("event_key")})
            raise LeadApiError("response lost after CRM success")
        return super().create_lead(payload)


def test_m3_crm_success_lost_response_no_duplicate():
    api = LostResponseApi()
    store = LeadStore()
    result, _, _, _ = run(make_event(), store=store, api=api)
    assert result["action"] == "recovered"
    assert result["lead_id"] == "L-0001"
    assert api.calls == 1
    assert len(store.leads) == 1
    assert store.backfills["ENR-0001"] == "L-0001"
    assert store.dead_letters == []


def test_m3_redelivery_after_dead_letter_retries():
    event = make_event()
    result, _, store, _ = run(event, fail_times=5)
    assert result["action"] == "dead_letter"
    result2, api2, _, _ = run(event, store=store,
                              api=MockLeadApi(fail_times=0))
    assert result2["action"] == "created"
    assert len(store.leads) == 1
    assert len(store.dead_letters) == 1


# --- M4: strict phone format, HMAC digest, private dead letter ---

@pytest.mark.parametrize("bad_phone", [
    "1380000000a",
    "13800000001x",
    "138-0000-000a",
    "+44 13800000001",
    "138 0000 000",
    "138--0000-0001",
    "138 0000  0001",
    "23800000001",
    "138000000011",
    "138.0000.0001",
    13800000001,
    "",
])
def test_m4_illegal_phone_format_rejected(bad_phone):
    with pytest.raises(ValueError):
        guard.phone_digest(bad_phone)


def test_m4_plus86_prefix_accepted():
    assert (guard.phone_digest("+86 13800000001")
            == guard.phone_digest("13800000001"))
    assert (guard.phone_digest("+86-138-0000-0001")
            == guard.phone_digest("13800000001"))
    assert (guard.phone_digest("+8613800000001")
            == guard.phone_digest("13800000001"))


def test_m4_spaces_and_dashes_accepted():
    assert (guard.phone_digest("138 0000 0001")
            == guard.phone_digest("138-0000-0001")
            == guard.phone_digest("13800000001"))


def test_m4_hmac_key_missing_raises(monkeypatch):
    monkeypatch.delenv("LEAD_PHONE_HMAC_KEY", raising=False)
    with pytest.raises(RuntimeError):
        guard.phone_digest("13800000001")
    with pytest.raises(RuntimeError):
        run(make_event())


def test_m4_hmac_digest_matches_key(monkeypatch):
    monkeypatch.setenv("LEAD_PHONE_HMAC_KEY", "k-1")
    expected = hmac.new(b"k-1", b"13800000001",
                        hashlib.sha256).hexdigest()
    assert guard.phone_digest("13800000001") == expected
    assert (guard.phone_digest("13800000001")
            != hashlib.sha256(b"13800000001").hexdigest())


def test_m4_different_keys_different_digests(monkeypatch):
    monkeypatch.setenv("LEAD_PHONE_HMAC_KEY", "k-1")
    first = guard.phone_digest("13800000001")
    monkeypatch.setenv("LEAD_PHONE_HMAC_KEY", "k-2")
    assert guard.phone_digest("13800000001") != first


def test_m4_dead_letter_has_no_raw_phone():
    _, _, store, _ = run(make_event(), fail_times=5)
    record = store.dead_letters[0]
    assert "phone" not in record
    assert "event" not in record
    assert "13800000001" not in json.dumps(record, ensure_ascii=False)
    assert record["phone_digest"] == guard.phone_digest("13800000001")


def test_m4_illegal_phone_rejected_in_event():
    with pytest.raises(ValueError):
        run(make_event(phone="13800000001x"))


# --- M13: record id chosen by event type; member skip before digest ---

def test_m13_event_record_id_chooses_by_event_type():
    enrollment = make_event(enrollment_id="ENR-0001",
                            application_id="APP-9999")
    assert guard.event_record_id(enrollment) == "ENR-0001"
    application = make_event(type="academy.application.submitted",
                             enrollment_id="ENR-9999",
                             application_id="APP-0001")
    assert guard.event_record_id(application) == "APP-0001"


def test_m13_enrollment_backfills_enrollment_id_not_application():
    result, api, store, _ = run(make_event())
    event = make_event(enrollment_id="ENR-0002",
                       application_id="APP-9999")
    result2, _, _, _ = run(event, store=store, api=api)
    assert result2["action"] == "followup_added"
    assert store.backfills["ENR-0002"] == result["lead_id"]
    assert "APP-9999" not in store.backfills


def test_m13_application_backfills_application_id_not_enrollment():
    result, api, store, _ = run(make_event())
    event = make_event(type="academy.application.submitted",
                       enrollment_id="ENR-9999",
                       application_id="APP-0001")
    result2, _, _, _ = run(event, store=store, api=api)
    assert result2["action"] == "followup_added"
    assert store.backfills["APP-0001"] == result["lead_id"]
    assert "ENR-9999" not in store.backfills


def test_m13_member_event_without_phone_skips_without_digest():
    result, api, store, _ = run(make_event(member_flag=True, phone=None))
    assert result["action"] == "skipped_member"
    assert api.calls == 0
    assert store.leads == []


def test_m13_member_event_without_hmac_key_skips(monkeypatch):
    monkeypatch.delenv("LEAD_PHONE_HMAC_KEY", raising=False)
    result, api, store, _ = run(make_event(member_flag=True))
    assert result["action"] == "skipped_member"
    assert api.calls == 0
    assert store.leads == []


def test_m13_member_event_never_calls_phone_digest(monkeypatch):
    def _must_not_run(phone):
        raise AssertionError("phone digest must not run for member events")
    monkeypatch.setattr(guard, "phone_digest", _must_not_run)
    result, api, store, _ = run(make_event(member_flag=True))
    assert result["action"] == "skipped_member"
    assert api.calls == 0


# --- M14: recovery after the last failure; replay never duplicates ---

class FifthLostResponseApi(MockLeadApi):
    """Calls 1-4 fail plainly; call 5 is accepted by the CRM but its
    response is lost."""

    def create_lead(self, payload):
        self.calls += 1
        if self.calls < 5:
            raise LeadApiError("mock lead API failure on call %d"
                               % self.calls)
        if self.calls == 5:
            self._seq += 1
            lead = {"lead_id": "L-%04d" % self._seq}
            self.created.append(dict(payload))
            self.server_leads.append(
                {"lead_id": lead["lead_id"],
                 "phone_digest": payload["phone_digest"],
                 "event_key": payload.get("event_key")})
            raise LeadApiError("response lost after CRM success")
        self._seq += 1
        lead = {"lead_id": "L-%04d" % self._seq}
        self.created.append(dict(payload))
        self.server_leads.append({"lead_id": lead["lead_id"],
                                  "phone_digest": payload["phone_digest"],
                                  "event_key": payload.get("event_key")})
        return lead


def test_m14_fifth_attempt_response_lost_recovers():
    api = FifthLostResponseApi()
    store = LeadStore()
    result, _, _, _ = run(make_event(), store=store, api=api)
    assert result["action"] == "recovered"
    assert result["lead_id"] == "L-0001"
    assert result["attempts"] == 5
    assert api.calls == 5
    assert len(store.leads) == 1
    assert store.backfills["ENR-0001"] == "L-0001"
    assert store.dead_letters == []
    assert store.alerts == []


class BlindFindApi(MockLeadApi):
    """find_by_digest never sees the CRM lead: the consumer cannot
    recover during the first run, so the event dead-letters even
    though the CRM already holds the lead."""

    def find_by_digest(self, digest, event_key=None):
        return None


def test_m14_dead_letter_replay_same_key_recovers_without_duplicate():
    event = make_event()
    api1 = BlindFindApi(fail_times=5)
    api1.server_leads.append(
        {"lead_id": "L-9001",
         "phone_digest": guard.phone_digest("13800000001"),
         "event_key": guard.event_key(event)})
    result, _, store, _ = run(event, store=LeadStore(), api=api1)
    assert result["action"] == "dead_letter"
    assert len(store.leads) == 0
    assert len(store.dead_letters) == 1
    api2 = MockLeadApi()
    api2.server_leads = list(api1.server_leads)
    result2, _, _, _ = run(event, store=store, api=api2)
    assert result2["action"] == "recovered"
    assert result2["lead_id"] == "L-9001"
    assert api2.calls == 0
    assert len(store.leads) == 1
    assert len(store.dead_letters) == 1
    result3, _, _, _ = run(event, store=store, api=api2)
    assert result3["action"] == "duplicate_ignored"
    assert api2.calls == 0
    assert len(store.leads) == 1


def test_m14_replay_after_recovery_is_duplicate():
    api = FifthLostResponseApi()
    store = LeadStore()
    result, _, _, _ = run(make_event(), store=store, api=api)
    assert result["action"] == "recovered"
    result2, _, _, _ = run(make_event(), store=store, api=api)
    assert result2["action"] == "duplicate_ignored"
    assert result2["lead_id"] == result["lead_id"]
    assert api.calls == 5
    assert len(store.leads) == 1


def test_m14_closed_lead_all_failures_dead_letter_no_false_recovery():
    result, api, store, _ = run(make_event())
    assert result["action"] == "created"
    store.leads[0]["status"] = "closed"
    api.fail_times = 6  # calls 2-6 fail: 5 failures on this run
    result2, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                           store=store, api=api)
    assert result2["action"] == "dead_letter"
    assert len(store.leads) == 1
    assert store.leads[0]["status"] == "closed"
    assert len(store.dead_letters) == 1


def test_m14_closed_lead_fifth_attempt_lost_recovers_new_lead():
    result, api, store, _ = run(make_event())
    assert result["action"] == "created"
    store.leads[0]["status"] = "closed"
    api2 = FifthLostResponseApi()
    api2.server_leads = api.server_leads
    api2._seq = api._seq
    result2, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                           store=store, api=api2)
    assert result2["action"] == "recovered"
    assert result2["lead_id"] == "L-0002"
    assert result2["lead_id"] != result["lead_id"]
    assert api2.calls == 5
    assert len(store.leads) == 2
    assert store.backfills["ENR-0002"] == "L-0002"
    assert store.dead_letters == []


# --- M15: dead letters and backfill alerts store fixed codes only ---

def test_m15_dead_letter_stores_fixed_error_code_only():
    _, _, store, _ = run(make_event(), fail_times=5)
    record = store.dead_letters[0]
    assert record["error"] == "lead_create_failed"
    dumped = json.dumps(store.dead_letters, ensure_ascii=False)
    assert "mock lead API failure" not in dumped
    assert "13800000001" not in dumped
    assert "phone" not in record
    assert "event" not in record


def test_m15_backfill_alert_stores_fixed_code_only():
    store = FailingBackfillStore()
    result, _, _, _ = run(make_event(), store=store)
    assert result["action"] == "created"
    alerts = [a for a in store.alerts
              if a["kind"] == "lead_backfill_failed"]
    assert len(alerts) == 1
    assert alerts[0]["detail"] == "backfill_failed"
    dumped = json.dumps(store.alerts, ensure_ascii=False)
    assert "backfill store unavailable" not in dumped


def test_m15_free_text_error_code_rejected():
    store = LeadStore()
    with pytest.raises(ValueError):
        guard.record_dead_letter(store, make_event(), 5,
                                 "mock lead API failure on call 5")
    assert store.dead_letters == []


# --- M20: CRM create/recovery bound to the event idempotency key ---

def test_m20_replay_does_not_revive_historical_closed_lead():
    # History: another event created a lead for this phone, then
    # closed it. The current event must never revive that lead.
    result, api, store, _ = run(make_event(enrollment_id="ENR-0001"))
    assert result["action"] == "created"
    history_id = result["lead_id"]
    store.leads[0]["status"] = "closed"
    # Current event, same phone, fails 5 times -> dead letter.
    api.fail_times = 6  # calls 2-6 fail: 5 failures on this run
    result2, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                           store=store, api=api)
    assert result2["action"] == "dead_letter"
    assert len(store.dead_letters) == 1
    # Dead-letter replay: a fresh create, never a revival.
    api2 = MockLeadApi()
    api2.server_leads = list(api.server_leads)
    api2._seq = api._seq
    result3, _, _, _ = run(make_event(enrollment_id="ENR-0002"),
                           store=store, api=api2)
    assert result3["action"] == "created"
    assert result3["lead_id"] != history_id
    assert len(store.leads) == 2
    assert store.leads[0]["id"] == history_id
    assert store.leads[0]["status"] == "closed"
    assert store.backfills["ENR-0002"] == result3["lead_id"]
    assert store.followups == []
    assert len(store.dead_letters) == 1
    assert api2.calls == 1


def test_m20_replay_with_foreign_key_lead_creates_new_lead():
    # Only a historical lead exists server-side, created by another
    # event's key. The current event dead-letters, then its replay
    # must create its own lead instead of recovering the foreign one.
    event = make_event(enrollment_id="ENR-0002")
    api1 = BlindFindApi(fail_times=5)
    api1.server_leads.append(
        {"lead_id": "L-9001",
         "phone_digest": guard.phone_digest("13800000001"),
         "event_key": "academy.enrollment.created:ENR-0000"})
    store = LeadStore()
    result, _, _, _ = run(event, store=store, api=api1)
    assert result["action"] == "dead_letter"
    assert len(store.leads) == 0
    assert len(store.dead_letters) == 1
    api2 = MockLeadApi()
    api2.server_leads = list(api1.server_leads)
    result2, _, _, _ = run(event, store=store, api=api2)
    assert result2["action"] == "created"
    assert result2["lead_id"] != "L-9001"
    assert len(store.leads) == 1
    assert store.leads[0]["id"] == result2["lead_id"]
    assert store.backfills["ENR-0002"] == result2["lead_id"]
    assert store.followups == []
    assert len(store.dead_letters) == 1
    assert api2.calls == 1


def test_m20_replay_recovers_own_key_lead():
    # Positive case: a lead created by this event's own key is still
    # recovered on dead-letter replay, with no new create call.
    event = make_event()
    api1 = BlindFindApi(fail_times=5)
    api1.server_leads.append(
        {"lead_id": "L-9001",
         "phone_digest": guard.phone_digest("13800000001"),
         "event_key": guard.event_key(event)})
    store = LeadStore()
    result, _, _, _ = run(event, store=store, api=api1)
    assert result["action"] == "dead_letter"
    api2 = MockLeadApi()
    api2.server_leads = list(api1.server_leads)
    result2, _, _, _ = run(event, store=store, api=api2)
    assert result2["action"] == "recovered"
    assert result2["lead_id"] == "L-9001"
    assert api2.calls == 0
    assert len(store.leads) == 1
    assert store.backfills["ENR-0001"] == "L-9001"
    assert len(store.dead_letters) == 1
    result3, _, _, _ = run(event, store=store, api=api2)
    assert result3["action"] == "duplicate_ignored"
