import json
import time

import pytest

import ai.tools as tools_module
from ai.recovery import ACTIONS
from ai.tools import NetworkDoctorTools
from experiments.runner import ExperimentRunner
from monitoring.metrics import MetricsCollector
from network.lab import NetworkLab

EXPECTED_TOOLS = {
    "get_network_status", "measure_latency", "check_udp_message_loss", "inspect_connections",
    "analyze_throughput", "test_server_connection", "get_experiment_history", "apply_recovery_action",
    "trace_path",
}


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def lab():
    lab = NetworkLab(base_port=20001)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    lab.start_all()
    yield lab
    lab.shutdown()


@pytest.fixture
def tools(lab):
    collector = MetricsCollector(lab, interval_s=1.0, probe_interval_s=None)
    collector.sample_once()
    time.sleep(0.2)
    collector.sample_once()
    t = NetworkDoctorTools(lab, collector, ExperimentRunner(lab))
    yield t
    collector.stop()


def fix(tools, action, server):
    proposal = tools.gate.propose(action, server, "test")
    return tools.gate.approve(proposal["id"])


# ---------- schemas ----------

def test_schemas_are_complete_and_valid(tools):
    schemas = tools.tool_schemas()
    assert {s["name"] for s in schemas} == EXPECTED_TOOLS
    for s in schemas:
        assert s["description"] and s["input_schema"]["type"] == "object"
    json.dumps(schemas)
    by_name = {s["name"]: s for s in schemas}
    assert set(by_name["measure_latency"]["input_schema"]["properties"]["server"]["enum"]) == {
        "tcp-server-1", "udp-server-1"}
    assert set(by_name["apply_recovery_action"]["input_schema"]["properties"]["action"]["enum"]) == set(ACTIONS)


# ---------- read-only tools ----------

def test_status_does_not_leak_the_injected_settings(lab, tools):
    lab.get_node("tcp-server-1").engine.set_latency(100)
    lab.get_node("udp-server-1").engine.set_udp_drop(30)
    tools.collector.sample_once()
    result = tools.call("get_network_status")
    text = json.dumps(result)
    assert len(result["servers"]) == 2 and len(result["clients"]) == 2
    assert "link_state" not in text and "cfg_" not in text
    assert "latency set to" not in text and "drop set to" not in text
    assert all(not e["source"].startswith("chaos:") for e in result["recent_events"])
    assert "engine_config" not in text


def test_status_reports_a_stopped_server(lab, tools):
    lab.stop_node("tcp-server-1")
    result = tools.call("get_network_status")
    entry = next(s for s in result["servers"] if s["name"] == "tcp-server-1")
    assert entry["status"] == "offline"


def test_inspect_connections(lab, tools):
    lab.get_node("udp-server-1").engine.set_udp_drop(100)
    one = tools.call("inspect_connections", {"server": "tcp-server-1"})["servers"][0]
    assert one["server_side"]["active_connections"] == 1
    assert one["lab_clients"][0]["name"] == "tcp-client-1"
    everything = tools.call("inspect_connections")
    assert len(everything["servers"]) == 2
    text = json.dumps(everything)
    assert "total_added_delay_ms" not in text and "udp_dropped_random" not in text
    udp_side = next(s for s in everything["servers"] if s["protocol"] == "udp")["link_side"]
    assert "datagrams_dropped_by_link" in udp_side


def test_experiment_history(lab, tools):
    assert tools.call("get_experiment_history") == {
        "experiments": [], "note": "this is what the user ran in the lab, newest first"}
    tools.runner.history.append({
        "id": "abc12345", "scenario_name": "UDP message loss", "target_server": "udp-server-1",
        "started_at": time.time() - 120, "problem_left_active": False, "recovery_verified": True})
    result = tools.call("get_experiment_history", {"limit": 5})
    assert result["experiments"][0]["scenario"] == "UDP message loss"
    assert result["experiments"][0]["minutes_ago"] == pytest.approx(2.0, abs=0.2)


def test_reveal_flag_exposes_the_settings(lab, tools):
    assert "engine_config" not in json.dumps(tools.call("get_network_status"))
    revealing = NetworkDoctorTools(lab, tools.collector, reveal_injected_settings=True)
    assert all("engine_config" in s for s in revealing.call("get_network_status")["servers"])


# ---------- measuring tools ----------

def test_measure_latency_tool(lab, tools):
    r = tools.call("measure_latency", {"server": "tcp-server-1", "samples": 3})
    assert r["successful"] == 3
    lab.get_node("tcp-server-1").engine.set_latency(100)
    slow = tools.call("measure_latency", {"server": "tcp-server-1", "samples": 3})
    assert slow["rtt_min_ms"] >= 90


def test_udp_loss_tool_hides_the_breakdown(lab, tools):
    lab.get_node("udp-server-1").engine.set_udp_drop(100)
    r = tools.call("check_udp_message_loss", {"server": "udp-server-1", "count": 20})
    assert r["loss_pct"] == 100.0
    assert set(r["drops_during_test"]) == {"total"} and r["drops_during_test"]["total"] == 20
    wrong = tools.call("check_udp_message_loss", {"server": "tcp-server-1"})
    assert "error" in wrong and "TCP" in wrong["error"]


def test_throughput_tool(tools):
    tcp = tools.call("analyze_throughput", {"server": "tcp-server-1", "duration_s": 0.5})
    assert tcp["ok"] and tcp["msgs_per_s"] > 0
    udp = tools.call("analyze_throughput", {"server": "udp-server-1", "duration_s": 0.5})
    assert udp["sent"] > 0


