"""The Guided Demo's eight steps, run for real against a private lab (no browser needed)."""

import pytest

from ai.recovery_flow import RecoveryFlow
from ai.tools import NetworkDoctorTools
from monitoring.metrics import MetricsCollector
from network.lab import NetworkLab
from network.traffic import TrafficGenerator
from ui import guided_demo_page as guided

pytestmark = pytest.mark.slow


class FakeStatus:
    def update(self, **kwargs):
        pass


@pytest.fixture(scope="module")
def ctx():
    lab = NetworkLab(base_port=26201, seed=2)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    collector = MetricsCollector(lab, interval_s=0.5, probe_interval_s=0.5)
    collector.start()
    tools = NetworkDoctorTools(lab, collector)
    traffic = TrafficGenerator(lab)
    yield {"lab": lab, "collector": collector, "traffic": traffic, "tools": tools,
           "flow": RecoveryFlow(tools, settle_s=0.1), "status": FakeStatus()}
    traffic.stop_all()
    collector.stop()
    lab.shutdown()


def test_every_step_runs_and_finds_what_it_injected(ctx, monkeypatch):
    monkeypatch.setattr(guided.settings, "ai_ready", lambda: False)     # step 6 falls back to the rules
    assert len(guided.STEPS) == 8
    results = [action(ctx) for _, action, points in guided.STEPS]
    assert all(r["ok"] for r in results), [r["lines"] for r in results]
    fixes = [{(f["node"], f["action"]) for f in r.get("findings") or []} for r in results]
    assert fixes[3] == {("tcp-server-1", "restart_server")}
    assert fixes[4] == {("tcp-server-1", "remove_rate_limit")}
    assert fixes[5] == {("udp-server-1", "disable_udp_drops"), ("udp-server-1", "remove_latency")}
    assert fixes[6] == {("router-1", "remove_latency")}
    assert results[6]["table"][0]["hop"].startswith("router-1")
    assert "not running" in results[5]["lines"][0]
    assert ctx["lab"].get_node("tcp-server-1").engine.is_clean()        # step 8 reset everything
    assert all(n.engine.is_clean() for n in ctx["lab"].links())


def test_a_proposed_fix_is_applied_only_through_the_approval_flow(ctx):
    result = guided._step_server_failure(ctx)
    finding = result["findings"][0]
    assert ctx["lab"].get_node("tcp-server-1").status != "online"      # nothing was fixed yet
    proposal = ctx["tools"].gate.propose(finding["action"], finding["node"], "test")
    verdict = ctx["flow"].approve_and_verify(proposal["id"])
    assert verdict["verdict"] == "improved" and ctx["lab"].get_node("tcp-server-1").status == "online"
    guided._step_reset(ctx)


def test_the_latency_step_draws_markers_and_the_configured_line(ctx):
    guided._step_start(ctx)
    guided._step_latency(ctx)
    import time
    time.sleep(1.5)                                                     # let the collector sample
    names = [t.name for t in guided._latency_figure(ctx).data]
    assert "problem injected" in names and "tcp-server-1 configured delay" in names
    guided._step_reset(ctx)
