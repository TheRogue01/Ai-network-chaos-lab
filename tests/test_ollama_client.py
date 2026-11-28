"""Tests for the FREE local AI option (Ollama). A fake HTTP layer stands in for the Ollama server,
so these tests need no Ollama installation, no internet and no API key."""

import json
from types import SimpleNamespace

import httpx
import pytest

from ai import settings
from ai.agent import NetworkDoctorAgent
from ai.llm_client import (
    ClaudeClient,
    LLMError,
    OllamaClient,
    from_ollama_message,
    make_client,
    to_ollama_messages,
    to_ollama_tools,
)
from ai.tools import NetworkDoctorTools
from network.lab import NetworkLab


class FakeReply:
    def __init__(self, data=None, status=200, text=""):
        self._data, self.status_code, self.text = data, status, text

    def json(self):
        return self._data


class FakeHTTP:
    """Returns (or raises) what it was given, and remembers every request."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def post(self, url, json=None, timeout=None):
        self.requests.append({"url": url, "json": json, "timeout": timeout})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def answer(content="", tool_calls=None, done_reason="stop", prompt_tokens=100, output_tokens=20):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = [{"type": "function", "function": {"name": n, "arguments": a}}
                                 for n, a in tool_calls]
    return FakeReply({"message": message, "done_reason": done_reason,
                      "prompt_eval_count": prompt_tokens, "eval_count": output_tokens})


SCHEMA = {"name": "measure_latency", "description": "d",
          "input_schema": {"type": "object", "properties": {"server": {"type": "string"}}, "required": ["server"]}}


def test_tools_and_messages_are_converted_to_the_ollama_format():
    tools = to_ollama_tools([SCHEMA])
    assert tools == [{"type": "function", "function": {
        "name": "measure_latency", "description": "d", "parameters": SCHEMA["input_schema"]}}]

    messages = [
        {"role": "user", "content": "check tcp"},
        {"role": "assistant", "content": [
            SimpleNamespace(type="text", text="Looking."),
            SimpleNamespace(type="tool_use", id="t1", name="measure_latency", input={"server": "tcp-server-1"})]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": '{"ok": 1}'}]},
    ]
    out = to_ollama_messages(messages, system="be careful")
    assert out[0] == {"role": "system", "content": "be careful"}
    assert out[1] == {"role": "user", "content": "check tcp"}
    assert out[2]["role"] == "assistant" and out[2]["content"] == "Looking."
    assert out[2]["tool_calls"][0]["function"] == {"name": "measure_latency",
                                                   "arguments": {"server": "tcp-server-1"}}
    assert out[3] == {"role": "tool", "tool_name": "measure_latency", "content": '{"ok": 1}'}


def test_a_user_message_with_text_after_tool_results_is_kept():
    messages = [
        {"role": "assistant", "content": [SimpleNamespace(type="tool_use", id="a", name="x", input={})]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": "r"},
                                     {"type": "text", "text": "and one more question"}]},
    ]
    out = to_ollama_messages(messages)
    assert [m["role"] for m in out] == ["assistant", "tool", "user"]
    assert out[2]["content"] == "and one more question"


def test_ollama_replies_become_claude_style_blocks():
    response = from_ollama_message(answer("Checking.", [("measure_latency", {"server": "s"})]).json())
    kinds = [b.type for b in response.content]
    assert kinds == ["text", "tool_use"] and response.stop_reason == "tool_use"
    call = response.content[1]
    assert call.name == "measure_latency" and call.input == {"server": "s"} and call.id.startswith("call_")
    assert response.usage.input_tokens == 100 and response.usage.output_tokens == 20

    as_text = from_ollama_message(answer("", [("measure_latency", json.dumps({"server": "s"}))]).json())
    assert as_text.content[0].input == {"server": "s"}                  # arguments sent as JSON text
    assert from_ollama_message(answer("Done.").json()).stop_reason == "end_turn"
    assert from_ollama_message(answer("cut", done_reason="length").json()).stop_reason == "max_tokens"


def test_the_client_sends_the_right_request_and_counts_usage_as_free():
    http = FakeHTTP(answer("OK", prompt_tokens=50, output_tokens=5))
    client = OllamaClient(model="qwen3:8b", url="http://localhost:11434/", http=http, num_ctx=8192)
    response = client.create_message([{"role": "user", "content": "hi"}], system="sys",
                                     tools=[SCHEMA], max_tokens=300)
    sent = http.requests[0]
    assert sent["url"] == "http://localhost:11434/api/chat"
    assert sent["json"]["model"] == "qwen3:8b" and sent["json"]["stream"] is False
    assert sent["json"]["options"]["num_predict"] == 2048 and sent["json"]["options"]["num_ctx"] == 8192
    assert sent["json"]["tools"][0]["function"]["name"] == "measure_latency"
    assert sent["json"]["messages"][0]["role"] == "system"
    assert client.usage == {"requests": 1, "input_tokens": 50, "output_tokens": 5}
    assert client.estimated_cost() == 0.0 and response.content[0].text == "OK"
    assert client.is_configured is True


def test_ollama_problems_become_friendly_errors():
    msg = [{"role": "user", "content": "hi"}]

    def attempt(outcome):
        return OllamaClient(model="qwen3:8b", http=FakeHTTP(outcome)).create_message(msg)

    with pytest.raises(LLMError, match="ollama pull"):
        attempt(httpx.ConnectError("refused"))
    with pytest.raises(LLMError, match="too long"):
        attempt(httpx.ReadTimeout("slow"))
    with pytest.raises(LLMError, match="not installed"):
        attempt(FakeReply(status=404, text='{"error":"model \'qwen3:8b\' not found"}'))
    with pytest.raises(LLMError, match="does not support tool"):
        attempt(FakeReply(status=400, text='{"error":"registry.ollama.ai/x does not support tools"}'))
    with pytest.raises(LLMError, match="Ollama error 500"):
        attempt(FakeReply(status=500, text="boom"))


def test_an_empty_local_answer_does_not_crash_the_agent_loop():
    client = OllamaClient(http=FakeHTTP(answer("")))
    response = client.create_message([{"role": "user", "content": "hi"}])
    assert response.content[0].type == "text" and "empty answer" in response.content[0].text


def test_the_connection_test_works_for_the_free_provider():
    ok = OllamaClient(http=FakeHTTP(answer("OK"))).test_connection()
    assert ok["ok"] and ok["reply"] == "OK" and ok["est_cost_usd"] == 0.0
    bad = OllamaClient(http=FakeHTTP(httpx.ConnectError("refused"))).test_connection()
    assert bad["ok"] is False and "Ollama" in bad["error"]


def test_provider_settings_default_to_the_free_option(monkeypatch):
    monkeypatch.delenv("CHAOS_LAB_PROVIDER", raising=False)
    assert settings.get_provider() == "ollama"
    assert isinstance(make_client(), OllamaClient)
    monkeypatch.setenv("CHAOS_LAB_PROVIDER", "nonsense")
    assert settings.get_provider() == "ollama"                           # unknown values fall back to free

    monkeypatch.setenv("CHAOS_LAB_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "your-key-here")
    assert settings.get_provider() == "anthropic" and settings.ai_ready() is False
    assert isinstance(make_client(), ClaudeClient)
    assert settings.ai_status() == ("AI: no API key", "neutral")

    monkeypatch.setenv("CHAOS_LAB_PROVIDER", "ollama")
    monkeypatch.setenv("CHAOS_LAB_OLLAMA_MODEL", "llama3.1:8b")
    monkeypatch.setenv("CHAOS_LAB_OLLAMA_URL", "http://127.0.0.1:1/")     # nothing listens there
    assert settings.active_model() == "llama3.1:8b" and settings.get_ollama_url() == "http://127.0.0.1:1"
    assert settings.ai_ready() is False
    assert settings.ai_status()[1] == "warn"


def test_the_doctor_agent_works_with_the_free_local_model():
    """The whole investigation loop, with a scripted Ollama server and the real lab tools."""
    lab = NetworkLab(base_port=21201)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.start_all()
    try:
        tools = NetworkDoctorTools(lab)
        http = FakeHTTP(
            answer("", [("get_network_status", {})]),
            answer("", [("measure_latency", {"server": "tcp-server-1", "samples": 2}),
                        ("test_server_connection", {"server": "tcp-server-1"})]),
            answer("## Observations\n- all healthy [E1]\n## Recommended action\nNone needed"),
        )
        agent = NetworkDoctorAgent(OllamaClient(model="qwen3:8b", http=http), tools)
        inv = agent.investigate("is tcp ok?")

        assert inv.stop_reason == "completed" and inv.tool_calls == 3
        assert [e["id"] for e in inv.evidence] == ["E1", "E2", "E3"]
        assert all(e["ok"] for e in inv.evidence)
        assert "Observations" in inv.final_report
        assert inv.est_cost_usd is None                       # no price for a local model
        assert inv.usage["requests"] == 3

        second = http.requests[1]["json"]["messages"]         # what the local model saw after tool call 1
        tool_msg = [m for m in second if m["role"] == "tool"][0]
        assert tool_msg["tool_name"] == "get_network_status"
        assert json.loads(tool_msg["content"])["evidence_id"] == "E1"
        assert http.requests[0]["json"]["tools"] and len(http.requests[0]["json"]["tools"]) == 9
    finally:
        lab.shutdown()


# ---------- thinking switched off for speed (improvement 1) ----------

def test_thinking_is_off_by_default_and_can_be_turned_on(monkeypatch):
    monkeypatch.delenv("CHAOS_LAB_OLLAMA_THINK", raising=False)
    http = FakeHTTP(answer("OK"))
    client = OllamaClient(http=http)
    client.create_message([{"role": "user", "content": "hi"}])
    sent = http.requests[0]["json"]
    assert sent["think"] is False
    assert sent["options"]["num_predict"] == 2048
    assert client.last_call_s is not None and client.last_call_s >= 0

    monkeypatch.setenv("CHAOS_LAB_OLLAMA_THINK", "true")
    http2 = FakeHTTP(answer("OK"))
    OllamaClient(http=http2).create_message([{"role": "user", "content": "hi"}])
    assert http2.requests[0]["json"]["think"] is True
    assert http2.requests[0]["json"]["options"]["num_predict"] == 4096


def test_a_model_that_rejects_the_think_field_is_asked_again_without_it():
    http = FakeHTTP(FakeReply(status=400, text='{"error":"model does not support thinking"}'), answer("OK"),
                    answer("again"))
    client = OllamaClient(http=http)
    response = client.create_message([{"role": "user", "content": "hi"}])
    assert response.content[0].text == "OK"
    assert "think" in http.requests[0]["json"] and "think" not in http.requests[1]["json"]
    client.create_message([{"role": "user", "content": "hi"}])           # remembered: no field next time
    assert "think" not in http.requests[2]["json"]


def test_the_agent_reports_rounds_and_model_time():
    lab = NetworkLab(base_port=21301)
    lab.add_server("tcp-server-1", "tcp")
    lab.start_all()
    try:
        http = FakeHTTP(answer("", [("get_network_status", {})]), answer("## Observations\n- fine"))
        agent = NetworkDoctorAgent(OllamaClient(http=http), NetworkDoctorTools(lab))
        events = []
        inv = agent.investigate(on_event=events.append)
        rounds = [e for e in events if e["type"] == "round"]
        assert [e["round"] for e in rounds] == [1, 2]
        assert rounds[0]["max_tool_calls"] == 10
        assert len([e for e in events if e["type"] == "model_answer"]) == 2
        assert inv.rounds == 2 and inv.model_seconds >= 0
        assert inv.to_dict()["rounds"] == 2
    finally:
        lab.shutdown()
