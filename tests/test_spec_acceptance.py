"""Acceptance tests that mirror section 6 of the project specification:
the five required demonstration scenarios. They use real sockets, the real chaos engine,
real measurements, the real approval and verification flow, and a SCRIPTED stand-in for Claude,
so they need no internet and no API credit. Each takes about a minute (run: pytest -m slow -v)."""

import time
from types import SimpleNamespace

import pytest

from ai.agent import NetworkDoctorAgent
from ai.llm_client import ClaudeClient
from ai.recovery_flow import RecoveryFlow
from ai.tools import NetworkDoctorTools
from experiments.runner import ExperimentRunner
from history import registry
from history.db import HistoryStore
from history.recorder import HistoryRecorder
from monitoring.metrics import MetricsCollector
from network.lab import NetworkLab

pytestmark = pytest.mark.slow


# ---------- a scripted stand-in for Claude ----------

def text(t):
    return SimpleNamespace(type="text", text=t)


def tool_use(call_id, name, **arguments):
    return SimpleNamespace(type="tool_use", id=call_id, name=name, input=arguments)


def reply(*blocks, stop="tool_use"):
    return SimpleNamespace(content=list(blocks), stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=1000, output_tokens=100))


def final(t):
    return reply(text(t), stop="end_turn")


class FakeSDK:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self.outcomes.pop(0)


def make_agent(tools, *outcomes):
    client = ClaudeClient(model="claude-sonnet-5-5", client=FakeSDK(*outcomes))
    return NetworkDoctorAgent(client, tools)


@pytest.fixture(autouse=True)
def clean_registry():
    registry.clear()
    yield
    registry.clear()


@pytest.fixture
def lab():
    lab = NetworkLab(base_port=21001)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    lab.start_all()
    yield lab
    lab.shutdown()


@pytest.fixture
def runner(lab):
    return ExperimentRunner(lab)


# ---------- scenario 1 ----------

def test_scenario_1_udp_message_loss_30_percent_100_messages(runner):
    """30% application-level datagram dropping, 100 numbered UDP messages, sent vs received."""
    r = runner.run("udp_loss", {}, seed=42)
    assert r["params"]["drop_pct"] == 30 and r["params"]["count"] == 100
    base, problem = r["baseline"]["udp_loss"], r["problem"]["udp_loss"]
    assert base["sent"] == 100 and base["received_by_server"] == 100
    assert problem["sent"] == 100
    assert problem["received_by_server"] + problem["missing_count"] == 100
    assert 10 <= problem["missing_count"] <= 50                     # about 30 of 100
    assert problem["missing_count"] == problem["drops_during_test"]["total"]
    assert "application-level" in r["basis"]
    assert r["effect_observed"] and r["recovery_verified"]


# ---------- scenario 2 ----------

def test_scenario_2_high_latency_500_ms(runner):
    """500 ms artificial delay, response times change."""
    r = runner.run("high_latency", {"samples": 4})
    assert r["params"]["latency_ms"] == 500
    base = r["baseline"]["latency"]["rtt_avg_ms"]
    problem = r["problem"]["latency"]["rtt_avg_ms"]
    assert problem >= base + 400
    assert r["effect_observed"] and r["recovery_verified"]


# ---------- scenario 3 ----------

def test_scenario_3_server_failure_investigated_by_the_doctor(lab, runner):
    """Stop a lab server and ask the AI Network Doctor why the connection is failing."""
    r = runner.run("server_failure", {"samples": 3}, keep_problem=True)
    assert r["effect_observed"] and r["problem_left_active"]
    node = lab.get_node("tcp-server-1")
    assert node.status == "offline"

    tools = NetworkDoctorTools(lab, None, runner)
    flow = RecoveryFlow(tools, settle_s=0.3)
    agent = make_agent(
        tools,
        reply(tool_use("a", "get_network_status")),
        reply(tool_use("b", "test_server_connection", server="tcp-server-1"),
              tool_use("c", "measure_latency", server="tcp-server-1", samples=2)),
        reply(tool_use("d", "apply_recovery_action", action="restart_server", server="tcp-server-1",
                       reason="neither the link nor the server answers [E2]")),
        final("## Likely cause\nThe server process is down, not the link [E2]. Confidence: High"),
    )
    inv = agent.investigate("connections to tcp-server-1 are failing")

    connection = next(e for e in inv.evidence if e["tool"] == "test_server_connection")
    assert connection["result"]["via_link"]["reachable"] is False
    assert connection["result"]["direct"]["reachable"] is False
    pending = tools.gate.pending()
    assert len(pending) == 1 and pending[0]["action"] == "restart_server"
    assert node.status == "offline"                                # proposing changed nothing

    result = flow.approve_and_verify(pending[0]["id"], inv=inv)
    assert result["verdict"] == "improved" and node.status == "online"


