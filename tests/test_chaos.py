import time
from types import SimpleNamespace

import pytest

from chaos.engine import DEFAULTS, ChaosEngine
from chaos.proxy import TCPChaosProxy, UDPChaosProxy
from network.tcp_client import TCPClient
from network.tcp_server import TCPServer
from network.udp_client import UDPClient
from network.udp_server import UDPServer


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


# =====================================================================
# Engine unit tests (no sockets)
# =====================================================================

def test_defaults_are_clean():
    eng = ChaosEngine()
    assert eng.is_clean()
    assert eng.get_config() == DEFAULTS


def test_validation_rejects_bad_values():
    eng = ChaosEngine()
    for call in (
        lambda: eng.set_latency(-1),
        lambda: eng.set_latency(20_000),
        lambda: eng.set_latency("abc"),
        lambda: eng.set_jitter(-5),
        lambda: eng.set_udp_drop(101),
        lambda: eng.set_udp_drop(-1),
        lambda: eng.set_rate_limit(-3),
    ):
        with pytest.raises(ValueError):
            call()
    assert eng.is_clean()


def test_rate_limit_zero_or_none_disables():
    eng = ChaosEngine()
    eng.set_rate_limit(10)
    assert eng.get_config()["rate_limit_msgs_per_s"] == 10
    eng.set_rate_limit(0)
    assert eng.get_config()["rate_limit_msgs_per_s"] is None


def test_forward_delay_without_jitter():
    eng = ChaosEngine()
    eng.set_latency(100)
    assert eng.forward_delay_s() == pytest.approx(0.1)


def test_forward_delay_with_jitter_stays_in_range():
    eng = ChaosEngine(seed=1)
    eng.set_latency(100)
    eng.set_jitter(50)
    delays = [eng.forward_delay_s() for _ in range(200)]
    assert all(0.1 <= d <= 0.15 for d in delays)
    assert max(delays) > min(delays)


def test_udp_drop_all_none_and_link_down():
    eng = ChaosEngine(seed=1)
    assert eng.udp_decision() is None
    eng.set_udp_drop(100)
    assert all(eng.udp_decision() == "random" for _ in range(50))
    eng.clear_all()
    eng.set_link(False)
    assert eng.udp_decision() == "link_down"


def test_seeded_decisions_are_repeatable():
    a, b = ChaosEngine(seed=5), ChaosEngine(seed=5)
    a.set_udp_drop(30)
    b.set_udp_drop(30)
    assert [a.udp_decision() for _ in range(60)] == [b.udp_decision() for _ in range(60)]


def test_drop_rate_is_roughly_the_configured_percentage():
    eng = ChaosEngine(seed=1)
    eng.set_udp_drop(30)
    drops = sum(1 for _ in range(2000) if eng.udp_decision() is not None)
    assert 540 <= drops <= 660            # 30% of 2000 = 600, about 3 standard deviations wide
    assert eng.get_stats()["udp_dropped_random"] == drops


def test_rate_limit_policing_for_udp():
    eng = ChaosEngine()
    eng.set_rate_limit(10)                # burst capacity is 1 token
    assert eng.udp_decision() is None
    assert eng.udp_decision() == "rate_limit"
    time.sleep(0.15)                      # one token refills after 0.1 s
    assert eng.udp_decision() is None
    assert eng.get_stats()["udp_dropped_rate_limit"] == 1


def test_listener_is_notified():
    eng = ChaosEngine()
    seen = []
    eng.subscribe(seen.append)
    eng.set_latency(50)
    assert seen[-1]["latency_ms"] == 50


def test_clear_all_resets_everything():
    eng = ChaosEngine()
    eng.set_latency(200)
    eng.set_jitter(20)
    eng.set_udp_drop(40)
    eng.set_rate_limit(5)
    eng.set_link(False)
    assert not eng.is_clean()
    eng.clear_all()
    assert eng.is_clean()
    assert all(eng.udp_decision() is None for _ in range(20))


def test_history_and_events_are_recorded():
    eng = ChaosEngine()
    eng.set_latency(10)
    eng.set_udp_drop(5)
    assert [h["action"] for h in eng.history] == ["set_latency", "set_udp_drop"]
    assert len(eng.events) == 2


# =====================================================================
# Integration tests with real sockets
# =====================================================================

class Lab:
    def __init__(self):
        self.engine = ChaosEngine(seed=123)
        self.tcp_server = TCPServer(port=0, name="t-tcp")
        self.udp_server = UDPServer(port=0, name="t-udp")
        self.tcp_server.start()
        self.udp_server.start()
        self.tcp_proxy = TCPChaosProxy(self.engine, upstream_port=self.tcp_server.port, listen_port=0)
        self.udp_proxy = UDPChaosProxy(self.engine, upstream_port=self.udp_server.port, listen_port=0)
        self.tcp_proxy.start()
        self.udp_proxy.start()
        self._clients = []

    def tcp_client(self, **kw):
        c = TCPClient(port=self.tcp_proxy.port, **kw)
        self._clients.append(c)
        return c

    def udp_client(self, **kw):
        c = UDPClient(port=self.udp_proxy.port, **kw)
        self._clients.append(c)
        return c

    def received(self, session):
        r = self.udp_server.get_session_report(session)
        return r["received_unique"] if r else 0

    def evaluated(self):
        return self.engine.get_stats()["udp_evaluated"]

    def close(self):
        for c in self._clients:
            c.close()
        self.udp_proxy.stop()
        self.tcp_proxy.stop()
        self.tcp_server.stop()
        self.udp_server.stop()


