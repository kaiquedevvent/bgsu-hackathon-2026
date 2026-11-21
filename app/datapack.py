"""Load the data pack from /data. The app never invents prices, distances or availability."""
import csv
import json
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _csv(name):
    with open(DATA_DIR / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _json(name):
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def load():
    raw_settings = _json("settings.json")
    return {
        "roster": _csv("roster.csv"),
        "schedule": _csv("schedule.csv"),  # 2026 history (reference only)
        "venues": _csv("venues.csv"),
        "vehicles": _csv("bus_vendors.csv"),
        "hotels": _csv("hotels.csv"),
        "restaurants": _csv("restaurants.csv"),
        "travel_times": _csv("travel_times.csv"),
        "settings_raw": raw_settings,
        "settings": {k: v["value"] for k, v in raw_settings.items() if not k.startswith("_")},
        "policies": {p["id"]: p for p in _json("policies.json")},
    }


def find_game(opponent: str | None = None, date: str | None = None, game_id: str | None = None):
    """Match a request to a scheduled game. With a date, only an exact date match counts (no silent swaps)."""
    games = load()["schedule"]
    if game_id:
        return next((g for g in games if g["game_id"] == game_id), None)
    if not opponent and not date:
        return next((g for g in games if g["scenario"] == "main"), None)
    cands = games
    if opponent:
        o = opponent.strip().lower()
        cands = [g for g in cands if o and (o in g["opponent"].lower() or g["opponent"].lower() in o)]
    if date:
        cands = [g for g in cands if g["date"] == date]
    return cands[0] if cands else None


def venue_for(opponent: str):
    """Where an opponent plays (venues.csv), shaped like a game record. Dates come from the user, not the schedule."""
    v = find_venue(opponent)
    if not v:
        from . import live  # lazy import: geocoding needs the network
        v = live.resolve_unknown_venue(opponent) if opponent else None
    if not v:
        return None
    return {"game_id": v["venue_id"], "venue_id": v["venue_id"], "opponent": v["opponent"], "venue": v["venue"],
            "venue_address": v["address"], "city": v["city"], "state": v["state"], "timezone": v["timezone"],
            "venue_lat": v["lat"], "venue_lon": v["lon"], "kickoff_local": v["default_kickoff"],
            "source_url": v["source_url"], "geocoded": bool(v.get("geocoded"))}


def travel_leg(from_id: str, to_id: str):
    return next((t for t in load()["travel_times"] if t["from_id"] == from_id and t["to_id"] == to_id), None)


def find_venue(opponent: str | None):
    """Match an opponent name to a venue. Code decides, not the model."""
    if not opponent:
        return None
    o = opponent.strip().lower()
    for v in load()["venues"]:
        name = v["opponent"].lower()
        if o == name or o in name or name in o:
            return v
    return None
