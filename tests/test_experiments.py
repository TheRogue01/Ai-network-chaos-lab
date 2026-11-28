import json
import threading
import time

import pytest

from experiments.runner import ExperimentError, ExperimentRunner
from experiments.scenarios import SCENARIOS, Metric, Scenario, build_comparison
from monitoring.metrics import MetricsCollector
from network.lab import NetworkLab


@pytest.fixture
def lab():
    lab = NetworkLab(base_port=19901)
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


def test_registry_and_unknown_scenario(runner):
    assert set(SCENARIOS) == {"udp_loss", "high_latency", "server_failure", "rate_limit", "known_problem"}
    for s in SCENARIOS.values():
        assert s.protocol in ("tcp", "udp")
        assert s.metrics
        for p in s.params:
            assert p.minimum <= p.default <= p.maximum
    with pytest.raises(ExperimentError):
        runner.run("does_not_exist")


def test_parameter_validation(runner):
    with pytest.raises(ValueError):
        runner.run("udp_loss", {"drop_pct": 500})
    with pytest.raises(ValueError):
        runner.run("udp_loss", {"nonsense": 1})
    with pytest.raises(ValueError):
        runner.run("udp_loss", {"count": "abc"})


def test_udp_loss_scenario_end_to_end(lab, runner):
    r = runner.run("udp_loss", {"count": 60, "drop_pct": 30}, seed=5)
    problem = r["problem"]["udp_loss"]
    assert r["baseline"]["udp_loss"]["loss_pct"] == 0.0
    assert problem["missing_count"] > 0
    assert problem["missing_count"] == problem["drops_during_test"]["total"]
    assert r["effect_observed"] is True
    assert r["recovery_verified"] is True
    assert r["recovery"]["udp_loss"]["loss_pct"] == 0.0
    assert r["problem_left_active"] is False
    assert lab.get_node("udp-server-1").engine.is_clean()


def test_same_seed_gives_identical_simulated_loss(runner):
    first = runner.run("udp_loss", {"count": 60, "drop_pct": 30}, seed=11)
    second = runner.run("udp_loss", {"count": 60, "drop_pct": 30}, seed=11)
    assert (first["problem"]["udp_loss"]["missing_count"]
            == second["problem"]["udp_loss"]["missing_count"])


def test_high_latency_scenario(lab, runner):
    r = runner.run("high_latency", {"latency_ms": 300, "samples": 4})
    base = r["baseline"]["latency"]["rtt_avg_ms"]
    prob = r["problem"]["latency"]["rtt_avg_ms"]
    assert prob >= base + 240
    assert r["effect_observed"] is True
    assert r["recovery_verified"] is True
    assert lab.get_node("tcp-server-1").engine.is_clean()


def test_server_failure_scenario(lab, runner):
    r = runner.run("server_failure", {"samples": 3})
    assert r["problem"]["latency"]["successful"] == 0
    assert r["problem"]["connection"]["via_link"]["reachable"] is False
    assert r["problem"]["connection"]["direct"]["reachable"] is False
    assert r["effect_observed"] is True
    assert r["recovery_verified"] is True
    assert lab.get_node("tcp-server-1").status == "online"
    assert lab.get_node("tcp-client-1").status == "connected"


def test_rate_limit_scenario(lab, runner):
    r = runner.run("rate_limit", {"rate": 8, "duration": 1.0})
    base = r["baseline"]["throughput"]["msgs_per_s"]
    prob = r["problem"]["throughput"]["msgs_per_s"]
    after = r["recovery"]["throughput"]["msgs_per_s"]
    assert prob < 0.5 * base
    assert r["effect_observed"] is True
    assert after > 3 * prob
    assert lab.get_node("tcp-server-1").engine.is_clean()


def test_known_problem_is_left_active_and_can_be_remeasured(lab, runner):
    r = runner.run("known_problem", {"count": 50, "samples": 4}, seed=3)
    assert r["problem_left_active"] is True
    assert r["recovery"] is None and r["recovery_verified"] is None
    cfg = lab.get_node("udp-server-1").engine.get_config()
    assert cfg["latency_ms"] > 0 and cfg["udp_drop_pct"] > 0

    lab.get_node("udp-server-1").engine.clear_all()
    now = runner.measure_now("known_problem", {"count": 40, "samples": 3})
    assert now["udp_loss"]["loss_pct"] == 0.0
    assert now["latency"]["successful"] == 3


def test_build_comparison_rows():
    scenario = Scenario(
        id="x", name="x", description="", expectation="", protocol="udp", params=(),
        metrics=(Metric("Message loss", "udp_loss", "loss_pct", "%"),
                 Metric("Drops", "udp_loss", "drops_during_test.total")),
        apply=None, recover=None, measure=None, effect=None, verify=None)
    base = {"udp_loss": {"loss_pct": 0.0, "drops_during_test": {"total": 0}}}
    prob = {"udp_loss": {"loss_pct": 30.0, "drops_during_test": {"total": 30}}}
    rec = {"udp_loss": {"loss_pct": 0.0, "drops_during_test": {"total": 0}}}
    rows = build_comparison(scenario, base, prob, rec)
    assert rows[0]["label"] == "Message loss" and rows[0]["unit"] == "%"
    assert rows[0]["baseline"] == 0.0 and rows[0]["problem"] == 30.0 and rows[0]["recovery"] == 0.0
    assert rows[0]["change"] == 30.0 and rows[0]["change_pct"] is None      # baseline is 0
    assert rows[1]["problem"] == 30


def test_offline_server_is_started_for_the_experiment(lab, runner):
    lab.stop_node("udp-server-1")
    r = runner.run("udp_loss", {"count": 30, "drop_pct": 20})
    assert lab.get_node("udp-server-1").status == "online"
    assert any("was offline" in step["message"] for step in r["timeline"])


def test_second_experiment_is_rejected_while_one_runs(runner):
    runner._lock.acquire()
    try:
        with pytest.raises(ExperimentError, match="already running"):
            runner.run("udp_loss", {"count": 20})
    finally:
        runner._lock.release()


def test_result_is_json_serializable(runner):
    r = runner.run("udp_loss", {"count": 30, "drop_pct": 20})
    data = json.loads(json.dumps(r))
    assert data["scenario_id"] == "udp_loss"
    assert "sequence-number" in data["basis"]
    assert data["timeline"] and data["comparison"]


def test_probe_interval_is_restored_after_the_run(lab):
    collector = MetricsCollector(lab, interval_s=0.5, probe_interval_s=0.5)
    try:
        runner = ExperimentRunner(lab, collector)
        runner.run("udp_loss", {"count": 20, "drop_pct": 20})
        assert collector.probe_interval_s == 0.5
    finally:
        collector.stop()


def test_history_is_recorded(runner):
    assert runner.history == []
    r = runner.run("udp_loss", {"count": 20, "drop_pct": 20})
    assert len(runner.history) == 1
    assert runner.history[0]["id"] == r["id"]
