from types import SimpleNamespace

import anthropic
import httpx
import pytest

from ai import settings
from ai.llm_client import ClaudeClient, LLMError, response_text, tool_uses


def make_response(text="OK", input_tokens=1000, output_tokens=200):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
        stop_reason="end_turn",
    )


class FakeSDK:
    """Stands in for anthropic.Anthropic. Returns or raises what it was given."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def http_error(cls, status):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("boom", response=httpx.Response(status, request=request), body=None)


def test_not_configured_raises_a_friendly_error(monkeypatch):
    monkeypatch.setattr("ai.settings.get_api_key", lambda: None)
    client = ClaudeClient()
    assert client.is_configured is False
    with pytest.raises(LLMError, match=".env"):
        client.create_message([{"role": "user", "content": "hi"}])


def test_usage_and_cost_are_tracked():
    fake = FakeSDK(make_response(input_tokens=1000, output_tokens=200))
    client = ClaudeClient(model="claude-sonnet-5-5", client=fake)
    client.create_message([{"role": "user", "content": "hi"}], system="be brief", max_tokens=50)
    assert client.usage == {"requests": 1, "input_tokens": 1000, "output_tokens": 200}
    assert client.estimated_cost() == pytest.approx((1000 * 2 + 200 * 10) / 1_000_000)
    sent = fake.calls[0]
    assert sent["model"] == "claude-sonnet-5-5" and sent["system"] == "be brief" and sent["max_tokens"] == 50
    assert "tools" not in sent


def test_helpers_extract_text_and_tool_calls():
    response = SimpleNamespace(content=[
        SimpleNamespace(type="text", text="Checking. "),
        SimpleNamespace(type="tool_use", id="t1", name="get_network_status", input={}),
        SimpleNamespace(type="text", text="Done."),
    ])
    assert response_text(response) == "Checking. Done."
    assert [c.name for c in tool_uses(response)] == ["get_network_status"]


def test_authentication_error_is_translated():
    fake = FakeSDK(http_error(anthropic.AuthenticationError, 401))
    with pytest.raises(LLMError, match="rejected"):
        ClaudeClient(client=fake).create_message([{"role": "user", "content": "hi"}])


def test_rate_limit_connection_and_credit_errors_are_translated():
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    fake = FakeSDK(
        http_error(anthropic.RateLimitError, 429),
        anthropic.APIConnectionError(request=request),
        http_error(anthropic.BadRequestError, 400),
    )
    client = ClaudeClient(client=fake)
    msg = [{"role": "user", "content": "hi"}]
    with pytest.raises(LLMError, match="rate limit"):
        client.create_message(msg)
    with pytest.raises(LLMError, match="internet"):
        client.create_message(msg)
    with pytest.raises(LLMError, match="Claude API error 400"):
        client.create_message(msg)


def test_connection_test_success_and_failure():
    ok = ClaudeClient(model="claude-haiku-5-5", client=FakeSDK(make_response("OK")))
    result = ok.test_connection()
    assert result["ok"] and result["reply"] == "OK" and result["est_cost_usd"] is not None
    bad = ClaudeClient(client=FakeSDK(http_error(anthropic.AuthenticationError, 401)))
    failed = bad.test_connection()
    assert failed["ok"] is False and "rejected" in failed["error"]


def test_settings_helpers(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "your-key-here")
    assert settings.get_api_key() is None and settings.has_api_key() is False
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-ABCDEFGH1234")
    assert settings.get_api_key() == "sk-ant-api03-ABCDEFGH1234"
    assert settings.mask_key(settings.get_api_key()) == "sk-ant-...1234"
    assert settings.estimate_cost("unknown-model", 1, 1) is None
    assert settings.estimate_cost("claude-sonnet-5-5", 1_000_000, 100_000) == pytest.approx(3.0)
    monkeypatch.setenv("CHAOS_LAB_MODEL", "claude-haiku-5-5")
    assert settings.get_model() == "claude-haiku-5-5"
    monkeypatch.delenv("CHAOS_LAB_MODEL")
    assert settings.get_model() == settings.DEFAULT_MODEL
