"""Tests for the S6-ACAD-023 lead-pool consumer.

AC tests (named test_ac1/2/3) map one-to-one to the platform acceptance
criteria. All data is fictional; no real personal or company data.
"""
from __future__ import annotations

import pytest

from conftest import load_fixtures, make_event, run
from src import guard
from src.lead_pool import build_payload, handle_event
from src.mock_lead_api import MockLeadApi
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


def test_ac3_dead_letter_keeps_original_event():
    _, _, store, _ = run(make_event(), fail_times=5)
    kept = store.dead_letters[0]["event"]
    assert kept["enrollment_id"] == "ENR-0001"
    assert kept["course_no"] == "ACAD-101"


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
