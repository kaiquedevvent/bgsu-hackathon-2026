# FalconAway · Away-Game Travel Planner

**Two Neurons | BGSU Hackathon 2026** — Project B, built on the Aivana API.

FalconAway helps BGSU athletics staff plan an away trip. It builds two or three complete travel
packages (bus, hotel, meals) from a data pack, prices them in code, checks them against BGSU
policies, and asks Aivana to recommend one and explain the tradeoffs. A person approves the final choice.

Main demo trip: **men's soccer at Bradley (Shea Stadium, Peoria, IL), Sat Oct 3, 2026, 7:00 PM CT**.

## How it works

1. **Request** — free text or form (opponent, players, coaches, staff, departure constraint, caps, preferences).
2. **Aivana call 1 (structured output)** — free text → JSON request. Guardrails flag numbers that do not
   appear in the text and match the opponent to the schedule. The user reviews the form before anything is computed.
3. **Date rule** — trips cannot be planned in the past. A past game can be *simulated* on the next equivalent
   weekday so that prices are current (clearly labelled in the UI).
4. **Live data** (`app/live.py`), each step streamed to the UI as it happens:
   - Route BGSU → stadium: **OpenRouteService**
   - Hotel prices for the night before the game: **SerpApi – Google Hotels**
   - Restaurants near the stadium: **OpenStreetMap (Overpass)**, per-person prices estimated by type
   - Drive times stadium → hotels/restaurants: **OpenRouteService matrix**
   Every call is cached in `data/cache/`; if an API or key is missing the app uses the cache, then the data pack, and says so.
5. **Python engine** (`app/engine.py`) — builds packages A (same day), B (balanced), C (comfort); counts
   buses and rooms, places meals on the timeline, prices everything, checks driver hours and BGSU policies.
6. **Aivana call 2 (structured output)** — reads only the computed summary and returns
   `recommended_option_id` (restricted to feasible IDs by the schema) plus pros/cons per option ID.
   Code checks every dollar amount the model mentions against the computed numbers.
7. **Human approval** — staff approve any feasible package and get an itinerary and next steps.

The model never supplies prices, distances or availability. **All costs are estimates.**

## Run it

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env               # macOS/Linux: cp .env.example .env
# paste your live key (ai_live_...) into .env
uvicorn app.main:app --reload
```

Open http://localhost:8000. Without keys the app still works on the data pack; the header shows what is live.

Check your keys: `python scripts/check_apis.py` (uses 1 SerpApi credit).

Tests (Aivana is mocked, no key needed): `pytest -q`
Data pack check: `python scripts/validate_datapack.py`

## Aivana features used

- Structured JSON output (`response_format` with JSON Schema) for request parsing and for the recommendation.
- `effort: low` for parsing; `max_tokens` on every call; compact prompts (the data pack is never sent to the model).
- Retries only on 429/502/504/network errors with Retry-After or 1-2-4-8 s backoff; friendly messages for 401/402/422.
- Key only in the backend via `AIVANA_API_KEY` in `.env` (ignored by Git).

## Data

See [`data/DATA.md`](data/DATA.md). Per the organizers' instruction at kickoff, each team built its own data pack.
Roster is synthetic. Schedule, approved charter vendors and BGSU policies are real and linked. Bus and hotel
prices are estimates labelled as such; restaurants are placeholders.

## Known limits

- Bus rates are benchmarks from a public university charter contract, not vendor quotes (charter companies have no public API).
- Hotel prices are public Google Hotels rates, not negotiated group rates. Restaurant prices are estimated by type.
- Driver hour limits and per diem values are assumptions to confirm.
- One vehicle type per package; relief drivers are not priced.
- Approvals are kept in memory (demo only).
