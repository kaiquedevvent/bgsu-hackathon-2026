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

from . import ai, aivana, datapack, dates, live  # noqa: E402  (load .env before reading the key)
from .engine import DISCLAIMER, EDITABLE, PlanError, TripRequest, check_destination, plan, resolve_game  # noqa: E402

log = logging.getLogger("falconaway")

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


class ApproveIn(PlanIn):
    package_id: str
    recommended_id: str | None = None


@app.exception_handler(PlanError)
@app.exception_handler(ValueError)
async def _bad_request(_: Request, exc: Exception):
    return JSONResponse({"error": str(exc)}, status_code=400)


@app.exception_handler(RequestValidationError)
@app.exception_handler(ValidationError)
async def _invalid(_: Request, exc):
    msgs = [f"{str(e['loc'][-1]).replace('_', ' ').capitalize()}: {e['msg'].replace('Value error, ', '')}" for e in exc.errors()]
    return JSONResponse({"error": "; ".join(msgs)}, status_code=400)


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
        except Exception:
            log.exception("plan stream failed")
            yield line({"type": "error", "error": "Something went wrong while planning. Please try again."})
    return StreamingResponse(events(), media_type="application/x-ndjson")


@app.post("/api/recommend")
def recommend(body: RecommendIn):
    # recompute server-side; never trust client numbers
    result = plan(body.request, body.settings, _live_quiet(body.request, body.settings))
    rec = ai.recommend(result, body.priorities)
    return {"plan": result, **rec}


@app.post("/api/memo")
def memo(body: ApproveIn):
    """Streams the trip memo text (Markdown) as it is written by Aivana."""
    result = plan(body.request, body.settings, _live_quiet(body.request, body.settings))
    pkg = next((p for p in result["packages"] if p["id"] == body.package_id and p["feasible"]), None)
    if not pkg:
        raise ValueError("Choose a feasible package first.")

    def chunks():
        try:
            yield from ai.memo_stream(result, pkg)
        except aivana.AivanaError as e:
            yield f"\n\n[[ERROR]] {e}"
    return StreamingResponse(chunks(), media_type="text/plain; charset=utf-8")


@app.post("/api/approve")
def approve(body: ApproveIn):
    result = plan(body.request, body.settings, _live_quiet(body.request, body.settings))
    pkg = next((p for p in result["packages"] if p["id"] == body.package_id), None)
    if not pkg:
        raise ValueError("Unknown package.")
    if not pkg["feasible"]:
        raise ValueError("This package is not feasible and cannot be approved.")
    record = {
        "status": "selected - nothing booked yet",
        "approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "game": result["game"],
        "venue_coords": result.get("venue_coords"),
        "package": pkg,
        "followed_ai": body.recommended_id == body.package_id if body.recommended_id else None,
        "disclaimer": DISCLAIMER,
    }
    APPROVALS.append(record)
    return record
