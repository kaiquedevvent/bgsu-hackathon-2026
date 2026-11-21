"""Package engine: builds and prices packages A/B/C from the data pack.

All counting, math, filtering and sorting happen here - never in the model.
Every result says it is an estimate and carries the source of its numbers.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator

from . import datapack

DISCLAIMER = "All costs are estimates built from the data pack. Rates marked 'estimate' are not vendor quotes."

PACKAGES = [
    {"id": "A", "name": "Same-day round trip", "nights": 0, "hotel_rule": None, "group_dinner": False,
     "idea": "Leave on game day, return after the match. Cheapest, least rest."},
    {"id": "B", "name": "Balanced", "nights": 1, "hotel_rule": "cheapest", "group_dinner": False,
     "idea": "Leave the day before, cheapest hotel within the travel-time limit, per diem meals."},
    {"id": "C", "name": "Comfort", "nights": 1, "hotel_rule": "closest", "group_dinner": True,
     "idea": "Leave the day before, closest hotel, reserved team dinner the night before."},
]

# Settings the user may change in the UI, with allowed ranges (guardrails).
EDITABLE = {
    "players_per_room": (2, 4),
    "staff_per_room": (1, 2),
    "seat_buffer_per_bus": (0, 20),
    "seats_per_bus_override": (10, 60),
    "meal_gap_before_game": (0, 8),
    "arrive_city_hours_before_game": (1, 24),
    "max_hotel_travel_min": (5, 90),
    "charter_rate_factor": (0.5, 5),
}


class Preferences(BaseModel):
    no_fast_food: bool = False
    preferred_cuisines: list[str] = Field(default_factory=list)
    breakfast_included: bool = False


class TripRequest(BaseModel):
    opponent: str = Field(min_length=1, max_length=80)
    date: str | None = None  # YYYY-MM-DD; code checks it against the schedule
    players: int = Field(ge=1, le=80)
    coaches: int = Field(ge=0, le=15)
    staff: int = Field(ge=0, le=25)
    earliest_departure: str | None = None  # local time at origin, "YYYY-MM-DDTHH:MM"
    budget_cap_usd: float | None = Field(default=None, gt=0)
    lodging_cap_per_night_usd: float | None = Field(default=None, gt=0)
    preferences: Preferences = Field(default_factory=Preferences)

    @field_validator("earliest_departure")
    @classmethod
    def _iso(cls, v):
        if v:
            datetime.fromisoformat(v)  # raises ValueError on bad input
        return v or None


class PlanError(ValueError):
    """A request the engine cannot plan, with a message safe to show the user."""


def effective_settings(overrides: dict | None = None) -> dict:
    s = dict(datapack.load()["settings"])
    for key, value in (overrides or {}).items():
        if key == "meal_per_diem_usd":
            if not isinstance(value, dict) or not all(isinstance(value.get(m), (int, float)) and 0 <= value[m] <= 200
                                                       for m in ("breakfast", "lunch", "dinner")):
                raise PlanError("Meal allowance needs breakfast, lunch and dinner between $0 and $200.")
            s[key] = {m: float(value[m]) for m in ("breakfast", "lunch", "dinner")}
            continue
        if key not in EDITABLE:
            raise PlanError(f"Setting '{key}' cannot be edited.")
        if value is None and key == "seats_per_bus_override":
            s[key] = None
            continue
        lo, hi = EDITABLE[key]
        if not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise PlanError(f"'{key}' must be between {lo} and {hi}.")
        s[key] = value
    return s


# ---------- helpers ----------

def _travelers(req: TripRequest):
    """Take people from the synthetic roster; add synthetic extras if the request asks for more."""
    roster = datapack.load()["roster"]
    out = []
    for role, n in (("player", req.players), ("coach", req.coaches), ("staff", req.staff)):
        pool = [p for p in roster if p["role"] == role]
        for i in range(n):
            if i < len(pool):
                out.append(pool[i])
            else:
                out.append({"id": f"X-{role}-{i + 1}", "display_name": f"Extra {role} {i + 1}", "role": role,
                            "gender": "M" if role == "player" else "U", "origin": "synthetic"})
    return out


def _rooms(people, s, n_drivers):
    players = [p for p in people if p["role"] == "player"]
    others = [p for p in people if p["role"] != "player"]
    player_rooms = math.ceil(len(players) / s["players_per_room"])
    staff_rooms = 0
    for g in sorted({p["gender"] for p in others}):  # never mix genders; unknown gender gets own group
        n = len([p for p in others if p["gender"] == g])
        staff_rooms += math.ceil(n / s["staff_per_room"]) if g != "U" else n
    return {"players": player_rooms, "coaches_staff": staff_rooms, "drivers": n_drivers,
            "total": player_rooms + staff_rooms + n_drivers}


def _seats(vehicle, s):
    cap = int(vehicle["capacity"])
    if s.get("seats_per_bus_override"):
        return min(cap, int(s["seats_per_bus_override"]))
    return cap - int(s["seat_buffer_per_bus"])


def _num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _bus_cost(vehicle, count, nights, hours, s):
    hourly = _num(vehicle["hourly_rate_usd"], 0)
    if vehicle["rate_source"] == "estimate":
        hourly = hourly / 1.5 * s["charter_rate_factor"]  # estimates are anchored on $117/h x factor
    if nights == 0:
        return count * hourly * max(hours, _num(vehicle["min_hours"], 0))
    daily = _num(vehicle["daily_rate_usd"])
    if daily is None:
        daily = hourly * 10
    elif vehicle["rate_source"] == "estimate":
        daily = daily / 1.5 * s["charter_rate_factor"]
    days = nights + 1
    return count * (daily * days + s["driver_meal_per_day_usd"] * days)


def _fmt(dt: datetime) -> str:
    # Portable formatting (Windows strftime has no %-d / %-I)
    hour = dt.hour % 12 or 12
    return f"{dt:%a %b} {dt.day}, {hour}:{dt:%M} {'AM' if dt.hour < 12 else 'PM'} {dt.tzname()}"


def _flag(level, code, message, source=None):
    return {"level": level, "code": code, "message": message, "source": source}


def _policy(pid, level=None):
    p = datapack.load()["policies"][pid]
    sev = level or {"block": "block", "warning": "warning"}.get(p["severity"], "info")
    return _flag(sev, pid, p["message"], p["source"])


# ---------- main entry ----------

def plan(req: TripRequest, overrides: dict | None = None) -> dict:
    s = effective_settings(overrides)
    data = datapack.load()
    game = datapack.find_game(req.opponent, req.date)
    if not game:
        raise PlanError(f"No scheduled game found for '{req.opponent}'"
                        + (f" on {req.date}" if req.date else "") + ". Check the schedule in the data pack.")
    if not game["kickoff_local"]:
        raise PlanError(f"The game at {game['opponent']} has no kickoff time in the data pack yet.")
    leg = datapack.travel_leg("BGSU", game["game_id"])
    if not leg:
        raise PlanError(f"No travel time from BGSU to {game['venue']} in the data pack.")

    home_tz = ZoneInfo(data["settings_raw"]["origin_location"]["timezone"])
    away_tz = ZoneInfo(game["timezone"])
    kickoff = datetime.fromisoformat(f"{game['date']}T{game['kickoff_local']}").replace(tzinfo=away_tz)
    drive = timedelta(minutes=float(leg["drive_min"]))
    distance = float(leg["distance_mi"])
    game_end = kickoff + timedelta(hours=s["game_duration_hours"])
    leave_after = game_end + timedelta(minutes=s["post_game_departure_min"])
    back_home = leave_after + drive
    earliest = datetime.fromisoformat(req.earliest_departure).replace(tzinfo=home_tz) if req.earliest_departure else None

    people = _travelers(req)
    n = len(people)

    trip_flags = [_policy("BGSU-PCARD-TEAM-TRAVEL"), _policy("BGSU-QUOTES-DOCUMENTATION")]
    if distance > 50:
        trip_flags.append(_policy("BGSU-SHUTTLE-RADIUS", "info"))
    if leg["source"] == "estimate_pending_api":
        trip_flags.append(_flag("info", "TRAVEL-TIME-ESTIMATE",
                                f"Drive time ({leg['drive_min']} min) is an estimate until real map data is fetched."))

    vehicles = [v for v in data["vehicles"] if v["approved_by_bgsu"] == "true"
                and not ("Shuttle" in v["vendor"] and distance > 50) and _seats(v, s) > 0]

    packages = []
    for spec in PACKAGES:
        flags, feasible = [], True
        nights = spec["nights"]

        # 1) Departure and arrival
        target_arrival = kickoff - timedelta(hours=s["arrive_city_hours_before_game"])
        if nights == 0:
            depart = target_arrival - drive
            if earliest and depart < earliest:
                depart = earliest
        else:
            day_before = (kickoff.astimezone(home_tz) - timedelta(days=1)).date()
            depart = datetime.fromisoformat(f"{day_before}T{s['day_before_departure_local']}").replace(tzinfo=home_tz)
            if earliest and earliest > depart:
                depart = earliest
            if depart.astimezone(away_tz).date() >= kickoff.date():
                feasible = False
                flags.append(_flag("block", "NO-OVERNIGHT", "The earliest allowed departure is on game day, so an overnight trip is not possible."))
        arrive = depart + drive
        if arrive > kickoff - timedelta(minutes=s["arrive_stadium_minutes_before_game"]):
            feasible = False
            flags.append(_flag("block", "LATE-ARRIVAL", f"Arrives {_fmt(arrive.astimezone(away_tz))}, too close to kickoff."))
        elif arrive > target_arrival:
            flags.append(_flag("warning", "TIGHT-ARRIVAL",
                               f"Arrives less than {s['arrive_city_hours_before_game']}h before the game."))

        # 2) Buses: cheapest approved vehicle type for this package
        hours_out = (back_home - depart).total_seconds() / 3600
        if not vehicles:
            raise PlanError("No approved vehicle in the data pack can make this trip.")
        options = []
        for v in vehicles:
            count = math.ceil(n / _seats(v, s))
            options.append((_bus_cost(v, count, nights, hours_out, s), v, count))
        bus_cost, vehicle, n_buses = min(options, key=lambda o: o[0])

        # Driver hours (one driver per bus)
        drive_h = drive.total_seconds() / 3600
        if nights == 0:
            on_duty, driving = hours_out + 0.5, 2 * drive_h
        else:
            game_day_start = kickoff - timedelta(hours=s["game_day_bus_call_hours"])
            on_duty = max(drive_h + 0.5, (back_home - game_day_start).total_seconds() / 3600)
            driving = drive_h + 0.5
        if on_duty > s["driver_max_on_duty_hours"] or driving > s["driver_max_driving_hours"]:
            feasible = False
            flags.append(_flag("block", "DRIVER-HOURS",
                               f"One driver would be on duty {on_duty:.1f}h and drive {driving:.1f}h "
                               f"(limits {s['driver_max_on_duty_hours']}h / {s['driver_max_driving_hours']}h). "
                               "Needs a relief driver, which is not priced in the data pack."))

        # 3) Hotel
        lodging, lodging_cost, rooms = None, 0.0, None
        if nights:
            hotels = [h for h in data["hotels"] if _num(h["travel_min_to_venue"], 999) <= s["max_hotel_travel_min"]]
            if req.lodging_cap_per_night_usd:
                hotels = [h for h in hotels if _num(h["price_per_night_usd"], 1e9) <= req.lodging_cap_per_night_usd]
            if req.preferences.breakfast_included:
                with_bf = [h for h in hotels if h["breakfast_included"] == "true"]
                if with_bf:
                    hotels = with_bf
                else:
                    flags.append(_flag("info", "PREF-BREAKFAST", "No hotel matching the other limits includes breakfast."))
            if not hotels:
                feasible = False
                flags.append(_flag("block", "NO-HOTEL", "No hotel fits the travel-time limit and lodging cap."))
            else:
                key = (lambda h: _num(h["price_per_night_usd"])) if spec["hotel_rule"] == "cheapest" \
                    else (lambda h: (_num(h["travel_min_to_venue"]), _num(h["price_per_night_usd"])))
                h = min(hotels, key=key)
                rooms = _rooms(people, s, n_buses)
                price = _num(h["price_per_night_usd"])
                lodging_cost = rooms["total"] * price * nights
                lodging = {"hotel_id": h["hotel_id"], "name": h["name"], "city": h["city"],
                           "travel_min_to_venue": _num(h["travel_min_to_venue"]),
                           "breakfast_included": h["breakfast_included"] == "true",
                           "price_per_night_usd": price, "price_source": h["price_source"],
                           "rooms": rooms, "nights": nights}

        # 4) Meals: windows that start during the trip; too close to kickoff -> after the game
        per_diem = s["meal_per_diem_usd"]
        meals, post_game = [], None
        day = depart.astimezone(away_tz).date()
        while day <= back_home.astimezone(away_tz).date():
            for meal, (a, b) in s["meal_windows_local"].items():
                start = datetime.fromisoformat(f"{day}T{a}").replace(tzinfo=away_tz)
                end = datetime.fromisoformat(f"{day}T{b}").replace(tzinfo=away_tz)
                if start < depart or start > back_home:
                    continue
                if start < kickoff and end > kickoff - timedelta(hours=s["meal_gap_before_game"]):
                    if leave_after < back_home and (post_game is None or per_diem[meal] > per_diem[post_game]):
                        post_game = meal  # one post-game meal, priced at the larger allowance
                    continue
                meals.append({"meal": meal, "time": start})
            day += timedelta(days=1)
        if post_game:
            meals.append({"meal": post_game, "time": leave_after, "post_game": True})
        meals.sort(key=lambda m: m["time"])

        group_restaurant = None
        if spec["group_dinner"] and nights:
            first_dinner = next((m for m in meals if m["meal"] == "dinner" and m["time"].date() < kickoff.date()), None)
            rests = [r for r in data["restaurants"] if r["fast_food"] == "false" and int(r["group_capacity"]) >= n]
            if first_dinner and rests:
                prefs = [c.lower() for c in req.preferences.preferred_cuisines]
                liked = [r for r in rests if any(p in r["cuisine"].lower() for p in prefs)]
                if prefs and not liked:
                    flags.append(_flag("info", "PREF-CUISINE", "No group restaurant in the data pack matches the preferred cuisine."))
                r = min(liked or rests, key=lambda r: _num(r["price_per_person_usd"]))
                group_restaurant = {"restaurant_id": r["restaurant_id"], "name": r["name"], "cuisine": r["cuisine"],
                                    "price_per_person_usd": _num(r["price_per_person_usd"]), "price_source": r["price_source"]}
                first_dinner["group"] = group_restaurant
                flags.append(_policy("BGSU-GROUP-MEAL-NO-PER-DIEM", "info"))
            elif first_dinner:
                flags.append(_flag("info", "NO-GROUP-RESTAURANT", "No non-fast-food restaurant can seat the whole group; per diem used."))

        meal_cost = 0.0
        for m in meals:
            m["type"] = "group" if m.get("group") else "per_diem"
            unit = m["group"]["price_per_person_usd"] if m.get("group") else per_diem[m["meal"]]
            m["cost_usd"] = round(unit * n, 2)
            meal_cost += unit * n
            m["time"] = _fmt(m["time"].astimezone(away_tz))
        if req.preferences.no_fast_food and not spec["group_dinner"]:
            flags.append(_flag("info", "PREF-NO-FAST-FOOD", "Meals are per diem; the no-fast-food preference is shared with travelers as guidance."))

        # 5) Policy notices that depend on the package
        if distance > 50 or nights > 0:
            flags.append(_policy("BGSU-STUDENT-TRAVEL-REGISTRATION"))
        if nights == 0:
            flags.append(_policy("BGSU-SAME-DAY-MEALS"))
        if back_home.astimezone(home_tz).hour < 6:
            flags.append(_flag("warning", "LATE-RETURN", f"Team gets home at {_fmt(back_home.astimezone(home_tz))}."))

        total = bus_cost + lodging_cost + meal_cost
        if req.budget_cap_usd and total > req.budget_cap_usd:
            flags.append(_flag("warning", "OVER-BUDGET",
                               f"Over the budget cap by ${total - req.budget_cap_usd:,.0f}."))

        packages.append({
            "id": spec["id"], "name": spec["name"], "idea": spec["idea"], "feasible": feasible,
            "nights": nights,
            "timeline": {
                "depart_home": _fmt(depart.astimezone(home_tz)),
                "arrive_city": _fmt(arrive.astimezone(away_tz)),
                "kickoff": _fmt(kickoff),
                "leave_after_game": _fmt(leave_after),
                "return_home": _fmt(back_home.astimezone(home_tz)),
            },
            "transport": {"vehicle_id": vehicle["vehicle_id"], "vendor": vehicle["vendor"],
                          "vehicle_type": vehicle["vehicle_type"], "count": n_buses, "seats_per_bus": _seats(vehicle, s),
                          "restroom": vehicle["restroom"] == "true", "rate_source": vehicle["rate_source"],
                          "driver_on_duty_h": round(on_duty, 1), "driver_driving_h": round(driving, 1)},
            "lodging": lodging,
            "meals": meals,
            "group_restaurant": group_restaurant,
            "costs_usd": {"transport": round(bus_cost), "lodging": round(lodging_cost),
                          "meals": round(meal_cost), "total": round(total)},
            "flags": flags,
        })

    return {
        "disclaimer": DISCLAIMER,
        "game": {k: game[k] for k in ("game_id", "date", "kickoff_local", "timezone", "opponent", "venue", "city", "state", "source_url")},
        "request": req.model_dump(),
        "travelers": {"total": n, "players": req.players, "coaches": req.coaches, "staff": req.staff},
        "route": {"distance_mi": distance, "drive_min": float(leg["drive_min"]), "source": leg["source"]},
        "settings_used": {k: s[k] for k in list(EDITABLE) + ["meal_per_diem_usd"]},
        "trip_flags": trip_flags,
        "packages": packages,
    }


def summary_for_model(result: dict) -> dict:
    """Compact, number-carrying summary sent to Aivana. The model reads it; it never computes."""
    return {
        "game": f"at {result['game']['opponent']} ({result['game']['city']}), {result['game']['date']} {result['game']['kickoff_local']} local",
        "travelers": result["travelers"]["total"],
        "budget_cap_usd": result["request"].get("budget_cap_usd"),
        "packages": [{
            "id": p["id"], "name": p["name"], "feasible": p["feasible"],
            "depart": p["timeline"]["depart_home"], "arrive": p["timeline"]["arrive_city"],
            "return": p["timeline"]["return_home"],
            "bus": f"{p['transport']['count']} x {p['transport']['vendor']} {p['transport']['vehicle_type']}"
                   + (" with restroom" if p["transport"]["restroom"] else " without restroom"),
            "hotel": (f"{p['lodging']['name']}, {p['lodging']['travel_min_to_venue']:.0f} min to venue, "
                      f"{p['lodging']['rooms']['total']} rooms") if p["lodging"] else "none",
            "group_dinner": p["group_restaurant"]["cuisine"] if p["group_restaurant"] else "none",
            "total_usd": p["costs_usd"]["total"],
            "issues": [f["message"] for f in p["flags"] if f["level"] in ("block", "warning")],
        } for p in result["packages"]],
    }
