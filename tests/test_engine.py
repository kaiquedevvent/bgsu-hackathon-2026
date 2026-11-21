import pytest

from app.engine import PlanError, TripRequest, effective_settings, plan


def req(**kw):
    base = dict(opponent="Bradley", players=26, coaches=3, staff=2, earliest_departure="2026-10-02T14:00")
    base.update(kw)
    return TripRequest(**base)


def by_id(result):
    return {p["id"]: p for p in result["packages"]}


def test_three_packages_with_totals_that_add_up():
    r = plan(req())
    assert [p["id"] for p in r["packages"]] == ["A", "B", "C"]
    for p in r["packages"]:
        c = p["costs_usd"]
        assert abs(c["transport"] + c["lodging"] + c["meals"] - c["total"]) <= 2  # rounding only
    assert r["travelers"]["total"] == 31
    assert "estimate" in r["disclaimer"].lower()


def test_same_day_trip_is_infeasible_for_a_7pm_game_330_miles_away():
    a = by_id(plan(req()))["A"]
    assert a["feasible"] is False
    assert any(f["code"] == "DRIVER-HOURS" for f in a["flags"])
    assert a["lodging"] is None


def test_room_count_follows_occupancy_setting():
    two = by_id(plan(req()))["B"]["lodging"]["rooms"]
    four = by_id(plan(req(), {"players_per_room": 4}))["B"]["lodging"]["rooms"]
    assert two["players"] == 13 and four["players"] == 7
    assert two["drivers"] == 1


def test_leaving_players_home_lowers_cost():
    full = by_id(plan(req()))["B"]["costs_usd"]["total"]
    fewer = by_id(plan(req(players=23)))["B"]["costs_usd"]["total"]
    assert fewer < full


def test_group_dinner_replaces_per_diem_in_package_c():
    c = by_id(plan(req()))["C"]
    group = [m for m in c["meals"] if m["type"] == "group"]
    assert len(group) == 1
    assert any(f["code"] == "BGSU-GROUP-MEAL-NO-PER-DIEM" for f in c["flags"])


def test_lodging_cap_can_make_overnight_packages_infeasible():
    b = by_id(plan(req(lodging_cap_per_night_usd=50)))["B"]
    assert b["feasible"] is False
    assert any(f["code"] == "NO-HOTEL" for f in b["flags"])


def test_budget_cap_flags_over_budget():
    c = by_id(plan(req(budget_cap_usd=5000)))["C"]
    assert any(f["code"] == "OVER-BUDGET" for f in c["flags"])


def test_post_game_meal_when_dinner_is_too_close_to_kickoff():
    b = by_id(plan(req()))["B"]
    assert any(m.get("post_game") for m in b["meals"])


def test_unknown_opponent_is_a_clear_error():
    with pytest.raises(PlanError):
        plan(req(opponent="Harvard"))


def test_settings_guardrails():
    with pytest.raises(PlanError):
        effective_settings({"players_per_room": 9})
    with pytest.raises(PlanError):
        effective_settings({"not_a_setting": 1})


def test_only_bgsu_approved_vehicles_are_used():
    for p in plan(req())["packages"]:
        assert p["transport"]["vendor"] != "Groome Transportation (BGSU Shuttle)"  # 50-mile radius
