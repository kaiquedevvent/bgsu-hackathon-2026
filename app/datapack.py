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
        "schedule": _csv("schedule.csv"),
        "vehicles": _csv("bus_vendors.csv"),
        "hotels": _csv("hotels.csv"),
        "restaurants": _csv("restaurants.csv"),
        "travel_times": _csv("travel_times.csv"),
        "settings_raw": raw_settings,
        "settings": {k: v["value"] for k, v in raw_settings.items() if not k.startswith("_")},
        "policies": {p["id"]: p for p in _json("policies.json")},
    }


def find_game(opponent: str | None = None, date: str | None = None, game_id: str | None = None):
    """Match a request to a scheduled game. Code decides, not the model."""
    games = load()["schedule"]
    if game_id:
        return next((g for g in games if g["game_id"] == game_id), None)
    cands = games
    if opponent:
        o = opponent.strip().lower()
        cands = [g for g in cands if o and (o in g["opponent"].lower() or g["opponent"].lower() in o)]
    if date:
        dated = [g for g in cands if g["date"] == date]
        cands = dated or cands
    if not opponent and not date:
        cands = [g for g in games if g["scenario"] == "main"]
    return cands[0] if cands else None


def travel_leg(from_id: str, to_id: str):
    return next((t for t in load()["travel_times"] if t["from_id"] == from_id and t["to_id"] == to_id), None)
