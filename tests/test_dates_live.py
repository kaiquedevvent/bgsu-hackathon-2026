import json
from datetime import date

import pytest

from app import dates, live
from app.engine import PlanError, TripRequest, plan

REQ = dict(opponent="Bradley", date="2026-10-03", kickoff_local="19:00", players=26, coaches=3, staff=2, earliest_departure="2026-10-02T14:00")


def test_next_equivalent_keeps_weekday():
    d = dates.next_equivalent(date(2026, 10, 3), date(2026, 11, 24))  # Sat game, Tue today+lead
    assert d == date(2026, 11, 28) and d.weekday() == 5


def test_past_trip_is_blocked(monkeypatch):
    monkeypatch.setenv("FALCONAWAY_TODAY", "2026-11-21")
    with pytest.raises(PlanError, match="Simulate"):
        plan(TripRequest(**REQ))


def test_past_trip_can_be_simulated(monkeypatch):
    monkeypatch.setenv("FALCONAWAY_TODAY", "2026-11-21")
    r = plan(TripRequest(**REQ, simulate_future=True))
    g = r["game"]
    assert g["simulated"] and g["original_date"] == "2026-10-03"
    assert date.fromisoformat(g["date"]).weekday() == 5 and g["date"] >= "2026-11-24"
    assert any(f["code"] == "SIMULATED-DATE" for f in r["trip_flags"])
    b = next(p for p in r["packages"] if p["id"] == "B")
    assert b["timeline"]["depart_home"].startswith("Fri")  # constraint moved with the date


def test_gather_uses_live_data_and_engine_accepts_it(monkeypatch, tmp_path):
    monkeypatch.setattr(live, "CACHE", tmp_path)
    monkeypatch.setattr(live, "ors_route", lambda a, b: {"distance_mi": 340.2, "drive_min": 322})
    monkeypatch.setattr(live, "serp_hotels", lambda q, i, o: [
        {"name": "Real Hotel Near Campus", "price": 133.0, "lat": 40.70, "lon": -89.61, "breakfast": True, "rating": 4.2, "url": "x"},
        {"name": "Far Cheap Inn", "price": 70.0, "lat": 40.95, "lon": -89.20, "breakfast": False, "rating": 3.1, "url": "y"}])
    monkeypatch.setattr(live, "osm_restaurants", lambda la, lo, r: [
        {"name": "Luigi's", "cuisine": "italian", "fast_food": False, "lat": 40.699, "lon": -89.60, "osm_url": "u"},
        {"name": "Burger Spot", "cuisine": "burger", "fast_food": True, "lat": 40.70, "lon": -89.61, "osm_url": "v"}])
    monkeypatch.setattr(live, "ors_matrix", lambda o, pts: [{"minutes": 6, "miles": 1.2}, {"minutes": 40, "miles": 30}, {"minutes": 5, "miles": 1}, {"minutes": 4, "miles": 1}])
    from app import datapack
    game = {**datapack.venue_for("Bradley"), "venue_game_id": "BRADLEY"}
    gen = live.gather(game, date(2026, 10, 3), 31)
    events = []
    while True:
        try:
            events.append(next(gen))
        except StopIteration as s:
            data = s.value
            break
    assert {e["id"] for e in events} >= {"route", "hotels", "restaurants", "times"}
    assert all(e["status"] in ("running", "done") for e in events)
    r = plan(TripRequest(**REQ), live=data)
    b = next(p for p in r["packages"] if p["id"] == "B")
    assert b["lodging"]["name"] == "Real Hotel Near Campus"  # far hotel filtered by 30-min rule
    assert b["lodging"]["price_source"] == "serpapi_google_hotels"
    c = next(p for p in r["packages"] if p["id"] == "C")
    assert c["group_restaurant"]["name"] == "Luigi's"  # fast food never used for the team dinner
    assert r["route"]["source"] == "openrouteservice"


def test_gather_falls_back_without_keys(monkeypatch, tmp_path):
    monkeypatch.setattr(live, "CACHE", tmp_path)
    monkeypatch.delenv("ORS_API_KEY", raising=False)
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    monkeypatch.setattr(live, "osm_restaurants", lambda *a: (_ for _ in ()).throw(RuntimeError("offline")))
    from app import datapack
    gen = live.gather({**datapack.venue_for("Bradley"), "venue_game_id": "BRADLEY"}, date(2026, 10, 3), 31)
    statuses = []
    while True:
        try:
            statuses.append(next(gen)["status"])
        except StopIteration as s:
            data = s.value
            break
    assert "fallback" in statuses
    r = plan(TripRequest(**REQ), live=data)  # still produces packages from the data pack
    assert len(r["packages"]) == 3
    assert any(f["code"] == "DATA-SOURCE" and f["level"] == "warning" for f in r["trip_flags"])


def test_stream_endpoint_emits_steps_then_result():
    from fastapi.testclient import TestClient
    from app import main
    c = TestClient(main.app)
    with c.stream("POST", "/api/plan/stream", json={"request": REQ}) as r:
        lines = [json.loads(l) for l in r.iter_lines() if l]
    assert lines[0]["id"] == "validate" and lines[-1]["type"] == "result"


