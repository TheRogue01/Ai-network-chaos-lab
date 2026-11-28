"""Multi-hop topology: client -> router -> server link -> server.

A router is a second chaos link with its own settings. These tests check that traffic really
flows through both hops, that trace_path finds WHICH hop has the problem, and that the AI tools,
recovery actions, monitoring and Demo helper all handle routers. Real sockets on 127.0.0.1.
"""

import time

import pytest

from ai.recovery import RecoveryGate
from ai.recovery_flow import RecoveryFlow
from ai.tools import NetworkDoctorTools
from monitoring import diagnostics
from monitoring.metrics import MetricsCollector
from network.lab import NetworkLab
from ui.lab_controls import inject_problem, reset_lab
from ui.topology import build_topology_figure


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def lab():
    lab = NetworkLab(base_port=24101)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_router("router-u", "udp-server-1")
    lab.add_client("udp-client-1", "udp", "router-u")
    lab.start_all()
    lab.add_multi_hop_demo()
    yield lab
    lab.shutdown()


# ---------- building the path ----------

def test_routers_are_part_of_the_lab(lab):
    router = lab.get_node("router-1")
    assert router.kind == "router" and router.upstream.name == "tcp-server-1"
    assert router.status == "online" and router.link_state == "healthy"
    summary = lab.get_summary()
    assert summary["routers_total"] == 2 and summary["routers_online"] == 2
    assert {n.name for n in lab.links()} == {"tcp-server-1", "udp-server-1", "router-1", "router-u"}
    assert {c.name for c in lab.clients_behind(lab.get_node("tcp-server-1"))} == {"tcp-client-1", "tcp-client-3"}
    assert [c.name for c in lab.clients_behind(router)] == ["tcp-client-3"]
    ports = [s.port for s in lab.servers()] + [s.proxy_port for s in lab.servers()] + [r.port for r in lab.routers()]
    assert len(ports) == len(set(ports))


def test_multi_hop_demo_is_idempotent(lab):
    first = lab.add_multi_hop_demo()
    assert lab.add_multi_hop_demo() is first
    assert len(lab.routers()) == 2 and lab.get_node("tcp-client-3").status == "connected"


def test_router_validation(lab):
    with pytest.raises(ValueError):
        lab.add_router("router-1", "tcp-server-1")            # name taken
    with pytest.raises(ValueError):
        lab.add_router("router-x", "nope")
    with pytest.raises(ValueError):
        lab.add_client("c-x", "udp", "router-1")              # protocol mismatch
    with pytest.raises(ValueError):
        lab.add_router("router-y", "tcp-server-1", port=lab.get_node("tcp-server-1").port)


def test_traffic_flows_through_both_hops(lab):
    tcp = lab.send_message("tcp-client-3", "through the router", count=3)
    assert tcp["ok"] and tcp["replies"] == 3
    udp = lab.send_message("udp-client-1", "via router-u", count=5)
    assert udp["ok"] and udp["acked"] == 5
    router = lab.get_node("router-1")
    assert router.proxy.get_status()["stats"]["frames_to_server"] >= 3
    assert lab.get_node("tcp-server-1").proxy.get_status()["stats"]["frames_to_server"] >= 3


def test_delay_on_either_hop_adds_up(lab):
    lab.get_node("router-1").engine.set_latency(100)
    lab.get_node("tcp-server-1").engine.set_latency(100)
    r = lab.send_message("tcp-client-3", "slow", count=2)
    assert r["rtt_avg_ms"] >= 180                             # both hops delay the request


# ---------- trace_path finds WHERE the problem is ----------

def test_trace_finds_the_slow_hop(lab):
    router = lab.get_node("router-1")
    router.engine.set_latency(150)
    t = diagnostics.trace_path(router, samples=2)
    assert [h["hop"].split(" ")[0] for h in t["hops"]] == ["router-1", "tcp-server-1", "tcp-server-1"]
    assert t["slowest_hop"].startswith("router-1") and t["hops"][0]["added_ms"] >= 120
    assert "router-1" in t["summary"]

    router.engine.clear_all()
    lab.get_node("tcp-server-1").engine.set_latency(150)
    t2 = diagnostics.trace_path(router, samples=2)
    assert t2["slowest_hop"] == "tcp-server-1 link"
    assert t2["hops"][0]["added_ms"] < 60                     # the router itself adds almost nothing


def test_trace_finds_a_cut_hop_and_a_dead_server(lab):
    router = lab.get_node("router-1")
    router.engine.set_link(False)
    t = diagnostics.trace_path(router, samples=1, timeout_s=1.0)
    assert t["broken_at"].startswith("router-1") and t["server_down"] is False
    router.engine.set_link(True)

    lab.get_node("tcp-server-1").engine.set_link(False)
    t2 = diagnostics.trace_path(router, samples=1, timeout_s=1.0)
    assert t2["broken_at"] == "tcp-server-1 link"
    lab.get_node("tcp-server-1").engine.set_link(True)

    lab.stop_node("tcp-server-1")
    t3 = diagnostics.trace_path(router, samples=1, timeout_s=1.0)
    assert t3["server_down"] is True and t3["broken_at"] is None and "server is down" in t3["summary"]


def test_trace_of_a_plain_server_and_a_udp_router(lab):
    t = diagnostics.trace_path(lab.get_node("tcp-server-1"), samples=2)
    assert len(t["hops"]) == 2 and all(h["reachable"] for h in t["hops"])
    ru = lab.get_node("router-u")
    ru.engine.set_latency(120)
    tu = diagnostics.trace_path(ru, samples=2)
    assert tu["slowest_hop"].startswith("router-u")


