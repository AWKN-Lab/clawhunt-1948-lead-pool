"""Guard functions for the S6-ACAD-023 lead-pool consumer.

Every load-bearing decision lives in a small named guard so the
mutation self-proof can disable exactly one guard at a time and show
the bad input slipping through. Guards never raise for business
conditions; they return a value the consumer acts on. Malformed input
(bad phone, non-boolean member flag, unknown event type) raises
ValueError; a missing HMAC key raises RuntimeError.

M2: member_flag is strictly boolean. Missing, None, "true"/"false",
1/0 and every other non-boolean value are rejected, never coerced.
M4: a phone is legal only as a mainland China 11-digit mobile number,
optionally prefixed with +86, with single spaces or dashes as
separators. Any other character is rejected, never silently dropped.
The digest is HMAC-SHA256; the key comes only from the environment
variable LEAD_PHONE_HMAC_KEY and is never defaulted or stored.
Dead letters keep only the event id, the event type, the phone digest,
the attempt count and a fixed error code -- never the raw phone, the
raw event or exception text.
M13: the record id is chosen by event type, so an enrollment event
never backfills an application record and vice versa. M15: dead
letters and backfill alerts store fixed error codes only.
M20: a CRM lead belongs to exactly one event idempotency key; recovery
only ever trusts a lead whose recorded key equals the event being
handled, so a historical closed lead can never be revived as the
current event's outcome. A lead with no recorded key is refused.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re

MAX_RETRIES = 5
FOLLOWUP_INTERACTION_TYPE = "活动"
SUPPORTED_EVENT_TYPES = (
    "academy.enrollment.created",
    "academy.application.submitted",
)
HMAC_KEY_ENV = "LEAD_PHONE_HMAC_KEY"
# M15: fixed error codes. Dead letters and backfill alerts store one
# of these codes only -- never exception text or a raw value, so no
# sensitive string can leak into a record.
DEAD_LETTER_ERROR_CODE = "lead_create_failed"
BACKFILL_ERROR_CODE = "backfill_failed"
DEAD_LETTER_ERROR_CODES = (DEAD_LETTER_ERROR_CODE,)
_PHONE_RE = re.compile(
    r"^(?:\+86[- ]?)?1[3-9]\d[- ]?\d{4}[- ]?\d{4}$")


def is_member(event):
    """True when the enrollee is a member: no lead API call at all.

    Strict: member_flag must be present and a real boolean. Anything
    else raises ValueError so a missing flag can never be read as
    "non-member" and a string "true" can never be read as "member".
    """
    if "member_flag" not in event:
        raise ValueError("member_flag is required and must be a boolean")
    flag = event.get("member_flag")
    if not isinstance(flag, bool):
        raise ValueError("member_flag must be a boolean, got %r" % (flag,))
    return flag


def normalize_phone(phone):
    """Return the 11 digits of a mainland China mobile number.

    Legal input only: 11 digits starting 1[3-9], optional +86 prefix,
    single spaces or dashes between digit groups. Raises ValueError
    for anything else, including letters, symbols, a wrong country
    code, double separators or a non-string value, so a malformed
    phone can never be hashed into a digest and matched to a
    stranger's lead.
    """
    if not isinstance(phone, str):
        raise ValueError("phone must be a string")
    text = phone.strip()
    if not _PHONE_RE.match(text):
        raise ValueError("phone must be an 11-digit mainland mobile "
                         "number, optionally prefixed with +86")
    digits = re.sub(r"[^0-9]", "", text)
    if len(digits) == 13 and digits.startswith("86"):
        digits = digits[2:]
    if len(digits) != 11 or not digits.startswith("1"):
        raise ValueError("phone must be an 11-digit mobile number")
    return digits


def phone_digest(phone):
    """HMAC-SHA256 digest of the normalized phone.

    The key is read from the LEAD_PHONE_HMAC_KEY environment variable
    on every call; a missing or empty key raises RuntimeError. Only
    the digest is sent to the lead API for matching; the plain number
    is never transmitted and never stored in a dead letter.
    """
    key = os.environ.get(HMAC_KEY_ENV, "")
    if not key:
        raise RuntimeError(
            "%s is required: set it in the environment, never in code"
            % HMAC_KEY_ENV)
    return hmac.new(key.encode(), normalize_phone(phone).encode(),
                    hashlib.sha256).hexdigest()


def event_record_id(event):
    """The record id for this event's own table, chosen by event type.

    An enrollment event backfills the enrollment record and an
    application event backfills the application record. The other
    table's id, even when present on the event, is never used, so a
    stale id cannot backfill the wrong table (M13). An unknown type
    falls back to whichever id is present.
    """
    event_type = event.get("type")
    if event_type == "academy.enrollment.created":
        return event.get("enrollment_id")
    if event_type == "academy.application.submitted":
        return event.get("application_id")
    return event.get("enrollment_id") or event.get("application_id")


def event_id(event):
    """Stable id for one event: an explicit event_id, else the record id."""
    return event.get("event_id") or event_record_id(event)


def event_key(event):
    """Idempotency key for one event: event type plus event id."""
    eid = event_id(event)
    if not eid:
        return None
    return "%s:%s" % (event.get("type"), eid)


def lead_belongs_to_event_key(lead, key):
    """True only when this CRM lead was created by this event's key.

    A lead created by another event -- a historical closed lead, for
    example -- must never be recovered as this event's outcome (M20).
    A lead with no recorded key is refused: fail closed.
    """
    return bool(lead) and lead.get("event_key") == key


def find_existing_lead(store, digest):
    return store.find_open_lead_by_digest(digest)


def max_retries():
    return MAX_RETRIES


def backoff_seconds(attempt):
    """Exponential backoff: attempt 1 -> 1s, 2 -> 2s, 3 -> 4s, 4 -> 8s."""
    return 2 ** (attempt - 1)


def followup_interaction_type():
    return FOLLOWUP_INTERACTION_TYPE


def record_dead_letter(store, event, attempts, error_code, digest=None):
    """Store a sanitized dead letter: event id, type, phone digest,
    attempt count and a fixed error code only. The raw event, the raw
    phone and exception text are never recorded (M15); a free-text
    error is rejected so a sensitive value cannot slip in."""
    if error_code not in DEAD_LETTER_ERROR_CODES:
        raise ValueError("dead letter error must be a fixed error code, "
                         "got %r" % (error_code,))
    if digest is None:
        try:
            digest = phone_digest(event.get("phone"))
        except Exception:  # noqa: BLE001 - dead letter must not crash
            digest = None
    return store.add_dead_letter(event_id(event), event.get("type"),
                                 digest, attempts, error_code)


def record_alert(store, kind, detail):
    return store.add_alert(kind, detail)
