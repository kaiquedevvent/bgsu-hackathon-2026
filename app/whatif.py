"""What-if (Level 2): turn a structured change from the AI into a new request, then diff the plans.

The AI only names fields from a closed list and gives values. This module validates every value,
applies it, and builds the before/after comparison. All numbers shown to the user come from here
or from the engine, never from the model.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta

from .engine import EDITABLE, PlanError, TripRequest, effective_settings

# field -> (where, kind, label)
FIELDS: dict[str, tuple[str, str, str]] = {
    "players": ("request", "int", "Players"),
    "coaches": ("request", "int", "Coaches"),
    "staff": ("request", "int", "Staff"),
    "earliest_departure": ("request", "datetime", "Earliest departure"),
    "kickoff_local": ("request", "time", "Kickoff (local)"),
    "budget_cap_usd": ("request", "money", "Budget cap"),
    "lodging_cap_per_night_usd": ("request", "money", "Max lodging per room/night"),
    "breakfast_included": ("pref", "bool", "Hotel breakfast included"),
    "preferred_cuisines": ("pref", "list", "Preferred cuisines"),
    "preferred_hotel": ("request", "text", "Hotel"),
    "players_per_room": ("setting", "int", "Players per room"),
    "staff_per_room": ("setting", "int", "Coaches/staff per room"),
    "seats_per_bus_override": ("setting", "int", "Seats per bus"),
    "seat_buffer_per_bus": ("setting", "int", "Seats kept free per bus"),
    "arrive_city_hours_before_game": ("setting", "num", "Arrive in city (hours before game)"),
    "max_hotel_travel_min": ("setting", "int", "Max hotel to stadium (minutes)"),
    "meal_gap_before_game": ("setting", "num", "Hours between last meal and kickoff"),
    "charter_rate_factor": ("setting", "num", "Bus rate multiplier"),
    "meal_allowance_breakfast": ("meal", "money", "Breakfast allowance"),
    "meal_allowance_lunch": ("meal", "money", "Lunch allowance"),
    "meal_allowance_dinner": ("meal", "money", "Dinner allowance"),
}
OPS = ["set", "increase", "decrease", "clear"]


def _num(v) -> float:
    try:
        return float(str(v).replace("$", "").replace(",", "").strip())
    except ValueError:
        raise PlanError(f"'{v}' is not a number.") from None


def _current(field: str, req: dict, settings: dict, base: dict):
    where = FIELDS[field][0]
    if where == "request":
        return req.get(field)
    if where == "pref":
        return (req.get("preferences") or {}).get(field)
    if where == "meal":
        meals = settings.get("meal_per_diem_usd") or base["meal_per_diem_usd"]
        return meals[field.rsplit("_", 1)[1]]
    return settings[field] if field in settings else base.get(field)


def _show(v, kind: str) -> str:
    if v is None or v == []:
        return "none"
    if kind == "money":
        return f"${float(v):,.0f}"
    if kind == "bool":
        return "yes" if v else "no"
    if kind == "list":
        return ", ".join(v)
    if kind == "datetime":
        d = datetime.fromisoformat(v)
        return f"{d:%a %b} {d.day}, {d.hour % 12 or 12}:{d.minute:02d} {'PM' if d.hour >= 12 else 'AM'}"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _new_value(field: str, op: str, value: str, cur, req: dict):
    kind = FIELDS[field][1]
    if op == "clear":
        if kind in ("money", "list", "text") or field in ("seats_per_bus_override", "earliest_departure"):
            return [] if kind == "list" else None
        raise PlanError(f"{FIELDS[field][2]} cannot be left empty.")
    if op in ("increase", "decrease"):
        if kind not in ("int", "num", "money"):
            raise PlanError(f"{FIELDS[field][2]} cannot be increased or decreased.")
        if cur is None:
            raise PlanError(f"{FIELDS[field][2]} has no value yet; say the exact number.")
        step = _num(value) * (1 if op == "increase" else -1)
        out = float(cur) + step
        return int(round(out)) if kind == "int" else out
    # set
    if kind == "int":
        return int(round(_num(value)))
    if kind in ("num", "money"):
        return _num(value)
    if kind == "bool":
        return str(value).strip().lower() in ("true", "yes", "1", "on")
    if kind == "list":
        return [x.strip() for x in str(value).split(",") if x.strip()]
    if kind in ("time", "text"):
        return str(value).strip()
    if kind == "datetime":
        v = str(value).strip().replace(" ", "T")
        if len(v) <= 5 and ":" in v:  # only a time: keep the current departure day (or the day before the game)
            day = (req.get("earliest_departure") or "")[:10]
            if not day and req.get("date"):  # no departure set yet: assume the day before the game
                day = (date.fromisoformat(req["date"]) - timedelta(days=1)).isoformat()
            if not day:
                raise PlanError("Say the day too, e.g. Friday 2 PM.")
            v = f"{day}T{v}"
        return datetime.fromisoformat(v).strftime("%Y-%m-%dT%H:%M")
    raise PlanError(f"Cannot change {field}.")


def apply_changes(req: dict, settings: dict, changes: list[dict]) -> tuple[dict, dict, list[dict]]:
    """Return (new_request, new_settings, applied) or raise PlanError with a readable message."""
    base = effective_settings({})
    new_req, new_set = copy.deepcopy(req), copy.deepcopy(settings or {})
    new_req.setdefault("preferences", {})
    applied = []
    for ch in changes:
        field, op = ch.get("field"), ch.get("op", "set")
        if field not in FIELDS:
            raise PlanError(f"'{field}' cannot be changed in the what-if chat.")
        if op not in OPS:
            raise PlanError(f"Unknown change '{op}'.")
        where, kind, label = FIELDS[field]
        cur = _current(field, new_req, new_set, base)
        val = _new_value(field, op, ch.get("value", ""), cur, new_req)
        if where == "request":
            new_req[field] = val
        elif where == "pref":
            new_req["preferences"][field] = val
        elif where == "meal":
            meals = dict(new_set.get("meal_per_diem_usd") or base["meal_per_diem_usd"])
            meals[field.rsplit("_", 1)[1]] = val
            new_set["meal_per_diem_usd"] = meals
        else:
            if field in EDITABLE and val is not None:
                lo, hi = EDITABLE[field]
                if not lo <= val <= hi:
                    raise PlanError(f"{label} must be between {_show(lo, kind)} and {_show(hi, kind)} (you asked for {_show(val, kind)}).")
            new_set[field] = val
        if _show(cur, kind) != _show(val, kind):
            applied.append({"field": field, "label": label, "before": _show(cur, kind), "after": _show(val, kind)})
    try:
        TripRequest(**new_req)
    except Exception as e:  # pydantic message -> one readable line
        errs = getattr(e, "errors", lambda: [])()
        raise PlanError("; ".join(f"{FIELDS.get(str(x['loc'][-1]), (0, 0, str(x['loc'][-1])))[2]}: {x['msg'].replace('Value error, ', '')}"
                                  for x in errs) or str(e)) from None
    effective_settings(new_set)  # raises PlanError if out of range
    return new_req, new_set, applied


def diff_plans(before: dict, after: dict) -> list[dict]:
    """One row per package: total before/after and whether it became (in)feasible or was ruled out."""
    def index(r):
        out = {p["id"]: {"name": p["name"], "status": "ok" if p["feasible"] else "not feasible", "total": p["costs_usd"]["total"]}
               for p in r["packages"]}
        for x in r.get("ruled_out", []):
            out.setdefault(x["id"], {"name": x["name"], "status": "ruled out", "total": None})
        return out
    b, a = index(before), index(after)
    rows = []
    for pid in sorted(set(b) | set(a)):
        x, y = b.get(pid), a.get(pid)
        rows.append({
            "id": pid, "name": (y or x)["name"],
            "before": x["total"] if x else None, "after": y["total"] if y else None,
            "status_before": x["status"] if x else "—", "status_after": y["status"] if y else "—",
            "delta": round(y["total"] - x["total"]) if x and y and x["total"] is not None and y["total"] is not None else None,
        })
    return rows


def code_reply(applied: list[dict], rows: list[dict]) -> str:
    """The sentence shown for a change. Written by code so every number is ours."""
    if not applied:
        return "That is already how the trip is set up, so nothing changed."
    parts = [f"{a['label']}: {a['before']} → {a['after']}" for a in applied]
    out = "Changed " + "; ".join(parts) + "."
    moved = [r for r in rows if r["status_before"] != r["status_after"]]
    for r in moved:
        out += f" {r['id']} · {r['name']} is now {r['status_after']}."
    return out
