"""AI accuracy test (Level 3): run real Aivana calls against requests with known answers.

    uv run python scripts/ai_accuracy.py            # all cases (~20 Aivana calls, about 30k tokens)
    uv run python scripts/ai_accuracy.py --limit 4  # quick check

Measures:
  1. Parse accuracy, field by field: free-text request -> structured request (opponent, date, kickoff,
     players, coaches, staff, earliest departure, budget caps), against an answer key.
  2. Recommendation validity: the AI must pick a feasible package ID and never mention a dollar
     amount the app did not compute.
  3. Memo fact check: every $, time, date and count in the streamed memo must match the planner.
Writes docs/ACCURACY.md (table for the README) and data/accuracy_report.json.
Dates are fixed to "today = Sat Nov 21, 2026" so relative dates ("next Saturday") have one right answer.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("FALCONAWAY_TODAY", "2026-11-21")
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
os.environ["FALCONAWAY_TODAY"] = "2026-11-21"
from app import ai, factcheck  # noqa: E402
from app.engine import TripRequest, plan  # noqa: E402

FIELDS = ["opponent", "date", "kickoff_local", "players", "coaches", "staff", "earliest_departure",
          "budget_cap_usd", "lodging_cap_per_night_usd"]

# Synthetic requests written the way staff talk: plain, terse, typos, words for numbers, relative dates.
CASES = [
    ("Away game at Bradley on Saturday, Dec 5 at 7 PM. 26 players, 3 coaches and 2 staff. We can't leave before 2 PM on Friday.",
     dict(opponent="Bradley", date="2026-12-05", kickoff_local="19:00", players=26, coaches=3, staff=2, earliest_departure="2026-12-04T14:00")),
    ("Marshall away Dec 12, kickoff 1 PM. twenty players, two coaches, one trainer. Leave no earlier than 8am Friday Dec 11.",
     dict(opponent="Marshall", date="2026-12-12", kickoff_local="13:00", players=20, coaches=2, staff=1, earliest_departure="2026-12-11T08:00")),
    ("We play at Evansville on 12/19 at 6:30pm with 24 players + 3 coaches + 2 staff, depart after 10:00 on the 18th",
     dict(opponent="Evansville", date="2026-12-19", kickoff_local="18:30", players=24, coaches=3, staff=2, earliest_departure="2026-12-18T10:00")),
    ("Trip to UIC, January 9 2027, 7pm kickoff, 22 athletes, 3 coaches, no staff. Bus can leave from noon the day before.",
     dict(opponent="UIC", date="2027-01-09", kickoff_local="19:00", players=22, coaches=3, staff=0, earliest_departure="2027-01-08T12:00")),
    ("Oakland game Dec 3 7 PM, 26 players 3 coaches 2 staff, earliest departure Dec 3 at 9 AM",
     dict(opponent="Oakland", date="2026-12-03", kickoff_local="19:00", players=26, coaches=3, staff=2, earliest_departure="2026-12-03T09:00")),
    ("away at bradly dec 5 7pm 25 playrs 3 coachs 2 staf leave after 1pm friday",
     dict(opponent="Bradley", date="2026-12-05", kickoff_local="19:00", players=25, coaches=3, staff=2, earliest_departure="2026-12-04T13:00")),
    ("Can you price the Toledo game on Tuesday Nov 24 at 7? 18 players, 2 coaches, 1 staff. We can leave anytime.",
     dict(opponent="Toledo", date="2026-11-24", kickoff_local="19:00", players=18, coaches=2, staff=1, earliest_departure=None)),
    ("Marshall, Saturday December 12th at 1:00 PM - bring 23 players, 3 coaches, 3 staff; we can't depart before 7:30 AM on game day.",
     dict(opponent="Marshall", date="2026-12-12", kickoff_local="13:00", players=23, coaches=3, staff=3, earliest_departure="2026-12-12T07:30")),
    ("Need a plan for Evansville next Saturday at 2pm. 26 players, 3 coaches, 2 support staff, leave Friday after classes at 3 pm.",
     dict(opponent="Evansville", date="2026-11-28", kickoff_local="14:00", players=26, coaches=3, staff=2, earliest_departure="2026-11-27T15:00")),
    ("Bradley Dec 5 7pm, 26 players 3 coaches 2 staff, budget $9,000, max $130 per room per night, leave Fri 2pm",
     dict(opponent="Bradley", date="2026-12-05", kickoff_local="19:00", players=26, coaches=3, staff=2, earliest_departure="2026-12-04T14:00",
          budget_cap_usd=9000, lodging_cap_per_night_usd=130)),
    ("Away at UIC on Feb 6, 2027 at 5 PM. Fifteen players and the head coach only.",
     dict(opponent="UIC", date="2027-02-06", kickoff_local="17:00", players=15, coaches=1, staff=0, earliest_departure=None)),
    ("Oakland on 11/28 at noon, 26 players, 3 coaches, 2 staff, can't leave before 6am that morning",
     dict(opponent="Oakland", date="2026-11-28", kickoff_local="12:00", players=26, coaches=3, staff=2, earliest_departure="2026-11-28T06:00")),
]

# Recommendation + memo scenarios on the data pack (no live data needed).
SCENARIOS = [
    ("default", dict(opponent="Bradley", date="2026-12-05", kickoff_local="19:00", players=26, coaches=3, staff=2,
                     earliest_departure="2026-12-04T14:00"), {}),
    ("tight budget", dict(opponent="Bradley", date="2026-12-05", kickoff_local="19:00", players=26, coaches=3, staff=2,
                          earliest_departure="2026-12-04T14:00", budget_cap_usd=7000), {}),
    ("4 per room", dict(opponent="Bradley", date="2026-12-05", kickoff_local="19:00", players=26, coaches=3, staff=2,
                        earliest_departure="2026-12-04T14:00"), {"players_per_room": 4}),
]


def same(field, got, want) -> bool:
    if want in (None, 0) and got in (None, 0, ""):
        return True
    if field == "opponent":
        g, w = str(got or "").lower(), want.lower()
        return w in g or difflib.SequenceMatcher(None, g, w).ratio() >= 0.8
    if isinstance(want, (int, float)) and got is not None:
        try:
            return abs(float(got) - want) < 0.01
        except (TypeError, ValueError):
            return False
    return str(got or "") == str(want or "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=len(CASES))
    ap.add_argument("--skip-memo", action="store_true")
    args = ap.parse_args()
    os.environ["LIVE_DATA"] = "0"  # recommendation/memo scenarios use the data pack, so they are repeatable

    per_field = {f: [0, 0] for f in FIELDS}
    rows, exact = [], 0
    for text, want in CASES[: args.limit]:
        try:
            got = ai.parse_request(text)["request"]
        except Exception as e:  # count as all wrong, keep going
            got = {}
            print(f"  ! parse failed: {e}")
        wrong = []
        for f in FIELDS:
            if f not in want and f in ("budget_cap_usd", "lodging_cap_per_night_usd"):
                want_v = None
            else:
                want_v = want.get(f)
            ok = same(f, got.get(f), want_v)
            per_field[f][0] += ok
            per_field[f][1] += 1
            if not ok:
                wrong.append(f"{f}: got {got.get(f)!r}, want {want_v!r}")
        exact += not wrong
        rows.append({"text": text, "wrong": wrong})
        print(("PASS " if not wrong else "MISS ") + text[:70] + ("" if not wrong else "\n       " + "; ".join(wrong)))
        time.sleep(0.3)

    recs = []
    for name, r, settings in SCENARIOS:
        result = plan(TripRequest(**r), settings)
        feasible = {p["id"] for p in result["packages"] if p["feasible"]}
        rec = ai.recommend(result)
        pick = rec["recommendation"]["recommended_option_id"]
        memo = None
        if not args.skip_memo:
            pkg = next(p for p in result["packages"] if p["id"] == pick)
            text = "".join(ai.memo_stream(result, pkg))
            memo = factcheck.check(text, ai.memo_facts(result, pkg))
        recs.append({"scenario": name, "pick": pick, "valid": pick in feasible, "money_warnings": len(rec["warnings"]),
                     "money_warning_text": rec["warnings"], "memo": memo})
        print(f"REC  {name}: picked {pick} (feasible: {sorted(feasible)}), invented $: {len(rec['warnings'])}"
              + (f", memo figures {memo['checked']}, unverified {memo['unverified']}" if memo else ""))
        for w in rec["warnings"]:
            print("       " + w)

    n = min(args.limit, len(CASES))
    total_ok = sum(v[0] for v in per_field.values())
    total = sum(v[1] for v in per_field.values())
    memo_checked = sum(x["memo"]["checked"] for x in recs if x["memo"])
    memo_bad = sum(len(x["memo"]["unverified"]) for x in recs if x["memo"])
    report = {
        "run_at": time.strftime("%Y-%m-%d %H:%M"), "cases": n,
        "parse_field_accuracy": round(100 * total_ok / total, 1), "parse_exact_match": f"{exact}/{n}",
        "per_field": {f: f"{a}/{b}" for f, (a, b) in per_field.items()},
        "recommend_valid_id": f"{sum(x['valid'] for x in recs)}/{len(recs)}",
        "recommend_invented_money": sum(x["money_warnings"] for x in recs),
        "memo_figures_verified": f"{memo_checked - memo_bad}/{memo_checked}" if memo_checked else "skipped",
        "misses": [r for r in rows if r["wrong"]], "recommendations": recs,
    }
    (ROOT / "data" / "accuracy_report.json").write_text(json.dumps(report, indent=2))
    md = ["# AI accuracy test", "",
          f"Run {report['run_at']} with the real Aivana API (`scripts/ai_accuracy.py`). {n} synthetic free-text requests with an answer key.", "",
          "| Measure | Result |", "|---|---|",
          f"| Parse: fields correct | **{report['parse_field_accuracy']}%** |",
          f"| Parse: requests fully correct | {report['parse_exact_match']} |",
          *[f"| Parse: {f} | {v} |" for f, v in report["per_field"].items()],
          f"| Recommendation picks a feasible package ID | {report['recommend_valid_id']} |",
          f"| Dollar amounts the AI invented in recommendations | {report['recommend_invented_money']} |",
          f"| Memo figures ($, times, dates, counts) that match the planner | {report['memo_figures_verified']} |", ""]
    if report["misses"]:
        md += ["## Misses", ""] + [f"- \"{m['text']}\": {'; '.join(m['wrong'])}" for m in report["misses"]] + [""]
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "ACCURACY.md").write_text("\n".join(md))
    print("\n" + "\n".join(md[4:12]))
    print("\nWrote docs/ACCURACY.md and data/accuracy_report.json")


if __name__ == "__main__":
    main()