def test_unknown_opponent_is_geocoded_with_state_time_zone(monkeypatch, tmp_path):
    monkeypatch.setattr(live, "CACHE", tmp_path)
    monkeypatch.setenv("LIVE_DATA", "1")
    monkeypatch.setenv("ORS_API_KEY", "k")
    monkeypatch.setattr(live, "_cached_call", lambda kind, key, ttl, fn: (
        {"label": "Stanford University", "city": "Stanford", "state": "CA", "lat": 37.43, "lon": -122.17}, "live"))
    v = live.resolve_unknown_venue("stanford")
    assert v["timezone"] == "America/Los_Angeles" and v["geocoded"]
    from app import datapack
    g = datapack.venue_for("Stanford")
    assert g["state"] == "CA" and g["geocoded"]


def test_campus_candidates_prefer_exact_school_names():
    from app.live import campus_candidates
    c = campus_candidates("iowa university")
    assert c[0] == "iowa university" and "university of iowa" in c
    assert campus_candidates("Stanford")[:2] == ["stanford university", "university of stanford"]
    assert campus_candidates("Ohio State University") == ["ohio state university"]


def test_best_campus_skips_partial_matches(monkeypatch):
    from app import live

    class R:
        def __init__(self, feats): self.feats = feats
        def raise_for_status(self): pass
        def json(self): return {"features": self.feats}

    def feat(name, region="IA"):
        return {"properties": {"name": name, "region_a": region}, "geometry": {"coordinates": [-91.5, 41.6]}}

    def fake_get(url, headers=None, timeout=None, params=None):
        if params["text"] == "university of iowa":
            return R([feat("University of Iowa")])
        return R([feat("Upper Iowa University")])
    monkeypatch.setattr(live.httpx, "get", fake_get)
    f = live._best_campus("iowa university", "k")
    assert f["properties"]["name"] == "University of Iowa"


def test_missing_opponent_is_a_readable_error():
    from fastapi.testclient import TestClient
    from app.main import app
    r = TestClient(app).post("/api/plan/stream", json={"request": {"opponent": None, "date": "2026-12-04", "players": 26}, "settings": {}})
    assert r.status_code == 400 and "Enter the opponent" in r.json()["error"]


def test_wikipedia_main_campus_beats_satellite_center(monkeypatch):
    from app import live

    class R:
        def __init__(self, code, body): self.status_code, self.body = code, body
        def raise_for_status(self): pass
        def json(self): return self.body

    def fake_get(url, headers=None, timeout=None, params=None, follow_redirects=False):
        if "wikipedia" in url:
            if url.endswith("/Upper_Iowa_University"):
                return R(200, {"type": "standard", "title": "Upper Iowa University",
                               "description": "Private university in Fayette, Iowa",
                               "coordinates": {"lat": 42.842, "lon": -91.802}})
            return R(404, {})
        return R(200, {"features": [{"properties": {"locality": "Fayette", "region_a": "IA"}}]})
    monkeypatch.setattr(live.httpx, "get", fake_get)
    g = live._wiki_campus("Upper Iowa University", "k")
    assert g["city"] == "Fayette" and g["state"] == "IA" and g["source"] == "wikipedia"


def test_google_maps_restaurants_parse_price_ranges(monkeypatch):
    from app import live
    monkeypatch.setenv("SERPAPI_API_KEY", "k")

    class R:
        def raise_for_status(self): pass
        def json(self):
            return {"local_results": [
                {"title": "Black Sheep Burritos", "type": "Mexican restaurant", "price": "$10–20", "place_id": "p1",
                 "gps_coordinates": {"latitude": 38.42, "longitude": -82.44}, "rating": 4.6},
                {"title": "Wendy's", "type": "Fast food restaurant", "price": "$",
                 "gps_coordinates": {"latitude": 38.41, "longitude": -82.43}},
                {"title": "No coords"}]}
    monkeypatch.setattr(live.httpx, "get", lambda *a, **k: R())
    out = live.serp_restaurants(38.42, -82.44)
    assert [r["name"] for r in out] == ["Black Sheep Burritos", "Wendy's"]
    assert out[0]["cuisine"] == "mexican" and out[0]["price_pp"] == 15 and not out[0]["fast_food"]
    assert out[1]["fast_food"] and out[1]["price_pp"] == 12


def test_restaurants_fall_back_to_openstreetmap(monkeypatch, tmp_path):
    from app import live
    monkeypatch.setattr(live, "CACHE", tmp_path, raising=False)
    monkeypatch.setattr(live, "serp_restaurants", lambda la, lo: (_ for _ in ()).throw(RuntimeError("serp down")))
    monkeypatch.setattr(live, "osm_restaurants", lambda la, lo, r: [{"name": "Diner", "cuisine": "american", "fast_food": False,
                                                                    "lat": la, "lon": lo, "osm_url": "u"}])
    rests, src, step = live._find_restaurants({"lat": 38.0, "lon": -82.0}, 5000)
    assert rests[0]["name"] == "Diner" and "OpenStreetMap" in src["message"]
