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


def test_multi_turn_uses_messages_and_counts_tokens(monkeypatch):
    from app import aivana
    sent = {}

    def fake_generate(body, **kw):
        sent.update(body=body, feature=kw.get("feature"))
        aivana._count(kw.get("feature"), {"input_tokens": 100, "output_tokens": 20, "credits": 0.00012})
        return {"structured": {"ok": True}, "usage": {}, "request_id": "r"}
    monkeypatch.setattr(aivana, "generate", fake_generate)
    monkeypatch.setattr(aivana, "USAGE", {})
    aivana.structured("", "sys", {"type": "object"}, messages=[{"role": "user", "content": "hi"},
                                                                 {"role": "assistant", "content": "hello"},
                                                                 {"role": "user", "content": "4 per room?"}], feature="chat")
    b = sent["body"]
    assert "prompt" not in b and [m["role"] for m in b["messages"]] == ["system", "user", "assistant", "user"]
    assert aivana.usage_summary()["total"]["input_tokens"] == 100 and sent["feature"] == "chat"