@pytest.fixture
def lab():
    lab = Lab()
    yield lab
    lab.close()


# ---------- TCP through the proxy ----------

def test_tcp_passthrough_without_chaos(lab):
    c = lab.tcp_client()
    assert c.connect()
    r = c.send_text("hello")
    assert r["ok"] and r["response"]["echo"] == "hello"


def test_tcp_latency_increases_rtt(lab):
    c = lab.tcp_client()
    c.connect()
    baseline = c.send_text("a")["rtt_ms"]
    lab.engine.set_latency(200)
    delayed = c.send_text("b")["rtt_ms"]
    assert baseline < 150
    assert delayed >= 180


def test_tcp_jitter_spreads_rtt(lab):
    lab.engine.set_jitter(200)
    c = lab.tcp_client()
    c.connect()
    rtts = [c.send_text("x")["rtt_ms"] for _ in range(8)]
    assert max(rtts) - min(rtts) > 20


def test_tcp_rate_limit_slows_throughput(lab):
    lab.engine.set_rate_limit(10)          # one message per 0.1 s after the first
    c = lab.tcp_client()
    c.connect()
    t0 = time.perf_counter()
    results = [c.send_text("x") for _ in range(6)]
    elapsed = time.perf_counter() - t0
    assert all(r["ok"] for r in results)
    assert elapsed >= 0.4


def test_tcp_link_down_cuts_connection_and_blocks_new_ones(lab):
    c = lab.tcp_client()
    assert c.connect() and c.send_text("a")["ok"]
    lab.engine.set_link(False)
    assert c.send_text("b")["ok"] is False
    c2 = lab.tcp_client()
    c2.connect()
    assert c2.send_text("c")["ok"] is False
    lab.engine.set_link(True)
    c3 = lab.tcp_client()
    assert c3.connect()
    assert c3.send_text("d")["ok"]


def test_tcp_server_down_is_seen_through_proxy(lab):
    lab.tcp_server.stop()
    c = lab.tcp_client()
    c.connect()
    assert c.send_text("anyone there?")["ok"] is False
    assert wait_until(lambda: lab.tcp_proxy.get_status()["stats"]["upstream_failures"] >= 1)


# ---------- UDP through the proxy ----------

def test_udp_passthrough_without_chaos(lab):
    c = lab.udp_client()
    summary = c.send_burst(20, interval_s=0.001)
    assert summary["acks_received"] == 20
    assert wait_until(lambda: lab.received(c.session_id) == 20)
    assert lab.engine.get_stats()["udp_dropped_total"] == 0


def test_udp_30_percent_drop_matches_engine_counters(lab):
    lab.engine.set_udp_drop(30)
    c = lab.udp_client()
    for seq in range(1, 101):
        c.send_datagram(seq)
        time.sleep(0.0005)
    assert wait_until(lambda: lab.evaluated() == 100)
    dropped = lab.engine.get_stats()["udp_dropped_total"]
    assert 10 <= dropped <= 50
    assert wait_until(lambda: lab.received(c.session_id) == 100 - dropped)
    report = lab.udp_server.get_session_report(c.session_id, expected_total=100)
    assert report["missing_count"] == dropped
    assert report["loss_pct"] == pytest.approx(float(dropped))


def test_udp_100_percent_drop_delivers_nothing(lab):
    lab.engine.set_udp_drop(100)
    c = lab.udp_client()
    for seq in range(1, 21):
        c.send_datagram(seq)
    assert wait_until(lambda: lab.evaluated() == 20)
    time.sleep(0.2)
    assert lab.udp_server.get_session_report(c.session_id) is None
    assert lab.engine.get_stats()["udp_dropped_random"] == 20


def test_udp_latency_increases_rtt(lab):
    lab.engine.set_latency(150)
    c = lab.udp_client()
    summary = c.send_burst(5, ack_wait_s=2.0)
    assert summary["acks_received"] == 5
    assert summary["rtt_min_ms"] >= 140


def test_udp_rate_limit_drops_excess(lab):
    lab.engine.set_rate_limit(20)
    c = lab.udp_client()
    for seq in range(1, 61):
        c.send_datagram(seq)              # sent as fast as possible
    assert wait_until(lambda: lab.evaluated() == 60)
    dropped = lab.engine.get_stats()["udp_dropped_rate_limit"]
    assert dropped > 0
    assert wait_until(lambda: lab.received(c.session_id) == 60 - dropped)


def test_udp_link_down_drops_everything(lab):
    lab.engine.set_link(False)
    c = lab.udp_client()
    for seq in range(1, 11):
        c.send_datagram(seq)
    assert wait_until(lambda: lab.evaluated() == 10)
    time.sleep(0.2)
    assert lab.engine.get_stats()["udp_dropped_link_down"] == 10
    assert lab.udp_server.get_session_report(c.session_id) is None
