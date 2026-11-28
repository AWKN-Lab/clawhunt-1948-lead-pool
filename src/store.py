"""In-memory store for the S6-ACAD-023 lead-pool sample.

Only fictional test data. A lead is keyed by phone digest; an open lead
blocks creation of a second lead for the same digest. Follow-up records,
dead letters and ops alerts live here so tests can inspect them.

Idempotency (M3): processed_events maps an event key to its outcome,
in_progress_events holds keys currently being handled. A key is
claimed before handling and marked processed only on a final outcome
(created, follow-up, recovered, skipped member); a dead letter
releases the claim so the same event can be redelivered and retried.
Dead letters never hold a raw phone or a raw event: only the event
id, the event type, the phone digest, the attempt count and a fixed
error code (M15).
"""
from __future__ import annotations

import threading


class LeadStore:
    def __init__(self):
        self.leads = []          # dicts: id, phone_digest, status, source, ...
        self.followups = []      # dicts: lead_id, interaction_type, note
        self.dead_letters = []   # dicts: event_id, event_type, phone_digest, attempts, error
        self.alerts = []         # dicts: kind, detail
        self.backfills = {}      # enrollment_id / application_id -> lead_id
        self.processed_events = {}  # event key -> {"action": ..., "lead_id": ...}
        self.in_progress_events = set()  # event keys currently handled
        self.lock = threading.Lock()
        self._seq = 0

    def next_lead_id(self):
        self._seq += 1
        return "L-%04d" % self._seq

    def find_open_lead_by_digest(self, digest):
        for lead in self.leads:
            if lead["phone_digest"] == digest and lead["status"] != "closed":
                return lead
        return None

    def save_lead(self, lead):
        self.leads.append(lead)
        return lead

    def add_followup(self, lead_id, interaction_type, note):
        record = {"lead_id": lead_id, "interaction_type": interaction_type,
                  "note": note}
        self.followups.append(record)
        return record

    def claim_event(self, key):
        """Claim an event key. Returns "new", or "duplicate" when the
        key was already processed or is currently being handled."""
        if key in self.processed_events or key in self.in_progress_events:
            return "duplicate"
        self.in_progress_events.add(key)
        return "new"

    def finish_event(self, key, action, lead_id):
        self.in_progress_events.discard(key)
        self.processed_events[key] = {"action": action, "lead_id": lead_id}

    def release_event(self, key):
        """Release a claim without marking it processed, so the same
        event can be redelivered (used after a dead letter)."""
        self.in_progress_events.discard(key)

    def add_dead_letter(self, event_id, event_type, phone_digest,
                        attempts, error):
        record = {"event_id": event_id, "event_type": event_type,
                  "phone_digest": phone_digest, "attempts": attempts,
                  "error": error}
        self.dead_letters.append(record)
        return record

    def has_dead_letter(self, event_id, event_type):
        """True when this event already dead-lettered once: a later
        delivery is a redelivery, and a CRM lead for its digest may
        already belong to the earlier attempt (M14)."""
        return any(d["event_id"] == event_id
                   and d["event_type"] == event_type
                   for d in self.dead_letters)

    def add_alert(self, kind, detail):
        record = {"kind": kind, "detail": detail}
        self.alerts.append(record)
        return record

    def backfill(self, record_id, lead_id):
        self.backfills[record_id] = lead_id
