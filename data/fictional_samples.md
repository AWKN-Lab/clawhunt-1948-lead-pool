# Fictional test data

Every person, phone, course, company and term in this repository is
fictional and used only to exercise the consumer. Phones use the
138/139/150/151/136 ranges with obviously patterned numbers
(13800000001 and similar). No real personal data, no real company
data, no client names appear anywhere in this repository.

Fixtures (`data/fixtures.json`):

| ID | Scenario | Phone | Member |
|----|----------|-------|--------|
| ENR-0001 | first_signup | 13800000001 | no |
| ENR-0002 | second_signup_same_phone | 13800000001 | no |
| ENR-0003 | member_signup | 13900000002 | yes |
| ENR-0004 | api_fails_five_times | 15000000003 | no |
| ENR-0005 | api_fails_four_times | 15100000004 | no |
| APP-0001 | application_signup | 13600000005 | no |

Sample run outputs (`data/sample_outputs/`) are the JSON results of
running these fixtures through the real consumer with the mock lead
API. Regenerate them with `python3 scripts/generate_samples.py`.