# ---------- scenario 4 ----------

def test_scenario_4_rate_limiting(runner):
    """Restrict message forwarding; throughput and response time change."""
    r = runner.run("rate_limit", {"rate": 5, "duration": 1.5})
    base_rate = r["baseline"]["throughput"]["msgs_per_s"]
    limited_rate = r["problem"]["throughput"]["msgs_per_s"]
    after_rate = r["recovery"]["throughput"]["msgs_per_s"]
    assert limited_rate < 0.5 * base_rate
    assert r["problem"]["latency"]["rtt_avg_ms"] > r["baseline"]["latency"]["rtt_avg_ms"] + 50
    assert after_rate > 3 * limited_rate
    assert r["effect_observed"]


# ---------- scenario 5 ----------

def test_scenario_5_ai_recovery_end_to_end_with_history(lab, tmp_path):
    """The Doctor investigates a known problem, recommends fixes, waits for approval, the fixes
    are applied, the tests re-run, before and after are compared, and everything is saved."""
    collector = MetricsCollector(lab, interval_s=0.5, probe_interval_s=None)
    collector.sample_once()
    runner = ExperimentRunner(lab, collector)
    tools = NetworkDoctorTools(lab, collector, runner)
    flow = RecoveryFlow(tools, settle_s=0.2)
    store = HistoryStore(tmp_path / "acceptance.db")
    recorder = HistoryRecorder(store, collector, runner, flow, tools.gate)
    udp = lab.get_node("udp-server-1")
    try:
        experiment = runner.run("known_problem", {"count": 50, "samples": 4}, seed=7)
        assert experiment["problem_left_active"]
        problem_config = udp.engine.get_config()
        assert problem_config["latency_ms"] > 0 and problem_config["udp_drop_pct"] > 0

        agent = make_agent(
            tools,
            reply(tool_use("a", "get_network_status")),
            reply(tool_use("b", "measure_latency", server="udp-server-1", samples=3),
                  tool_use("c", "check_udp_message_loss", server="udp-server-1", count=30)),
            reply(tool_use("d", "apply_recovery_action", action="remove_latency",
                           server="udp-server-1", reason="round-trip time is far above normal [E2]"),
                  tool_use("e", "apply_recovery_action", action="disable_udp_drops",
                           server="udp-server-1", reason="many numbered datagrams are missing [E3]")),
            final("## Likely cause\nAdded delay and message drops on the UDP link. Confidence: High"),
            final("## Result\nBoth fixes worked: round-trip time and message loss are back to normal."),
        )
        inv = agent.investigate()
        registry.register_investigation(inv)
        assert inv.stop_reason == "completed" and len(inv.proposal_ids) == 2
        assert udp.engine.get_config() == problem_config            # waiting for approval: nothing changed

        results = [flow.approve_and_verify(pid, inv=inv) for pid in inv.proposal_ids]
        assert [r["verdict"] for r in results] == ["improved", "improved"]
        flow.explain(agent, inv)
        assert len(inv.reports) == 2 and "worked" in inv.final_report
        assert udp.engine.is_clean()

        recorder.sync()
        assert len(store.list_experiments()) == 1
        assert len(store.list_investigations()) == 1
        assert len(store.list_recovery_actions()) == 2
    finally:
        recorder.stop()
        collector.stop()
        store.close()
