# AI accuracy test

Run 2026-11-21 12:00 with the real Aivana API (`scripts/ai_accuracy.py`). 12 synthetic free-text requests with an answer key.

| Measure | Result |
|---|---|
| Parse: fields correct | **100.0%** |
| Parse: requests fully correct | 12/12 |
| Parse: opponent | 12/12 |
| Parse: date | 12/12 |
| Parse: kickoff_local | 12/12 |
| Parse: players | 12/12 |
| Parse: coaches | 12/12 |
| Parse: staff | 12/12 |
| Parse: earliest_departure | 12/12 |
| Parse: budget_cap_usd | 12/12 |
| Parse: lodging_cap_per_night_usd | 12/12 |
| Recommendation picks a feasible package ID | 3/3 |
| Dollar amounts the AI invented in recommendations | 0 |
| Memo figures ($, times, dates, counts) that match the planner | 56/56 |
