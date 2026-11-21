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
3. **Python engine** (`app/engine.py`) — builds packages A (same day), B (balanced), C (comfort); counts
   buses and rooms, places meals on the timeline, prices everything, checks driver hours and BGSU policies.
4. **Aivana call 2 (structured output)** — reads only the computed summary and returns
   `recommended_option_id` (restricted to feasible IDs by the schema) plus pros/cons per option ID.
   Code checks every dollar amount the model mentions against the computed numbers.
5. **Human approval** — staff approve any feasible package; the app records whether it matched the AI.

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

Open http://localhost:8000. Without a key, the form path still works; AI buttons explain what is missing.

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

- Prices are estimates, not vendor quotes. Drive times are estimates until `scripts/fetch_travel_times.py` is run.
- Driver hour limits and per diem values are assumptions to confirm.
- One vehicle type per package; relief drivers are not priced.
- Approvals are kept in memory (demo only).
