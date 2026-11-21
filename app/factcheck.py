"""Fact guard for AI prose: every money amount, clock time, date and counted quantity in the text
must match a value the app supplied. Anything else is reported so the UI can highlight it."""
from __future__ import annotations

import json
import re

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")
CLOCK = re.compile(r"\b(\d{1,2}):(\d{2})\s*([AaPp]\.?[Mm]\.?)?")
MDAY = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})\b")
ISO = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
COUNT = re.compile(r"\b(\d+(?:\.\d+)?)[\s-]*(travelers|people|players|coaches|staff|rooms?|buses|bus|coaches?|nights?|hours?|hrs?|h|miles?|mi|minutes?|mins?)\b", re.I)


def _minutes(h: str, m: str, ampm: str | None) -> int:
    hh = int(h) % 12 if ampm else int(h)
    if ampm and ampm.lower().startswith("p"):
        hh += 12
    return hh * 60 + int(m)


def known_numbers(facts) -> set[float]:
    return {float(n) for n in re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)", json.dumps(facts, default=str))}


def _known(facts) -> dict:
    blob = json.dumps(facts, default=str)
    nums = known_numbers(facts)
    times = {_minutes(*m) for m in CLOCK.findall(blob)}
    days = {(MONTHS[m.lower()[:3]], int(d)) for m, d in MDAY.findall(blob)}
    days |= {(int(mo), int(d)) for _, mo, d in ISO.findall(blob)}
    return {"nums": nums, "times": times, "days": days}


def check(text: str, facts) -> dict:
    k = _known(facts)
    found, bad = 0, []
    for m in MONEY.finditer(text):
        found += 1
        v = float(m.group(1).replace(",", ""))
        if not any(abs(v - n) <= 1 for n in k["nums"] if n >= 5):  # money: no tiny numbers like "1 x bus"
            bad.append(m.group(0))
    for m in CLOCK.finditer(text):
        found += 1
        if _minutes(*m.groups()) not in k["times"]:
            bad.append(m.group(0).strip().rstrip("."))
    for m in MDAY.finditer(text):
        found += 1
        if (MONTHS[m.group(1).lower()[:3]], int(m.group(2))) not in k["days"]:
            bad.append(m.group(0))
    for m in ISO.finditer(text):
        found += 1
        if (int(m.group(2)), int(m.group(3))) not in k["days"]:
            bad.append(m.group(0))
    for m in COUNT.finditer(text):
        found += 1
        if float(m.group(1)) not in k["nums"]:
            bad.append(m.group(0))
    return {"checked": found, "unverified": list(dict.fromkeys(bad))}
