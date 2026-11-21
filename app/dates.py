"""Date rules: no trips in the past; past games can be simulated on the next equivalent date."""
from __future__ import annotations

import os
from datetime import date, timedelta


def today() -> date:
    """Today's date. FALCONAWAY_TODAY=YYYY-MM-DD overrides it (tests, demos)."""
    forced = os.environ.get("FALCONAWAY_TODAY")
    return date.fromisoformat(forced) if forced else date.today()


def next_equivalent(original: date, min_date: date) -> date:
    """First date on or after min_date that falls on the same weekday as original."""
    delta = (original.weekday() - min_date.weekday()) % 7
    return min_date + timedelta(days=delta)


def resolve_trip_date(game_date: date, simulate: bool, lead_days: int, now: date | None = None):
    """Return (effective_date, shift_days, simulated). Raises ValueError for past trips without simulation."""
    now = now or today()
    earliest_allowed = now + timedelta(days=lead_days)
    if game_date >= earliest_allowed:
        return game_date, 0, False
    if not simulate:
        when = "already happened" if game_date < now else f"is less than {lead_days} days away"
        raise ValueError(
            f"This game ({game_date:%b %d, %Y}) {when}. Trips can only be planned for future dates "
            f"(at least {lead_days} days ahead). Turn on 'Simulate on the next equivalent date' to price "
            f"the same trip on the next {game_date:%A} with today's real prices."
        )
    eff = next_equivalent(game_date, earliest_allowed)
    return eff, (eff - game_date).days, True
