"""Check the data pack before the demo: required columns, types, and that every
price and time carries its source. Exit code 1 if anything is wrong.

    python scripts/validate_datapack.py
"""
import csv
import json
import re
import sys
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
errors, warnings = [], []

REQUIRED = {
    "roster.csv": ["id", "display_name", "role", "gender", "traveling", "origin"],
    "bus_vendors.csv": ["vehicle_id", "vendor", "capacity", "approved_by_bgsu", "hourly_rate_usd", "min_hours", "rate_source", "rate_date"],
    "hotels.csv": ["hotel_id", "name", "travel_min_to_venue", "breakfast_included", "price_per_night_usd", "price_source", "price_date"],
    "restaurants.csv": ["restaurant_id", "name", "cuisine", "fast_food", "price_per_person_usd", "group_capacity", "price_source", "price_date"],
    "travel_times.csv": ["from_id", "to_id", "distance_mi", "drive_min", "source", "fetched_date"],
}
PRICE_SOURCES = {"estimate", "quote", "screenshot", "public_rate"}
TIME_SOURCES = {"estimate_pending_api", "openrouteservice", "osrm", "google", "mapbox"}
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def load(name):
    with open(DATA / name, newline="") as f:
        return list(csv.DictReader(f))


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


tables = {}
for name, cols in REQUIRED.items():
    if not (DATA / name).exists():
        errors.append(f"{name}: missing file")
        continue
    rows = load(name)
    tables[name] = rows
    missing = [c for c in cols if c not in (rows[0].keys() if rows else [])]
    if missing:
        errors.append(f"{name}: missing columns {missing}")
    if not rows:
        errors.append(f"{name}: no rows")

# Roster: synthetic people only
for r in tables.get("roster.csv", []):
    if r["origin"] != "synthetic":
        errors.append(f"roster {r['id']}: origin must be 'synthetic' (event rule)")
    if not re.match(r"^(Player \d{2}|Head Coach|Assistant Coach \d|Athletic Trainer|Equipment Manager|Staff \d+)$", r["display_name"]):
        warnings.append(f"roster {r['id']}: display_name '{r['display_name']}' does not look synthetic - check it is not a real person")
    if r["role"] not in {"player", "coach", "staff"}:
        errors.append(f"roster {r['id']}: bad role {r['role']}")

# Prices need a source and a date
for name, price_col, src_col, date_col in [
    ("bus_vendors.csv", "hourly_rate_usd", "rate_source", "rate_date"),
    ("hotels.csv", "price_per_night_usd", "price_source", "price_date"),
    ("restaurants.csv", "price_per_person_usd", "price_source", "price_date"),
]:
    for r in tables.get(name, []):
        rid = next(iter(r.values()))
        if num(r[price_col]) is None or num(r[price_col]) <= 0:
            errors.append(f"{name} {rid}: {price_col} must be a positive number")
        if r[src_col] not in PRICE_SOURCES:
            errors.append(f"{name} {rid}: {src_col} must be one of {sorted(PRICE_SOURCES)}")
        if not DATE.match(r[date_col] or ""):
            errors.append(f"{name} {rid}: {date_col} must be YYYY-MM-DD")
        if r[src_col] == "estimate":
            warnings.append(f"{name} {rid}: price is an estimate (replace with quote/screenshot when available)")

# Vendors: approved flag and capacity
for r in tables.get("bus_vendors.csv", []):
    if r["approved_by_bgsu"] not in {"true", "false"}:
        errors.append(f"bus_vendors {r['vehicle_id']}: approved_by_bgsu must be true/false")
    if num(r["capacity"]) is None:
        errors.append(f"bus_vendors {r['vehicle_id']}: capacity must be a number")

# Travel times
for r in tables.get("travel_times.csv", []):
    if r["source"] not in TIME_SOURCES:
        errors.append(f"travel_times {r['from_id']}->{r['to_id']}: unknown source {r['source']}")
    if r["source"] == "estimate_pending_api":
        warnings.append(f"travel_times {r['from_id']}->{r['to_id']}: still an estimate - run scripts/fetch_travel_times.py")

# Venues: every venue has a time zone and default kickoff; the main venue has a stored route
venues = load("venues.csv") if (DATA / "venues.csv").exists() else []
if not venues:
    errors.append("venues.csv: missing or empty")
for v in venues:
    if not v["timezone"] or not v["default_kickoff"]:
        errors.append(f"venues {v['venue_id']}: needs timezone and default_kickoff")
    if not v["lat"]:
        warnings.append(f"venues {v['venue_id']}: no coordinates - geocoded at runtime when ORS_API_KEY is set")
if not any(t["from_id"] == "BGSU" and t["to_id"] == "BRADLEY" for t in tables.get("travel_times.csv", [])):
    errors.append("travel_times.csv: missing BGSU -> BRADLEY")

# JSON files
for name in ["settings.json", "policies.json"]:
    try:
        obj = json.loads((DATA / name).read_text())
    except Exception as e:
        errors.append(f"{name}: {e}")
        continue
    if name == "settings.json":
        for k, v in obj.items():
            if k.startswith("_"):
                continue
            if not isinstance(v, dict) or "value" not in v or "origin" not in v:
                errors.append(f"settings.json: '{k}' needs 'value' and 'origin'")
    else:
        for p in obj:
            for k in ["id", "rule", "severity", "message", "source"]:
                if k not in p:
                    errors.append(f"policies.json {p.get('id', '?')}: missing '{k}'")

for w in warnings:
    print("WARN ", w)
for e in errors:
    print("ERROR", e)
print(f"\n{len(errors)} errors, {len(warnings)} warnings")
sys.exit(1 if errors else 0)
