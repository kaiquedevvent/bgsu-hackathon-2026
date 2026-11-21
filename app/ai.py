"""The two Aivana steps: (1) free text -> trip request, (2) computed packages -> recommendation.

The model only reads and explains. Guardrails in code check everything it returns.
"""
from __future__ import annotations

import json
import re

from . import aivana, datapack
from .engine import summary_for_model

# ---------- Step 1: parse the request ----------

PARSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "opponent": {"type": "string", "description": "Opponent school as written, e.g. 'Bradley'. Empty if not stated."},
        "date": {"type": "string", "description": "Game date YYYY-MM-DD if stated, else empty."},
        "players": {"type": "integer", "description": "Number of players traveling. 0 if not stated."},
        "coaches": {"type": "integer", "description": "Number of coaches. 0 if not stated."},
        "staff": {"type": "integer", "description": "Number of other staff. 0 if not stated."},
        "earliest_departure": {"type": "string", "description": "Earliest departure as YYYY-MM-DDTHH:MM (origin local time) if stated, else empty."},
        "budget_cap_usd": {"type": "number", "description": "Total budget cap if stated, else 0."},
        "lodging_cap_per_night_usd": {"type": "number", "description": "Max price per hotel room per night if stated, else 0."},
        "no_fast_food": {"type": "boolean"},
        "preferred_cuisines": {"type": "array", "items": {"type": "string"}},
        "breakfast_included": {"type": "boolean", "description": "True only if the user asks for hotel breakfast."},
        "missing": {"type": "array", "items": {"type": "string"}, "description": "Names of required fields the text did not state."},
    },
    "required": ["opponent", "date", "players", "coaches", "staff", "earliest_departure", "budget_cap_usd",
                 "lodging_cap_per_night_usd", "no_fast_food", "preferred_cuisines", "breakfast_included", "missing"],
}

PARSE_SYSTEM = (
    "You extract a sports team travel request into JSON. Copy only what the text states. "
    "Never invent numbers, dates, prices or names. Use 0 or an empty string when something is not stated, "
    "and list it in 'missing'. Resolve dates using the team schedule provided. "
    "Times are local to Bowling Green, Ohio unless the text says otherwise."
)


def _schedule_context() -> str:
    games = datapack.load()["schedule"]
    return "; ".join(f"{g['date']} at {g['opponent']} ({g['city']})" for g in games)


def parse_request(text: str) -> dict:
    text = (text or "").strip()
    if not text:
        raise ValueError("Write the trip request first.")
    if len(text) > 2000:
        raise ValueError("The request is too long (max 2,000 characters).")
    prompt = f"Team schedule (2026 season): {_schedule_context()}\n\nTrip request:\n\"\"\"{text}\"\"\""
    res = aivana.structured(prompt, PARSE_SYSTEM, PARSE_SCHEMA, max_tokens=500, effort="low")
    d = res["data"]

    # Guardrails: normalize, then check what the model returned against the text and the schedule.
    warnings = []
    req = {
        "opponent": d.get("opponent", "").strip(),
        "date": d.get("date") or None,
        "players": max(0, int(d.get("players", 0))),
        "coaches": max(0, int(d.get("coaches", 0))),
        "staff": max(0, int(d.get("staff", 0))),
        "earliest_departure": d.get("earliest_departure") or None,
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
    game = datapack.find_game(req["opponent"], req["date"]) if req["opponent"] else None
    if game:
        req["opponent"], req["date"] = game["opponent"], game["date"]
    else:
        warnings.append("No matching game in the schedule. Pick the opponent from the list.")
    missing = list(d.get("missing", []))
    if not req["players"] and "players" not in missing:
        missing.append("players")
    return {"request": req, "missing": missing, "warnings": warnings,
            "usage": res["usage"], "request_id": res["request_id"]}


# ---------- Step 2: recommend one package ----------

RECOMMEND_SYSTEM = (
    "You advise BGSU athletics staff choosing an away-game travel package. "
    "Use only the facts in the JSON. Do not add prices, distances, availability or rules that are not in it. "
    "Recommend exactly one feasible package and explain tradeoffs for every package, referring to packages by ID. "
    "Weigh player rest and game readiness, schedule risk, budget and policy issues. "
    "If you mention money, use only the total_usd values given. Keep each pro and con under 15 words."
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
    res = aivana.structured(prompt, RECOMMEND_SYSTEM, recommend_schema([p["id"] for p in pkgs], feasible), max_tokens=900)
    d = res["data"]

    # Guardrails
    warnings = []
    if d["recommended_option_id"] not in feasible:  # schema enum should prevent this; double-check anyway
        raise ValueError("The AI recommended a package that is not feasible.")
    seen = {o["id"] for o in d["options"]}
    for p in pkgs:
        if p["id"] not in seen:
            d["options"].append({"id": p["id"], "pros": [], "cons": ["(The AI gave no explanation for this package.)"]})
    known = {v for p in pkgs for v in p["costs_usd"].values()}
    texts = [d["headline"], *d["watch_outs"], *(s for o in d["options"] for s in o["pros"] + o["cons"])]
    for t in texts:
        for m in MONEY.findall(t):
            amount = float(m.replace(",", ""))
            if not any(abs(amount - k) <= 1 for k in known):
                warnings.append(f"The AI mentioned ${m}, which the app did not compute. Trust the cost table.")
    return {"recommendation": d, "warnings": warnings, "usage": res["usage"], "request_id": res["request_id"]}
