"""Consumer academy_lead_sync for S6-ACAD-023.

Listens to academy.enrollment.created and academy.application.submitted.
When member_flag is false, calls the lead API POST /api/internal/leads
to create or merge a lead: source=academy, source_detail carries the
course number, term id and course category; industry direction comes
from the course track tags; the demand field reads
"参加学院课程：{course_name}". A second signup with the same phone
digest never creates a second lead: it only appends one follow-up
record (interaction type 活动). On success the enrollment or
application record is backfilled with lead_id -- including the
existing-lead branch (M1): a follow-up also backfills the new record.

Idempotency (M3): every event carries an idempotency key (event type
plus event id). A key already processed or in progress is ignored as a
duplicate; one store lock serializes concurrent signups with the same
digest so only one lead is created; before each retry the consumer
asks the CRM for the digest, so a lead the CRM already accepted but
whose response was lost is recovered, never created twice. A dead
letter releases the claim so the same event can be redelivered.

member_flag is strictly boolean (M2): a missing or non-boolean flag
raises ValueError and the event is not processed. Phones are strictly
validated and digested with HMAC-SHA256 (M4); dead letters keep only
the event id, the event type and the phone digest, never the raw
phone or the raw event.

On failure the call is retried up to 5 times with exponential backoff;
after 5 consecutive failures the message goes to the dead-letter queue
and one record appears in the ops-backend alert list.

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


def _try_backfill(store, record_id, lead_id):
    """Backfill lead_id; a failing backfill never loses the lead.

    Returns True on success. On failure one ops alert is recorded and
    False is returned, so the caller still reports the lead outcome.
    """
    if not record_id:
        return False
    try:
        store.backfill(record_id, lead_id)
    except Exception as exc:  # noqa: BLE001 - backfill failure is data
        guard.record_alert(store, "lead_backfill_failed",
                           "lead_id 回填失败：%s" % exc)
        return False
    return True


def _save_crm_lead(store, payload, digest, lead_id):
    lead = {"id": lead_id, "phone_digest": digest,
            "status": "open", "source": "academy",
            "source_detail": payload["source_detail"],
            "industry_direction": payload["industry_direction"],
            "demand": payload["demand"]}
    store.save_lead(lead)
    return lead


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
    member = guard.is_member(event)
    digest = guard.phone_digest(event.get("phone"))
    key = guard.event_key(event)
    if key is None:
        raise ValueError("event_id is required: enrollment_id or "
                         "application_id missing")
    record_id = guard.event_record_id(event)
    finder = getattr(api, "find_by_digest", None)
    if not callable(finder):
        finder = None
    with store.lock:
        if store.claim_event(key) == "duplicate":
            prior = store.processed_events[key]
            return {"action": "duplicate_ignored",
                    "lead_id": prior.get("lead_id"),
                    "prior_action": prior.get("action"),
                    "lead_api_calls": api.calls}
        try:
            if member:
                store.finish_event(key, "skipped_member", None)
                return {"action": "skipped_member",
                        "lead_api_calls": api.calls}
            existing = guard.find_existing_lead(store, digest)
            if existing is not None:
                store.add_followup(
                    existing["id"], guard.followup_interaction_type(),
                    "同一手机号摘要第二次报名：只新增跟进记录，不新建线索")
                _try_backfill(store, record_id, existing["id"])
                store.finish_event(key, "followup_added", existing["id"])
                return {"action": "followup_added",
                        "lead_id": existing["id"],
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
                        if finder is not None:
                            crm_lead = finder(digest)
                            if crm_lead is not None:
                                lead = _save_crm_lead(
                                    store, payload, digest,
                                    crm_lead["lead_id"])
                                _try_backfill(store, record_id, lead["id"])
                                store.finish_event(key, "recovered",
                                                   lead["id"])
                                return {"action": "recovered",
                                        "lead_id": lead["id"],
                                        "attempts": attempts,
                                        "delays": delays,
                                        "lead_api_calls": api.calls}
                        delay = guard.backoff_seconds(attempts)
                        delays.append(delay)
                        sleep(delay)
                    continue
                lead = _save_crm_lead(store, payload, digest,
                                      created["lead_id"])
                _try_backfill(store, record_id, lead["id"])
                store.finish_event(key, "created", lead["id"])
                return {"action": "created", "lead_id": lead["id"],
                        "attempts": attempts, "delays": delays,
                        "lead_api_calls": api.calls}
            guard.record_dead_letter(store, event, attempts,
                                     str(last_error), digest=digest)
            guard.record_alert(store, "lead_sync_dead_letter",
                               "线索接口连续失败 %d 次，消息已进入死信队列"
                               % attempts)
            store.release_event(key)
            return {"action": "dead_letter", "attempts": attempts,
                    "delays": delays, "lead_api_calls": api.calls}
        except Exception:
            store.release_event(key)
            raise
