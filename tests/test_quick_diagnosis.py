"""Quick diagnosis (rule-based, no AI): every demo problem is found on the right node with the
right fix, a healthy lab gives no findings, and an approved quick fix really repairs the lab.
Real sockets on 127.0.0.1."""

import time

import pytest

from ai.quick_diagnosis import run_quick_diagnosis
from ai.recovery_flow import RecoveryFlow
from ai.tools import NetworkDoctorTools
from network.lab import NetworkLab
from ui.lab_controls import inject_problem, reset_lab

pytestmark = pytest.mark.slow

EXPECTED = {
    "udp_loss": {("udp-server-1", "disable_udp_drops")},
    "high_latency": {("tcp-server-1", "remove_latency")},
    "rate_limit": {("tcp-server-1", "remove_rate_limit")},
    "link_down": {("tcp-server-1", "restore_link")},
    "server_failure": {("tcp-server-1", "restart_server")},
    "combined": {("udp-server-1", "disable_udp_drops"), ("udp-server-1", "remove_latency")},
    "router_latency": {("router-1", "remove_latency")},
    "router_down": {("router-1", "restore_link")},
}


@pytest.fixture(scope="module")
def lab():
    lab = NetworkLab(base_port=24601, seed=5)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    lab.start_all()
    yield lab
    lab.shutdown()


def found(report):
    return {(f["node"], f["action"]) for f in report["findings"]}


def test_a_healthy_lab_has_no_findings(lab):
    reset_lab(lab)
    report = run_quick_diagnosis(NetworkDoctorTools(lab))
    assert report["healthy"] and report["findings"] == [] and "healthy" in report["summary"]
    assert report["checks"] and report["duration_s"] < 30


@pytest.mark.parametrize("problem", list(EXPECTED))
def test_each_demo_problem_is_found_with_the_right_fix(lab, problem):
    reset_lab(lab)
    inject_problem(lab, problem)
    time.sleep(0.2)
    steps = []
    report = run_quick_diagnosis(NetworkDoctorTools(lab), on_step=steps.append)
    assert found(report) == EXPECTED[problem], report["findings"]
    assert steps and all(f["evidence"] and f["explanation"] for f in report["findings"])
    reset_lab(lab)


def test_jitter_is_told_apart_from_latency(lab):
    reset_lab(lab)
    lab.get_node("tcp-server-1").engine.set_jitter(200)
    report = run_quick_diagnosis(NetworkDoctorTools(lab))
    assert ("tcp-server-1", "remove_jitter") in found(report)
    reset_lab(lab)


def test_an_approved_quick_fix_repairs_the_lab(lab):
    reset_lab(lab)
    inject_problem(lab, "high_latency")
    tools = NetworkDoctorTools(lab)
    finding = run_quick_diagnosis(tools)["findings"][0]
    proposal = tools.gate.propose(finding["action"], finding["node"], finding["explanation"])
    assert lab.get_node("tcp-server-1").engine.get_config()["latency_ms"] == 500   # not applied yet
    result = RecoveryFlow(tools, settle_s=0.1).approve_and_verify(proposal["id"])
    assert result["verdict"] == "improved"
    assert run_quick_diagnosis(tools)["healthy"]
    reset_lab(lab)


def test_rate_limit_is_found_even_with_background_traffic(lab):
    """Background clients compete for the same rate limit; the rule looks at the link's total."""
    from network.traffic import TrafficGenerator
    traffic = TrafficGenerator(lab)
    try:
        traffic.start_all(rate_per_s=8)
        for problem, expected in (("rate_limit", {("tcp-server-1", "remove_rate_limit")}),
                                  ("high_latency", {("tcp-server-1", "remove_latency")})):
            reset_lab(lab)
            inject_problem(lab, problem)
            time.sleep(0.5)
            report = run_quick_diagnosis(NetworkDoctorTools(lab))
            assert found(report) == expected, (problem, [c["summary"] for c in report["checks"]])
    finally:
        traffic.stop_all()
        reset_lab(lab)
