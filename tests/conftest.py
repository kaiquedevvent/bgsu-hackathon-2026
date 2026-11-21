import os

# Tests run as if today were before the 2026 season, with live APIs off (no network, no keys).
os.environ.setdefault("FALCONAWAY_TODAY", "2026-09-01")
os.environ["LIVE_DATA"] = "0"

# Saved trips go to a temporary file during tests, never to data/trips.json
import tempfile  # noqa: E402

os.environ["FALCONAWAY_TRIPS_FILE"] = os.path.join(tempfile.mkdtemp(), "trips.json")
