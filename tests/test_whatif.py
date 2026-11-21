"""What-if chat: the AI only picks fields; code validates, applies, recomputes and diffs."""
import pytest
from fastapi.testclient import TestClient

from app import aivana, main
from app.engine import PlanError
from app.whatif import apply_changes

client = TestClient(main.app)
REQ = {"opponent": "Bradley", "date": "2026-10-03", "kickoff_local": "19:00", "players": 26, "coaches": 3, "staff": 2,
       "earliest_departure": "2026-10-02T14:00"}


def fake_ai(monkeypatch, whatif_data, rec_id="B"):
    def _f(prompt, system, schema, **kw):
        if "intent" in schema["properties"]:
            return {"data": whatif_data, "usage": {}, "request_id": "t"}
        enum = schema["properties"]["recommended_option_id"]["enum"]
        pick = rec_id if rec_id in enum else enum[0]
        return {"data": {"recommended_option_id": pick, "headline": f"{pick} is best.", "options": [], "watch_outs": []},
                "usage": {}, "request_id": "t"}
    monkeypatch.setattr(aivana, "structured", _f)


def test_relative_and_setting_changes_are_applied_by_code():
    req, st, applied = apply_changes(REQ, {}, [{"field": "players", "op": "decrease", "value": "3"},
                                               {"field": "players_per_room", "op": "set", "value": "4"}])
    assert req["players"] == 23 and st["players_per_room"] == 4
    assert [a["label"] for a in applied] == ["Players", "Players per room"]
    assert applied[0]["before"] == "26" and applied[0]["after"] == "23"


def test_out_of_range_setting_is_refused():
    with pytest.raises(PlanError, match="between"):
        apply_changes(REQ, {}, [{"field": "players_per_room", "op": "set", "value": "9"}])


def test_departure_time_only_keeps_the_day():
    req, _, _ = apply_changes(REQ, {}, [{"field": "earliest_departure", "op": "set", "value": "10:00"}])
    assert req["earliest_departure"] == "2026-10-02T10:00"


def test_whatif_endpoint_recomputes_and_diffs(monkeypatch):
    fake_ai(monkeypatch, {"intent": "change", "changes": [{"field": "players_per_room", "op": "set", "value": "4"}],
                          "reply": "ignored"})
    r = client.post("/api/whatif", json={"request": REQ, "settings": {}, "message": "4 per room?", "recommend": True}).json()
    assert r["changed"] and r["settings"]["players_per_room"] == 4
    b = next(x for x in r["diff"] if x["id"] == "B")
    assert b["after"] < b["before"] and b["delta"] == round(b["after"] - b["before"])
    assert "Players per room: 2 → 4" in r["reply"]  # sentence written by code
    assert r["recommendation"]["recommendation"]["recommended_option_id"] in ("B", "C")


def test_change_that_breaks_everything_keeps_the_current_plan(monkeypatch):
    fake_ai(monkeypatch, {"intent": "change", "changes": [{"field": "earliest_departure", "op": "set", "value": "2026-10-03T20:00"}],
                          "reply": ""})
    r = client.post("/api/whatif", json={"request": REQ, "settings": {}, "message": "leave at 8 PM on game day"}).json()
    assert not r["changed"] and r["error"] and "kept the current plan" in r["reply"]


def test_new_game_is_not_changed_in_chat(monkeypatch):
    fake_ai(monkeypatch, {"intent": "new_trip", "changes": [], "reply": "x"})
    r = client.post("/api/whatif", json={"request": REQ, "settings": {}, "message": "what about Evansville instead?"}).json()
    assert not r["changed"] and "new trip" in r["reply"]


def test_question_answer_flags_invented_money(monkeypatch):
    fake_ai(monkeypatch, {"intent": "question", "changes": [], "reply": "B is cheaper, it costs $1,234,567."})
    r = client.post("/api/whatif", json={"request": REQ, "settings": {}, "message": "why is B cheaper?"}).json()
    assert not r["changed"] and r["warnings"] and "$1,234,567" in r["warnings"][0]


