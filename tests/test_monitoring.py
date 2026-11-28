import time

import pytest

from monitoring import diagnostics
from monitoring.metrics import MetricsCollector, MetricsStore
from monitoring.stats import counter_delta, summarize
from network.lab import NetworkLab


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def sample_until(collector, server, predicate, timeout=6.0):
    """Keep sampling until the latest sample for `server` satisfies `predicate`."""
    end = time.time() + timeout
    while time.time() < end:
        collector.sample_once()
        sample = collector.store.latest(server)
        if sample is not None and predicate(sample):
            return sample
        time.sleep(0.2)
    return None


@pytest.fixture
def lab():
    lab = NetworkLab(seed=7, base_port=19601)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    lab.start_all()
    yield lab
    lab.shutdown()


@pytest.fixture
def collector(lab):
    c = MetricsCollector(lab, interval_s=0.2, probe_interval_s=None)    # no probes
    yield c
    c.stop()


@pytest.fixture
def probing(lab):
    c = MetricsCollector(lab, interval_s=0.2, probe_interval_s=0.1, probe_timeout_s=1.0)
    yield c
    c.stop()


# ---------- pure helpers ----------

def test_summarize():
    s = summarize([1, 2, 3, 4, 5])
    assert s["count"] == 5 and s["avg"] == 3 and s["min"] == 1 and s["max"] == 5
    assert s["jitter"] == pytest.approx(1.0)
    assert s["p95"] == 5
    assert summarize([None])["avg"] is None


def test_counter_delta_handles_resets():
    assert counter_delta(10, 4) == 6
    assert counter_delta(3, 10) == 3          # counter was reset
    assert counter_delta(5, None) is None


def test_store_keeps_a_ring_buffer():
    store = MetricsStore(history=3)
    for t in range(1, 6):
        store.append("s", {"t": float(t), "value": t})
    assert [x["t"] for x in store.get_series("s")] == [3.0, 4.0, 5.0]
    assert [x["t"] for x in store.get_series("s", limit=2)] == [4.0, 5.0]
    assert store.latest("s")["t"] == 5.0
    assert store.servers() == ["s"]
    df = store.to_dataframe("s")
    assert "time" in df.columns and len(df) == 3


# ---------- collector ----------

def test_sample_reports_online_servers(collector):
    collector.sample_once()
    for name in ("tcp-server-1", "udp-server-1"):
        s = collector.store.latest(name)
        assert s["status"] == "online"
        assert s["health"] == "online"          # probes are disabled in this fixture
        assert s["bytes_per_s"] is None         # no previous sample yet, so no rate
    assert len(collector.store.get_global()) == 1


def test_throughput_reflects_real_traffic(lab, collector):
    collector.sample_once()
    client = lab.get_node("tcp-client-1").client
    for _ in range(20):
        assert client.send_text("hello metrics")["ok"]
    time.sleep(0.1)
    collector.sample_once()
    s = collector.store.latest("tcp-server-1")
    assert s["bytes_per_s"] > 0
    assert s["delivered_msgs_per_s"] > 0
    assert s["connections"] == 1


def test_probes_measure_rtt_for_tcp_and_udp(probing):
    for name in ("tcp-server-1", "udp-server-1"):
        s = sample_until(probing, name, lambda s: s["probe_ok"] is True and s["probe_rtt_ms"] > 0)
        assert s is not None, f"no successful probe for {name}"


def test_latency_chaos_is_visible_in_probe_rtt(lab, probing):
    lab.get_node("tcp-server-1").engine.set_latency(200)
    s = sample_until(probing, "tcp-server-1",
                     lambda s: s["probe_ok"] is True and s["probe_rtt_ms"] >= 150)
    assert s is not None
    assert s["link_state"] == "degraded"
    assert s["cfg_latency_ms"] == 200


def test_stopped_server_is_reported_offline(lab, collector):
    lab.stop_node("tcp-server-1")
    s = sample_until(collector, "tcp-server-1", lambda s: s["status"] == "offline")
    assert s is not None and s["health"] == "offline"


def test_link_down_makes_server_unreachable_then_recovers(lab, probing):
    engine = lab.get_node("tcp-server-1").engine
    assert sample_until(probing, "tcp-server-1", lambda s: s["probe_ok"] is True) is not None
    engine.set_link(False)
    s = sample_until(probing, "tcp-server-1", lambda s: s["health"] == "unreachable")
    assert s is not None and s["status"] == "online"
    engine.set_link(True)
    assert sample_until(probing, "tcp-server-1", lambda s: s["probe_ok"] is True) is not None


def test_udp_interval_loss_comes_from_proxy_counters(lab, collector):
    lab.get_node("udp-server-1").engine.set_udp_drop(100)
    collector.sample_once()                                 # baseline
    client = lab.get_node("udp-client-1").client
    for _ in range(20):
        client.send_next()
    time.sleep(0.2)
    collector.sample_once()
    s = collector.store.latest("udp-server-1")
    assert s["udp_loss_pct"] == pytest.approx(100.0)
    assert s["offered_msgs_per_s"] > 0
    assert s["delivered_msgs_per_s"] == 0


