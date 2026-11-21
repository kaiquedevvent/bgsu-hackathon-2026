"""Package engine: builds and prices packages A/B/C from the data pack.

All counting, math, filtering and sorting happen here - never in the model.
Every result says it is an estimate and carries the source of its numbers.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator

from . import datapack, dates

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
    date: str | None = None  # YYYY-MM-DD game date chosen by the user (past dates need simulate_future)
    kickoff_local: str | None = None  # HH:MM local time at the venue; overrides/sets the kickoff
    players: int = Field(ge=1, le=80)
    coaches: int = Field(ge=0, le=15)
    staff: int = Field(ge=0, le=25)
    earliest_departure: str | None = None  # local time at origin, "YYYY-MM-DDTHH:MM"
    budget_cap_usd: float | None = Field(default=None, gt=0)
    lodging_cap_per_night_usd: float | None = Field(default=None, gt=0)
    preferences: Preferences = Field(default_factory=Preferences)
    preferred_hotel: str | None = Field(default=None, max_length=120)  # staff pick from "What we compared"
    simulate_future: bool = False  # past game -> price it on the next equivalent future date

    @field_validator("earliest_departure")
    @classmethod
    def _iso(cls, v):
        if not v:
            return None
        return datetime.fromisoformat(v.replace(" ", "T")).strftime("%Y-%m-%dT%H:%M")  # drop seconds

    @field_validator("date")
    @classmethod
    def _date(cls, v):
        if v:
            date.fromisoformat(v)
        return v or None

    @field_validator("opponent", mode="before")
    @classmethod
    def _opp(cls, v):
        if v is None or not str(v).strip():
            raise ValueError("Enter the opponent (for example Bradley or University of Iowa)")
        return str(v).strip()

    @field_validator("kickoff_local")
    @classmethod
    def _kick(cls, v):
        """Accept 19:00, 19:00:00 or 7:00 PM; store HH:MM."""
        if not v:
            return None
        for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I %p"):
            try:
                return datetime.strptime(v.strip().upper(), fmt).strftime("%H:%M")
            except ValueError:
                continue
        raise ValueError("Kickoff time must look like 19:00")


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
    factor = s["charter_rate_factor"] if vehicle["rate_source"] == "estimate" else 1.0
    hourly = _num(vehicle["hourly_rate_usd"], 0) * factor  # estimates = benchmark x factor
    if nights == 0:
        return count * hourly * max(hours, _num(vehicle["min_hours"], 0))
    daily = _num(vehicle["daily_rate_usd"])
    daily = hourly * 10 if daily is None else daily * factor
    days = nights + 1
    return count * (daily * days + s["driver_meal_per_day_usd"] * days)


def _fmt(dt: datetime) -> str:
    # Portable formatting (Windows strftime has no %-d / %-I)
    hour = dt.hour % 12 or 12
    return f"{dt:%a %b} {dt.day}, {hour}:{dt:%M} {'AM' if dt.hour < 12 else 'PM'} {dt.tzname()}"


def _flag(level, code, message, source=None, fix=None):
    return {"level": level, "code": code, "message": message, "source": source, "fix": fix}


DINNER_FIRST = ("italian", "american", "steak", "bbq", "barbecue", "mexican", "chinese", "seafood", "regional")


def _dinner_rank(cuisine: str) -> int:
    """Team dinner: sit-down cuisines first, pizza last (price breaks ties)."""
    c = (cuisine or "").lower()
    if "pizza" in c:
        return 2
    return 0 if any(k in c for k in DINNER_FIRST) else 1


def _policy(pid, level=None):
    p = datapack.load()["policies"][pid]
    sev = level or {"block": "block", "warning": "warning"}.get(p["severity"], "info")
    return _flag(sev, pid, p["message"], p["source"])


# ---------- main entry ----------

def resolve_game(req: TripRequest, overrides: dict | None = None, now: date | None = None):
    """Find the game and its effective date (business rule: no trips in the past)."""
    s = effective_settings(overrides)
    game = datapack.venue_for(req.opponent)
    if not game:
        raise PlanError(f"FalconAway could not locate '{req.opponent}'. Check the spelling, or add ORS_API_KEY so new "
                        "opponents can be found automatically.")
    if not req.date:
        raise PlanError("Enter the game date.")
    game = {**game, "game_id": f"{game['venue_id']}-{req.date}", "date": req.date, "venue_game_id": game["venue_id"]}
    if not req.kickoff_local:
        game["kickoff_assumed"] = True  # venue's usual kickoff; the user should confirm
    if req.kickoff_local:
        game["kickoff_local"] = req.kickoff_local
    if not game["kickoff_local"]:
        game["kickoff_local"] = s["default_kickoff_local"]
        game["kickoff_assumed"] = True
    try:
        eff, shift, simulated = dates.resolve_trip_date(date.fromisoformat(game["date"]), req.simulate_future,
                                                        int(s["min_lead_days"]), now)
    except ValueError as e:
        raise PlanError(str(e)) from None
    return game, eff, shift, simulated


def plan(req: TripRequest, overrides: dict | None = None, live: dict | None = None, now: date | None = None) -> dict:
    """Build packages. `live` may carry real hotels/restaurants/route fetched by app.live; else the data pack."""
    s = effective_settings(overrides)
    base = datapack.load()
    live = live or {}
    game, eff_date, shift_days, simulated = resolve_game(req, overrides, now)
    # Stored hotels are for their own city only (never show Peoria hotels for a Huntington trip)
    local_hotels = [h for h in base["hotels"] if game["city"].lower() in h.get("city", "").lower()]
    data = {**base, "hotels": live.get("hotels") or local_hotels,
            "restaurants": live.get("restaurants") or base["restaurants"]}
    leg = live.get("route") or datapack.travel_leg("BGSU", game["venue_game_id"])
    if not leg:
        raise PlanError(f"No route to {game['venue']} yet. Add ORS_API_KEY to .env so FalconAway can map it.")
    if float(leg["drive_min"]) > s["max_bus_drive_hours"] * 60:
        raise PlanError(f"{game['venue']} is about {float(leg['distance_mi']):,.0f} miles away "
                        f"({float(leg['drive_min']) / 60:.0f} h by road each way). That is too far for a charter bus. "
                        "FalconAway plans bus trips only - flights are not supported yet.")

    home_tz = ZoneInfo(data["settings_raw"]["origin_location"]["timezone"])
    away_tz = ZoneInfo(game["timezone"])
    kickoff = datetime.fromisoformat(f"{eff_date}T{game['kickoff_local']}").replace(tzinfo=away_tz)
    drive = timedelta(minutes=float(leg["drive_min"]))
    distance = float(leg["distance_mi"])
    game_end = kickoff + timedelta(hours=s["game_duration_hours"])
    leave_after = game_end + timedelta(minutes=s["post_game_departure_min"])
    back_home = leave_after + drive
    earliest = datetime.fromisoformat(req.earliest_departure).replace(tzinfo=home_tz) if req.earliest_departure else None
    if earliest and shift_days:
        earliest += timedelta(days=shift_days)  # move the constraint with the simulated date

    if earliest and earliest >= kickoff:
        raise PlanError(f"The earliest departure ({_fmt(earliest)}) is after kickoff ({_fmt(kickoff)}). "
                        "The team has to leave before the game - please fix the departure time.")
    people = _travelers(req)
    n = len(people)
    latest_ok_departure = kickoff - timedelta(minutes=s["arrive_stadium_minutes_before_game"]) - drive

    trip_flags = [_policy("BGSU-PCARD-TEAM-TRAVEL"), _policy("BGSU-QUOTES-DOCUMENTATION")]
    if game.get("geocoded"):
        trip_flags.insert(0, _flag("warning", "NEW-OPPONENT",
                                   f"{game['opponent']} is not in the venue list. Location found automatically "
                                   f"({game['city']}, {game['state']}; time zone {game['timezone']} inferred from the state). Please confirm."))
    if game.get("kickoff_assumed"):
        trip_flags.insert(0, _flag("warning", "KICKOFF-ASSUMED",
                                   f"Kickoff time not given; using the usual {game['kickoff_local']} local kickoff at {game['venue']}. Confirm it."))
    if simulated:
        trip_flags.insert(0, _flag("warning", "SIMULATED-DATE",
                                   f"The date entered ({date.fromisoformat(game['date']):%a %b %d, %Y}) is in the past. "
                                   f"This plan simulates the same trip on {eff_date:%a %b %d, %Y} so prices are current."))
    if req.coaches + req.staff == 0:
        trip_flags.insert(0, _flag("warning", "NO-SUPERVISOR",
                                   "No coach or staff listed. BGSU student travel needs at least one university employee "
                                   "travelling with the team.", "https://www.bgsu.edu/dean-of-students/student-travel-policy"))
    for src in live.get("sources", []):
        trip_flags.append(_flag("info" if src["live"] else "warning", "DATA-SOURCE", src["message"], src.get("url")))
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
                flags.append(_flag("block", "NO-OVERNIGHT", "The earliest allowed departure is on game day, so an overnight trip is not possible.",
                                   fix={"label": "Allow leaving the day before", "extra_cost_usd": 0, "kind": "request",
                                        "change": {"field": "earliest_departure", "op": "set",
                                                   "value": f"{day_before}T{s['day_before_departure_local']}"}}))
        arrive = depart + drive
        if arrive > kickoff - timedelta(minutes=s["arrive_stadium_minutes_before_game"]):
            feasible = False
            flags.append(_flag("block", "LATE-ARRIVAL", f"Arrives {_fmt(arrive.astimezone(away_tz))}, too close to kickoff.",
                               fix={"label": f"Allow departure by {_fmt(latest_ok_departure.astimezone(home_tz))}",
                                    "extra_cost_usd": 0, "kind": "request",
                                    "change": {"field": "earliest_departure", "op": "set",
                                               "value": latest_ok_departure.astimezone(home_tz).strftime("%Y-%m-%dT%H:%M")}}))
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
        max_day = s.get("max_same_day_trip_hours", 24)
        if nights == 0 and hours_out > max_day:
            feasible = False
            flags.append(_flag("block", "LONG-DAY",
                               f"A same-day round trip keeps the team on the road about {hours_out:.0f}h "
                               f"(limit {max_day}h). Not safe for players or drivers."))
        elif on_duty > s["driver_max_on_duty_hours"] or driving > s["driver_max_driving_hours"]:
            feasible = False
            msg_hours = (f"One driver would be on duty {on_duty:.1f}h and drive {driving:.1f}h "
                         f"(limits {s['driver_max_on_duty_hours']}h / {s['driver_max_driving_hours']}h).")
            if driving <= 2 * s["driver_max_driving_hours"] and on_duty <= 2 * s["driver_max_on_duty_hours"]:
                relief = round(n_buses * s["relief_driver_cost_per_hour"] * on_duty)
                flags.append(_flag("block", "DRIVER-HOURS", msg_hours,
                                   fix={"label": f"Add a relief driver{'s' if n_buses > 1 else ''}", "extra_cost_usd": relief,
                                        "kind": "cost", "note": "Estimate - confirm with the charter vendor."}))
            else:
                flags.append(_flag("block", "DRIVER-HOURS", msg_hours + " Even two drivers could not cover it."))

        # 3) Hotel
        lodging, lodging_cost, rooms = None, 0.0, None
        picked = _find_hotel(data["hotels"], req.preferred_hotel) if nights and req.preferred_hotel else None
        if nights and req.preferred_hotel and not picked:
            flags.append(_flag("warning", "HOTEL-NOT-FOUND", f"'{req.preferred_hotel}' is not in the hotel list for this trip, so the usual rule was used."))
        if nights:
            if picked:  # the staff chose this hotel: use it even outside the limits, but say so
                hotels = [picked]
                flags.append(_flag("info", "HOTEL-CHOSEN", f"Hotel chosen by staff: {picked['name']}."))
                if _num(picked["travel_min_to_venue"], 999) > s["max_hotel_travel_min"]:
                    flags.append(_flag("warning", "HOTEL-FAR", f"{picked['name']} is {_num(picked['travel_min_to_venue']):.0f} min from the stadium "
                                                               f"(limit {s['max_hotel_travel_min']} min)."))
                if req.lodging_cap_per_night_usd and _num(picked["price_per_night_usd"], 0) > req.lodging_cap_per_night_usd:
                    flags.append(_flag("warning", "HOTEL-OVER-CAP", f"{picked['name']} costs ${_num(picked['price_per_night_usd']):,.0f}/night, "
                                                                    f"over your ${req.lodging_cap_per_night_usd:,.0f} cap."))
            else:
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
                near = [h for h in data["hotels"] if _num(h["travel_min_to_venue"], 999) <= s["max_hotel_travel_min"]]
                fix = None
                if near and req.lodging_cap_per_night_usd:
                    cheapest = min(_num(h["price_per_night_usd"]) for h in near)
                    fix = {"label": f"Raise the lodging cap to ${cheapest:,.0f}/night", "extra_cost_usd": 0, "kind": "request",
                           "change": {"field": "lodging_cap_per_night_usd", "op": "set", "value": f"{cheapest:.0f}"}}
                why = ("No hotel prices for this city right now (the live hotel search did not answer). Try again in a minute."
                       if not data["hotels"] else "No hotel fits the travel-time limit and lodging cap.")
                flags.append(_flag("block", "NO-HOTEL", why, fix=fix))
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
                           "lat": _num(h.get("lat")), "lon": _num(h.get("lon")), "url": h.get("url") or "",
                           "rating": h.get("rating"), "rooms": rooms, "nights": nights}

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
            rests = [r for r in data["restaurants"] if r["fast_food"] == "false"
                     and (not r.get("group_capacity") or int(r["group_capacity"]) >= n)]
            if first_dinner and rests:
                prefs = [c.lower() for c in req.preferences.preferred_cuisines]
                liked = [r for r in rests if any(p in r["cuisine"].lower() for p in prefs)]
                if prefs and not liked:
                    flags.append(_flag("info", "PREF-CUISINE", "No group restaurant in the data pack matches the preferred cuisine."))
                r = min(liked or rests, key=lambda r: (_dinner_rank(r["cuisine"]), _num(r["price_per_person_usd"])))
                group_restaurant = {"restaurant_id": r["restaurant_id"], "name": r["name"], "cuisine": r["cuisine"],
                                    "price_per_person_usd": _num(r["price_per_person_usd"]), "price_source": r["price_source"],
                                    "travel_min": _num(r.get("travel_min_from_downtown")), "url": r.get("url"),
                                    "lat": _num(r.get("lat")), "lon": _num(r.get("lon"))}
                if not r.get("group_capacity"):
                    flags.append(_flag("info", "CONFIRM-GROUP-TABLE", f"Call {r['name']} to confirm a table for {n}."))
                first_dinner["group"] = group_restaurant
                if first_dinner["time"] < arrive + timedelta(minutes=45):  # team dinner only after arriving and checking in
                    first_dinner["time"] = arrive + timedelta(minutes=45)
                flags.append(_policy("BGSU-GROUP-MEAL-NO-PER-DIEM", "info"))
            elif first_dinner:
                flags.append(_flag("info", "NO-GROUP-RESTAURANT", "No non-fast-food restaurant can seat the whole group; per diem used."))

        meal_cost = 0.0
        for m in meals:
            m["type"] = "group" if m.get("group") else "per_diem"
            unit = m["group"]["price_per_person_usd"] if m.get("group") else per_diem[m["meal"]]
            m["cost_usd"] = round(unit * n, 2)
            meal_cost += unit * n
            m["on_road"] = not m.get("post_game") and (depart <= m["time"] < arrive or leave_after <= m["time"] < back_home)
            m["time_iso"] = m["time"].isoformat()
            m["time"] = _fmt(m["time"].astimezone(away_tz))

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
            "metrics": {"rest_hours_before_game": round((kickoff - arrive).total_seconds() / 3600, 1),
                        "hotel_minutes": lodging["travel_min_to_venue"] if lodging else None,
                        "home_iso": back_home.isoformat(), "total": round(total)},
            "timeline": {
                "depart_home": _fmt(depart.astimezone(home_tz)),
                "arrive_city": _fmt(arrive.astimezone(away_tz)),
                "kickoff": _fmt(kickoff),
                "leave_after_game": _fmt(leave_after),
                "return_home": _fmt(back_home.astimezone(home_tz)),
                "iso": {"depart_home": depart.isoformat(), "arrive_city": arrive.isoformat(), "kickoff": kickoff.isoformat(),
                        "leave_after_game": leave_after.isoformat(), "return_home": back_home.isoformat()},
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

    # Infeasible packages: keep only those with a known fix (shown greyed); else drop to "ruled out"
    ruled_out = []
    for p in packages:
        blocks = [f for f in p["flags"] if f["level"] == "block"]
        p["fixable"] = bool(blocks) and all(f.get("fix") for f in blocks)
        if p["fixable"]:
            p["fixes"] = [f["fix"] for f in blocks]
            p["total_with_fix_usd"] = p["costs_usd"]["total"] + sum(f["fix"].get("extra_cost_usd", 0) for f in blocks)
    feasible_pkgs = [p for p in packages if p["feasible"]]
    if not feasible_pkgs:
        # Long trips: if the only thing missing is a priced extra (a relief driver), include it instead of refusing.
        for p in packages:
            if cost_fix_only(p):
                apply_cost_fixes(p, req)
        feasible_pkgs = [p for p in packages if p["feasible"]]
    if not feasible_pkgs:
        reasons = "; ".join(f"{p['name']}: " + " ".join(f["message"] for f in p["flags"] if f["level"] == "block")
                            + (" (fix: " + ", ".join(x["label"] for x in p.get("fixes", [])) + ")" if p.get("fixable") else "")
                            for p in packages)
        raise PlanError(f"No package works with these inputs. {reasons}")
    for p in packages:
        if not p["feasible"] and not p["fixable"]:
            ruled_out.append({"id": p["id"], "name": p["name"],
                              "reasons": [f["message"] for f in p["flags"] if f["level"] == "block"]})
    packages = [p for p in packages if p["feasible"] or p["fixable"]]

    # Comparative badges, computed by code across feasible packages
    def _best(key, pick):
        cands = [p for p in feasible_pkgs if key(p) is not None]
        if not cands:
            return None
        top = key(pick(cands, key=key))
        winners = [p for p in cands if key(p) == top]
        return winners[0]["id"] if len(winners) == 1 else None  # no badge on ties
    badge_of = {}
    for label, pid in (("Cheapest", _best(lambda p: p["costs_usd"]["total"], min)),
                       ("Most rest before the game", _best(lambda p: p["metrics"]["rest_hours_before_game"], max)),
                       ("Closest hotel", _best(lambda p: p["metrics"]["hotel_minutes"], min)),
                       ("Earliest home", _best(lambda p: p["metrics"]["home_iso"], min))):
        if pid and len(feasible_pkgs) > 1:
            badge_of.setdefault(pid, []).append(label)
    for p in packages:
        p["badges"] = badge_of.get(p["id"], [])

    # What was compared (shown to the user so the search is visible)
    chosen = {}
    for p in packages:
        if p.get("lodging"):
            chosen.setdefault(p["lodging"]["hotel_id"], []).append(p["id"])
    hotels_cmp = sorted(({"hotel_id": h["hotel_id"], "name": h["name"], "price_per_night_usd": _num(h["price_per_night_usd"]),
                          "travel_min_to_venue": _num(h["travel_min_to_venue"]), "breakfast": h["breakfast_included"] == "true",
                          "source": h["price_source"], "url": h.get("url") or "", "rating": h.get("rating"),
                          "within_limit": _num(h["travel_min_to_venue"], 999) <= s["max_hotel_travel_min"]
                                          and (not req.lodging_cap_per_night_usd or _num(h["price_per_night_usd"], 1e9) <= req.lodging_cap_per_night_usd),
                          "chosen_by": chosen.get(h["hotel_id"], [])} for h in data["hotels"]),
                        key=lambda h: (not h["within_limit"], h["price_per_night_usd"] or 1e9))
    group_ids = {p["group_restaurant"]["restaurant_id"]: p["id"] for p in packages if p.get("group_restaurant")}
    rest_cmp = [{"name": r["name"], "cuisine": r["cuisine"], "price_per_person_usd": _num(r["price_per_person_usd"]),
                 "travel_min": _num(r.get("travel_min_from_downtown")), "url": r.get("url") or "",
                 "excluded": "fast food" if r["fast_food"] == "true" else "",
                 "chosen_by": [group_ids[r["restaurant_id"]]] if r["restaurant_id"] in group_ids else []}
                for r in data["restaurants"]]

    return {
        "disclaimer": DISCLAIMER,
        "return_policy": f"Return right after the game, the same night (home around {_fmt(back_home.astimezone(home_tz))}).",
        "ruled_out": ruled_out,
        "compared": {"hotels": hotels_cmp[:15], "restaurants": rest_cmp[:20]},
        "venue_coords": live.get("venue") or ({"lat": _num(game.get("venue_lat")), "lon": _num(game.get("venue_lon"))}
                                              if game.get("venue_lat") else None),
        "game": {**{k: game[k] for k in ("game_id", "kickoff_local", "timezone", "opponent", "venue", "city", "state", "source_url")},
                 "date": eff_date.isoformat(), "original_date": game["date"], "simulated": simulated, "shift_days": shift_days,
                 "kickoff_assumed": bool(game.get("kickoff_assumed"))},
        "request": req.model_dump(),
        "travelers": {"total": n, "players": req.players, "coaches": req.coaches, "staff": req.staff},
        "route": {"distance_mi": distance, "drive_min": float(leg["drive_min"]), "source": leg["source"]},
        "hotels_considered": len(data["hotels"]), "restaurants_considered": len(data["restaurants"]),
        "settings_used": {k: s[k] for k in list(EDITABLE) + ["meal_per_diem_usd"]},
        "trip_flags": trip_flags,
        "packages": packages,
    }


def _find_hotel(hotels: list[dict], name: str):
    n = name.strip().lower()
    return next((h for h in hotels if h["name"].lower() == n), None) or \
        next((h for h in hotels if n in h["name"].lower()), None)


def cost_fix_only(p: dict) -> bool:
    """Not feasible, but every fix is a priced extra (e.g. a relief driver), not a change to the request."""
    return (not p["feasible"] and p.get("fixable") and bool(p.get("fixes"))
            and all(x.get("kind") == "cost" for x in p["fixes"]))


def apply_cost_fixes(p: dict, req: "TripRequest") -> dict:
    """Make the package feasible by including its priced fixes (code adds the cost; the rule is still met)."""
    extra = sum(x.get("extra_cost_usd", 0) for x in p["fixes"])
    p["costs_usd"]["transport"] += extra
    p["costs_usd"]["total"] += extra
    p["metrics"]["total"] += extra
    p["transport"]["relief_driver_usd"] = extra
    p["flags"] = [f if f["level"] != "block" else
                  {**f, "level": "warning", "fix": None,
                   "message": f"{f['message']} Included: {f['fix']['label'].lower()} (+${f['fix']['extra_cost_usd']:,} estimate, confirm with the vendor)."}
                  for f in p["flags"]]
    if req.budget_cap_usd and p["costs_usd"]["total"] > req.budget_cap_usd and not any(f["code"] == "OVER-BUDGET" for f in p["flags"]):
        p["flags"].append(_flag("warning", "OVER-BUDGET", f"Over the budget cap by ${p['costs_usd']['total'] - req.budget_cap_usd:,.0f}."))
    p.update(feasible=True, fixable=False, fixes=[], total_with_fix_usd=None)
    return p


def summary_for_model(result: dict) -> dict:
    """Compact, number-carrying summary sent to Aivana. The model reads it; it never computes.
    Differences between packages are computed here, so the model can compare without doing math."""
    feas = [p["costs_usd"]["total"] for p in result["packages"] if p["feasible"]]
    cheapest = min(feas) if feas else None
    n = result["travelers"]["total"] or 1
    return {
        "game": f"at {result['game']['opponent']} ({result['game']['city']}), {result['game']['date']} {result['game']['kickoff_local']} local",
        "travelers": result["travelers"]["total"],
        "budget_cap_usd": result["request"].get("budget_cap_usd"),
        "lodging_cap_per_night_usd": result["request"].get("lodging_cap_per_night_usd"),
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
            "costs_usd": {k: v for k, v in p["costs_usd"].items() if k != "total"},
            "extra_vs_cheapest_usd": (p["costs_usd"]["total"] - cheapest) if cheapest is not None and p["feasible"] else None,
            "per_traveler_usd": round(p["costs_usd"]["total"] / n),
            "hotel_price_per_night_usd": p["lodging"]["price_per_night_usd"] if p["lodging"] else None,
            "rest_hours_before_game": p["metrics"]["rest_hours_before_game"],
            "issues": [f["message"] for f in p["flags"] if f["level"] in ("block", "warning")],
            **({"would_work_with": [x["label"] for x in p.get("fixes", [])],
                "total_with_fix_usd": p.get("total_with_fix_usd")} if not p["feasible"] else {}),
        } for p in result["packages"]],
    }


def check_destination(opponent: str) -> dict:
    """Where is this opponent and is it reachable by bus? Used on the review screen before planning."""
    s = datapack.load()["settings"]
    g = datapack.venue_for(opponent) if opponent and opponent.strip() else None
    if not g:
        return {"ok": False, "found": False,
                "message": f"Could not locate '{opponent}'. Check the spelling (e.g. 'Iowa' or 'University of Iowa')."}
    leg = datapack.travel_leg("BGSU", g["venue_id"])
    if leg:
        miles, minutes, est = float(leg["distance_mi"]), float(leg["drive_min"]), leg["source"] == "estimate_pending_api"
    elif g.get("venue_lat"):
        from .live import BGSU, _haversine_mi, route_from_bgsu
        lat, lon = float(g["venue_lat"]), float(g["venue_lon"])
        r = route_from_bgsu(lat, lon)  # same road data the planner uses, so the numbers match
        if r:
            miles, minutes, est = float(r["distance_mi"]), float(r["drive_min"]), False
        else:
            miles = _haversine_mi(BGSU, {"lat": lat, "lon": lon}) * 1.2
            minutes, est = miles / 55 * 60, True
    else:
        miles = minutes = None
        est = True
    out = {"found": True, "opponent": g["opponent"], "venue": g["venue"], "city": g["city"], "state": g["state"],
           "timezone": g["timezone"], "geocoded": g.get("geocoded", False), "default_kickoff": g["kickoff_local"],
           "distance_mi": round(miles) if miles else None, "drive_hours": round(minutes / 60, 1) if minutes else None,
           "estimate": est}
    if minutes and minutes > s["max_bus_drive_hours"] * 60:
        out.update(ok=False, message=f"{g['city']}, {g['state']} is about {miles:,.0f} miles away (~{minutes / 60:.0f} h by road each way). "
                                     "That is too far for a charter bus - FalconAway plans bus trips only.")
    else:
        out.update(ok=True, message=f"{g['venue']}, {g['city']}, {g['state']}"
                   + (f" · ~{miles:,.0f} mi · ~{minutes / 60:.1f} h by road" if miles else "")
                   + (" (located automatically - please confirm)" if g.get("geocoded") else ""))
    return out
