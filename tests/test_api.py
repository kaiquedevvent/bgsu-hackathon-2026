"""API tests with Aivana mocked out (no key or network needed)."""
import pytest
from fastapi.testclient import TestClient

from app import aivana, main

client = TestClient(main.app)
REQ = {"opponent": "Bradley", "players": 26, "coaches": 3, "staff": 2, "earliest_departure": "2026-10-02T14:00"}


def fake_structured(responses):
    def _f(prompt, system, schema, **kw):
        key = "recommended_option_id" if "recommended_option_id" in schema["properties"] else "players"
        return {"data": responses[key](schema), "usage": {"credits": 0}, "request_id": "test"}
    return _f


@pytest.fixture
def ai(monkeypatch):
    def parse(_):
        return {"opponent": "Bradley", "date": "2026-10-03", "players": 26, "coaches": 3, "staff": 2,
                "earliest_departure": "2026-10-02T14:00", "budget_cap_usd": 0, "lodging_cap_per_night_usd": 0,
                "no_fast_food": True, "preferred_cuisines": [], "breakfast_included": False, "missing": []}

    def rec(schema):
        assert schema["properties"]["recommended_option_id"]["enum"] == ["B", "C"]  # infeasible A excluded
        return {"recommended_option_id": "B", "headline": "B keeps the team rested at lower cost.",
                "options": [{"id": "B", "pros": ["Rested team"], "cons": ["Hotel farther away"]},
                            {"id": "C", "pros": ["Closest hotel"], "cons": ["Costs $99,999 more"]}],
                "watch_outs": ["Confirm driver lodging"]}
    monkeypatch.setattr(aivana, "structured", fake_structured({"players": parse, "recommended_option_id": rec}))


def test_meta():
    r = client.get("/api/meta").json()
    assert any(g["opponent"] == "Bradley" for g in r["games"])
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
