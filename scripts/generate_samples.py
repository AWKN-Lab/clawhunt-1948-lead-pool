"""Generate the five sample run outputs under data/sample_outputs/.

Each scenario is one fictional enrollment/application event run through
the real consumer with the mock lead API. Outputs are JSON so a
reviewer can diff them without running code.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import load_fixtures, make_event, run  # noqa: E402


def dump(name, payload):
    out = ROOT / "data" / "sample_outputs" / (name + ".json")
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print("wrote %s" % out.name)


def main() -> int:
    fixtures = load_fixtures()
    by_scenario = {e["scenario"]: e for e in fixtures["enrollments"]}

    event = dict(by_scenario["first_signup"])
    result, api, store, _ = run(event)
    dump("01-first-signup-creates-lead",
         {"result": result, "api_calls": api.calls,
          "leads": store.leads, "followups": store.followups,
          "backfills": store.backfills})

    event = dict(by_scenario["second_signup_same_phone"])
    result2, _, _, _ = run(event, store=store, api=api)
    dump("02-second-signup-adds-followup-only",
         {"result": result2, "api_calls": api.calls,
          "leads": store.leads, "followups": store.followups})

    result, api, store, _ = run(dict(by_scenario["member_signup"]))
    dump("03-member-signup-zero-api-calls",
         {"result": result, "api_calls": api.calls, "leads": store.leads})

    result, api, store, _ = run(dict(by_scenario["api_fails_five_times"]),
                                fail_times=5)
    dump("04-five-failures-dead-letter",
         {"result": result, "api_calls": api.calls,
          "dead_letters": store.dead_letters, "alerts": store.alerts,
          "leads": store.leads})

    result, api, store, _ = run(dict(by_scenario["api_fails_four_times"]),
                                fail_times=4)
    dump("05-four-failures-then-success",
         {"result": result, "api_calls": api.calls,
          "dead_letters": store.dead_letters, "alerts": store.alerts,
          "leads": store.leads})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
