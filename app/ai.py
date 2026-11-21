"""The two Aivana steps: (1) free text -> trip request, (2) computed packages -> recommendation.

The model only reads and explains. Guardrails in code check everything it returns.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

from . import aivana, datapack, dates, factcheck
from .engine import summary_for_model

# ---------- Step 1: parse the request ----------

PARSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "opponent": {"type": "string", "description": "Opponent school as written, e.g. 'Bradley'. Empty if not stated."},
        "date": {"type": "string", "description": "Game date YYYY-MM-DD. If the year is missing, use the next upcoming date after today. Empty if not stated."},
        "kickoff_local": {"type": "string", "description": "Kickoff time HH:MM (24h) local to the venue if stated, else empty."},
        "game_weekday_stated": {"type": "string", "description": "Weekday the text gives for the GAME (e.g. 'Saturday'), else empty."},
        "players": {"type": "integer", "description": "Number of players traveling. 0 if not stated."},
        "coaches": {"type": "integer", "description": "Number of coaches. 0 if not stated."},
        "staff": {"type": "integer", "description": "Number of other staff. 0 if not stated."},
        "earliest_departure": {"type": "string", "description": "Earliest departure as YYYY-MM-DDTHH:MM (Bowling Green time) if stated, resolved relative to the game date (e.g. 'Friday' = the Friday before the game). Else empty."},
        "budget_cap_usd": {"type": "number", "description": "Total budget cap if stated, else 0."},
        "lodging_cap_per_night_usd": {"type": "number", "description": "Max price per hotel room per night if stated, else 0."},
        "no_fast_food": {"type": "boolean"},
        "preferred_cuisines": {"type": "array", "items": {"type": "string"}},
        "breakfast_included": {"type": "boolean", "description": "True only if the user asks for hotel breakfast."},
        "missing": {"type": "array", "items": {"type": "string"}, "description": "Names of required fields the text did not state."},
        "not_supported": {"type": "array", "items": {"type": "string"},
                          "description": "Only travel requirements in the text that no field above can hold (e.g. 'stay 9 days', 'fly instead of bus'). Empty if none."},
    },
    "required": ["opponent", "date", "kickoff_local", "game_weekday_stated", "players", "coaches", "staff", "earliest_departure", "budget_cap_usd",
                 "lodging_cap_per_night_usd", "no_fast_food", "preferred_cuisines", "breakfast_included", "missing", "not_supported"],
}

PARSE_SYSTEM = (
    "You extract a sports team travel request into JSON. Copy only what the text states. "
    "Never invent numbers, dates, prices or names. Use 0 or an empty string when something is not stated, "
    "and list it in 'missing'. List anything you could not place in a field in 'not_supported'. "
    "Times are local to Bowling Green, Ohio unless the text says otherwise. "
    "If a date has no year, use its next occurrence on or after today (never a year later than needed)."
)


def _context() -> str:
    venues = ", ".join(f"{v['opponent']} ({v['city']}, {v['state']})" for v in datapack.load()["venues"])
    return (f"Today is {dates.today():%A, %Y-%m-%d}. Opponents with saved venues (others are allowed too): {venues}.")


def parse_request(text: str) -> dict:
    text = (text or "").strip()
    if not text:
        raise ValueError("Write the trip request first.")
    if len(text) > 2000:
        raise ValueError("The request is too long (max 2,000 characters).")
    prompt = f"{_context()}\n\nTrip request:\n\"\"\"{text}\"\"\""
    res = aivana.structured(prompt, PARSE_SYSTEM, PARSE_SCHEMA, max_tokens=500, effort="low", feature="parse request")
    d = res["data"]

    # Guardrails: normalize, then check what the model returned against the text and the schedule.
    warnings = []
    req = {
        "opponent": d.get("opponent", "").strip(),
        "date": _iso_date(d.get("date")),
        "kickoff_local": _hhmm(d.get("kickoff_local")),
        "players": max(0, int(d.get("players", 0))),
        "coaches": max(0, int(d.get("coaches", 0))),
        "staff": max(0, int(d.get("staff", 0))),
        "earliest_departure": _iso_minutes(d.get("earliest_departure")),
        "budget_cap_usd": d.get("budget_cap_usd") or None,
        "lodging_cap_per_night_usd": d.get("lodging_cap_per_night_usd") or None,
        "preferences": {
            "no_fast_food": bool(d.get("no_fast_food")),
            "preferred_cuisines": [c for c in d.get("preferred_cuisines", []) if isinstance(c, str)][:5],
            "breakfast_included": bool(d.get("breakfast_included")),
        },
    }
    for field in ("players", "coaches", "staff"):
        n = req[field]
        if n and str(n) not in text:
            warnings.append(f"'{field} = {n}' does not appear in your text. Please check it.")
    for field in ("budget_cap_usd", "lodging_cap_per_night_usd"):
        v = req[field]
        if v and not re.search(rf"\b{int(v):,}\b|\b{int(v)}\b", text):
            warnings.append(f"'{field} = {v:,.0f}' does not appear in your text. Please check it.")
    errors = []
    venue = datapack.find_venue(req["opponent"])
    if venue:
        req["opponent"] = venue["opponent"]  # canonical name; the date is never replaced
    if req["opponent"]:
        from .engine import check_destination
        dest = check_destination(req["opponent"])
        if not dest["ok"]:
            errors.append(dest["message"])
        elif dest.get("geocoded"):
            warnings.append(f"{req['opponent']} is not a saved venue. Located automatically: {dest['message']}")
    req["date"], req["earliest_departure"], fixed = _fix_missing_year(text, req["date"], req["earliest_departure"])
    if fixed:
        warnings.append(f"No year in your text, so we used the next {fixed}. Please check the date.")
    if d.get("date") and not req["date"]:
        warnings.append(f"Could not read the game date '{d['date']}'. Please enter it.")
    if req["date"]:
        gd = date.fromisoformat(req["date"])
        if gd < dates.today():
            warnings.append(f"{gd:%a %b %d, %Y} is in the past. You can simulate it on the next equivalent date.")
        stated = (d.get("game_weekday_stated") or "").strip().lower()
        if stated and stated[:3] != f"{gd:%a}".lower():
            warnings.append(f"You wrote {stated.title()}, but {gd:%b %d, %Y} is a {gd:%A}. Please check the date.")
        if req["earliest_departure"] and req["earliest_departure"][:10] > req["date"]:
            warnings.append("The earliest departure is after the game date. Please check it.")
    for item in [x for x in d.get("not_supported", []) if "opponent" not in x.lower() and "list" not in x.lower()][:5]:
        warnings.append(f"FalconAway cannot plan this yet: {item}. The packages assume a return right after the game.")
    # Only required fields count as "missing"; caps and preferences are optional.
    missing = [m for m in d.get("missing", []) if m in ("opponent", "date", "players", "coaches", "staff")]
    if not req["players"] and "players" not in missing:
        missing.append("players")
    return {"request": req, "missing": missing, "warnings": warnings, "errors": errors,
            "usage": res["usage"], "request_id": res["request_id"]}


def _fix_missing_year(text: str, game: str | None, depart: str | None):
    """The text has no year but the AI picked one too far ahead (e.g. 'dec 5' -> next year's Dec 5).
    Code moves the game to its next occurrence; the departure moves by whole weeks so its weekday stays right."""
    if not game or re.search(r"\b20\d\d\b", text):
        return game, depart, None
    g, today = date.fromisoformat(game), dates.today()
    try:
        earlier = g.replace(year=g.year - 1)
    except ValueError:  # Feb 29
        return game, depart, None
    if earlier < today:
        return game, depart, None
    weeks = round((g - earlier).days / 7)
    new_depart = None
    if depart:
        dd = datetime.fromisoformat(depart) - timedelta(weeks=weeks)
        new_depart = dd.strftime("%Y-%m-%dT%H:%M")
    return earlier.isoformat(), new_depart, f"{earlier:%b %d, %Y}"


def _iso_date(v):
    try:
        return date.fromisoformat(str(v)[:10]).isoformat() if v else None
    except ValueError:
        return None


def _hhmm(v):
    try:
        return datetime.strptime(str(v)[:5], "%H:%M").strftime("%H:%M") if v else None
    except ValueError:
        return None


def _iso_minutes(v):
    """Normalize to YYYY-MM-DDTHH:MM (what the form's datetime input accepts)."""
    try:
        return datetime.fromisoformat(str(v).replace(" ", "T")).strftime("%Y-%m-%dT%H:%M") if v else None
    except ValueError:
        return None


# ---------- Step 2: recommend one package ----------

RECOMMEND_SYSTEM = (
    "You advise BGSU athletics staff choosing an away-game travel package. "
    "Use only the facts in the JSON. Do not add prices, distances, availability or rules that are not in it. "
    "Recommend exactly one feasible package and explain tradeoffs for every package, referring to packages by ID. "
    "Weigh player rest and game readiness, schedule risk, budget and policy issues. "
    "If you mention money, copy a dollar value exactly as given (totals, costs, extra_vs_cheapest_usd, per_traveler_usd); "
    "never add, subtract or round. Keep each pro and con under 15 words. "
    "For a package that is not feasible, say what would make it work (would_work_with)."
)


def recommend_schema(all_ids: list[str], feasible_ids: list[str]) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "recommended_option_id": {"type": "string", "enum": feasible_ids},
            "headline": {"type": "string", "description": "One sentence: which package and why."},
            "options": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "id": {"type": "string", "enum": all_ids},
                        "pros": {"type": "array", "items": {"type": "string"}},
                        "cons": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["id", "pros", "cons"],
                },
            },
            "watch_outs": {"type": "array", "items": {"type": "string"}, "description": "Up to 3 things staff should check before booking."},
        },
        "required": ["recommended_option_id", "headline", "options", "watch_outs"],
    }


MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")


def recommend(result: dict, priorities: str = "") -> dict:
    pkgs = result["packages"]
    feasible = [p["id"] for p in pkgs if p["feasible"]]
    if not feasible:
        raise ValueError("No package is feasible with these settings, so there is nothing to recommend.")
    summary = summary_for_model(result)
    prompt = "Packages (computed by the app):\n" + json.dumps(summary, separators=(",", ":"))
    if priorities.strip():
        prompt += f"\n\nStaff priorities: {priorities.strip()[:300]}"
    res = aivana.structured(prompt, RECOMMEND_SYSTEM, recommend_schema([p["id"] for p in pkgs], feasible), max_tokens=900,
                            feature="recommend")
    d = res["data"]

    # Guardrails
    warnings = []
    if d["recommended_option_id"] not in feasible:  # schema enum should prevent this; double-check anyway
        raise ValueError("The AI recommended a package that is not feasible.")
    seen = {o["id"] for o in d["options"]}
    for p in pkgs:
        if p["id"] not in seen:
            d["options"].append({"id": p["id"], "pros": [], "cons": ["(The AI gave no explanation for this package.)"]})
    known = {n for n in factcheck.known_numbers(summary) if n >= 5}  # every dollar value the app gave the model
    texts = [d["headline"], *d["watch_outs"], *(s for o in d["options"] for s in o["pros"] + o["cons"])]
    for t in texts:
        for m in MONEY.findall(t):
            amount = float(m.replace(",", ""))
            if not any(abs(amount - k) <= 1 for k in known):
                warnings.append(f"The AI mentioned ${m}, which the app did not compute. Trust the cost table.")
    return {"recommendation": d, "warnings": warnings, "usage": res["usage"], "request_id": res["request_id"]}


