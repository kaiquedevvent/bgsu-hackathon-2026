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
