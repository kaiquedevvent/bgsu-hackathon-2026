"""FalconAway API. Run: uvicorn app.main:app --reload"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

load_dotenv()

from . import ai, aivana, datapack, dates, factcheck, live, rooming, trips, whatif  # noqa: E402  (load .env before reading the key)
from .engine import _travelers as engine_travelers  # noqa: E402
from .engine import (DISCLAIMER, EDITABLE, PlanError, TripRequest, apply_cost_fixes, check_destination,  # noqa: E402
                     cost_fix_only, effective_settings, plan, resolve_game)

log = logging.getLogger("falconaway")
logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines print full URLs, including API keys

logging.basicConfig(level=logging.INFO)
ROOT = Path(__file__).resolve().parent.parent
app = FastAPI(title="FalconAway")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
APPROVALS: list[dict] = []  # in-memory for the demo


class ParseIn(BaseModel):
    text: str = Field(max_length=2000)


class PlanIn(BaseModel):
    request: TripRequest
    settings: dict = Field(default_factory=dict)


class RecommendIn(PlanIn):
    priorities: str = Field(default="", max_length=300)


class WhatIfIn(PlanIn):
    message: str = Field(min_length=1, max_length=400)
    history: list[dict] = Field(default_factory=list)
    recommend: bool = False


class ApproveIn(PlanIn):
    package_id: str
    recommended_id: str | None = None
    accept_fix: bool = False  # choose a package that needs a priced fix (e.g. relief driver), with the fix included


class ApplyIn(PlanIn):
    changes: list[dict] = Field(min_length=1, max_length=5)
    recommend: bool = False


def _chosen(body: ApproveIn):
    """Recompute server-side (never trust client numbers) and return (plan, package) for the chosen ID."""
    result = plan(body.request, body.settings, _live_quiet(body.request, body.settings))
    pkg = next((p for p in result["packages"] if p["id"] == body.package_id), None)
    if not pkg:
        raise ValueError("Unknown package.")
    if not pkg["feasible"] and body.accept_fix and cost_fix_only(pkg):
        apply_cost_fixes(pkg, body.request)
    if not pkg["feasible"]:
        raise ValueError("This package is not feasible and cannot be chosen. Apply its fix first.")
    return result, pkg


@app.exception_handler(PlanError)
@app.exception_handler(ValueError)
async def _bad_request(_: Request, exc: Exception):
    return JSONResponse({"error": str(exc)}, status_code=400)


@app.exception_handler(RequestValidationError)
@app.exception_handler(ValidationError)
async def _invalid(_: Request, exc):
    msgs = [f"{str(e['loc'][-1]).replace('_', ' ').capitalize()}: {e['msg'].replace('Value error, ', '')}" for e in exc.errors()]
    return JSONResponse({"error": "; ".join(msgs)}, status_code=400)


@app.exception_handler(Exception)
async def _unexpected(_: Request, exc: Exception):
    log.exception("unexpected error")
    return JSONResponse({"error": f"Something went wrong ({type(exc).__name__}: {str(exc)[:160]}). Please try again."}, status_code=500)


@app.exception_handler(aivana.AivanaError)
async def _ai_error(_: Request, exc: aivana.AivanaError):
    code = 503 if exc.status == 503 else 502
    return JSONResponse({"error": str(exc), "request_id": exc.request_id}, status_code=code)


@app.middleware("http")
async def _no_stale_ui(request: Request, call_next):
    """Make the browser re-check the page and its JS/CSS on every load, so a new version is never mixed with an old one."""
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/meta")
def meta():
    d = datapack.load()
    raw = d["settings_raw"]
    return {
        "disclaimer": DISCLAIMER,
        "ai_configured": bool(os.environ.get("AIVANA_API_KEY", "").strip()),
        "live": {"enabled": live.enabled(), "serpapi": bool(os.environ.get("SERPAPI_API_KEY", "").strip()),
                 "ors": bool(os.environ.get("ORS_API_KEY", "").strip()), "osm": True},
        "today": dates.today().isoformat(),
        "min_lead_days": int(d["settings"]["min_lead_days"]),
        "venues": [{"opponent": v["opponent"], "venue": v["venue"], "city": v["city"], "state": v["state"],
                    "default_kickoff": v["default_kickoff"]} for v in d["venues"]],
        "settings": {k: {"value": raw[k]["value"], "origin": raw[k]["origin"], "range": EDITABLE.get(k)}
                     for k in list(EDITABLE) + ["meal_per_diem_usd"]},
    }


@app.get("/api/usage")
def usage():
    """Aivana token use since the server started, per feature."""
    return aivana.usage_summary()


@app.get("/api/destination")
def destination(opponent: str):
    return check_destination(opponent)


@app.post("/api/parse")
def parse(body: ParseIn):
    return ai.parse_request(body.text)


def _people(req: TripRequest) -> int:
    return req.players + req.coaches + req.staff


def _live_quiet(req: TripRequest, settings: dict):
    """Gather live data without progress events (served from cache after the first run)."""
    if not live.enabled():
        return None
    game, eff, _, _ = resolve_game(req, settings)
    gen = live.gather(game, eff, _people(req))
    while True:
        try:
            next(gen)
        except StopIteration as stop:
            return stop.value


@app.post("/api/plan")
def make_plan(body: PlanIn):
    return plan(body.request, body.settings, _live_quiet(body.request, body.settings))


@app.post("/api/plan/stream")
def plan_stream(body: PlanIn):
    """NDJSON stream: one line per real step, then the result. The UI animates these steps."""
    def line(obj):
        return json.dumps(obj) + "\n"

    def events():
        try:
            game, eff, shift, simulated = resolve_game(body.request, body.settings)
            msg = f"Trip date checked: {eff:%a %b %d, %Y}" + (" (simulated next equivalent date)" if simulated else "")
            yield line({"type": "step", "id": "validate", "status": "done", "message": msg})
            live_data = None
            if live.enabled():
                gen = live.gather(game, eff, _people(body.request))
                while True:
                    try:
                        yield line(next(gen))
                    except StopIteration as stop:
                        live_data = stop.value
                        break
            yield line({"type": "step", "id": "pricing", "status": "running", "message": "Pricing 3 packages and checking BGSU rules"})
            result = plan(body.request, body.settings, live_data)
            yield line({"type": "step", "id": "pricing", "status": "done", "message": "3 packages priced"})
            yield line({"type": "result", "data": result})
        except (PlanError, ValueError) as e:
            yield line({"type": "error", "error": str(e)})
        except Exception as e:
            log.exception("plan stream failed")
            yield line({"type": "error", "error": f"Something went wrong while planning ({type(e).__name__}: {str(e)[:160]}). "
                                                   "Please try again, and send this message to the team if it repeats."})
    return StreamingResponse(events(), media_type="application/x-ndjson")


@app.post("/api/recommend")
def recommend(body: RecommendIn):
    # recompute server-side; never trust client numbers
    result = plan(body.request, body.settings, _live_quiet(body.request, body.settings))
    try:
        rec = ai.recommend(result, body.priorities)
    except aivana.AivanaError as e:  # AI down, no credits, rate limit: a labelled rule-based pick instead
        rec = ai.rule_recommend(result, body.priorities, str(e))
    return {"plan": result, **rec}


@app.post("/api/whatif")
def what_if(body: WhatIfIn):
    """AI reads the sentence -> code validates and applies -> code recomputes and diffs."""
    req0 = body.request.model_dump()
    before = plan(body.request, body.settings, _live_quiet(body.request, body.settings))
    eff = effective_settings(body.settings)
    current = {**{k: v for k, v in req0.items() if k not in ("simulate_future",)},
               **{k: eff.get(k) for k in whatif.FIELDS if whatif.FIELDS[k][0] == "setting"},
               "meal_allowance_usd": eff["meal_per_diem_usd"], "game_date": before["game"]["date"]}
    current["hotels_you_can_choose"] = [h["name"] for h in before["compared"]["hotels"]]
    try:
        d = ai.whatif_interpret(body.message, body.history, before, current)
    except aivana.AivanaError as e:
        return {"intent": "unclear", "warnings": [], "changed": False, "error": True,
                "reply": f"The AI is unavailable right now ({e}). Everything else still works: use the fix buttons and "
                         "'Use this hotel' on this page, or change the details on the Review step."}
    base = {"intent": d["intent"], "warnings": d["warnings"], "changed": False}
    if d["intent"] == "recommend":
        try:
            rec = ai.recommend(before, body.message)
        except aivana.AivanaError as e:
            rec = ai.rule_recommend(before, body.message, str(e))
        return {**base, "reply": rec["recommendation"]["headline"], "recommendation": {"plan": before, **rec}}
    if d["intent"] == "new_trip":
        return {**base, "reply": "A different opponent or game date is a new trip. Change it on the Review step and plan again."}
    if d["intent"] != "change" or not d["changes"]:
        return {**base, "reply": d["reply"]}
    return _apply_and_diff(body, req0, before, d["changes"], base)


@app.post("/api/whatif/apply")
def what_if_apply(body: ApplyIn):
    """One-click changes from the UI (a fix button, 'use this hotel'): same validation and diff, no AI needed."""
    before = plan(body.request, body.settings, _live_quiet(body.request, body.settings))
    return _apply_and_diff(body, body.request.model_dump(), before, body.changes,
                           {"intent": "change", "warnings": [], "changed": False})


def _apply_and_diff(body, req0: dict, before: dict, changes: list[dict], base: dict) -> dict:
    try:
        new_req, new_set, applied = whatif.apply_changes(req0, body.settings, changes)
    except PlanError as e:
        return {**base, "reply": f"I can't apply that: {e}", "error": True}
    if not applied:
        return {**base, "reply": whatif.code_reply([], [])}
    req1 = TripRequest(**new_req)
    try:
        after = plan(req1, new_set, _live_quiet(req1, new_set))
    except PlanError as e:
        return {**base, "reply": f"That change would leave no workable package, so I kept the current plan. {e}", "error": True,
                "applied": applied}
    rows = whatif.diff_plans(before, after)
    out = {**base, "changed": True, "applied": applied, "diff": rows, "reply": whatif.code_reply(applied, rows),
           "request": req1.model_dump(), "settings": new_set, "plan": after, "recommendation": None}
    if body.recommend:
        try:
            out["recommendation"] = ai.recommend(after)
        except aivana.AivanaError as e:
            out["recommendation"] = {"plan": after, **ai.rule_recommend(after, "", str(e))}
        except ValueError as e:
            out["warnings"].append(f"Could not refresh the recommendation: {e}")
    return out


@app.post("/api/memo")
def memo(body: ApproveIn):
    """Streams the trip memo text (Markdown) as it is written by Aivana."""
    result, pkg = _chosen(body)

    def chunks():
        sent = False
        try:
            for part in ai.memo_stream(result, pkg):
                sent = True
                yield part
        except aivana.AivanaError as e:
            if not sent:  # nothing streamed yet: give the approver a memo written by code from the same facts
                log.warning("memo stream failed, using template: %s", e)
                yield ai.template_memo(result, pkg)
            else:
                yield f"\n\n[[ERROR]] {e}"
    return StreamingResponse(chunks(), media_type="text/plain; charset=utf-8")


class MemoCheckIn(ApproveIn):
    text: str = Field(max_length=8000)


@app.post("/api/memo/check")
def memo_check(body: MemoCheckIn):
    """After the memo streams: every $, time, date and count in it must match the planner's numbers."""
    result, pkg = _chosen(body)
    return factcheck.check(body.text, ai.memo_facts(result, pkg))