# ---------- Step 3 (Level 2): streamed trip memo for the approver ----------

MEMO_SYSTEM = (
    "You write a short trip memo that BGSU athletics staff will send to the person who approves team travel. "
    "Use only the facts in the JSON. Do not add prices, times, names or rules that are not in it, and do not do new math. "
    "Format in Markdown with these headings: Summary, Itinerary, Estimated costs, Policies and checks, Next steps. "
    "Say clearly that nothing has been booked and that costs are estimates. Maximum 230 words."
)


def memo_facts(result: dict, pkg: dict) -> dict:
    return {
        "game": {k: result["game"][k] for k in ("opponent", "venue", "city", "state", "date", "kickoff_local", "simulated")},
        "travelers": result["travelers"],
        "package": {"id": pkg["id"], "name": pkg["name"], "timeline": {k: v for k, v in pkg["timeline"].items() if k != "iso"},
                    "bus": f"{pkg['transport']['count']} x {pkg['transport']['vendor']} {pkg['transport']['vehicle_type']} (BGSU-approved vendor)",
                    "hotel": ({"name": pkg["lodging"]["name"], "rooms": pkg["lodging"]["rooms"]["total"],
                               "price_per_night_usd": pkg["lodging"]["price_per_night_usd"],
                               "price_source": pkg["lodging"]["price_source"]} if pkg["lodging"] else None),
                    "meals": [f"{m['meal']} {m['time']} ({'team dinner at ' + m['group']['name'] if m.get('group') else 'per diem'})"
                              for m in pkg["meals"]],
                    "costs_usd": pkg["costs_usd"]},
        "notices": [f["message"] for f in pkg["flags"] + result["trip_flags"]
                    if f["level"] in ("warning", "info") and f["code"] != "DATA-SOURCE"][:8],
        "next_steps": ["Request a firm quote from the charter vendor", "Ask the hotel for a group rate",
                       "Register the trip under the BGSU Student Travel Policy", "Pay with the BGSU PCard; keep dated quotes"],
    }


