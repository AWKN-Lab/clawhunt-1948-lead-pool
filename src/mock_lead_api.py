"""Mock of the lead API POST /api/internal/leads.

The mock counts every call, records every payload, and can be told to
fail the first N calls (or every call) so retry and dead-letter behaviour
is observable. Production replaces this with the real S2-CRM endpoint;
see README for the handover point.

server_leads is the CRM-side state: a lead the CRM accepted stays
there even when the response is lost, so find_by_digest lets the
consumer recover instead of creating a duplicate on retry.
"""
from __future__ import annotations


class LeadApiError(Exception):
    pass


class MockLeadApi:
    def __init__(self, fail_times=0):
        self.fail_times = fail_times
        self.calls = 0
        self.created = []   # payloads accepted
        self.server_leads = []  # CRM-side leads: {"lead_id", "phone_digest"}
        self._seq = 0

    def create_lead(self, payload):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise LeadApiError("mock lead API failure on call %d" % self.calls)
        self._seq += 1
        lead = {"lead_id": "L-%04d" % self._seq}
        self.created.append(dict(payload))
        self.server_leads.append({"lead_id": lead["lead_id"],
                                  "phone_digest": payload["phone_digest"]})
        return lead

    def find_by_digest(self, digest):
        """Return the CRM-side lead for a digest, or None.

        The most recent match wins: when an earlier event's lead and
        a lead this run just created share a digest, recovery must
        see the new one, not the old one (M14).
        """
        for lead in reversed(self.server_leads):
            if lead["phone_digest"] == digest:
                return dict(lead)
        return None
