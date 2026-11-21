"""Minimal Aivana client (REST), following the hackathon API guide.

- Called only from the backend; the key comes from AIVANA_API_KEY (.env, never committed).
- Retries only 429 / 502 / 504 / network errors: Retry-After, else 1-2-4-8 s with jitter.
- Errors become AivanaError with a message that is safe to show users.
"""
from __future__ import annotations

import json
import logging
import os
import random
import time

import httpx

BASE_URL = os.environ.get("AIVANA_BASE_URL", "https://api.aivana.ai")
log = logging.getLogger("aivana")


class AivanaError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, request_id: str | None = None):
        super().__init__(message)
        self.status = status
        self.request_id = request_id


FRIENDLY = {
    400: "The AI request was invalid.",
    401: "The Aivana API key is missing, invalid or expired.",
    402: "The Aivana token balance is empty.",
    403: "This Aivana key is not allowed to do that.",
    413: "The AI request was too large.",
    422: "The AI request was rejected (invalid schema or fields).",
    429: "Aivana rate limit reached. Try again in a moment.",
    502: "Aivana could not finish the answer.",
    504: "Aivana took too long to answer.",
}
RETRYABLE = {429, 502, 504}


def _key() -> str:
    key = os.environ.get("AIVANA_API_KEY", "").strip()
    if not key:
        raise AivanaError("AI is not configured: set AIVANA_API_KEY in your .env file.", status=503)
    return key


# Token use since the server started, per feature (shown in the UI so the team can keep it in check)
USAGE: dict[str, dict] = {}


def _count(feature: str, usage: dict | None):
    u = USAGE.setdefault(feature, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "credits": 0.0})
    u["calls"] += 1
    for k in ("input_tokens", "output_tokens"):
        u[k] += int((usage or {}).get(k) or 0)
    u["credits"] += float((usage or {}).get("credits") or 0)


def usage_summary() -> dict:
    total = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "credits": 0.0}
    for u in USAGE.values():
        for k in total:
            total[k] += u[k]
    total["credits"] = round(total["credits"], 6)
    return {"total": total, "by_feature": USAGE}


def generate(body: dict, *, attempts: int = 4, timeout: float = 60.0, client: httpx.Client | None = None,
             feature: str = "other") -> dict:
    """POST /v1/generate. Returns the parsed JSON response (answer, structured, usage, ...)."""
    headers = {"X-API-Key": _key(), "Content-Type": "application/json"}
    own = client is None
    client = client or httpx.Client(base_url=BASE_URL, timeout=timeout)
    try:
        for i in range(attempts):
            try:
                r = client.post("/v1/generate", headers=headers, json=body)
            except httpx.HTTPError as e:
                if i == attempts - 1:
                    raise AivanaError("Could not reach Aivana (network error).") from e
                _sleep(i, None)
                continue
            rid = r.headers.get("X-Request-Id")
            if r.status_code == 200:
                data = r.json()
                log.info("aivana ok feature=%s request_id=%s usage=%s", feature, data.get("request_id", rid), data.get("usage"))
                _count(feature, data.get("usage"))
                return data
            if r.status_code in RETRYABLE and i < attempts - 1:
                log.warning("aivana %s request_id=%s, retrying", r.status_code, rid)
                _sleep(i, r.headers.get("Retry-After"))
                continue
            detail = ""
            if r.status_code == 422:
                try:
                    detail = " " + json.dumps(r.json().get("details", ""))[:300]
                except ValueError:
                    pass
            raise AivanaError(FRIENDLY.get(r.status_code, f"Aivana error {r.status_code}.") + detail,
                              status=r.status_code, request_id=rid)
        raise AivanaError("Aivana did not answer after several attempts.")
    finally:
        if own:
            client.close()


def stream(body: dict, *, timeout: float = 120.0, feature: str = "memo"):
    """POST /v1/generate:stream. Yields text chunks from 'delta' events; raises on 'error' events."""
    headers = {"X-API-Key": _key(), "Content-Type": "application/json", "Accept": "text/event-stream"}
    with httpx.Client(base_url=BASE_URL, timeout=timeout) as client:
        with client.stream("POST", "/v1/generate:stream", headers=headers, json=body) as r:
            if r.status_code != 200:
                r.read()
                raise AivanaError(FRIENDLY.get(r.status_code, f"Aivana error {r.status_code}."), status=r.status_code)
            event = None
            for line in r.iter_lines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    payload = line[5:].strip()
                    try:
                        data = json.loads(payload) if payload else {}
                    except ValueError:
                        data = {}
                    if event == "delta":
                        yield data.get("text", "")
                    elif event == "error":
                        raise AivanaError(data.get("message", "Aivana stream error."))
                    elif event == "done":
                        _count(feature, data.get("usage"))
                        return


def structured(prompt: str, system: str, schema: dict, *, max_tokens: int = 1200, effort: str = "auto",
               messages: list[dict] | None = None, feature: str = "other") -> dict:
    """Structured JSON output: Aivana validates shape/types and returns the object in 'structured'.
    With `messages`, the conversation is sent as native multi-turn chat (system, user, assistant roles)."""
    body = {"response_format": {"type": "json_schema", "schema": schema}, "max_tokens": max_tokens, "effort": effort}
    if messages:
        body["messages"] = [{"role": "system", "content": system}, *messages][-40:]  # API limit: 40 items
    else:
        body.update(prompt=prompt, system=system)
    res = generate(body, feature=feature)
    obj = res.get("structured")
    if not isinstance(obj, dict):
        raise AivanaError("Aivana returned no structured answer.", request_id=res.get("request_id"))
    return {"data": obj, "usage": res.get("usage"), "request_id": res.get("request_id")}


def _sleep(i: int, retry_after: str | None):
    try:
        wait = float(retry_after) if retry_after else 2 ** i
    except ValueError:
        wait = 2 ** i
    time.sleep(min(wait, 10) + random.uniform(0, 0.5))
