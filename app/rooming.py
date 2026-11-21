"""Rooming list (Level 3): who sleeps in which room. Assigned by code from the synthetic roster.

Rules (simple and explainable):
- Players room with players, grouped by position so units stay together; inside a position,
  upperclassmen are paired with underclassmen (Sr with Fr, Jr with So) to help newcomers.
- Coaches and staff room separately from players, by gender, using the staff occupancy setting.
- Each bus driver gets a single room (BGSU/vendor requirement for overnight charters).
The room counts always match the cost calculation, because both use the same settings.
"""
from __future__ import annotations

POS_ORDER = {"GK": 0, "DEF": 1, "MID": 2, "FWD": 3}
YEAR_ORDER = {"Sr": 0, "Jr": 1, "So": 2, "Fr": 3}


def _mentor_order(group: list[dict]) -> list[dict]:
    """Sr, Fr, Jr, So, ... : take from the oldest and youngest ends in turn."""
    g = sorted(group, key=lambda p: (YEAR_ORDER.get(p.get("class_year", ""), 9), p["id"]))
    out, lo, hi = [], 0, len(g) - 1
    while lo <= hi:
        out.append(g[lo]); lo += 1
        if lo <= hi:
            out.append(g[hi]); hi -= 1
    return out


def _label(p: dict) -> str:
    if p["role"] == "player":
        bits = [b for b in (p.get("position"), p.get("class_year")) if b]
        return f"#{p.get('jersey') or '?'} {p['display_name']}" + (f" ({', '.join(bits)})" if bits else "")
    return p["display_name"]


def assign(people: list[dict], players_per_room: int, staff_per_room: int, n_drivers: int) -> list[dict]:
    players = [p for p in people if p["role"] == "player"]
    others = [p for p in people if p["role"] != "player"]
    rooms: list[dict] = []

    by_pos: dict[str, list] = {}
    for p in players:
        by_pos.setdefault(p.get("position") or "?", []).append(p)
    ordered = [p for pos in sorted(by_pos, key=lambda x: POS_ORDER.get(x, 9)) for p in _mentor_order(by_pos[pos])]
    for i in range(0, len(ordered), players_per_room):
        rooms.append({"kind": "players", "occupants": [_label(p) for p in ordered[i:i + players_per_room]]})

    for g in sorted({p["gender"] for p in others}):
        grp = sorted([p for p in others if p["gender"] == g], key=lambda p: (p["role"] != "coach", p["id"]))
        size = staff_per_room if g != "U" else 1  # unknown gender: own room, never mixed
        for i in range(0, len(grp), size):
            rooms.append({"kind": "coaches/staff", "occupants": [_label(p) for p in grp[i:i + size]]})

    for d in range(n_drivers):
        rooms.append({"kind": "driver", "occupants": [f"Bus driver {d + 1} (vendor)"]})

    for n, r in enumerate(rooms, 1):
        r["room"] = n
    return rooms
