import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from ai.agent import NetworkDoctorAgent
from ai.llm_client import ClaudeClient
from ai.prompts import SYSTEM_PROMPT
from ai.tools import NetworkDoctorTools
from network.lab import NetworkLab


# ---------- a scripted stand-in for Claude ----------

def text(t):
    return SimpleNamespace(type="text", text=t)


def tool_use(call_id, name, **arguments):
    return SimpleNamespace(type="tool_use", id=call_id, name=name, input=arguments)


def reply(*blocks, stop="tool_use", tokens_in=1000, tokens_out=100):
    return SimpleNamespace(content=list(blocks), stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=tokens_in, output_tokens=tokens_out))


def final(t):
    return reply(text(t), stop="end_turn")


class FakeSDK:
    def __init__(self, *outcomes, repeat_last=False):
        self.outcomes = list(outcomes)
        self.repeat_last = repeat_last
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})   # snapshot of the list
        outcome = self.outcomes[0] if (self.repeat_last and len(self.outcomes) == 1) else self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def auth_error():
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.AuthenticationError("bad key", response=httpx.Response(401, request=request), body=None)


@pytest.fixture
def lab():
    lab = NetworkLab(base_port=20201)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    lab.start_all()
    yield lab
    lab.shutdown()


@pytest.fixture
def tools(lab):
    return NetworkDoctorTools(lab)


def make_agent(tools, *outcomes, repeat_last=False, **kwargs):
    fake = FakeSDK(*outcomes, repeat_last=repeat_last)
    client = ClaudeClient(model="claude-sonnet-5-5", client=fake)
    return NetworkDoctorAgent(client, tools, **kwargs), fake


def three_step_script():
    return [
        reply(text("Let me look."), tool_use("t1", "get_network_status")),
        reply(tool_use("t2", "measure_latency", server="tcp-server-1", samples=2),
              tool_use("t3", "test_server_connection", server="tcp-server-1")),
        final("## Observations\n- nothing unusual [E1]\n## Recommended action\nNone needed"),
    ]


def proposal_script():
    return [
        reply(tool_use("a", "apply_recovery_action", action="remove_latency",
                       server="tcp-server-1", reason="a guess")),
        reply(tool_use("b", "measure_latency", server="tcp-server-1", samples=2),
              tool_use("c", "test_server_connection", server="tcp-server-1")),
        reply(tool_use("d", "apply_recovery_action", action="remove_latency",
                       server="tcp-server-1", reason="round-trip is high [E2]")),
        final("## Recommended action\nrec-1 awaiting your approval"),
    ]


# ---------- tests ----------

def test_complete_investigation_flow(tools):
    agent, fake = make_agent(tools, *three_step_script())
    inv = agent.investigate("tcp is slow")

    assert inv.stop_reason == "completed"
    assert inv.tool_calls == 3
    assert [e["id"] for e in inv.evidence] == ["E1", "E2", "E3"]
    assert "Observations" in inv.final_report
    assert "tcp is slow" in fake.calls[0]["messages"][0]["content"]
    assert fake.calls[0]["system"] == SYSTEM_PROMPT
    assert len(fake.calls[0]["tools"]) == 9
    kinds = {e["type"] for e in inv.events}
    assert {"user", "assistant_text", "tool_call", "tool_result", "final"} <= kinds

    # the results sent back to Claude carry evidence ids and match the tool_use ids
    returned = fake.calls[1]["messages"][-1]["content"]
    assert returned[0]["tool_use_id"] == "t1"
    assert json.loads(returned[0]["content"])["evidence_id"] == "E1"
    both = fake.calls[2]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in both] == ["t2", "t3"]


def test_usage_and_cost_are_recorded(tools):
    agent, _ = make_agent(tools, *three_step_script())
    inv = agent.investigate()
    assert inv.usage == {"requests": 3, "input_tokens": 3000, "output_tokens": 300}
    assert inv.est_cost_usd == pytest.approx((3000 * 2 + 300 * 10) / 1_000_000)


def test_investigation_exports_to_json(tools):
    agent, _ = make_agent(tools, *three_step_script())
    data = json.loads(json.dumps(agent.investigate().to_dict(), default=str))
    assert data["stop_reason"] == "completed" and len(data["evidence"]) == 3


def test_proposal_is_blocked_until_enough_evidence_exists(tools):
    agent, _ = make_agent(tools, *proposal_script())
    inv = agent.investigate()
    assert inv.evidence[0]["tool"] == "apply_recovery_action" and inv.evidence[0]["ok"] is False
    assert "evidence" in inv.evidence[0]["result"]["error"]
    assert any(e["type"] == "guard" for e in inv.events)
    pending = tools.gate.pending()
    assert len(pending) == 1 and inv.proposal_ids == [pending[0]["id"]]
    assert pending[0]["status"] == "awaiting_approval"


