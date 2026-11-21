# FalconAway · Away-Game Travel Planner

![tests](https://github.com/kaiquedevvent/bgsu-hackathon-2026/actions/workflows/tests.yml/badge.svg)

**Team Two Neurons · 2026 BGSU Hackathon · Project B: Away-Game Travel Planner**, built on the Aivana MMI API.

FalconAway helps BGSU athletics staff plan an away trip in minutes instead of days. A coach writes the request
the way they talk ("NCAA game at Marshall on Sunday at 1 PM, 26 players, can't leave before 10 AM Saturday").
The app reads it with Aivana, then **its own code** builds two or three complete packages (buses, hotel rooms,
meals, timeline), prices them with **live data**, checks them against **BGSU travel policies and driver-hour
rules**, and Aivana recommends one and explains the tradeoffs. A person reviews every AI step and makes the
final choice. **Nothing is booked, and all costs are estimates.**

## Run it

Requires Python 3.10+.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt          # or: uv pip install -r requirements.txt
copy .env.example .env                   # macOS/Linux: cp .env.example .env
# put your keys in .env (only AIVANA_API_KEY is needed for the AI steps)
uvicorn app.main:app --reload            # or: uv run uvicorn app.main:app --reload
```

Open http://localhost:8000. The header shows which data sources are live.

| Command | What it does |
|---|---|
| `python scripts/check_apis.py` | Checks every external API with your keys (uses 2 SerpApi searches) |
| `pytest -q` | 70 tests; Aivana and the map APIs are mocked, so no key or network is needed. They also run on every push (GitHub Actions) |
| `python scripts/ai_accuracy.py` | AI accuracy test against the real Aivana API (~30k tokens), writes [`docs/ACCURACY.md`](docs/ACCURACY.md) |
| `python scripts/validate_datapack.py` | Checks the data pack: schema, every price has a source and date, roster is synthetic |

Without `SERPAPI_API_KEY` / `ORS_API_KEY` (or with `LIVE_DATA=0`) the app runs on the data pack and says so.
Tip for a demo: run the demo trip once beforehand; live results are cached in `data/cache/`, so the second run is instant.

## The flow (5 steps in the UI)

1. **Request**: free text (two example buttons) or a form.
2. **Review (human check)**: the AI fills the form; staff fix anything before a single number is computed.
   Code flags numbers that are not in the text, a weekday that does not match the date, past dates, departures
   after the game, and destinations that do not exist or are too far for a bus (shown in red, planning blocked).
3. **Planning**: each real step is streamed to the screen as it happens: route, hotel prices, restaurants,
   drive times, packages and BGSU rules.
4. **Compare**: three packages, A same-day, B balanced, C comfort, with costs, rest before the game,
   hotel distance and return time. Packages that fail a rule are shown greyed out with the fix and its cost
   (for example "add a relief driver, about +$1,021"), or listed as ruled out. Beside them is the **Aivana agent**:
   - "Recommend a package": structured recommendation restricted to feasible option IDs, pros and cons per ID.
   - **What-if chat**: "what if 3 players stay home?", "4 per room", "we can't leave before 6 PM", "cap lodging at $120".
     The AI turns the sentence into a structured change; **code** validates it, recomputes every package and shows
     a before/after table, whether the AI pick changed, and an Undo button. It refuses to change the opponent or date
     (that is a new trip) and explains when a change would make every package infeasible.
   - Questions about the plan are answered only from the computed facts.
5. **Trip plan**: map (hotel, team dinner, stadium), itinerary, **rooming list** (CSV for the hotel),
   next steps with a drafted quote email to the approved charter vendor and links to the BGSU policies,
   `.ics` calendar export, print/PDF, and a **streamed memo** for the approver with an automatic fact check.

**Trips** (button in the header, outside the 5 steps): every chosen plan is saved (`data/trips.json`), grouped by
month, against an editable **season travel budget**. Open a trip to see its plan and memo again (no new AI call), and
after the trip enter the **actual costs** (bus, hotel, meals): the app shows the difference per category and the
season total uses the actual cost where it exists.

## Aivana features used, and where

All calls go through the backend (`app/aivana.py`); the key is read from `AIVANA_API_KEY` and never reaches the browser.

| Feature | Aivana endpoint | Where | Output |
|---|---|---|---|
| Parse a free-text request | `/v1/generate` · **structured output** (JSON Schema) | `ai.parse_request` | fields + `missing` + `not_supported`, then human review |
| Recommend a package | `/v1/generate` · **structured output**, `recommended_option_id` is an enum of the feasible IDs only | `ai.recommend` | pick, headline, pros/cons per option ID, watch-outs |
| What-if agent | `/v1/generate` · **multi-turn chat** (`messages` with system/user/assistant) + **structured output** | `ai.whatif_interpret` | intent + list of changes from a closed list of fields, which code validates and applies |
| Trip memo | `/v1/generate:stream` · **streaming** (SSE relayed to the page) | `ai.memo_stream` | Markdown memo, then fact-checked |

**Token use is kept in check**: the model never sees the data pack or the roster, only a compact JSON summary
that code builds per call; `max_tokens` on every call and `effort: low` for parsing; the chat keeps the last
8 turns; facts are rebuilt each turn instead of growing the history; no files and no web search.
The agent panel shows the tokens used since the server started, per feature (`GET /api/usage`).

## How we keep the AI honest

- **Code does all the math**: buses, seats, rooms, meals, per diem, timeline, costs, differences between
  packages, driver hours, policy checks, rooming. The model only reads, chooses among IDs and explains.
- **Closed choices**: the recommendation schema only allows feasible option IDs; the what-if schema only allows
  a fixed list of fields and operations, and code checks each value against the editable ranges.
- **Money guard**: every dollar amount in the recommendation and in chat answers must be a value the app supplied
  (totals, cost lines, `extra_vs_cheapest_usd`, per traveler); otherwise the user sees a warning.
- **Memo fact check** (`app/factcheck.py`): after streaming, every $, clock time, date and counted quantity in the
  memo is compared with the planner's numbers. Anything else is highlighted in the memo.
- **Human review**: the parsed request is shown for review before any cost is computed; the final choice is always the user's.
- **Errors are handled**: retries with backoff and `Retry-After` on 429/502/504/network errors; clear messages
  for 401, 402 (empty token balance), 422.
- **Works without the AI**: planning, pricing and the BGSU checks never call Aivana, so the form path always works.
  If Aivana is down or out of credits, the recommendation falls back to a simple rule in code (clearly labelled
  "Rule-based pick (AI unavailable)"), the memo is written from a code template with the same facts, and the agent
  explains what still works.

## Accuracy test (Level 3)

`scripts/ai_accuracy.py` runs 12 synthetic free-text requests with an answer key (words for numbers, typos,
relative dates such as "next Saturday", missing years, budget caps), plus 3 recommendation and memo scenarios,
against the real API. Latest run (full table in [`docs/ACCURACY.md`](docs/ACCURACY.md)):

| Measure | Result |
|---|---|
| Parse: fields correct | **100%** (12/12 requests fully correct) |
| Recommendation picks a feasible package ID | 3/3 |
| Dollar amounts invented by the AI in recommendations | **0** |
| Memo figures ($, times, dates, counts) that match the planner | **56/56** |

The first run found two real issues: a date without a year was placed a year late, and the model computed price
differences on its own. We fixed both (prompt rule plus a code guard for the year; code now supplies the
differences) and re-ran the test.

## Live data and BGSU rules

| What | Source | Fallback |
|---|---|---|
| Route and drive time BGSU → stadium | OpenRouteService directions | data pack, then straight-line estimate |
| Hotel prices for the night before the game | SerpApi Google Hotels (hotels only, no rentals) | data pack (same city only) |
| Restaurants near the stadium | SerpApi Google Maps (price range when shown); OpenStreetMap Overpass as backup | data pack placeholders |
| Drive times stadium → hotels and restaurants | OpenRouteService matrix | straight-line estimate |
| Opponents not in our list | Wikipedia main-campus coordinates + OpenRouteService geocoding | refused with a clear message |

Every live answer is cached in `data/cache/` with its date. The UI labels each source as LIVE or ESTIMATE.

BGSU-specific rules in `data/policies.json` and the engine: only **BGSU-contracted charter vendors**; the BGSU
shuttle only within 50 miles; driver duty/driving limits with a priced relief driver; group meals replace per diem;
student travel registration; PCard for team travel; dated quotes as documentation; no trips in the past
(a past game can be simulated on the next equivalent date); same-day trips over 24 h are ruled out.

## Brief coverage

- **Level 1**: free-text or form request, structured parse, code-built packages with buses/rooms/meals/total,
  structured recommendation by option ID, costs from our own data.
- **Level 2**: what-if chat that updates the request and recomputes; streamed trip memo with itinerary.
- **Level 3**: all five options: rooming list; budget vs actual after the trip (Trips page); risk flags (late or tight arrival, driver hours, late return, 24 h+ day, over budget;
  meals are placed at least N hours before kickoff by rule);
  real driving distances from a public map service; exported itinerary (.ics, print/PDF); AI accuracy test.
- Editable settings: seats per bus, players and staff per room, meal allowance (breakfast/lunch/dinner), arrival
  and meal gaps, hotel distance limit, bus rate multiplier. Every setting shows where its default comes from.

## Data

See [`data/DATA.md`](data/DATA.md). The roster is **synthetic** (event rule): 26 players with positions and class
years, 3 coaches, 2 staff. Schedule, venues, approved charter vendors and BGSU policies are real and linked.

## Known limits

- **Costs are estimates.** Bus rates are benchmarks from a public university charter contract, not vendor quotes
  (charter companies have no public API). Hotel prices are public Google rates, not group rates. Restaurant prices
  come from Google's price range when shown, otherwise from an estimate by type.
- Nothing is booked; the app prepares the quote request and the approval memo.
- Return is always right after the game; longer stays are not planned yet. One vehicle type per package.
- The engine picks the cheapest BGSU-approved vehicle that fits everyone, so a long trip can get a mini coach without a
  restroom. A "restroom required over N hours" rule is the next thing we would add.
- Driver-hour limits and per diem values are assumptions to confirm with BGSU and the vendor.
- The fact check covers $, times, dates and counts, not every claim; that is why all numbers on screen come from code.
- Saved trips live in one local JSON file (single user, no database or sign-in); token counters are kept in memory; the public OpenStreetMap servers can be slow, so we use
  them only as a backup and never wait more than 25 s.
- The accuracy test has 12 cases; more cases would give a tighter estimate.

## Roadmap

Several things a production version would need already work here (live hotel prices, real routes, any opponent and
date, quote emails, calendar export). Next, in order:

1. **Next weeks**: restroom rule for long bus trips; official GSA per diem by city instead of default meal rates;
   stays longer than one night; more than one vehicle type per trip.
2. **Pilot with BGSU men's soccer**: real quotes from the BGSU-approved vendors replacing the benchmarks (the engine
   already takes rates as inputs); approval flow coach → athletics operations → finance using the memo;
   BGSU single sign-on and the real travel roster, with dietary needs visible only to staff who need them.
3. **All of BGSU Athletics**: every sport and vehicle size (vans for small teams), flights when a trip is beyond
   12 hours by bus, and a season view of the travel budget across teams.

**How we will know it works**: minutes from the coach's message to an approved plan; the gap between our estimate
and the final invoice per trip; how often a plan is approved without being redone.

## Project layout

```
app/        main.py (API) · engine.py (packages, costs, rules) · ai.py (Aivana prompts and guards)
            aivana.py (client: retries, streaming, usage) · whatif.py · factcheck.py · rooming.py · trips.py · live.py · datapack.py
static/     index.html · app.js · style.css · vendor/leaflet
data/       data pack (CSV/JSON), cache/, accuracy_report.json
scripts/    check_apis.py · ai_accuracy.py · validate_datapack.py · fetch_travel_times.py
tests/      pytest suite (AI and network mocked)
docs/       ACCURACY.md
```