def memo_stream(result: dict, pkg: dict):
    body = {"prompt": "Trip facts:\n" + json.dumps(memo_facts(result, pkg), separators=(",", ":")),
            "system": MEMO_SYSTEM, "max_tokens": 700}
    yield from aivana.stream(body, feature="trip memo")


# ---------- Level 2: what-if chat ----------

WHATIF_SYSTEM = (
    "You help BGSU athletics staff explore changes to an away-game trip plan. "
    "Classify the latest message. intent=change: list each change using only the allowed fields; "
    "use op increase/decrease for relative changes ('3 fewer players' -> players decrease 3), set for absolute values, "
    "clear to remove a cap. Dates and times as YYYY-MM-DDTHH:MM using the dates in the facts. "
    "intent=question: answer in reply using only the facts; never invent prices, distances or rules. "
    "intent=recommend: the user asks which package to choose or wants a recommendation (no change). "
    "intent=new_trip: the user wants a different opponent or game date. intent=unclear: ask one short question in reply. "
    "Longer stays (extra nights after the game) are not supported yet: answer as a question and say so. "
    "To pick a hotel use field preferred_hotel with a name from hotels_you_can_choose (clear = back to the automatic choice). "
    "Never do arithmetic on prices. Keep reply under 60 words."
)


def whatif_schema(fields: list[str], ops: list[str]) -> dict:
    return {
        "type": "object", "additionalProperties": False,
        "properties": {
            "intent": {"type": "string", "enum": ["change", "question", "recommend", "new_trip", "unclear"]},
            "changes": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "properties": {"field": {"type": "string", "enum": fields}, "op": {"type": "string", "enum": ops},
                               "value": {"type": "string", "description": "New value or amount; empty for clear."}},
                "required": ["field", "op", "value"]}},
            "reply": {"type": "string"},
        },
        "required": ["intent", "changes", "reply"],
    }


def whatif_interpret(message: str, history: list[dict], result: dict, current: dict) -> dict:
    from .whatif import FIELDS, OPS
    facts = {"current_request_and_settings": current, "plan": summary_for_model(result)}
    # Native multi-turn chat: the facts go in the system message (rebuilt every turn, so they are always current),
    # then the last few turns as user/assistant messages, then the new message. Short history keeps tokens low.
    system = WHATIF_SYSTEM + "\n\nFacts (computed by the app):\n" + json.dumps(facts, separators=(",", ":"), default=str)
    turns = [{"role": "assistant" if h.get("role") == "assistant" else "user", "content": str(h.get("text", ""))[:300]}
             for h in history[-8:] if str(h.get("text", "")).strip()]
    messages = [*turns, {"role": "user", "content": message.strip()[:400]}]
    res = aivana.structured("", system, whatif_schema(list(FIELDS), OPS), max_tokens=500, messages=messages, feature="what-if chat")
    d = res["data"]
    warnings = []
    if d["intent"] != "change":
        known = {n for n in factcheck.known_numbers(summary_for_model(result)) if n >= 5}
        for m in MONEY.findall(d["reply"]):
            if not any(abs(float(m.replace(",", "")) - k) <= 1 for k in known):
                warnings.append(f"The AI mentioned ${m}, which the app did not compute. Trust the cost table.")
    return {**d, "warnings": warnings}


