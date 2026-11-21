import pytest

from app.engine import PlanError, TripRequest, effective_settings, plan


def req(**kw):
    base = dict(opponent="Bradley", date="2026-10-03", kickoff_local="19:00", players=26, coaches=3, staff=2,
                earliest_departure="2026-10-02T14:00")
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


def test_low_lodging_cap_keeps_a_workable_same_day_option_and_greys_the_rest():
    r = by_id(plan(req(lodging_cap_per_night_usd=50)))
    assert r["A"]["feasible"] and r["A"]["transport"]["relief_driver_usd"] > 0
    for k in ("B", "C"):
        assert not r[k]["feasible"] and r[k]["fixes"][0]["label"].startswith("Raise the lodging cap")


def test_departure_after_the_game_is_rejected():
    with pytest.raises(PlanError, match="before the game"):
        plan(req(earliest_departure="2026-10-05T14:00"))


def test_same_day_option_is_kept_only_with_a_priced_fix():
    a = by_id(plan(req()))["A"]
    assert not a["feasible"] and a["fixable"]
    assert a["fixes"][0]["label"].startswith("Add a relief driver") and a["fixes"][0]["extra_cost_usd"] > 0
    assert a["total_with_fix_usd"] > a["costs_usd"]["total"]


def test_badges_and_compared_lists():
    r = plan(req())
    badges = {b for p in r["packages"] for b in p["badges"]}
    assert {"Cheapest", "Closest hotel"} <= badges
    assert all(not p["badges"] for p in r["packages"] if not p["feasible"])
    assert r["compared"]["hotels"] and any(h["chosen_by"] for h in r["compared"]["hotels"])
    assert "right after the game" in r["return_policy"]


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


def test_any_future_date_keeps_the_users_date_and_flags_assumed_kickoff():
    r = plan(req(date="2026-12-05", kickoff_local=None, earliest_departure="2026-12-04T14:00"))
    assert r["game"]["date"] == "2026-12-05" and not r["game"]["simulated"]
    assert r["game"]["kickoff_assumed"]
    assert any(f["code"] == "KICKOFF-ASSUMED" for f in r["trip_flags"])


def test_missing_date_is_a_clear_error():
    with pytest.raises(PlanError, match="date"):
        plan(req(date=None))


def test_too_far_for_a_bus(monkeypatch):
    from app import datapack
    far = {"from_id": "BGSU", "to_id": "BRADLEY", "distance_mi": "2400", "drive_min": "2160", "source": "test"}
    monkeypatch.setattr(datapack, "travel_leg", lambda a, b: far)
    with pytest.raises(PlanError, match="too far for a charter bus"):
        plan(req())


def test_unknown_opponent_without_geocoding_is_a_clear_error():
    with pytest.raises(PlanError, match="could not locate"):
        plan(req(opponent="Stanford"))


def test_far_trip_includes_relief_driver_instead_of_refusing(monkeypatch):
    # Every package needs a relief driver -> include it (priced) rather than show "no package works".
    from app import engine
    real = engine.datapack.travel_leg
    monkeypatch.setattr(engine.datapack, "travel_leg",
                        lambda a, b: {**real(a, b), "distance_mi": "580", "drive_min": "582"} if real(a, b) else None)
    r = plan(req())
    ids = [p["id"] for p in r["packages"]]
    assert "A" not in ids and any(x["id"] == "A" for x in r["ruled_out"])  # same-day ~28h day is ruled out
    for p in r["packages"]:
        assert p["feasible"] and p["transport"]["relief_driver_usd"] > 0
        assert any(f["code"] == "DRIVER-HOURS" and "Included" in f["message"] for f in p["flags"])
        c = p["costs_usd"]
        assert abs(c["transport"] + c["lodging"] + c["meals"] - c["total"]) <= 2


def test_trip_without_coach_or_staff_is_flagged():
    r = plan(req(coaches=0, staff=0))
    assert any(f["code"] == "NO-SUPERVISOR" for f in r["trip_flags"])
    assert not any(f["code"] == "NO-SUPERVISOR" for f in plan(req())["trip_flags"])
