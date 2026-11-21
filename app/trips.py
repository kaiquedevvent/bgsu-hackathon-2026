"""Saved trips (one JSON file): every chosen plan, the season budget, and actual costs after the trip.

Simple on purpose: one user, one file, no database. The same game (opponent + date) is saved once;
choosing again replaces it. Path can be changed with FALCONAWAY_TRIPS_FILE (tests use a temp file).
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

_LOCK = threading.Lock()
CATS = ("transport", "lodging", "meals")


def _path() -> Path:
    return Path(os.environ.get("FALCONAWAY_TRIPS_FILE") or Path(__file__).resolve().parent.parent / "data" / "trips.json")


def _load() -> dict:
    p = _path()
    if not p.exists():
        return {"season_budget_usd": None, "trips": []}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {"season_budget_usd": None, "trips": []}


def _save(db: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(db, indent=1), encoding="utf-8")
    tmp.replace(p)  # atomic on Windows and Linux


def trip_id(game: dict) -> str:
    return f"{game['opponent'].strip().lower().replace(' ', '-')}-{game['date']}"


def save_choice(record: dict, request: dict, settings: dict, accept_fix: bool) -> str:
    tid = trip_id(record["game"])
    pkg = record["package"]
    with _LOCK:
        db = _load()
        old = next((t for t in db["trips"] if t["id"] == tid), None)
        trip = {
            "id": tid, "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "game": {k: record["game"].get(k) for k in ("opponent", "venue", "city", "state", "date", "kickoff_local", "simulated")},
            "package_id": pkg["id"], "package_name": pkg["name"],
            "estimate": {k: pkg["costs_usd"][k] for k in (*CATS, "total")},
            "travelers": record.get("travelers"), "status": "selected - nothing booked yet",
            "request": request, "settings": settings, "accept_fix": accept_fix, "record": record,
            "memo": "", "actual": old.get("actual") if old and old.get("package_id") == pkg["id"] else None,
        }
        db["trips"] = [t for t in db["trips"] if t["id"] != tid] + [trip]
        _save(db)
    return tid


def _summary(t: dict) -> dict:
    out = {k: t[k] for k in ("id", "saved_at", "game", "package_id", "package_name", "estimate", "status", "actual")}
    if t.get("actual"):
        out["variance"] = {k: round(t["actual"][k] - t["estimate"][k]) for k in (*CATS, "total")}
    return out


def overview() -> dict:
    db = _load()
    trips = sorted(db["trips"], key=lambda t: t["game"]["date"])
    planned = sum(t["estimate"]["total"] for t in trips)
    # season "spent so far": actual cost when entered, otherwise the estimate
    expected = sum((t["actual"] or t["estimate"])["total"] for t in trips)
    actual = sum(t["actual"]["total"] for t in trips if t.get("actual"))
    budget = db.get("season_budget_usd")
    return {"season_budget_usd": budget, "trips": [_summary(t) for t in trips],
            "totals": {"planned": round(planned), "actual_entered": round(actual), "expected": round(expected),
                       "remaining": round(budget - expected) if budget else None, "count": len(trips)}}


def get(tid: str) -> dict:
    t = next((t for t in _load()["trips"] if t["id"] == tid), None)
    if not t:
        raise ValueError("Trip not found. It may have been removed.")
    return {**_summary(t), "record": t["record"], "request": t["request"], "settings": t["settings"],
            "accept_fix": t["accept_fix"], "memo": t.get("memo", ""), "travelers": t.get("travelers")}


def _update(tid: str, fn) -> dict:
    with _LOCK:
        db = _load()
        t = next((t for t in db["trips"] if t["id"] == tid), None)
        if not t:
            raise ValueError("Trip not found. It may have been removed.")
        fn(t)
        _save(db)
        return t


def set_memo(tid: str, text: str) -> None:
    _update(tid, lambda t: t.update(memo=text[:12000]))


def set_actual(tid: str, actual: dict) -> dict:
    vals = {}
    for k in CATS:
        v = actual.get(k)
        if not isinstance(v, (int, float)) or v < 0 or v > 1_000_000:
            raise ValueError(f"Actual {k} must be a number between $0 and $1,000,000.")
        vals[k] = round(float(v), 2)
    vals["total"] = round(sum(vals.values()), 2)
    t = _update(tid, lambda t: t.update(actual=vals))
    return _summary(t)


def clear_actual(tid: str) -> None:
    _update(tid, lambda t: t.update(actual=None))


def remove(tid: str) -> None:
    with _LOCK:
        db = _load()
        db["trips"] = [t for t in db["trips"] if t["id"] != tid]
        _save(db)


def set_budget(value) -> None:
    if value is not None and (not isinstance(value, (int, float)) or value <= 0 or value > 50_000_000):
        raise ValueError("Season budget must be a positive number.")
    with _LOCK:
        db = _load()
        db["season_budget_usd"] = value
        _save(db)
