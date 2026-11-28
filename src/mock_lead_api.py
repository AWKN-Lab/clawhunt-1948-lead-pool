"""Mock of the lead API POST /api/internal/leads.

The mock counts every call, records every payload, and can be told to
fail the first N calls (or every call) so retry and dead-letter behaviour
is observable. Production replaces this with the real S2-CRM endpoint;
see README for the handover point.
"""
from __future__ import annotations


class LeadApiError(Exception):
    pass


class MockLeadApi:
    def __init__(self, fail_times=0):
        self.fail_times = fail_times
        self.calls = 0
        self.created = []   # payloads accepted
        self._seq = 0

    def create_lead(self, payload):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise LeadApiError("mock lead API failure on call %d" % self.calls)
        self._seq += 1
        lead = {"lead_id": "L-%04d" % self._seq}
        self.created.append(dict(payload))
        return lead
