"""Live data: real route (OpenRouteService), hotel prices (SerpApi Google Hotels) and
restaurants (OpenStreetMap Overpass). Every call is cached on disk; if an API fails or a key
is missing, the app falls back to the cache, then to the data pack, and says so.

gather() is a generator of progress events; its return value is the `live` dict for engine.plan().
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx

from . import datapack

log = logging.getLogger("live")
CACHE = Path(__file__).resolve().parent.parent / "data" / "cache"
ORS = "https://api.openrouteservice.org"
SERP = "https://serpapi.com/search.json"
OVERPASS_MIRRORS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
                    "https://overpass.private.coffee/api/interpreter"]
BGSU = {"name": "Bowling Green State University, Bowling Green, OH 43403", "lat": 41.3784, "lon": -83.6366}
UA = {"User-Agent": "FalconAway/1.0 (BGSU Hackathon 2026 student project)"}


def enabled() -> bool:
    return os.environ.get("LIVE_DATA", "1") != "0"


# ---------- cache ----------

def _cache_get(kind: str, key: dict, ttl_h: float, allow_stale=False):
    p = CACHE / f"{kind}_{hashlib.sha1(json.dumps(key, sort_keys=True).encode()).hexdigest()[:16]}.json"
    if not p.exists():
        return None
    obj = json.loads(p.read_text(encoding="utf-8"))
    age_h = (time.time() - obj["ts"]) / 3600
    if age_h <= ttl_h or allow_stale:
        obj["stale"] = age_h > ttl_h
        return obj
    return None


def _cache_put(kind: str, key: dict, data):
    CACHE.mkdir(parents=True, exist_ok=True)
    p = CACHE / f"{kind}_{hashlib.sha1(json.dumps(key, sort_keys=True).encode()).hexdigest()[:16]}.json"
    p.write_text(json.dumps({"ts": time.time(), "fetched_at": _now(), "key": key, "data": data}, indent=1), encoding="utf-8")


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


OSM_WAIT_S = 25  # longest we wait for restaurants before using the stored list
_RECENT_FAIL: dict[str, float] = {}


def _find_restaurants(venue: dict, radius: int):
    """Return (restaurants, source_message, step_message) or raise if no live source works."""
    if venue["lat"] is None:
        raise RuntimeError("venue coordinates missing")
    try:  # reliable, real places with Google's price range; cached for a week
        rests, note = _cached_call("restaurants_g", {"lat": venue["lat"], "lon": venue["lon"]}, 24 * 7,
                                   lambda: serp_restaurants(venue["lat"], venue["lon"]))
        if rests:
            return (rests, {"message": f"Restaurants: Google Maps via SerpApi ({note}). Per-person price from Google's price range where shown, else an estimate by type.",
                            "url": "https://serpapi.com/google-maps-api"}, f"{len(rests)} restaurants nearby (Google Maps)")
    except Exception as e:
        log.warning("google maps restaurants failed: %s; trying OpenStreetMap", e)
    rkey = {"lat": venue["lat"], "lon": venue["lon"], "r": radius}
    fkey = json.dumps(rkey, sort_keys=True)
    down = _RECENT_FAIL.get(fkey)
    if down and time.time() - down < 15 * 60 and not _cache_get("restaurants", rkey, 24 * 7, allow_stale=True):
        raise RuntimeError("OpenStreetMap did not answer a few minutes ago; not waiting again")
    try:
        rests, note = _cached_call("restaurants", rkey, 24 * 7, lambda: osm_restaurants(venue["lat"], venue["lon"], radius))
    except Exception:
        _RECENT_FAIL[fkey] = time.time()  # what-if / recommend / approve skip the wait
        raise
    if not rests:
        raise RuntimeError("no restaurants found")
    return (rests, {"message": f"Restaurants: OpenStreetMap ({note}). Prices per person are estimates by type.",
                    "url": "https://www.openstreetmap.org/copyright"}, f"{len(rests)} restaurants nearby (OpenStreetMap)")  # in memory: slow sources that just failed


def _cached_call(kind, key, ttl_h, fn):
    """Fresh cache -> API -> stale cache. Returns (data, note) or raises the API error if nothing works."""
    hit = _cache_get(kind, key, ttl_h)
    if hit:
        return hit["data"], f"cached {hit['fetched_at']}"
    try:
        data = fn()
        _cache_put(kind, key, data)
        return data, f"live {_now()}"
    except Exception as e:
        stale = _cache_get(kind, key, ttl_h, allow_stale=True)
        if stale:
            log.warning("%s failed (%s); using stale cache", kind, e)
            return stale["data"], f"cached {stale['fetched_at']} (live call failed)"
        raise


# ---------- providers ----------

def ors_route(a: dict, b: dict) -> dict:
    key = os.environ.get("ORS_API_KEY", "").strip()
    if not key:
        raise RuntimeError("ORS_API_KEY not set")
    r = httpx.post(f"{ORS}/v2/directions/driving-car", headers={"Authorization": key, **UA}, timeout=25,
                   json={"coordinates": [[a["lon"], a["lat"]], [b["lon"], b["lat"]]]})
    r.raise_for_status()
    summ = r.json()["routes"][0]["summary"]
    return {"distance_mi": round(summ["distance"] / 1609.344, 1), "drive_min": round(summ["duration"] / 60)}


def ors_geocode(text: str) -> dict:
    key = os.environ.get("ORS_API_KEY", "").strip()
    if not key:
        raise RuntimeError("ORS_API_KEY not set")
    r = httpx.get(f"{ORS}/geocode/search", headers=UA, timeout=20,
                  params={"api_key": key, "text": text, "size": 1, "boundary.country": "US"})
    r.raise_for_status()
    feats = r.json().get("features", [])
    if not feats:
        raise RuntimeError(f"address not found: {text}")
    lon, lat = feats[0]["geometry"]["coordinates"]
    return {"lat": lat, "lon": lon}


def ors_matrix(origin: dict, points: list[dict]) -> list[dict]:
    """Driving minutes/miles from origin to each point (one API call)."""
    key = os.environ.get("ORS_API_KEY", "").strip()
    if not key:
        raise RuntimeError("ORS_API_KEY not set")
    locs = [[origin["lon"], origin["lat"]]] + [[p["lon"], p["lat"]] for p in points]
    r = httpx.post(f"{ORS}/v2/matrix/driving-car", headers={"Authorization": key, **UA}, timeout=25,
                   json={"locations": locs, "sources": [0], "destinations": list(range(1, len(locs))),
                         "metrics": ["duration", "distance"], "units": "mi"})
    r.raise_for_status()
    d = r.json()
    return [{"minutes": round((dur or 0) / 60, 1), "miles": round(dist or 0, 1)}
            for dur, dist in zip(d["durations"][0], d["distances"][0])]


def serp_hotels(query: str, check_in: date, check_out: date) -> list[dict]:
    key = os.environ.get("SERPAPI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("SERPAPI_API_KEY not set")
    r = httpx.get(SERP, timeout=40, params={
        "engine": "google_hotels", "q": query, "check_in_date": check_in.isoformat(),
        "check_out_date": check_out.isoformat(), "adults": 2, "currency": "USD", "gl": "us", "hl": "en",
        "api_key": key})
    r.raise_for_status()
    body = r.json()
    if body.get("error"):
        raise RuntimeError(body["error"])
    out = []
    for p in body.get("properties", []):
        if p.get("type") and p["type"] != "hotel":  # skip vacation rentals
            continue
        price = (p.get("rate_per_night") or {}).get("extracted_lowest")
        gps = p.get("gps_coordinates") or {}
        if not price or "latitude" not in gps:
            continue
        amen = " ".join(p.get("amenities", [])).lower()
        out.append({"name": p.get("name", "Hotel"), "price": float(price), "lat": gps["latitude"],
                    "lon": gps["longitude"], "breakfast": "breakfast" in amen,
                    "rating": p.get("overall_rating"), "url": p.get("link") or ""})
    return out


FAST = ("burger", "sandwich", "chicken", "fast", "hot_dog", "hot dog", "donut", "coffee")
PRICE_LEVEL_USD = {"$": 12, "$$": 22, "$$$": 40, "$$$$": 65}  # per person, when Google shows only $ signs


def _price_pp(price: str | None) -> float | None:
    """'$10–20' -> 15; '$$' -> 22; None -> None."""
    if not price:
        return None
    nums = [float(n) for n in re.findall(r"\d+", price)]
    if nums:
        return round(sum(nums[:2]) / len(nums[:2]))
    return PRICE_LEVEL_USD.get(price.strip())


def serp_restaurants(lat: float, lon: float) -> list[dict]:
    """Restaurants near the venue from Google Maps (via SerpApi): real places with Google's price range."""
    key = os.environ.get("SERPAPI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("SERPAPI_API_KEY not set")
    r = httpx.get(SERP, timeout=40, params={"engine": "google_maps", "type": "search", "q": "restaurants",
                                            "ll": f"@{lat},{lon},14z", "hl": "en", "gl": "us", "api_key": key})
    r.raise_for_status()
    body = r.json()
    if body.get("error"):
        raise RuntimeError(body["error"])
    out = []
    for p in body.get("local_results", []):
        gps = p.get("gps_coordinates") or {}
        if "latitude" not in gps or not p.get("title"):
            continue
        kind = (p.get("type") or "restaurant").lower()
        cuisine = kind.replace(" restaurant", "").replace("restaurant", "").strip() or "american"
        fast = "fast food" in kind or any(k in kind for k in FAST) or ("pizza" in kind and (p.get("price") or "") == "$")
        url = p.get("website") or (f"https://www.google.com/maps/place/?q=place_id:{p['place_id']}" if p.get("place_id") else "")
        out.append({"name": p["title"], "cuisine": cuisine, "fast_food": fast, "lat": gps["latitude"], "lon": gps["longitude"],
                    "price_pp": _price_pp(p.get("price")), "price_text": p.get("price") or "", "rating": p.get("rating"),
                    "osm_url": url, "origin": "google_maps"})
    return out


def osm_restaurants(lat: float, lon: float, radius_m: int) -> list[dict]:
    q = (f'[out:json][timeout:25];(node["amenity"~"^(restaurant|fast_food)$"]["name"](around:{radius_m},{lat},{lon});'
         f'way["amenity"~"^(restaurant|fast_food)$"]["name"](around:{radius_m},{lat},{lon}););out center 80;')
    # Ask every public mirror at the same time and keep the first good answer (they are often busy).
    def ask(url):
        r = httpx.post(url, data={"data": q}, headers=UA, timeout=OSM_WAIT_S)
        r.raise_for_status()
        return r.json().get("elements", [])

    pool = ThreadPoolExecutor(max_workers=len(OVERPASS_MIRRORS))
    futures = {pool.submit(ask, u): u for u in OVERPASS_MIRRORS}
    elements, errors = None, []
    try:
        for f in as_completed(futures, timeout=OSM_WAIT_S + 2):
            try:
                elements = f.result()
                break
            except Exception as e:
                errors.append(e)
                log.warning("overpass %s failed: %s", futures[f], e)
    except FuturesTimeout:
        errors.append(TimeoutError(f"no answer in {OSM_WAIT_S} s"))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if elements is None:
        raise RuntimeError(f"all OpenStreetMap servers failed ({errors[-1] if errors else 'no answer'})")
    out = []
    for el in elements:
        t = el.get("tags", {})
        la, lo = el.get("lat") or el.get("center", {}).get("lat"), el.get("lon") or el.get("center", {}).get("lon")
        if not la:
            continue
        cuisine = t.get("cuisine", "").replace(";", ", ") or ("fast food" if t.get("amenity") == "fast_food" else "american")
        chain = bool(t.get("brand") or t.get("brand:wikidata"))
        fast = t.get("amenity") == "fast_food" or any(k in cuisine for k in FAST) or (chain and "pizza" in cuisine)
        out.append({"name": t["name"], "cuisine": cuisine, "fast_food": fast, "lat": la, "lon": lo,
                    "osm_url": f"https://www.openstreetmap.org/{el['type']}/{el['id']}"})
    return out


# ---------- helpers ----------

def _haversine_mi(a, b):
    r = 3958.8
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dp, dl = p2 - p1, math.radians(b["lon"] - a["lon"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _estimate_minutes(a, b):
    """Fallback: straight line x 1.3 road factor at 25 mph urban speed."""
    return round(_haversine_mi(a, b) * 1.3 / 25 * 60, 1)


def _price_for(cuisine: str, fast: bool, table: dict) -> float:
    if fast:
        return table["fast_food"]
    for k, v in table.items():
        if k != "default" and k.replace("_", " ") in cuisine.replace("_", " "):
            return v
    return table["default"]


def _step(id_, status, message, **extra):
    return {"type": "step", "id": id_, "status": status, "message": message, **extra}


# ---------- orchestrator ----------

def gather(game: dict, eff_date: date, n_people: int):
    """Yield progress events; return dict(route, hotels, restaurants, sources)."""
    s = datapack.load()["settings"]
    live = {"sources": []}
    venue = {"name": game.get("venue_address") or f"{game['venue']}, {game['city']}, {game['state']}",
             "lat": float(game["venue_lat"]) if game.get("venue_lat") else None,
             "lon": float(game["venue_lon"]) if game.get("venue_lon") else None}
    today = date.today().isoformat()

    vid = game.get("venue_game_id", game["game_id"])

    # 0) Venue coordinates (geocoded once if the data pack has none)
    if venue["lat"] is not None:
        live["venue"] = {"lat": venue["lat"], "lon": venue["lon"]}
    if venue["lat"] is None:
        try:
            pt, _ = _cached_call("geocode", {"q": venue["name"]}, 24 * 365, lambda: ors_geocode(venue["name"]))
            venue.update(pt)
            live["venue"] = pt
        except Exception as e:
            log.warning("geocode failed: %s", e)

    # 1) Route BGSU -> venue
    yield _step("route", "running", f"Mapping the route from Bowling Green to {game['city']}")
    try:
        if venue["lat"] is None:
            raise RuntimeError("venue coordinates missing")
        data, note = _cached_call("route", {"to": vid}, 24 * 30, lambda: ors_route(BGSU, venue))
        live["route"] = {**data, "source": "openrouteservice"}
        live["sources"].append({"live": True, "message": f"Route: OpenRouteService ({note}).", "url": "https://openrouteservice.org"})
        yield _step("route", "done", f"{data['distance_mi']:.0f} mi, about {data['drive_min'] / 60:.1f} h each way")
    except Exception as e:
        if not datapack.travel_leg("BGSU", vid) and venue["lat"] is not None:
            miles = _haversine_mi(BGSU, venue) * 1.2
            live["route"] = {"distance_mi": round(miles), "drive_min": round(miles / 55 * 60), "source": "estimate (straight line)"}
        live["sources"].append({"live": False, "message": f"Route: estimate (OpenRouteService unavailable: {e})."})
        yield _step("route", "fallback", "Using an estimated route")

    # 2) Hotels with real prices (night before the game)
    check_in, check_out = eff_date - timedelta(days=1), eff_date
    yield _step("hotels", "running", f"Searching hotels near {game['venue']} for {check_in:%a %b %d}")
    hotels_raw = []
    try:
        query = f"hotels near {venue['name']}"
        hotels_raw, note = _cached_call("hotels", {"q": query, "in": check_in.isoformat()}, 12,
                                        lambda: serp_hotels(query, check_in, check_out))
        if not hotels_raw:
            raise RuntimeError("no priced hotels returned")
        live["sources"].append({"live": True, "message": f"Hotel prices: Google Hotels via SerpApi for {check_in:%b %d} ({note}). Public rates, not group quotes.",
                                "url": "https://serpapi.com/google-hotels-api"})
        yield _step("hotels", "done", f"{len(hotels_raw)} hotels with live prices")
    except Exception as e:
        live["sources"].append({"live": False, "message": f"Hotels: data pack estimates (SerpApi unavailable: {e})."})
        yield _step("hotels", "fallback", "Using stored hotel estimates")

    # 3) Restaurants near the venue: Google Maps (SerpApi) first, OpenStreetMap second, data pack last
    yield _step("restaurants", "running", f"Looking for restaurants that can feed {n_people} people")
    rests_raw = []
    try:
        rests_raw, src_msg, step_msg = _find_restaurants(venue, int(s["restaurant_search_radius_m"]))
        live["sources"].append({"live": True, **src_msg})
        yield _step("restaurants", "done", step_msg)
    except Exception as e:
        live["sources"].append({"live": False, "message": f"Restaurants: data pack placeholders (no live source answered: {e})."})
        yield _step("restaurants", "fallback", "Using stored restaurant options")

    # 4) Travel times venue -> hotels / restaurants
    if (hotels_raw or rests_raw) and venue["lat"] is not None:
        yield _step("times", "running", "Measuring drive times to the stadium")
        rests_raw = sorted(rests_raw, key=lambda r: _haversine_mi(venue, r))[:20]
        points = hotels_raw + rests_raw
        try:
            key = {"v": vid, "pts": [[round(p["lat"], 5), round(p["lon"], 5)] for p in points]}
            times, note = _cached_call("matrix", key, 24 * 30, lambda: ors_matrix(venue, points))
            src = "openrouteservice"
            yield _step("times", "done", f"Drive times for {len(points)} places")
        except Exception:
            times = [{"minutes": _estimate_minutes(venue, p), "miles": round(_haversine_mi(venue, p) * 1.3, 1)} for p in points]
            src = "estimate (straight line x 1.3)"
            live["sources"].append({"live": False, "message": "Drive times to hotels/restaurants: straight-line estimate (OpenRouteService unavailable)."})
            yield _step("times", "fallback", "Estimated drive times from map distance")
        for p, t in zip(points, times):
            p["minutes"], p["miles"] = t["minutes"], t["miles"]
        if hotels_raw:
            live["hotels"] = [{
                "hotel_id": f"L{i + 1:02d}", "name": h["name"], "city": game["city"],
                "distance_to_venue_mi": h["miles"], "travel_min_to_venue": h["minutes"],
                "breakfast_included": "true" if h["breakfast"] else "false",
                "price_per_night_usd": h["price"], "price_source": "serpapi_google_hotels",
                "price_date": today, "time_source": src, "url": h["url"], "rating": h.get("rating"),
                "lat": h["lat"], "lon": h["lon"],
            } for i, h in enumerate(hotels_raw)]
        if rests_raw:
            table = s["restaurant_price_estimates_usd"]
            live["restaurants"] = [{
                "restaurant_id": f"O{i + 1:02d}", "name": r["name"], "cuisine": r["cuisine"],
                "fast_food": "true" if r["fast_food"] else "false",
                "price_per_person_usd": r.get("price_pp") or _price_for(r["cuisine"].lower(), r["fast_food"], table),
                "group_capacity": "", "reservation_required": "true",
                "travel_min_from_downtown": r["minutes"],
                "price_source": f"google_price_range {r['price_text']}" if r.get("price_pp") else "estimate_by_type",
                "price_date": today, "origin": r.get("origin", "openstreetmap"), "url": r["osm_url"], "lat": r["lat"], "lon": r["lon"],
                "rating": r.get("rating"),
            } for i, r in enumerate(rests_raw)]
    return live


# ---------- opponents that are not in venues.csv ----------

STATE_TZ = {
    **dict.fromkeys("CT DE DC FL GA IN KY ME MD MA MI NH NJ NY NC OH PA RI SC VT VA WV".split(), "America/New_York"),
    **dict.fromkeys("AL AR IL IA LA MN MS MO OK WI TX TN KS NE ND SD".split(), "America/Chicago"),
    **dict.fromkeys("CO ID MT NM UT WY".split(), "America/Denver"), "AZ": "America/Phoenix",
    **dict.fromkeys("CA NV OR WA".split(), "America/Los_Angeles"), "AK": "America/Anchorage", "HI": "Pacific/Honolulu",
}


def route_from_bgsu(lat: float, lon: float):
    """Real road distance/time from BGSU (cached), or None when live data is off or the API fails."""
    if not enabled() or not os.environ.get("ORS_API_KEY", "").strip():
        return None
    try:
        data, _ = _cached_call("route_pt", {"to": f"{lat:.4f},{lon:.4f}"}, 24 * 30,
                               lambda: ors_route(BGSU, {"lat": lat, "lon": lon}))
        return data
    except Exception as e:
        log.warning("route check failed: %s", e)
        return None


def _norm(name: str) -> str:
    n = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    n = re.sub(r"\buniv\b", "university", n)
    n = re.sub(r"^the ", "", re.sub(r"\s+", " ", n).strip())
    return n


def campus_candidates(opponent: str) -> list[str]:
    """Names to try, most likely first. 'iowa university' -> exact text, then 'University of Iowa'."""
    o = _norm(opponent)
    m = re.match(r"^(.+?) university$", o) or re.match(r"^university of (.+)$", o)
    core = m.group(1) if m else o
    if re.search(r"\b(university|college|institute|tech|state)\b", core):
        return [o]  # already a full school name, e.g. 'Ohio State University'
    if m:
        return list(dict.fromkeys([o, f"university of {core}", f"{core} university"]))
    out = [f"{core} university", f"university of {core}", f"{core} college", f"{core} state university"]
    return list(dict.fromkeys(out))  # keep order, drop duplicates


def _title(cand: str) -> str:
    small = {"of", "at", "the", "and"}
    return " ".join(w if (i and w in small) else w.capitalize() for i, w in enumerate(cand.split()))


def _wiki_campus(opponent: str, key: str):
    """Main-campus coordinates from the school's Wikipedia article, then city/state by reverse geocoding.
    The geocoder alone can return a satellite center (e.g. Upper Iowa's West Des Moines center instead of Fayette)."""
    for cand in campus_candidates(opponent):
        try:
            r = httpx.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{_title(cand).replace(' ', '_')}",
                          headers=UA, timeout=15, follow_redirects=True)
            if r.status_code != 200:
                continue
            d = r.json()
            desc = (d.get("description") or "").lower()
            c = d.get("coordinates")
            if d.get("type") != "standard" or not c or not any(w in desc for w in ("university", "college", "school")):
                continue
            rv = httpx.get(f"{ORS}/geocode/reverse", headers=UA, timeout=20,
                           params={"api_key": key, "point.lat": c["lat"], "point.lon": c["lon"], "size": 1})
            rv.raise_for_status()
            feats = rv.json().get("features", [])
            pr = feats[0]["properties"] if feats else {}
            if pr.get("region_a") not in STATE_TZ:
                continue
            return {"label": d.get("title") or _title(cand), "city": pr.get("locality") or pr.get("county") or "",
                    "state": pr["region_a"], "lat": c["lat"], "lon": c["lon"], "source": "wikipedia"}
        except Exception as e:
            log.warning("wikipedia lookup failed for %s: %s", cand, e)
    return None


def _best_campus(opponent: str, key: str):
    """Ask the geocoder for each candidate name and keep only an exact name match (avoids 'Upper Iowa University')."""
    for cand in campus_candidates(opponent):
        r = httpx.get(f"{ORS}/geocode/search", headers=UA, timeout=20,
                      params={"api_key": key, "text": cand, "size": 10, "boundary.country": "US"})
        r.raise_for_status()
        for f in r.json().get("features", []):
            pr = f["properties"]
            n = _norm(pr.get("name", ""))
            if (n == cand or n.startswith(cand + " main campus")) and pr.get("region_a") in STATE_TZ:
                return f
    return None


def resolve_unknown_venue(opponent: str):
    """Locate an opponent's campus with OpenRouteService geocoding. Returns a venues.csv-like row or None."""
    if not enabled() or not os.environ.get("ORS_API_KEY", "").strip():
        return None
    key = os.environ["ORS_API_KEY"].strip()

    def fetch():
        w = _wiki_campus(opponent, key)
        if w:
            return w
        f = _best_campus(opponent, key)
        if not f:
            return None
        pr = f["properties"]
        lon, lat = f["geometry"]["coordinates"]
        return {"label": pr.get("name") or pr.get("label"), "city": pr.get("locality") or pr.get("county") or "",
                "state": pr.get("region_a") or "", "lat": lat, "lon": lon}
    try:
        g, _ = _cached_call("opponent3", {"q": opponent.lower().strip()}, 24 * 365, fetch)
    except Exception as e:
        log.warning("opponent geocode failed: %s", e)
        return None
    if not g or g["state"] not in STATE_TZ:
        return None
    return {"venue_id": "GEO-" + "".join(ch for ch in opponent.upper() if ch.isalnum())[:20], "opponent": opponent.strip().title(),
            "venue": f"{g['label']} (campus, approximate)", "address": f"{g['label']}, {g['city']}, {g['state']}",
            "city": g["city"], "state": g["state"], "timezone": STATE_TZ[g["state"]], "lat": str(g["lat"]), "lon": str(g["lon"]),
            "default_kickoff": "19:00", "coords_source": "Wikipedia (main campus) + openrouteservice" if g.get("source") == "wikipedia" else "openrouteservice geocoding",
            "source_url": f"https://en.wikipedia.org/wiki/{g['label'].replace(' ', '_')}" if g.get("source") == "wikipedia" else "",
            "geocoded": True}
