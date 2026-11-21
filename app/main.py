"""FalconAway API. Run: uvicorn app.main:app --reload"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

load_dotenv()

from . import ai, aivana, datapack  # noqa: E402  (load .env before reading the key)
from .engine import DISCLAIMER, EDITABLE, PlanError, TripRequest, plan  # noqa: E402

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


@app.exception_handler(ValidationError)
async def _invalid(_: Request, exc: ValidationError):
    msgs = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
    return JSONResponse({"error": "; ".join(msgs)}, status_code=400)


@app.exception_handler(aivana.AivanaError)
async def _ai_error(_: Request, exc: aivana.AivanaError):
    code = 503 if exc.status == 503 else 502
    return JSONResponse({"error": str(exc), "request_id": exc.request_id}, status_code=code)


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
        "games": [{k: g[k] for k in ("game_id", "date", "kickoff_local", "opponent", "city", "state", "scenario")}
                  for g in d["schedule"]],
        "settings": {k: {"value": raw[k]["value"], "origin": raw[k]["origin"], "range": EDITABLE.get(k)}
                     for k in list(EDITABLE) + ["meal_per_diem_usd"]},
    }


@app.post("/api/parse")
def parse(body: ParseIn):
    return ai.parse_request(body.text)


@app.post("/api/plan")
def make_plan(body: PlanIn):
    return plan(body.request, body.settings)


@app.post("/api/recommend")
def recommend(body: RecommendIn):
    result = plan(body.request, body.settings)  # recompute server-side; never trust client numbers
    rec = ai.recommend(result, body.priorities)
    return {"plan": result, **rec}


@app.post("/api/approve")
def approve(body: ApproveIn):
    result = plan(body.request, body.settings)
    pkg = next((p for p in result["packages"] if p["id"] == body.package_id), None)
    if not pkg:
        raise ValueError("Unknown package.")
    if not pkg["feasible"]:
        raise ValueError("This package is not feasible and cannot be approved.")
    record = {
        "approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "game": result["game"],
        "package": pkg,
        "followed_ai": body.recommended_id == body.package_id if body.recommended_id else None,
        "disclaimer": DISCLAIMER,
    }
    APPROVALS.append(record)
    return record
