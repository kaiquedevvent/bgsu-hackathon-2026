"""Quick check of every external API with the keys in .env.

    uv run python scripts/check_apis.py

Uses 1 SerpApi search credit. Prints OK / FAIL per service with the reason.
"""
import os
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402

load_dotenv()
from app import aivana, live  # noqa: E402

venue = {"lat": 40.6984, "lon": -89.6158}


def check(name, fn):
    try:
        print(f"OK    {name}: {fn()}")
    except Exception as e:
        print(f"FAIL  {name}: {e}")


check("Aivana", lambda: aivana.generate({"prompt": "Reply with the word ok.", "max_tokens": 5, "effort": "low"})["answer"].strip())
check("OpenRouteService route", lambda: live.ors_route(live.BGSU, venue))
check("Google Maps restaurants (SerpApi)", lambda: f"{len(live.serp_restaurants(venue['lat'], venue['lon']))} found")
check("OpenStreetMap restaurants", lambda: f"{len(live.osm_restaurants(venue['lat'], venue['lon'], 3000))} found")
d = date.today() + timedelta(days=7)
check("SerpApi Google Hotels", lambda: (lambda h: f"{len(h)} hotels, e.g. {h[0]['name']} ${h[0]['price']:.0f}" if h else "0 hotels")(
    live.serp_hotels("hotels near Bradley University, Peoria, IL", d, d + timedelta(days=1))))
print("\nKeys present:", {k: bool(os.environ.get(k)) for k in ("AIVANA_API_KEY", "ORS_API_KEY", "SERPAPI_API_KEY")})