# ---------- When Aivana is unavailable: simple, labelled code fallbacks (the planner never needs the AI) ----------

def rule_recommend(result: dict, priorities: str = "", reason: str = "") -> dict:
    """Pick a package by a plain rule: within the budget cap if possible; 'cheap/budget' in the priorities ->
    lowest cost, otherwise -> most rest before the game, then lowest cost. Labelled as not AI."""
    pkgs = [p for p in result["packages"] if p["feasible"]]
    if not pkgs:
        raise ValueError("No package is feasible with these settings, so there is nothing to recommend.")
    cap = result["request"].get("budget_cap_usd")
    pool = [p for p in pkgs if not cap or p["costs_usd"]["total"] <= cap] or pkgs
    cheap = any(w in (priorities or "").lower() for w in ("cheap", "budget", "cost", "save", "money"))
    key = (lambda p: p["costs_usd"]["total"]) if cheap else \
        (lambda p: (-p["metrics"]["rest_hours_before_game"], p["costs_usd"]["total"]))
    pick = min(pool, key=key)
    why = "lowest estimated cost" if cheap else "most rest before the game"
    options = []
    for p in result["packages"]:
        pros, cons = [], []
        if p["feasible"]:
            pros.append(f"{p['metrics']['rest_hours_before_game']} h rest before the game")
            if p["lodging"]:
                pros.append(f"Hotel {p['lodging']['travel_min_to_venue']:.0f} min from the stadium")
            if cap and p["costs_usd"]["total"] > cap:
                cons.append("Over the budget cap")
        else:
            cons.append("Not feasible as planned")
        options.append({"id": p["id"], "pros": pros, "cons": cons})
    rec = {"recommended_option_id": pick["id"],
           "headline": f"Rule-based pick (AI unavailable): {pick['id']} · {pick['name']}, the {why}"
                       + (" within your budget" if cap and pick in pool and pool != pkgs else "") + ".",
           "options": options, "watch_outs": []}
    note = "Aivana is unavailable right now" + (f" ({reason})" if reason else "") + \
           ". This pick comes from a simple rule in our code, not from the AI."
    return {"recommendation": rec, "warnings": [note], "fallback": True, "usage": None, "request_id": None}


def template_memo(result: dict, pkg: dict) -> str:
    """Approval memo written by code from the same facts, used when the AI cannot stream one."""
    f = memo_facts(result, pkg)
    g, p, t, c = f["game"], f["package"], f["package"]["timeline"], f["package"]["costs_usd"]
    hotel = p["hotel"]
    lines = [
        "## Summary",
        f"Package {p['id']} ({p['name']}) for the away game at {g['opponent']} ({g['venue']}, {g['city']}, {g['state']}) "
        f"on {g['date']}, kickoff {g['kickoff_local']} local. {f['travelers']['total']} travelers. "
        "**Nothing has been booked.** All costs are estimates.",
        "", "## Itinerary",
        f"- Depart BGSU: {t['depart_home']}", f"- Arrive: {t['arrive_city']}", f"- Kickoff: {t['kickoff']}",
        f"- Leave after the game: {t['leave_after_game']}", f"- Back at BGSU: {t['return_home']}",
        "", "## Estimated costs",
        f"- Transport: ${c['transport']:,} ({p['bus']})",
        f"- Lodging: ${c['lodging']:,}" + (f" ({hotel['rooms']} rooms at {hotel['name']})" if hotel else " (no hotel)"),
        f"- Meals: ${c['meals']:,}", f"- **Total: ${c['total']:,}**",
        "", "## Policies and checks", *[f"- {n}" for n in f["notices"]],
        "", "## Next steps", *[f"- {s}" for s in f["next_steps"]],
        "", "_Written from a template because the AI was unavailable._",
    ]
    return "\n".join(lines)