def test_time_without_a_departure_means_the_day_before_the_game():
    req, _, _ = apply_changes({**REQ, "earliest_departure": None}, {}, [{"field": "earliest_departure", "op": "set", "value": "18:00"}])
    assert req["earliest_departure"] == "2026-10-02T18:00"


def test_typed_recommendation_request_goes_to_the_recommender(monkeypatch):
    fake_ai(monkeypatch, {"intent": "recommend", "changes": [], "reply": ""}, rec_id="C")
    r = client.post("/api/whatif", json={"request": REQ, "settings": {}, "message": "which one should we pick? rest matters"}).json()
    assert not r["changed"] and r["recommendation"]["recommendation"]["recommended_option_id"] == "C"
    assert r["reply"] == "C is best."


def test_choose_infeasible_package_with_its_priced_fix():
    no = client.post("/api/approve", json={"request": REQ, "settings": {}, "package_id": "A"})
    assert no.status_code == 400
    r = client.post("/api/approve", json={"request": REQ, "settings": {}, "package_id": "A", "accept_fix": True}).json()
    assert r["package"]["feasible"] and r["package"]["transport"]["relief_driver_usd"] > 0
    assert any("Included: add a relief driver" in f["message"] for f in r["package"]["flags"])


def test_one_click_fix_and_use_this_hotel():
    capped = {**REQ, "lodging_cap_per_night_usd": 50}
    plan_b = client.post("/api/plan", json={"request": capped, "settings": {}}).json()
    fix = next(p for p in plan_b["packages"] if p["id"] == "B")["fixes"][0]
    r = client.post("/api/whatif/apply", json={"request": capped, "settings": {}, "changes": [fix["change"]]}).json()
    assert r["changed"] and next(x for x in r["diff"] if x["id"] == "B")["status_after"] == "ok"
    h = client.post("/api/whatif/apply", json={"request": REQ, "settings": {},
                                                "changes": [{"field": "preferred_hotel", "op": "set", "value": "Courtyard Peoria Downtown"}]}).json()
    assert all(p["lodging"]["name"] == "Courtyard Peoria Downtown" for p in h["plan"]["packages"] if p["lodging"])


def _ai_down(monkeypatch):
    def boom(*a, **k):
        raise aivana.AivanaError("The Aivana token balance is empty.", status=402)
    monkeypatch.setattr(aivana, "structured", boom)
    monkeypatch.setattr(aivana, "stream", boom)


def test_when_ai_is_down_recommend_uses_a_labelled_rule(monkeypatch):
    _ai_down(monkeypatch)
    r = client.post("/api/recommend", json={"request": REQ, "settings": {}}).json()
    assert r["fallback"] and r["recommendation"]["recommended_option_id"] in ("B", "C")
    assert "Rule-based pick (AI unavailable)" in r["recommendation"]["headline"] and "not from the AI" in r["warnings"][0]
    cheap = client.post("/api/recommend", json={"request": REQ, "settings": {}, "priorities": "keep it cheap"}).json()
    totals = {p["id"]: p["costs_usd"]["total"] for p in cheap["plan"]["packages"] if p["feasible"]}
    assert cheap["recommendation"]["recommended_option_id"] == min(totals, key=totals.get)


def test_when_ai_is_down_chat_explains_and_memo_uses_template(monkeypatch):
    _ai_down(monkeypatch)
    r = client.post("/api/whatif", json={"request": REQ, "settings": {}, "message": "4 per room?"}).json()
    assert not r["changed"] and r["error"] and "unavailable" in r["reply"]
    memo = client.post("/api/memo", json={"request": REQ, "settings": {}, "package_id": "B"}).text
    assert "Nothing has been booked" in memo and "template" in memo
    check = client.post("/api/memo/check", json={"request": REQ, "settings": {}, "package_id": "B", "text": memo}).json()
    assert check["unverified"] == []  # the template only uses the planner's numbers
