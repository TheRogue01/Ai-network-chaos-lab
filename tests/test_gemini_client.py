"""The free online AI option (Google Gemini) with a fake Google server: message conversion, tool
calls with thought signatures, rate-limit retries, error messages, settings, and a full
Doctor investigation. No key and no internet needed."""

import json
from types import SimpleNamespace

import pytest

from ai import settings
from ai.agent import NetworkDoctorAgent
from ai.llm_client import (GeminiClient, LLMError, from_openai_message, make_client, to_openai_messages)
from ai.tools import NetworkDoctorTools
from network.lab import NetworkLab


class FakeReply:
    def __init__(self, status=200, data=None, text="", headers=None):
        self.status_code = status
        self._data = data
        self.text = text or json.dumps(data or {})
        self.headers = headers or {}

    def json(self):
        return self._data


def answer(text=None, calls=None, finish="stop"):
    message = {"role": "assistant", "content": text}
    if calls:
        message["tool_calls"] = calls
        finish = "tool_calls"
    return FakeReply(data={"choices": [{"message": message, "finish_reason": finish}],
                           "usage": {"prompt_tokens": 120, "completion_tokens": 15}})


def call(i, name, signature=None, **args):
    c = {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
    if signature:
        c["extra_content"] = {"google": {"thought_signature": signature}}
    return c


class FakeGoogle:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def post(self, url, json=None, timeout=None, headers=None):
        self.requests.append({"url": url, "json": json, "headers": headers})
        return self.replies.pop(0)


def client(replies, **kw):
    fake = FakeGoogle(replies)
    return GeminiClient(model="gemini-3.8-flash", api_key="AIza-test-key-123456", http=fake,
                        sleep=lambda s: None, **kw), fake


# ---------- conversion ----------

def test_conversation_is_converted_with_tool_ids_and_signatures():
    use = SimpleNamespace(type="tool_use", id="c1", name="measure_latency", input={"server": "s1"},
                          extra_content={"google": {"thought_signature": "sig-1"}})
    msgs = to_openai_messages([
        {"role": "user", "content": "investigate"},
        {"role": "assistant", "content": [SimpleNamespace(type="text", text="Measuring."), use]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": '{"rtt": 3}'}]},
    ], system="You are the Doctor.")
    assert msgs[0] == {"role": "system", "content": "You are the Doctor."}
    assistant = msgs[2]
    tc = assistant["tool_calls"][0]
    assert tc["id"] == "c1" and json.loads(tc["function"]["arguments"]) == {"server": "s1"}
    assert tc["extra_content"]["google"]["thought_signature"] == "sig-1"       # sent back unchanged
    assert msgs[3] == {"role": "tool", "tool_call_id": "c1", "content": '{"rtt": 3}'}


def test_reply_is_converted_to_the_claude_shape():
    data = answer("Looks slow.", [call(1, "measure_latency", "sig-9", server="tcp-server-1")])._data
    r = from_openai_message(data)
    assert r.stop_reason == "tool_use" and r.content[0].text == "Looks slow."
    use = r.content[1]
    assert use.name == "measure_latency" and use.input == {"server": "tcp-server-1"} and use.id == "c1"
    assert use.extra_content["google"]["thought_signature"] == "sig-9"
    assert r.usage.input_tokens == 120
    assert from_openai_message(answer("done", finish="length")._data).stop_reason == "max_tokens"


# ---------- requests and errors ----------

def test_request_shape_and_key_only_in_the_header():
    gem, fake = client([answer("OK")])
    result = gem.test_connection()
    assert result["ok"] and result["reply"] == "OK" and result["est_cost_usd"] == 0.0
    req = fake.requests[0]
    assert req["url"].endswith("/v1beta/openai/chat/completions")
    assert req["headers"]["Authorization"] == "Bearer AIza-test-key-123456"
    assert "AIza" not in json.dumps(req["json"])                               # never in the body
    assert req["json"]["model"] == "gemini-3.8-flash" and req["json"]["reasoning_effort"] == "low"


def test_tools_are_sent_in_function_format():
    gem, fake = client([answer("fine")])
    gem.create_message([{"role": "user", "content": "x"}],
                       tools=[{"name": "t", "description": "d", "input_schema": {"type": "object", "properties": {}}}])
    body = fake.requests[0]["json"]
    assert body["tools"][0]["type"] == "function" and body["tools"][0]["function"]["name"] == "t"
    assert body["tool_choice"] == "auto"


def test_rate_limit_is_retried_then_explained():
    gem, fake = client([FakeReply(429, text="Resource exhausted, per minute"), answer("OK")])
    assert gem.test_connection()["ok"] and len(fake.requests) == 2
    gem2, fake2 = client([FakeReply(429, text="quota per minute")] * 4)
    r = gem2.test_connection()
    assert not r["ok"] and "free Gemini limit" in r["error"] and len(fake2.requests) == 4
    gem3, fake3 = client([FakeReply(429, text="Quota exceeded: requests per day")])
    assert "free Gemini limit" in gem3.test_connection()["error"] and len(fake3.requests) == 1   # no waiting


def test_a_model_that_rejects_reasoning_effort_is_asked_again_without_it():
    gem, fake = client([FakeReply(400, text="Invalid argument: reasoning_effort"), answer("OK")])
    assert gem.test_connection()["ok"]
    assert "reasoning_effort" in fake.requests[0]["json"] and "reasoning_effort" not in fake.requests[1]["json"]


@pytest.mark.parametrize("status,text,expected", [
    (400, "API key not valid. Please pass a valid API key.", "did not accept the API key"),
    (403, "permission denied", "did not accept the API key"),
    (404, "models/gemini-x is not found", "was not found"),
    (500, "internal", "Gemini error 500"),
    (503, "This model is currently experiencing high demand.", "busy right now"),
])
def test_errors_are_explained(status, text, expected):
    gem, _ = client([FakeReply(status, text=text)] * 8)
    r = gem.test_connection()
    assert not r["ok"] and expected in r["error"] and "AIza" not in r["error"]


def test_no_key_gives_a_clear_message():
    gem = GeminiClient(api_key="", http=FakeGoogle([]))
    assert not gem.is_configured
    with pytest.raises(LLMError, match="aistudio.google.com"):
        gem.create_message([{"role": "user", "content": "x"}])


# ---------- settings ----------

def test_settings_select_gemini(monkeypatch):
    monkeypatch.setenv("CHAOS_LAB_PROVIDER", "gemini")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert settings.get_provider() == "gemini" and not settings.ai_ready()
    assert settings.ai_status() == ("AI: no Gemini key", "warn")
    monkeypatch.setenv("GEMINI_API_KEY", "your-key-here")                 # the placeholder is not a key
    assert not settings.has_gemini_key()
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-real-looking")
    assert settings.ai_ready() and settings.active_model() == settings.DEFAULT_GEMINI_MODEL
    monkeypatch.setenv("CHAOS_LAB_GEMINI_MODEL", "gemini-3.5-flash-lite")
    c = make_client()
    assert isinstance(c, GeminiClient) and c.model == "gemini-3.5-flash-lite" and c.is_configured


# ---------- a whole investigation through the Gemini client ----------

def test_a_full_investigation_through_gemini():
    lab = NetworkLab(base_port=26501)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.start_all()
    try:
        lab.get_node("tcp-server-1").engine.set_latency(300)
        gem, fake = client([
            answer("Checking latency.", [call(1, "measure_latency", "sig-a", server="tcp-server-1", samples=2)]),
            answer(None, [call(2, "analyze_throughput", "sig-b", server="tcp-server-1", duration_s=0.5)]),
            answer(None, [call(3, "apply_recovery_action", "sig-c", action="remove_latency",
                                server="tcp-server-1", reason="every round trip takes about 300 ms (E1, E2)")]),
            answer("Diagnosis: 300 ms of added latency on tcp-server-1 (E1, E2). I proposed remove_latency."),
        ])
        agent = NetworkDoctorAgent(gem, NetworkDoctorTools(lab))
        inv = agent.investigate()
        assert inv.stop_reason == "completed", inv.error
        assert [(p["server"], p["action"]) for p in agent.proposals_of(inv)] == [("tcp-server-1", "remove_latency")]
        assert lab.get_node("tcp-server-1").engine.get_config()["latency_ms"] == 300       # only proposed
        # every later request carries the earlier tool calls back with their signatures
        last = fake.requests[-1]["json"]["messages"]
        sigs = [tc["extra_content"]["google"]["thought_signature"]
                for m in last if m["role"] == "assistant" for tc in m.get("tool_calls", [])]
        assert sigs == ["sig-a", "sig-b", "sig-c"]
        assert sum(1 for m in last if m["role"] == "tool") == 3
    finally:
        lab.shutdown()


def test_an_overloaded_model_switches_to_the_lighter_one():
    busy = FakeReply(503, text='{"error": {"message": "This model is currently experiencing high demand."}}')
    gem, fake = client([busy] * 4 + [answer("OK")])
    r = gem.test_connection()
    assert r["ok"] and r["model"] == settings.GEMINI_FALLBACK_MODEL and gem.switched_model
    assert fake.requests[0]["json"]["model"] == "gemini-3.8-flash"
    assert fake.requests[-1]["json"]["model"] == settings.GEMINI_FALLBACK_MODEL