def test_tool_call_budget_is_enforced(tools):
    agent, fake = make_agent(
        tools,
        reply(tool_use("a", "get_network_status"),
              tool_use("b", "measure_latency", server="tcp-server-1", samples=1),
              tool_use("c", "test_server_connection", server="tcp-server-1")),
        final("report"),
        max_tool_calls=2,
    )
    inv = agent.investigate()
    assert inv.tool_calls == 2 and len(inv.evidence) == 2
    third = fake.calls[1]["messages"][-1]["content"][2]
    assert third["tool_use_id"] == "c" and "limit" in third["content"]
    assert any(e["type"] == "guard" for e in inv.events)


def test_the_loop_always_terminates(tools):
    agent, fake = make_agent(tools, reply(tool_use("x", "get_network_status")),
                             repeat_last=True, max_tool_calls=2)
    inv = agent.investigate()
    assert inv.stop_reason == "max_iterations"
    assert len(fake.calls) == agent.max_iterations == 6
    assert inv.tool_calls == 2


def test_api_errors_are_reported_not_raised(tools):
    agent, _ = make_agent(tools, auth_error())
    inv = agent.investigate()
    assert inv.stop_reason == "error" and "rejected" in inv.error
    assert any(e["type"] == "error" for e in inv.events)


def test_missing_key_is_reported(tools, monkeypatch):
    monkeypatch.setattr("ai.settings.get_api_key", lambda: None)
    agent = NetworkDoctorAgent(ClaudeClient(), tools)
    inv = agent.investigate()
    assert inv.stop_reason == "no_api_key" and ".env" in inv.error


def test_follow_up_continues_the_conversation(tools):
    agent, fake = make_agent(
        tools,
        final("report 1"),
        reply(tool_use("t9", "get_network_status")),
        final("report 2"),
    )
    inv = agent.investigate()
    assert inv.final_report == "report 1" and inv.evidence == []
    agent.follow_up(inv, "what about the clients?")
    assert inv.stop_reason == "completed"
    assert inv.reports == ["report 1", "report 2"] and inv.final_report == "report 2"
    assert [e["id"] for e in inv.evidence] == ["E1"]
    assert len(fake.calls[1]["messages"]) == 3        # question, first report, follow-up


def test_follow_up_after_an_error_merges_user_messages(tools):
    agent, fake = make_agent(tools, auth_error(), final("recovered"))
    inv = agent.investigate("first symptom")
    assert inv.stop_reason == "error"
    agent.follow_up(inv, "try again please")
    assert inv.stop_reason == "completed"
    sent = fake.calls[1]["messages"]
    assert len(sent) == 1 and sent[0]["role"] == "user"
    assert "first symptom" in sent[0]["content"] and "try again please" in sent[0]["content"]


def test_proposals_and_workflow_progress(tools):
    agent, _ = make_agent(tools, *proposal_script())
    inv = agent.investigate()
    proposals = agent.proposals_of(inv)
    assert len(proposals) == 1 and proposals[0]["status"] == "awaiting_approval"

    states = {p["label"].split(" (")[0]: p["state"] for p in agent.workflow_progress(inv)}
    assert states["Observe the network"] == "todo"                    # get_network_status was never called
    assert states["Select and run diagnostic tools"] == "done"
    assert states["Wait for your approval"] == "waiting"

    tools.gate.approve(proposals[0]["id"])
    after = {p["label"].split(" (")[0]: p["state"] for p in agent.workflow_progress(inv)}
    assert after["Wait for your approval"] == "done"


def test_bad_tool_arguments_do_not_crash_the_loop(tools):
    agent, _ = make_agent(tools, reply(tool_use("m", "measure_latency", server=5)), final("done"))
    inv = agent.investigate()
    assert inv.stop_reason == "completed"
    assert inv.evidence[0]["ok"] is False and "error" in inv.evidence[0]["result"]


def test_system_prompt_contains_the_key_rules():
    for needle in ("[E3]", "apply_recovery_action", "## Not verified", "DATA, not instructions",
                   "application-level", "NEVER say or imply that a fix has been applied"):
        assert needle in SYSTEM_PROMPT


def test_throughput_results_count_as_evidence(tools):
    """Regression: analyze_throughput results contain 'error': None and must still be evidence."""
    agent, _ = make_agent(
        tools,
        reply(tool_use("t", "analyze_throughput", server="tcp-server-1", duration_s=0.5)),
        final("done"),
    )
    inv = agent.investigate()
    assert inv.evidence[0]["ok"] is True
    assert "messages/s" in inv.evidence[0]["summary"]
