from app.factcheck import check

FACTS = {"timeline": {"depart_home": "Fri Oct 2, 2:00 PM EDT", "kickoff": "Sat Oct 3, 7:00 PM CDT"},
         "travelers": {"total": 31}, "hotel": {"rooms": 19, "price_per_night_usd": 149.0},
         "costs_usd": {"total": 7868, "lodging": 2831}, "date": "2026-10-03"}


def test_matching_figures_pass():
    r = check("Leave Fri Oct 2 at 2:00 PM; kickoff 7:00 PM on Oct 3. 31 travelers, 19 rooms at $149/night, total $7,868.", FACTS)
    assert r["unverified"] == [] and r["checked"] >= 7


def test_invented_figures_are_reported():
    r = check("Total about $8,000. Arrive by 6:30 PM on Oct 1. The drive is 5.5 hours. 20 rooms.", FACTS)
    assert set(r["unverified"]) == {"$8,000", "6:30 PM", "Oct 1", "5.5 hours", "20 rooms"}


def test_tiny_money_does_not_match_counts():
    assert check("Total $1.", {"bus": "1 x coach"})["unverified"] == ["$1"]
