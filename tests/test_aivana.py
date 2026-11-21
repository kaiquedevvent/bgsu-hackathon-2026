import httpx
import pytest

from app import aivana


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AIVANA_API_KEY", "ai_live_test")
    monkeypatch.setattr(aivana.time, "sleep", lambda s: None)


def client_with(statuses):
    calls = []

    def handler(request):
        calls.append(request)
        status = statuses[len(calls) - 1]
        body = {"answer": "ok", "structured": {"x": 1}, "usage": {}, "request_id": "r1"} if status == 200 else {"error": "x"}
        return httpx.Response(status, json=body, headers={"X-Request-Id": "r1"})

    return httpx.Client(base_url="https://api.aivana.ai", transport=httpx.MockTransport(handler)), calls


def test_retries_502_then_succeeds():
    c, calls = client_with([502, 200])
    assert aivana.generate({"prompt": "hi"}, client=c)["answer"] == "ok"
    assert len(calls) == 2
    assert calls[0].headers["X-API-Key"] == "ai_live_test"


def test_does_not_retry_402():
    c, calls = client_with([402, 200])
    with pytest.raises(aivana.AivanaError) as e:
        aivana.generate({"prompt": "hi"}, client=c)
    assert e.value.status == 402 and len(calls) == 1


def test_gives_up_after_attempts():
    c, calls = client_with([429, 429, 429, 429])
    with pytest.raises(aivana.AivanaError):
        aivana.generate({"prompt": "hi"}, client=c)
    assert len(calls) == 4