def test_measurements_work_through_a_router(lab):
    ru = lab.get_node("router-u")
    ru.engine.set_udp_drop(100)
    loss = diagnostics.measure_udp_loss(ru, count=20, interval_s=0.001)
    assert loss["loss_pct"] == 100.0 and loss["drops_during_test"]["total"] == 20
    conn = diagnostics.test_server_connection(lab.get_node("router-1"))
    assert conn["via_link"]["reachable"] and conn["direct"]["reachable"]


# ---------- the AI's tools and recovery ----------

def test_tools_accept_routers_and_offer_trace_path(lab):
    tools = NetworkDoctorTools(lab)
    names = {s["name"] for s in tools.tool_schemas()}
    assert "trace_path" in names
    enum = next(s for s in tools.tool_schemas() if s["name"] == "measure_latency")["input_schema"]["properties"]["server"]["enum"]
    assert "router-1" in enum and "tcp-server-1" in enum
    lab.get_node("router-1").engine.set_latency(120)
    r = tools.call("trace_path", {"server": "router-1", "samples": 2})
    assert "error" not in r and r["slowest_hop"].startswith("router-1")
    status = tools.call("get_network_status")
    assert {x["name"] for x in status["routers"]} == {"router-1", "router-u"}
    assert "engine_config" not in str(status)                  # still no answer key
    inspected = tools.call("inspect_connections", {"server": "router-1"})["servers"][0]
    assert inspected["router"] == "router-1" and inspected["forwards_to"] == "tcp-server-1"
    assert len(tools.call("inspect_connections")["servers"]) == 4
    assert "error" in tools.call("trace_path", {"server": "tcp-client-1"})


def test_recovery_on_a_router_hop(lab):
    tools = NetworkDoctorTools(lab)
    router = lab.get_node("router-1")
    router.engine.set_latency(200)
    proposal = tools.gate.propose("remove_latency", "router-1", "the router hop adds 200 ms")
    result = RecoveryFlow(tools, settle_s=0.1).approve_and_verify(proposal["id"])
    assert result["verdict"] == "improved" and router.engine.get_config()["latency_ms"] == 0

    router.engine.set_link(False)
    assert wait_until(lambda: lab.get_node("tcp-client-3").status == "disconnected")
    p2 = tools.gate.propose("restore_link", "router-1", "the router hop does not answer")
    r2 = RecoveryFlow(tools, settle_s=0.1).approve_and_verify(p2["id"])
    assert r2["verdict"] == "improved" and lab.get_node("tcp-client-3").status == "connected"


def test_restart_is_for_servers_only_and_reconnects_clients_behind_routers(lab):
    gate = RecoveryGate(lab)
    with pytest.raises(ValueError, match="servers only"):
        gate.propose("restart_server", "router-1")
    lab.stop_node("tcp-server-1")
    assert wait_until(lambda: lab.get_node("tcp-client-3").status == "disconnected")
    p = gate.propose("restart_server", "tcp-server-1", "server down")
    assert gate.approve(p["id"])["status"] == "executed"
    assert lab.get_node("tcp-client-3").status == "connected"   # the client behind the router too
    assert lab.get_node("tcp-client-1").status == "connected"


# ---------- monitoring, UI helpers, removal ----------

def test_collector_samples_routers(lab):
    collector = MetricsCollector(lab, interval_s=0.2, probe_interval_s=0.2, probe_timeout_s=1.0)
    try:
        lab.get_node("router-1").engine.set_latency(120)
        end = time.time() + 6
        sample = None
        while time.time() < end:
            collector.sample_once()
            sample = collector.store.latest("router-1")
            if sample and sample["probe_rtt_ms"] and sample["probe_rtt_ms"] >= 100:
                break
            time.sleep(0.2)
        assert sample is not None and sample["kind"] == "router" and sample["probe_rtt_ms"] >= 100
        assert sample["cfg_latency_ms"] == 120 and sample["health"] in ("healthy", "degraded")
        assert collector.store.latest("router-u")["kind"] == "router"
        assert any(e["source"] == "chaos:router-1" for e in collector.get_events(limit=50))
    finally:
        collector.stop()


def test_demo_helper_router_problems_and_reset(lab):
    assert "router-1" in inject_problem(lab, "router_latency")
    assert lab.get_node("router-1").engine.get_config()["latency_ms"] == 300
    report = reset_lab(lab)
    assert "router-1" in report["chaos_cleared"] and lab.get_node("router-1").engine.is_clean()
    inject_problem(lab, "router_down")
    assert lab.get_node("router-1").link_state == "down"
    reset_lab(lab)
    assert all(n.engine.is_clean() for n in lab.links())


def test_topology_has_backbone_edges_and_draws_routers(lab):
    topo = lab.get_topology()
    kinds = {(e["client"], e["server"]): e["kind"] for e in topo["edges"]}
    assert kinds[("router-1", "tcp-server-1")] == "backbone"
    assert kinds[("tcp-client-3", "router-1")] == "access"
    lab.stop_node("router-1")
    states = {(e["client"], e["server"]): e["link_state"] for e in lab.get_topology()["edges"]}
    assert states[("router-1", "tcp-server-1")] == "router_offline"
    assert states[("tcp-client-3", "router-1")] == "router_offline"
    fig = build_topology_figure(lab.get_topology())
    assert len(fig.data) >= 3


def test_removing_a_server_removes_its_routers_and_their_clients(lab):
    lab.remove_node("tcp-server-1")
    names = {n.name for n in lab.links()} | {c.name for c in lab.clients()}
    assert "router-1" not in names and "tcp-client-3" not in names and "tcp-client-1" not in names
    lab.remove_node("router-u")
    assert "udp-client-1" not in {c.name for c in lab.clients()}
