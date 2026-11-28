"""Guard functions for the S6-ACAD-023 lead-pool consumer.

Every load-bearing decision lives in a small named guard so the
mutation self-proof can disable exactly one guard at a time and show
the bad input slipping through. Guards never raise for business
conditions; they return a value the consumer acts on. Only malformed
input (bad phone) raises ValueError.
"""
from __future__ import annotations

import hashlib

MAX_RETRIES = 5
FOLLOWUP_INTERACTION_TYPE = "活动"
SUPPORTED_EVENT_TYPES = (
    "academy.enrollment.created",
    "academy.application.submitted",
)


def is_member(event):
    """True when the enrollee is a member: no lead API call at all."""
    return bool(event.get("member_flag"))


def normalize_phone(phone):
    """Return the 11 digits of a fictional mainland mobile number.

    Raises ValueError for anything that is not exactly 11 digits, so a
    malformed phone can never be hashed into a digest and matched to a
    stranger's lead.
    """
    if phone is None:
        raise ValueError("phone is required")
    digits = "".join(ch for ch in str(phone) if ch.isdigit())
    if len(digits) != 11 or not digits.startswith("1"):
        raise ValueError("phone must be an 11-digit mobile number")
    return digits


def phone_digest(phone):
    """SHA-256 digest of the normalized phone. Only the digest is sent
    to the lead API for matching; the plain number is never transmitted."""
    return hashlib.sha256(normalize_phone(phone).encode()).hexdigest()


def find_existing_lead(store, digest):
    return store.find_open_lead_by_digest(digest)


def max_retries():
    return MAX_RETRIES


def backoff_seconds(attempt):
    """Exponential backoff: attempt 1 -> 1s, 2 -> 2s, 3 -> 4s, 4 -> 8s."""
    return 2 ** (attempt - 1)


def followup_interaction_type():
    return FOLLOWUP_INTERACTION_TYPE


def record_dead_letter(store, event, attempts, error):
    return store.add_dead_letter(event, attempts, error)


def record_alert(store, kind, detail):
    return store.add_alert(kind, detail)
