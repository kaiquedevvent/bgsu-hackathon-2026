# FalconAway data pack

Per the organizers' instruction at kickoff, each team builds its own data pack. Ours is anchored on a real BGSU trip:
**men's soccer at Bradley (Shea Stadium, Peoria, IL), Saturday Oct 3, 2026, 7:00 PM CT**.

The app only reads these files. The model never supplies prices, distances or availability.
**All costs are estimates.** Every price and travel time carries its source and date.

| File | What it holds | Origin |
| --- | --- | --- |
| `roster.csv` | 26 players (position, class year, jersey), 3 coaches, 2 staff | **Synthetic** (event rule: no real people) |
| `schedule.csv` | Main game + backlog scenarios | Real public schedule |
| `bus_vendors.csv` | Vehicles from BGSU's contracted charter suppliers | Attributes from BGSU Purchasing; rates **estimated** (anchor: BGSU Shuttle $117/h) |
| `hotels.csv` | Hotels near Bradley University | Real names/locations; prices **estimated** inside the public online band |
| `restaurants.csv` | Group-meal options used only when no live source answers | **Placeholders**; live restaurants come from Google Maps (SerpApi) or OpenStreetMap |
| `travel_times.csv` | Distances and drive times | Estimate until `scripts/fetch_travel_times.py` is run |
| `settings.json` | Editable defaults (rooms, meal gap, per diem, limits) | Each value states its origin |
| `policies.json` | BGSU rules turned into checks and notices | Real BGSU policies, with links |

Price sources: `estimate` → `screenshot` (dated online price) → `quote` (vendor reply) → `public_rate`.
BGSU purchasing policy accepts dated screenshots of online pricing as quote documentation.

## Scripts

```
python scripts/validate_datapack.py     # schema + every price has a source/date
ORS_API_KEY=... python scripts/fetch_travel_times.py   # real drive times (run once, saved to CSV)
```

## Known limits

- Bus and hotel prices are estimates, not vendor quotes. Vendor quote requests are pending.
- The capacity-to-vendor mapping on BGSU's charter table should be confirmed.
- Meal per diem values are placeholders based on the standard federal breakdown; replace with BGSU's published rates.
- Driver hour limits follow federal passenger-carrier rules as we understand them; confirm.
