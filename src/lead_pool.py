"""Consumer academy_lead_sync for S6-ACAD-023.

Listens to academy.enrollment.created and academy.application.submitted.
When member_flag is false, calls the lead API POST /api/internal/leads
to create or merge a lead: source=academy, source_detail carries the
course number, term id and course category; industry direction comes
from the course track tags; the demand field reads
"参加学院课程：{course_name}". A second signup with the same phone
digest never creates a second lead: it only appends one follow-up
record (interaction type 活动). On success the enrollment or
application record is backfilled with lead_id. On failure the call is
retried up to 5 times with exponential backoff; after 5 consecutive
failures the message goes to the dead-letter queue and one record
appears in the ops-backend alert list.

Only the phone digest is sent to the lead API for matching; the plain
number is kept by the lead object under CRM encryption rules.
"""
from __future__ import annotations

from src import guard
from src.mock_lead_api import LeadApiError


def build_payload(event):
    return {
        "source": "academy",
        "source_detail": {
            "course_no": event.get("course_no"),
            "term_id": event.get("term_id"),
            "category": event.get("category"),
        },
        "industry_direction": (event.get("track_tags") or [""])[0],
        "demand": "参加学院课程：%s" % event.get("course_name", ""),
        "phone_digest": guard.phone_digest(event.get("phone")),
    }


def handle_event(event, api, store, sleep=None):
    """Process one enrollment/application event. Returns a result dict.

    sleep(attempt_seconds) is injectable so tests observe the backoff
    schedule without waiting; production passes time.sleep.
    """
    if sleep is None:
        sleep = lambda seconds: None  # noqa: E731
    event_type = event.get("type")
    if event_type not in guard.SUPPORTED_EVENT_TYPES:
        raise ValueError("unsupported event type: %r" % (event_type,))
    if guard.is_member(event):
        return {"action": "skipped_member", "lead_api_calls": api.calls}
    digest = guard.phone_digest(event.get("phone"))
    existing = guard.find_existing_lead(store, digest)
    if existing is not None:
        store.add_followup(
            existing["id"], guard.followup_interaction_type(),
            "同一手机号摘要第二次报名：只新增跟进记录，不新建线索")
        return {"action": "followup_added", "lead_id": existing["id"],
                "lead_api_calls": api.calls}
    payload = build_payload(event)
    attempts = 0
    last_error = None
    delays = []
    while attempts < guard.max_retries():
        attempts += 1
        try:
            created = api.create_lead(payload)
        except LeadApiError as exc:
            last_error = exc
            if attempts < guard.max_retries():
                delay = guard.backoff_seconds(attempts)
                delays.append(delay)
                sleep(delay)
            continue
        lead = {"id": created["lead_id"], "phone_digest": digest,
                "status": "open", "source": "academy",
                "source_detail": payload["source_detail"],
                "industry_direction": payload["industry_direction"],
                "demand": payload["demand"]}
        store.save_lead(lead)
        record_id = event.get("enrollment_id") or event.get("application_id")
        if record_id:
            store.backfill(record_id, lead["id"])
        return {"action": "created", "lead_id": lead["id"],
                "attempts": attempts, "delays": delays,
                "lead_api_calls": api.calls}
    guard.record_dead_letter(store, event, attempts, str(last_error))
    guard.record_alert(store, "lead_sync_dead_letter",
                       "线索接口连续失败 %d 次，消息已进入死信队列" % attempts)
    return {"action": "dead_letter", "attempts": attempts, "delays": delays,
            "lead_api_calls": api.calls}
