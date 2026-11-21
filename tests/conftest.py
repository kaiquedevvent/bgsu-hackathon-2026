import os

# Tests run as if today were before the 2026 season, with live APIs off (no network, no keys).
os.environ.setdefault("FALCONAWAY_TODAY", "2026-09-01")
os.environ["LIVE_DATA"] = "0"
