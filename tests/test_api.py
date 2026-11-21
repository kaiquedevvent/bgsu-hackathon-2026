"""API tests with Aivana mocked out (no key or network needed)."""
import pytest
from fastapi.testclient import TestClient

from app import aivana, main

client = TestClient(main.app)
REQ = {"opponent": "Bradley", "date": "2026-10-03", "kickoff_local": "19:00", "game_weekday_stated": "", "players": 26, "coaches": 3, "staff": 2, "earliest_departure": "2026-10-02T14:00"}


def fake_structured(responses):
    def _f(prompt, system, schema, **kw):
        key = "recommended_option_id" if "recommended_option_id" in schema["properties"] else "players"
        return {"data": responses[key](schema), "usage": {"credits": 0}, "request_id": "test"}
    return _f


@pytest.fixture
def ai(monkeypatch):
    def parse(_):
        return {"opponent": "Bradley", "date": "2026-10-03", "kickoff_local": "19:00", "game_weekday_stated": "", "players": 26, "coaches": 3, "staff": 2,
                "earliest_departure": "2026-10-02T14:00", "budget_cap_usd": 0, "lodging_cap_per_night_usd": 0,
                "no_fast_food": True, "preferred_cuisines": [], "breakfast_included": False, "missing": [], "not_supported": []}

    def rec(schema):
        assert schema["properties"]["recommended_option_id"]["enum"] == ["B", "C"]  # infeasible A excluded
        return {"recommended_option_id": "B", "headline": "B keeps the team rested at lower cost.",
                "options": [{"id": "B", "pros": ["Rested team"], "cons": ["Hotel farther away"]},
                            {"id": "C", "pros": ["Closest hotel"], "cons": ["Costs $99,999 more"]}],
                "watch_outs": ["Confirm driver lodging"]}
    monkeypatch.setattr(aivana, "structured", fake_structured({"players": parse, "recommended_option_id": rec}))


def test_meta():
    r = client.get("/api/meta").json()
    assert any(v["opponent"] == "Bradley" for v in r["venues"])
    assert "players_per_room" in r["settings"]


def test_plan_and_settings_guardrail():
    r = client.post("/api/plan", json={"request": REQ, "settings": {"players_per_room": 3}})
    assert r.status_code == 200 and len(r.json()["packages"]) == 3
    bad = client.post("/api/plan", json={"request": REQ, "settings": {"players_per_room": 12}})
    assert bad.status_code == 400 and "players_per_room" in bad.json()["error"]


def test_invalid_request_is_400():
    r = client.post("/api/plan", json={"request": {**REQ, "players": -1}})
    assert r.status_code in (400, 422)


def test_parse_with_guardrails(ai):
    text = "Bradley Oct 3, 26 players, 3 coaches, 2 staff, leave after 2pm Friday, no fast food"
    r = client.post("/api/parse", json={"text": text}).json()
    assert r["request"]["players"] == 26 and r["request"]["preferences"]["no_fast_food"]
    assert r["warnings"] == []


def test_parse_flags_numbers_not_in_text(ai):
    r = client.post("/api/parse", json={"text": "Trip to Bradley with the full team"}).json()
    assert any("players = 26" in w for w in r["warnings"])


def test_recommend_checks_money_and_only_feasible(ai):
    r = client.post("/api/recommend", json={"request": REQ}).json()
    assert r["recommendation"]["recommended_option_id"] == "B"
    assert any("99,999" in w for w in r["warnings"])  # invented figure caught


def test_approve_blocks_infeasible():
    r = client.post("/api/approve", json={"request": REQ, "package_id": "A"})
    assert r.status_code == 400
    ok = client.post("/api/approve", json={"request": REQ, "package_id": "B", "recommended_id": "B"})
    assert ok.status_code == 200 and ok.json()["followed_ai"] is True


def test_missing_key_is_clear(monkeypatch):
    monkeypatch.delenv("AIVANA_API_KEY", raising=False)
    r = client.post("/api/parse", json={"text": "Bradley trip"})
    assert r.status_code == 503 and "AIVANA_API_KEY" in r.json()["error"]


def test_parse_keeps_user_date_and_reports_unsupported(monkeypatch):
    def parse(_):
        return {"opponent": "Bradley", "date": "2026-11-30", "kickoff_local": "", "game_weekday_stated": "Saturday", "players": 26, "coaches": 3, "staff": 2,
                "earliest_departure": "2026-11-27 14:00:00", "budget_cap_usd": 0, "lodging_cap_per_night_usd": 0,
                "no_fast_food": True, "preferred_cuisines": [], "breakfast_included": False, "missing": [],
                "not_supported": ["stay 9 days"]}
    monkeypatch.setattr(aivana, "structured", fake_structured({"players": parse, "recommended_option_id": None}))
    text = "Away game at Bradley on Nov 30. 26 players, 3 coaches and 2 staff. Leave after 2 PM Friday. Stay 9 days."
    r = client.post("/api/parse", json={"text": text}).json()
    assert r["request"]["date"] == "2026-11-30"  # never swapped for a schedule date
    assert r["request"]["earliest_departure"] == "2026-11-27T14:00"  # normalized for the form
    assert any("stay 9 days" in w for w in r["warnings"])
    assert any("is a Monday" in w for w in r["warnings"])  # Nov 30 2026 is not a Saturday


def test_memo_streams_text(monkeypatch):
    monkeypatch.setattr(aivana, "stream", lambda body: iter(["## Summary\n", "Nothing has been booked."]))
    r = client.post("/api/memo", json={"request": REQ, "package_id": "B"})
    assert r.status_code == 200 and "Nothing has been booked" in r.text
    bad = client.post("/api/memo", json={"request": REQ, "package_id": "A"})  # not feasible
    assert bad.status_code == 400


def test_time_with_seconds_is_accepted_and_bad_input_is_readable():
    ok = client.post("/api/plan", json={"request": {**REQ, "kickoff_local": "19:00:00"}})
    assert ok.status_code == 200 and ok.json()["game"]["kickoff_local"] == "19:00"
    bad = client.post("/api/plan", json={"request": {**REQ, "kickoff_local": "late"}})
    assert bad.status_code == 400 and "kickoff" in bad.json()["error"].lower()


def test_destination_check():
    r = client.get("/api/destination", params={"opponent": "Bradley"}).json()
    assert r["ok"] and r["distance_mi"] == 393
    r = client.get("/api/destination", params={"opponent": "Nowhere Tech"}).json()  # live off in tests
    assert not r["ok"] and not r["found"]
