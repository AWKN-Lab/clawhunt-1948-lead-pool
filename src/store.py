"""In-memory store for the S6-ACAD-023 lead-pool sample.

Only fictional test data. A lead is keyed by phone digest; an open lead
blocks creation of a second lead for the same digest. Follow-up records,
dead letters and ops alerts live here so tests can inspect them.
"""
from __future__ import annotations


class LeadStore:
    def __init__(self):
        self.leads = []          # dicts: id, phone_digest, status, source, ...
        self.followups = []      # dicts: lead_id, interaction_type, note
        self.dead_letters = []   # dicts: event, attempts, error
        self.alerts = []         # dicts: kind, detail
        self.backfills = {}      # enrollment_id / application_id -> lead_id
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

    def add_dead_letter(self, event, attempts, error):
        record = {"event": dict(event), "attempts": attempts, "error": error}
        self.dead_letters.append(record)
        return record

    def add_alert(self, kind, detail):
        record = {"kind": kind, "detail": detail}
        self.alerts.append(record)
        return record

    def backfill(self, record_id, lead_id):
        self.backfills[record_id] = lead_id