def _rooming(body: PlanIn, pkg: dict) -> list[dict]:
    if not pkg.get("lodging"):
        return []
    s = effective_settings(body.settings)
    rooms = rooming.assign(engine_travelers(body.request), int(s["players_per_room"]), int(s["staff_per_room"]),
                           pkg["lodging"]["rooms"]["drivers"])
    assert len(rooms) == pkg["lodging"]["rooms"]["total"], "rooming list must match the priced room count"
    return rooms


@app.post("/api/approve")
def approve(body: ApproveIn):
    result, pkg = _chosen(body)
    record = {
        "status": "selected - nothing booked yet",
        "approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "game": result["game"],
        "venue_coords": result.get("venue_coords"),
        "package": pkg,
        "followed_ai": body.recommended_id == body.package_id if body.recommended_id else None,
        "rooming": _rooming(body, pkg),
        "travelers": result["travelers"],
        "disclaimer": DISCLAIMER,
    }
    APPROVALS.append(record)
    record["trip_id"] = trips.save_choice(record, body.request.model_dump(), body.settings, body.accept_fix)
    return record


# ---------- Trips: saved plans, season budget, budget vs actual ----------

class MemoIn(BaseModel):
    text: str = Field(max_length=12000)


class ActualIn(BaseModel):
    transport: float
    lodging: float
    meals: float


class BudgetIn(BaseModel):
    season_budget_usd: float | None = None


@app.get("/api/trips")
def trips_list():
    return trips.overview()


@app.get("/api/trips/{tid}")
def trip_get(tid: str):
    return trips.get(tid)


@app.put("/api/trips/{tid}/memo")
def trip_memo(tid: str, body: MemoIn):
    trips.set_memo(tid, body.text)
    return {"ok": True}


@app.put("/api/trips/{tid}/actual")
def trip_actual(tid: str, body: ActualIn):
    return trips.set_actual(tid, body.model_dump())


@app.delete("/api/trips/{tid}/actual")
def trip_actual_clear(tid: str):
    trips.clear_actual(tid)
    return {"ok": True}


@app.delete("/api/trips/{tid}")
def trip_delete(tid: str):
    trips.remove(tid)
    return {"ok": True}


@app.put("/api/trips-budget")
def trips_budget(body: BudgetIn):
    trips.set_budget(body.season_budget_usd)
    return trips.overview()