def test_events_are_collected_from_components(lab, collector):
    lab.get_node("tcp-server-1").engine.set_latency(50)
    lab.stop_node("udp-server-1")
    events = collector.get_events(limit=50)
    messages = [e["message"] for e in events]
    assert any("latency set to 50" in m for m in messages)
    assert any("UDP server stopped" in m for m in messages)
    assert events == sorted(events, key=lambda e: e["time"], reverse=True)


def test_collector_thread_samples_and_stops(lab):
    c = MetricsCollector(lab, interval_s=0.2, probe_interval_s=None)
    c.start()
    assert wait_until(lambda: len(c.store.get_series("tcp-server-1")) >= 3, timeout=4)
    c.stop()
    count = len(c.store.get_series("tcp-server-1"))
    time.sleep(0.5)
    assert len(c.store.get_series("tcp-server-1")) == count


# ---------- diagnostics ----------

def test_measure_latency_tcp(lab):
    node = lab.get_node("tcp-server-1")
    r = diagnostics.measure_latency(node, samples=5)
    assert r["successful"] == 5 and r["failure_pct"] == 0.0 and r["rtt_avg_ms"] > 0
    node.engine.set_latency(100)
    r2 = diagnostics.measure_latency(node, samples=3)
    assert r2["rtt_min_ms"] >= 90


def test_measure_latency_server_offline(lab):
    node = lab.get_node("tcp-server-1")
    lab.stop_node("tcp-server-1")
    r = diagnostics.measure_latency(node, samples=3, timeout_s=1.0)
    assert r["successful"] == 0 and r["failure_pct"] == 100.0
    assert r["errors"]


def test_measure_latency_udp(lab):
    r = diagnostics.measure_latency(lab.get_node("udp-server-1"), samples=5)
    assert r["successful"] == 5 and r["rtt_avg_ms"] > 0


def test_measure_udp_loss_matches_proxy_drops(lab):
    node = lab.get_node("udp-server-1")
    node.engine.set_udp_drop(30)
    r = diagnostics.measure_udp_loss(node, count=100, interval_s=0.001)
    assert r["sent"] == 100
    assert r["received_by_server"] + r["missing_count"] == 100
    assert r["missing_count"] == r["drops_during_test"]["total"]
    assert 5 <= r["missing_count"] <= 60
    node.engine.clear_all()
    clean = diagnostics.measure_udp_loss(node, count=50, interval_s=0.001)
    assert clean["missing_count"] == 0 and clean["loss_pct"] == 0.0


def test_udp_loss_with_stopped_server_has_no_deliberate_drops(lab):
    node = lab.get_node("udp-server-1")
    lab.stop_node("udp-server-1")
    r = diagnostics.measure_udp_loss(node, count=20, interval_s=0.001)
    assert r["received_by_server"] == 0 and r["loss_pct"] == 100.0
    assert r["drops_during_test"]["total"] == 0          # the loss is NOT from chaos
    assert r["server_status"] == "offline"


def test_measure_throughput_tcp_and_udp(lab):
    t = diagnostics.measure_throughput(lab.get_node("tcp-server-1"), duration_s=0.5)
    assert t["ok"] and t["msgs_per_s"] > 0 and t["bytes_per_s"] > 0
    u = diagnostics.measure_throughput(lab.get_node("udp-server-1"), duration_s=0.5, max_messages=300)
    assert u["sent"] > 0 and u["received_by_server"] > 0 and u["delivered_msgs_per_s"] > 0


def test_rate_limit_lowers_tcp_throughput(lab):
    node = lab.get_node("tcp-server-1")
    free = diagnostics.measure_throughput(node, duration_s=0.6)
    node.engine.set_rate_limit(10)
    limited = diagnostics.measure_throughput(node, duration_s=0.6)
    assert limited["msgs_per_s"] < free["msgs_per_s"]
    assert limited["msgs_per_s"] <= 20


def test_connection_test_separates_link_from_server_tcp(lab):
    node = lab.get_node("tcp-server-1")
    ok = diagnostics.test_server_connection(node)
    assert ok["via_link"]["reachable"] and ok["direct"]["reachable"]

    node.engine.set_link(False)
    cut = diagnostics.test_server_connection(node)
    assert cut["via_link"]["reachable"] is False
    assert cut["direct"]["reachable"] is True            # the server itself is fine
    node.engine.set_link(True)

    lab.stop_node("tcp-server-1")
    down = diagnostics.test_server_connection(node)
    assert down["via_link"]["reachable"] is False
    assert down["direct"]["reachable"] is False
    assert down["server_process_running"] is False


def test_connection_test_separates_link_from_server_udp(lab):
    node = lab.get_node("udp-server-1")
    node.engine.set_link(False)
    r = diagnostics.test_server_connection(node, timeout_s=1.0)
    assert r["via_link"]["reachable"] is False
    assert r["direct"]["reachable"] is True
