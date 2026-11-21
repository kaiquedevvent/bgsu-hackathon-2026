"""Saved trips: choosing a plan saves it; the same game replaces; budget vs actual; season totals."""
from fastapi.testclient import TestClient

from app import main

client = TestClient(main.app)
REQ = {"opponent": "Bradley", "date": "2026-10-03", "kickoff_local": "19:00", "players": 26, "coaches": 3, "staff": 2,
       "earliest_departure": "2026-10-02T14:00"}


def test_choose_saves_and_reopens_the_trip():
    r = client.post("/api/approve", json={"request": REQ, "settings": {}, "package_id": "B"}).json()
    tid = r["trip_id"]
    again = client.post("/api/approve", json={"request": REQ, "settings": {}, "package_id": "C"}).json()
    assert again["trip_id"] == tid  # same game -> replaced, not duplicated
    ov = client.get("/api/trips").json()
    assert [t["id"] for t in ov["trips"]].count(tid) == 1 and ov["trips"][-1]["package_id"] in ("B", "C")
    full = client.get(f"/api/trips/{tid}").json()
    assert full["record"]["package"]["id"] == "C" and full["travelers"]["total"] == 31
    assert client.put(f"/api/trips/{tid}/memo", json={"text": "## Summary"}).status_code == 200
    assert client.get(f"/api/trips/{tid}").json()["memo"] == "## Summary"


def test_budget_vs_actual_and_season_totals():
    tid = client.post("/api/approve", json={"request": REQ, "settings": {}, "package_id": "B"}).json()["trip_id"]
    est = client.get(f"/api/trips/{tid}").json()["estimate"]
    s = client.put(f"/api/trips/{tid}/actual", json={"transport": est["transport"] + 100, "lodging": est["lodging"] - 50,
                                                      "meals": est["meals"]}).json()
    assert s["variance"]["transport"] == 100 and s["variance"]["lodging"] == -50 and s["variance"]["total"] == 50
    assert client.put(f"/api/trips/{tid}/actual", json={"transport": -1, "lodging": 0, "meals": 0}).status_code == 400
    ov = client.put("/api/trips-budget", json={"season_budget_usd": 50000}).json()
    assert ov["season_budget_usd"] == 50000 and ov["totals"]["remaining"] == 50000 - ov["totals"]["expected"]
    client.delete(f"/api/trips/{tid}")
    assert all(t["id"] != tid for t in client.get("/api/trips").json()["trips"])
