import json
import time
from types import SimpleNamespace

import pytest

from ai.agent import NetworkDoctorAgent
from ai.llm_client import ClaudeClient
from ai.recovery import ACTIONS
from ai.recovery_flow import (
    PLANS,
    RecoveryFlow,
    RecoveryFlowError,
    judge_bool,
    judge_number,
)
from ai.tools import NetworkDoctorTools
from network.lab import NetworkLab


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


# ---------- scripted fake Claude (for the explanation test) ----------

def final(t):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=t)], stop_reason="end_turn",
                           usage=SimpleNamespace(input_tokens=500, output_tokens=50))


class FakeSDK:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.outcomes.pop(0)


@pytest.fixture
def lab():
    lab = NetworkLab(base_port=20401)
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


@pytest.fixture
def flow(tools):
    return RecoveryFlow(tools, settle_s=0.1)


def run(flow, tools, action, server, **kwargs):
    proposal = tools.gate.propose(action, server, "test")
    return flow.approve_and_verify(proposal["id"], **kwargs)


# ---------- the rules ----------

def test_every_recovery_action_has_a_verification_plan():
    assert set(PLANS) == set(ACTIONS)


def test_judging_rules():
    assert judge_number(200, 2, True, 10) == "improved"
    assert judge_number(2, 200, True, 10) == "worse"
    assert judge_number(100, 90, True, 10) == "no_change"          # not enough of an improvement
    assert judge_number(5, 400, False, 5) == "improved"
    assert judge_number(400, 5, False, 5) == "worse"
    assert judge_number(None, 5, True, 10) == "inconclusive"
    assert judge_bool(False, True) == "improved"
    assert judge_bool(True, False) == "worse"
    assert judge_bool(True, True) == "no_change"
    assert judge_bool(None, True) == "inconclusive"


# ---------- each action, with real measurements ----------

def test_remove_latency_is_verified(lab, tools, flow):
    lab.get_node("tcp-server-1").engine.set_latency(200)
    r = run(flow, tools, "remove_latency", "tcp-server-1")
    assert r["verdict"] == "improved"
    assert r["before"]["latency"]["result"]["rtt_avg_ms"] >= 150
    assert r["after"]["latency"]["result"]["rtt_avg_ms"] < 50
    assert r["proposal"]["status"] == "executed"
    assert lab.get_node("tcp-server-1").engine.get_config()["latency_ms"] == 0
    json.dumps(r, default=str)                                      # exportable


def test_remove_jitter_is_verified(lab, tools, flow):
    lab.get_node("tcp-server-1").engine.set_jitter(200)
    r = run(flow, tools, "remove_jitter", "tcp-server-1")
    assert r["verdict"] == "improved"
    assert lab.get_node("tcp-server-1").engine.get_config()["jitter_ms"] == 0


def test_disable_udp_drops_is_verified(lab, tools, flow):
    lab.get_node("udp-server-1").engine.set_udp_drop(50)
    r = run(flow, tools, "disable_udp_drops", "udp-server-1")
    assert r["verdict"] == "improved"
    assert r["before"]["udp_loss"]["result"]["loss_pct"] > 20
    assert r["after"]["udp_loss"]["result"]["loss_pct"] == 0.0


def test_restore_link_is_verified(lab, tools, flow):
    client = lab.get_node("tcp-client-1")
    lab.get_node("tcp-server-1").engine.set_link(False)
    assert wait_until(lambda: client.status == "disconnected")
    r = run(flow, tools, "restore_link", "tcp-server-1")
    assert r["verdict"] == "improved"
    assert r["before"]["connection"]["result"]["via_link"]["reachable"] is False
    assert r["after"]["connection"]["result"]["via_link"]["reachable"] is True
    assert client.status == "connected"


def test_restart_server_is_verified(lab, tools, flow):
    lab.stop_node("tcp-server-1")
    r = run(flow, tools, "restart_server", "tcp-server-1")
    assert r["verdict"] == "improved"
    before = r["before"]["connection"]["result"]
    assert before["via_link"]["reachable"] is False and before["direct"]["reachable"] is False
    assert r["after"]["connection"]["result"]["direct"]["reachable"] is True
    assert lab.get_node("tcp-server-1").status == "online"


def test_remove_rate_limit_is_verified(lab, tools, flow):
    lab.get_node("tcp-server-1").engine.set_rate_limit(5)
    r = run(flow, tools, "remove_rate_limit", "tcp-server-1")
    assert r["verdict"] == "improved"
    assert (r["after"]["throughput"]["result"]["msgs_per_s"]
            > 3 * r["before"]["throughput"]["result"]["msgs_per_s"])


