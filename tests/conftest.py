"""Shared fixtures for the S6-ACAD-023 lead-pool tests.

All people, phones, courses and companies are fictional. Phones use
the 138/139/150/151 ranges reserved here for test data only.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

# Tests and sample scripts run with a test-only HMAC key. Production
# never defaults: guard.phone_digest raises when the variable is
# absent, and this default only applies where conftest is imported.
os.environ.setdefault(
    "LEAD_PHONE_HMAC_KEY",
    "test-only-hmac-key-1948-do-not-use-in-production")

from src.lead_pool import handle_event
from src.mock_lead_api import MockLeadApi
from src.store import LeadStore


def load_fixtures():
    path = Path(__file__).resolve().parents[1] / "data" / "fixtures.json"
    return json.loads(path.read_text(encoding="utf-8"))


def make_event(**overrides):
    event = {
        "type": "academy.enrollment.created",
        "member_flag": False,
        "phone": "13800000001",
        "course_no": "ACAD-101",
        "term_id": "T-2026-11",
        "category": "公开课",
        "track_tags": ["智能制造"],
        "course_name": "智能制造公开课",
        "enrollment_id": "ENR-0001",
    }
    event.update(overrides)
    return event


def run(event, fail_times=0, store=None, api=None):
    store = store or LeadStore()
    api = api or MockLeadApi(fail_times=fail_times)
    delays = []
    result = handle_event(event, api, store, sleep=delays.append)
    return result, api, store, delays
