"""Fetch real driving distances/times once and save them to data/travel_times.csv.

Run before the demo, never during a user request:
    export ORS_API_KEY=...   # free key from openrouteservice.org
    python scripts/fetch_travel_times.py

Uses OpenRouteService (geocode + directions). Rows that cannot be fetched keep
their previous estimate so the app always has a number to work with.
"""
import csv
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
ORS = "https://api.openrouteservice.org"
KEY = os.environ.get("ORS_API_KEY")

ORIGIN = ("BGSU", "BGSU campus (Bowling Green OH)", "Bowling Green State University, Bowling Green, OH 43403")


def get(url):
    req = urllib.request.Request(url, headers={"Authorization": KEY, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def geocode(text):
    q = urllib.parse.urlencode({"text": text, "size": 1, "boundary.country": "US"})
    feats = get(f"{ORS}/geocode/search?{q}")["features"]
    if not feats:
        raise ValueError(f"no geocode result for {text!r}")
    return feats[0]["geometry"]["coordinates"]  # [lon, lat]


def drive(a, b):
    q = urllib.parse.urlencode({"start": f"{a[0]},{a[1]}", "end": f"{b[0]},{b[1]}"})
    s = get(f"{ORS}/v2/directions/driving-car?{q}")["features"][0]["properties"]["summary"]
    return round(s["distance"] / 1609.344, 1), round(s["duration"] / 60)


def main():
    if not KEY:
        sys.exit("Set ORS_API_KEY first (free key at openrouteservice.org).")

    today = dt.date.today().isoformat()
    with open(DATA / "venues.csv") as f:
        games = [{"game_id": v["venue_id"], "venue_address": v["address"], "venue": v["venue"], "city": v["city"],
                  "state": v["state"]} for v in csv.DictReader(f)]
    with open(DATA / "hotels.csv") as f:
        hotels = list(csv.DictReader(f))

    pairs = []  # (from_id, to_id, from_label, to_label, from_query, to_query)
    for g in games:
        venue_q = g["venue_address"] or f"{g['venue']}, {g['city']}, {g['state']}"
        pairs.append((ORIGIN[0], g["game_id"], ORIGIN[1], f"{g['venue']} ({g['city']} {g['state']})", ORIGIN[2], venue_q))
        for h in hotels:
            hq = f"{h['name']}, {h['address']}, {h['city']}" if h["address"] else f"{h['name']}, {h['city']}"
            pairs.append((h["hotel_id"], g["game_id"], h["name"], g["venue"], hq, venue_q))

    out_path = DATA / "travel_times.csv"
    old = {}
    if out_path.exists():
        with open(out_path) as f:
            old = {(r["from_id"], r["to_id"]): r for r in csv.DictReader(f)}

    cache, rows = {}, []
    for fid, tid, fl, tl, fq, tq in pairs:
        try:
            a = cache.setdefault(fq, geocode(fq))
            b = cache.setdefault(tq, geocode(tq))
            mi, mins = drive(a, b)
            rows.append(dict(from_id=fid, to_id=tid, from_label=fl, to_label=tl, distance_mi=mi,
                             drive_min=mins, source="openrouteservice", fetched_date=today, notes=""))
            print(f"ok   {fl} -> {tl}: {mi} mi, {mins} min")
            time.sleep(1.6)  # stay under the free-tier rate limit
        except Exception as e:  # keep the previous estimate
            prev = old.get((fid, tid))
            if prev:
                rows.append(prev)
            print(f"FAIL {fl} -> {tl}: {e}")

    with open(out_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["from_id", "to_id", "from_label", "to_label", "distance_mi",
                                          "drive_min", "source", "fetched_date", "notes"])
        w.writeheader()
        w.writerows(rows)
    print(f"Saved {len(rows)} rows to {out_path}")


if __name__ == "__main__":
    main()
