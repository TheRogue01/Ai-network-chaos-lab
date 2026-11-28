import time

import pytest

from network.lab import NetworkLab
from network.traffic import TrafficGenerator


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def lab():
    lab = NetworkLab(base_port=19801)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    lab.start_all()
    yield lab
    lab.shutdown()


@pytest.fixture
def gen(lab):
    g = TrafficGenerator(lab)
    yield g
    g.stop_all()


def test_tcp_traffic_runs_and_counts(gen):
    gen.start("tcp-client-1", rate_per_s=40, payload_size=32)
    assert wait_until(lambda: gen.status()["tcp-client-1"]["ok"] >= 10)
    assert gen.is_running("tcp-client-1")
    assert gen.status()["tcp-client-1"]["failed"] == 0


def test_udp_traffic_reaches_the_server(lab, gen):
    gen.start("udp-client-1", rate_per_s=50, payload_size=32)
    assert wait_until(lambda: gen.status()["udp-client-1"]["ok"] >= 10)
    session = lab.get_node("udp-client-1").client.session_id
    server = lab.get_node("udp-server-1").server
    assert wait_until(lambda: (server.get_session_report(session) or {}).get("received_unique", 0) > 0)


def test_rate_is_roughly_respected(gen):
    gen.start("tcp-client-1", rate_per_s=20, payload_size=16)
    time.sleep(1.0)
    gen.stop("tcp-client-1")
    assert 8 <= gen.status()["tcp-client-1"]["sent"] <= 30


def test_stop_halts_the_traffic(gen):
    gen.start("tcp-client-1", rate_per_s=40)
    assert wait_until(lambda: gen.status()["tcp-client-1"]["sent"] >= 3)
    gen.stop("tcp-client-1")
    assert gen.is_running("tcp-client-1") is False
    count = gen.status()["tcp-client-1"]["sent"]
    time.sleep(0.3)
    assert gen.status()["tcp-client-1"]["sent"] == count


def test_validation(gen):
    with pytest.raises(ValueError):
        gen.start("tcp-client-1", rate_per_s=0)
    with pytest.raises(ValueError):
        gen.start("tcp-client-1", rate_per_s=10, payload_size=0)
    with pytest.raises(KeyError):
        gen.start("nobody")
    with pytest.raises(ValueError):
        gen.start("tcp-server-1")                      # a server, not a client


def test_tcp_job_reconnects_after_server_restart(lab, gen):
    node = lab.get_node("tcp-client-1")
    gen.start("tcp-client-1", rate_per_s=20)
    assert wait_until(lambda: gen.status()["tcp-client-1"]["ok"] >= 3)
    lab.stop_node("tcp-server-1")
    assert wait_until(lambda: node.status == "disconnected")
    lab.start_node("tcp-server-1")
    before = gen.status()["tcp-client-1"]["ok"]
    assert wait_until(lambda: gen.status()["tcp-client-1"]["ok"] > before + 3, timeout=8)


def test_start_all_and_stop_all(gen):
    gen.start_all(rate_per_s=10)
    status = gen.status()
    assert set(status) == {"tcp-client-1", "udp-client-1"}
    assert all(s["running"] for s in status.values())
    gen.stop_all()
    assert not any(s["running"] for s in gen.status().values())
