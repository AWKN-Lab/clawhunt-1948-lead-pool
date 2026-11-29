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
the event id, the event type, the phone digest, the attempt count
and a fixed error code, never the raw phone, the raw event or
exception text (M15).

M13: the record id is chosen by event type, and a member event is
skipped before any phone digest is computed, so a member event with
no phone or no HMAC key is skipped without error. M14: a lead the
CRM already accepted is recovered after the last failure as well as
on redelivery after a dead letter, so a replay with the same
idempotency key never creates a duplicate. M20: the CRM create and
both recovery queries are bound to the event idempotency key -- the
payload carries the key, the CRM records it on the lead, and a lead
is recovered only when its recorded key equals the event being
handled, so a historical closed lead is never revived as the current
event's outcome.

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
        # M20: the event idempotency key travels with the create, so
        # the CRM records which event created the lead.
        "event_key": guard.event_key(event),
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
    except Exception:  # noqa: BLE001 - backfill failure is data
        # M15: the alert stores the fixed error code only, never the
        # exception text, so no raw value leaks into the record.
        guard.record_alert(store, "lead_backfill_failed",
                           guard.BACKFILL_ERROR_CODE)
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


def _recover_lead(store, payload, digest, record_id, key, lead_id,
                  attempts, delays, api):
    """Save a CRM lead the consumer did not create in this run and
    finish the event as recovered, without a new create call."""
    lead = _save_crm_lead(store, payload, digest, lead_id)
    _try_backfill(store, record_id, lead["id"])
    store.finish_event(key, "recovered", lead["id"])
    return {"action": "recovered", "lead_id": lead["id"],
            "attempts": attempts, "delays": delays,
            "lead_api_calls": api.calls}


def _find_crm_lead(finder, digest, key):
    """Query the CRM for a digest, bound to this event's key.

    A finder that accepts the key filters on it; a legacy finder
    that takes only the digest still works, and the caller verifies
    the returned lead's event key before trusting it (M20).
    """
    if finder is None:
        return None
    try:
        return finder(digest, key)
    except TypeError:
        return finder(digest)


def _try_recover(store, finder, payload, digest, record_id, key,
                 attempts, delays, api, pre_existing_id=None):
    """Recover a lead the CRM accepted during this run, without a new
    create.

    Returns a "recovered" result dict when the CRM holds a lead for
    the digest that was created by this event's key and was not
    there before this run, else None. A lead that already existed
    before the run (pre_existing_id) belongs to an earlier event --
    a closed lead, for example -- and must never be mistaken for
    this run's create (M14); a lead whose recorded key is not this
    event's key is refused as well, even when the lookup itself did
    not filter on the key (M20). Called after every failed attempt,
    including the last one, so a response lost on attempt 5 still
    recovers instead of dead-lettering.
    """
    if finder is None:
        return None
    crm_lead = _find_crm_lead(finder, digest, key)
    if crm_lead is None:
        return None
    if not guard.lead_belongs_to_event_key(crm_lead, key):
        return None
    if crm_lead["lead_id"] == pre_existing_id:
        return None
    return _recover_lead(store, payload, digest, record_id, key,
                         crm_lead["lead_id"], attempts, delays, api)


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
                # M13: skip before any phone digest is computed, so a
                # member event with no phone or no HMAC key is
                # skipped without error and without an HMAC call.
                store.finish_event(key, "skipped_member", None)
                return {"action": "skipped_member",
                        "lead_api_calls": api.calls}
            digest = guard.phone_digest(event.get("phone"))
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
            # Snapshot what the CRM held before this run, bound to
            # this event's key. A lead already there that was created
            # by another event belongs to that earlier event, not to
            # this run's create.
            pre_existing = (_find_crm_lead(finder, digest, key)
                            if finder is not None else None)
            if (pre_existing is not None
                    and guard.lead_belongs_to_event_key(pre_existing, key)
                    and store.has_dead_letter(guard.event_id(event),
                                              event_type)):
                # M14 redelivery, M20 key binding: this event
                # dead-lettered before and the CRM already holds a
                # lead created by this event's own key, so recover it
                # instead of creating a second one. A historical
                # lead with another key is never recovered here.
                return _recover_lead(store, payload, digest, record_id,
                                     key, pre_existing["lead_id"],
                                     0, [], api)
            pre_existing_id = (pre_existing["lead_id"]
                               if pre_existing is not None else None)
            attempts = 0
            delays = []
            while attempts < guard.max_retries():
                attempts += 1
                try:
                    created = api.create_lead(payload)
                except LeadApiError:
                    # M14: recover on every failure, including the
                    # last attempt, before deciding to retry or
                    # dead-letter.
                    recovered = _try_recover(store, finder, payload,
                                             digest, record_id, key,
                                             attempts, delays, api,
                                             pre_existing_id)
                    if recovered is not None:
                        return recovered
                    if attempts < guard.max_retries():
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
                                     guard.DEAD_LETTER_ERROR_CODE,
                                     digest=digest)
            guard.record_alert(store, "lead_sync_dead_letter",
                               "线索接口连续失败 %d 次，消息已进入死信队列"
                               % attempts)
            store.release_event(key)
            return {"action": "dead_letter", "attempts": attempts,
                    "delays": delays, "lead_api_calls": api.calls}
        except Exception:
            store.release_event(key)
            raise