# ---------- decisions and edge cases ----------

def test_no_change_is_reported_when_nothing_was_wrong(lab, tools, flow):
    r = run(flow, tools, "remove_latency", "tcp-server-1")
    assert r["verdict"] == "no_change"
    assert r["proposal"]["result"]["changed"] is False
    assert "did not change anything" in r["explanation"]


def test_rejecting_changes_nothing(lab, tools, flow):
    engine = lab.get_node("tcp-server-1").engine
    engine.set_latency(200)
    proposal = tools.gate.propose("remove_latency", "tcp-server-1", "slow")
    assert flow.reject(proposal["id"])["status"] == "rejected"
    assert engine.get_config()["latency_ms"] == 200
    assert flow.results() == []


def test_unknown_and_repeated_approvals_are_refused(lab, tools, flow):
    with pytest.raises(KeyError):
        flow.approve_and_verify("rec-999")
    r = run(flow, tools, "remove_latency", "tcp-server-1")
    with pytest.raises(ValueError):
        flow.approve_and_verify(r["proposal"]["id"])


def test_a_failed_action_is_reported(lab, tools, flow, monkeypatch):
    def boom(lab, action_id, node):
        raise RuntimeError("boom")
    monkeypatch.setattr("ai.recovery.execute_action", boom)
    r = run(flow, tools, "remove_latency", "tcp-server-1")
    assert r["verdict"] == "failed" and "boom" in r["explanation"]
    assert r["proposal"]["status"] == "failed"
    assert r["after"] is None and r["comparison"] == []


def test_parallel_recoveries_are_refused(tools, flow):
    proposal = tools.gate.propose("remove_latency", "tcp-server-1", "x")
    flow._lock.acquire()
    try:
        with pytest.raises(RecoveryFlowError, match="already running"):
            flow.approve_and_verify(proposal["id"])
    finally:
        flow._lock.release()
    assert tools.gate.get(proposal["id"])["status"] == "awaiting_approval"


def test_before_and_after_results_become_evidence(lab, tools, flow):
    fake = FakeSDK(final("diagnosis"))
    agent = NetworkDoctorAgent(ClaudeClient(model="claude-sonnet-5-5", client=fake), tools)
    inv = agent.investigate()
    lab.get_node("tcp-server-1").engine.set_latency(200)
    r = run(flow, tools, "remove_latency", "tcp-server-1", inv=inv)
    assert [e["id"] for e in inv.evidence] == ["E1", "E2"]
    assert inv.evidence[0]["summary"].startswith("(before fix)")
    assert inv.evidence[1]["summary"].startswith("(after fix)")
    assert r["evidence_ids"] == {"before": ["E1"], "after": ["E2"]}
    assert r["investigation_id"] == inv.id


def test_comparison_rows_are_structured(lab, tools, flow):
    lab.get_node("udp-server-1").engine.set_udp_drop(50)
    r = run(flow, tools, "disable_udp_drops", "udp-server-1")
    rows = {row["label"]: row for row in r["comparison"]}
    assert {"Messages sent", "Received by server", "Message loss"} <= set(rows)
    assert rows["Message loss"]["unit"] == "%"
    assert rows["Message loss"]["change"] < 0


def test_the_doctor_explains_the_result_and_progress_updates(lab, tools, flow):
    fake = FakeSDK(final("diagnosis"), final("## Result\nThe recovery worked [E2]."))
    agent = NetworkDoctorAgent(ClaudeClient(model="claude-sonnet-5-5", client=fake), tools)
    inv = agent.investigate()
    lab.get_node("tcp-server-1").engine.set_latency(200)
    run(flow, tools, "remove_latency", "tcp-server-1", inv=inv)

    states = {s["label"]: s["state"] for s in flow.recovery_progress(inv)}
    assert states["Execute the approved action"] == "done"
    assert states["Compare before and after"] == "done"
    assert states["Explain whether the recovery worked"] == "todo"
    assert len(flow.unexplained(inv.id)) == 1

    flow.explain(agent, inv)
    assert inv.stop_reason == "completed"
    assert inv.reports == ["diagnosis", "## Result\nThe recovery worked [E2]."]
    request = fake.calls[1]["messages"][-1]["content"]
    assert "APPROVED" in request and "BEFORE:" in request and "AFTER:" in request
    assert "Automatic verdict" in request and "## Next step" in request
    assert flow.unexplained(inv.id) == []
    done = {s["label"]: s["state"] for s in flow.recovery_progress(inv)}
    assert done["Explain whether the recovery worked"] == "done"
    with pytest.raises(RecoveryFlowError):
        flow.explain(agent, inv)                                    # nothing new to explain