def test_server_connection_tool(lab, tools):
    ok = tools.call("test_server_connection", {"server": "tcp-server-1"})
    assert ok["via_link"]["reachable"] and ok["direct"]["reachable"]
    lab.get_node("tcp-server-1").engine.set_link(False)
    cut = tools.call("test_server_connection", {"server": "tcp-server-1"})
    assert cut["via_link"]["reachable"] is False and cut["direct"]["reachable"] is True


# ---------- recovery: proposals only ----------

def test_apply_recovery_action_only_proposes(lab, tools):
    engine = lab.get_node("tcp-server-1").engine
    engine.set_latency(100)
    r = tools.call("apply_recovery_action", {
        "action": "remove_latency", "server": "tcp-server-1", "reason": "RTT is high"})
    assert r["status"] == "awaiting_user_approval" and r["proposal_id"]
    assert engine.get_config()["latency_ms"] == 100            # nothing changed
    assert len(tools.gate.pending()) == 1


def test_gate_approve_executes_and_reject_does_not(lab, tools):
    tcp = lab.get_node("tcp-server-1")
    tcp.engine.set_latency(100)
    p = tools.gate.propose("remove_latency", "tcp-server-1", "slow")
    done = tools.gate.approve(p["id"])
    assert done["status"] == "executed" and tcp.engine.get_config()["latency_ms"] == 0
    assert done["result"]["before"] == {"latency_ms": 100}
    with pytest.raises(ValueError):
        tools.gate.approve(p["id"])                            # cannot approve twice

    tcp.engine.set_rate_limit(5)
    q = tools.gate.propose("remove_rate_limit", "tcp-server-1", "slow")
    assert tools.gate.reject(q["id"])["status"] == "rejected"
    assert tcp.engine.get_config()["rate_limit_msgs_per_s"] == 5
    with pytest.raises(KeyError):
        tools.gate.approve("rec-999")


def test_each_recovery_action_works(lab, tools):
    tcp, udp = lab.get_node("tcp-server-1"), lab.get_node("udp-server-1")

    tcp.engine.set_latency(200)
    fix(tools, "remove_latency", "tcp-server-1")
    assert tcp.engine.get_config()["latency_ms"] == 0

    tcp.engine.set_jitter(50)
    fix(tools, "remove_jitter", "tcp-server-1")
    assert tcp.engine.get_config()["jitter_ms"] == 0

    udp.engine.set_udp_drop(40)
    fix(tools, "disable_udp_drops", "udp-server-1")
    assert udp.engine.get_config()["udp_drop_pct"] == 0

    tcp.engine.set_rate_limit(5)
    fix(tools, "remove_rate_limit", "tcp-server-1")
    assert tcp.engine.get_config()["rate_limit_msgs_per_s"] is None

    client = lab.get_node("tcp-client-1")
    tcp.engine.set_link(False)
    assert wait_until(lambda: client.status == "disconnected")
    fix(tools, "restore_link", "tcp-server-1")
    assert tcp.engine.get_config()["link_up"] is True
    assert client.status == "connected"

    lab.stop_node("tcp-server-1")
    done = fix(tools, "restart_server", "tcp-server-1")
    assert done["status"] == "executed" and tcp.status == "online"
    assert client.status == "connected"


def test_proposal_validation(lab, tools):
    with pytest.raises(ValueError):
        tools.gate.propose("format_disk", "tcp-server-1")
    with pytest.raises(ValueError):
        tools.gate.propose("disable_udp_drops", "tcp-server-1")      # UDP-only action on a TCP server
    with pytest.raises(ValueError):
        tools.gate.propose("remove_latency", "no-such-server")
    assert "error" in tools.call("apply_recovery_action", {"action": "format_disk", "server": "tcp-server-1"})
    assert "error" in tools.call("apply_recovery_action", {"action": "disable_udp_drops", "server": "tcp-server-1"})
    first = tools.gate.propose("remove_latency", "tcp-server-1", "a")
    again = tools.gate.propose("remove_latency", "tcp-server-1", "b")
    assert first["id"] == again["id"]                                # duplicates are merged


# ---------- calling convention ----------

def test_call_never_raises_and_validates(tools):
    assert "error" in tools.call("no_such_tool")
    assert "server" in tools.call("measure_latency", {})["error"]
    assert "error" in tools.call("measure_latency", {"server": "nope"})
    assert "error" in tools.call("measure_latency", {"server": "tcp-server-1", "surprise": 1})
    assert tools.call("measure_latency", {"server": "tcp-server-1", "samples": "2"})["successful"] == 2
    assert tools.call("measure_latency", {"server": "tcp-server-1", "samples": 1000})["samples"] == 20


def test_call_log_records_calls(tools):
    tools.reset_log()
    tools.call("get_network_status")
    tools.call("no_such_tool")
    assert [e["name"] for e in tools.call_log] == ["get_network_status", "no_such_tool"]
    assert [e["ok"] for e in tools.call_log] == [True, False]
    assert {"time", "input", "duration_s", "summary"} <= set(tools.call_log[0])


def test_oversized_results_are_truncated(tools, monkeypatch):
    monkeypatch.setattr(tools_module, "MAX_RESULT_CHARS", 300)
    data = json.loads(tools.call_json("get_network_status"))
    assert data["truncated"] is True


def test_a_successful_throughput_test_is_logged_as_ok(tools):
    """Regression: a null 'error' field in a result must not make a successful tool call look failed."""
    tools.reset_log()
    r = tools.call("analyze_throughput", {"server": "tcp-server-1", "duration_s": 0.5})
    assert tools.call_log[-1]["ok"] is True, r
