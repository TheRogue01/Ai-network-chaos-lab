"""Regression tests for the Phase 1 audit fixes (see docs/AUDIT.md).

Each test reproduces a problem found in the audit and checks that it can no longer happen.
All of them use real sockets on 127.0.0.1.
"""

import json
import socket
import threading
import time

import pytest

import chaos.proxy as proxy_module
import network.udp_client as udp_client_module
from ai.agent import NetworkDoctorAgent, _to_json
from ai.llm_client import ClaudeClient, OllamaClient, strip_thinking
from ai.recovery_flow import _explanation_request
from chaos.engine import ChaosEngine
from chaos.proxy import TCPChaosProxy, UDPChaosProxy
from history.recorder import HistoryRecorder
from monitoring import diagnostics
from network.lab import NetworkLab
from network.nodes import _tcp_peer_closed
from network.protocol import send_message, recv_frame
from network.tcp_client import TCPClient
from network.tcp_server import TCPServer
from network.udp_client import UDPClient
from network.udp_server import MAX_SEQ, MAX_SESSIONS, MISSING_LIST_LIMIT, UDPServer


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def raw_udp(port, message):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.sendto(json.dumps(message).encode(), ("127.0.0.1", port))
    s.close()


@pytest.fixture
def tcp_server():
    server = TCPServer(port=0, name="hard-tcp")
    server.start()
    yield server
    server.stop()


@pytest.fixture
def udp_server():
    server = UDPServer(port=0, name="hard-udp")
    server.start()
    yield server
    server.stop()


# =====================================================================
# Bug 1: a connection set up while the link is cut must not survive
# =====================================================================

def test_connection_registered_after_a_link_cut_is_closed(tcp_server):
    engine = ChaosEngine()
    proxy = TCPChaosProxy(engine, upstream_port=tcp_server.port, listen_port=0)
    proxy.start()
    try:
        engine.set_link(False)                       # the cut happens with no connection registered
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        client = socket.create_connection(listener.getsockname())
        accepted, addr = listener.accept()
        proxy._serve(accepted, addr)                 # the late connection reaches registration
        assert len(proxy._pairs) == 0
        client.settimeout(2)
        assert client.recv(1) == b""                 # the client sees the connection closed
        assert proxy.get_status()["stats"]["rejected_link_down"] >= 1
        client.close()
        listener.close()
    finally:
        proxy.stop()


def test_link_cut_disconnects_a_client_that_just_connected():
    lab = NetworkLab(base_port=22001)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    try:
        for _ in range(5):                           # the race happened right after connecting
            lab.start_all()
            lab.get_node("tcp-server-1").engine.set_link(False)
            assert wait_until(lambda: lab.get_node("tcp-client-1").status == "disconnected")
            lab.get_node("tcp-server-1").engine.set_link(True)
    finally:
        lab.shutdown()


# =====================================================================
# Bug 2: one TCP client used by two threads
# =====================================================================

def test_one_tcp_client_shared_by_two_threads_never_mixes_replies(tcp_server):
    client = TCPClient(port=tcp_server.port)
    assert client.connect()
    wrong = []

    def worker(tag):
        for i in range(150):
            r = client.send_text(f"{tag}-{i}")
            if not r["ok"] or r["response"]["echo"] != f"{tag}-{i}":
                wrong.append((tag, i, r))

    threads = [threading.Thread(target=worker, args=(t,)) for t in "AB"]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    client.close()
    assert wrong == []


def test_tcp_client_rejects_a_reply_with_the_wrong_sequence_number():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def bad_server():
        conn, _ = listener.accept()
        msg, _ = recv_frame(conn)
        send_message(conn, {"type": "response", "seq": msg["seq"] + 7, "echo": msg["text"]})
        time.sleep(0.3)
        conn.close()

    threading.Thread(target=bad_server, daemon=True).start()
    client = TCPClient(port=listener.getsockname()[1])
    assert client.connect()
    r = client.send_text("hello")
    assert r["ok"] is False and r["error_kind"] == "protocol_error"
    assert "does not match" in r["error"] and client.connected is False
    listener.close()


# =====================================================================
# Bug 3: status check on a socket that is closing
# =====================================================================

def test_status_check_never_raises():
    closed = socket.socket()
    closed.close()
    assert _tcp_peer_closed(closed) is True          # used to raise ValueError
    assert _tcp_peer_closed(None) is True


# =====================================================================
# Bug 4: UDP limits
# =====================================================================

def test_huge_sequence_numbers_and_totals_are_rejected(udp_server):
    raw_udp(udp_server.port, {"type": "data", "session": "evil", "seq": MAX_SEQ + 1, "sent_at": time.time()})
    raw_udp(udp_server.port, {"type": "end", "session": "evil2", "total_sent": MAX_SEQ * 50})
    raw_udp(udp_server.port, {"type": "end", "session": "evil3", "total_sent": True})
    assert wait_until(lambda: udp_server.get_status()["stats"]["datagrams_received"] == 3)
    assert udp_server.get_session_report("evil") is None
    assert udp_server.get_status()["stats"]["errors"] >= 1
    for sid in ("evil2", "evil3"):
        report = udp_server.get_session_report(sid)
        assert report is None or report["expected_source"] != "client_end_message"


def test_missing_list_is_capped_but_the_count_is_exact(udp_server):
    raw_udp(udp_server.port, {"type": "data", "session": "s", "seq": 1, "sent_at": time.time()})
    assert wait_until(lambda: udp_server.get_session_report("s") is not None)
    started = time.time()
    report = udp_server.get_session_report("s", expected_total=50_000)
    assert time.time() - started < 1.0
    assert report["missing_count"] == 49_999
    assert len(report["missing"]) == MISSING_LIST_LIMIT and report["missing_list_truncated"] is True
    assert report["loss_pct"] == pytest.approx(100.0 * 49_999 / 50_000)


def test_udp_server_keeps_a_bounded_number_of_sessions(udp_server):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for i in range(MAX_SESSIONS + 40):
        s.sendto(json.dumps({"type": "data", "session": f"s{i}", "seq": 1}).encode(), ("127.0.0.1", udp_server.port))
    s.close()
    assert wait_until(lambda: udp_server.get_status()["stats"]["datagrams_received"] == MAX_SESSIONS + 40)
    sessions = udp_server.get_status()["sessions"]
    assert len(sessions) == MAX_SESSIONS
    assert udp_server.get_session_report(f"s{MAX_SESSIONS + 39}") is not None   # newest kept
    assert udp_server.get_session_report("s0") is None                          # oldest forgotten


# =====================================================================
# UDP client: thread safety and bounded memory
# =====================================================================

def test_udp_sequence_numbers_are_unique_across_threads(udp_server):
    client = UDPClient(port=udp_server.port)
    seqs = []
    lock = threading.Lock()

    def worker():
        for _ in range(300):
            seq = client.send_next()
            with lock:
                seqs.append(seq)

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    client.close()
    assert len(seqs) == 900 and len(set(seqs)) == 900


def test_udp_client_memory_is_bounded(udp_server, monkeypatch):
    monkeypatch.setattr(udp_client_module, "RTT_WINDOW", 50)
    client = UDPClient(port=udp_server.port)
    client.send_burst(200, ack_wait_s=2.0)
    assert client.stats["acks_received"] == 200                 # totals stay exact
    assert len(client._rtts) <= 50
    assert client.get_summary()["rtt_avg_ms"] is not None
    client.close()

    monkeypatch.setattr(udp_client_module, "PENDING_TTL_S", 0.0)
    nobody = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    nobody.bind(("127.0.0.1", 0))
    lost = UDPClient(port=nobody.getsockname()[1])
    for _ in range(20):
        lost.send_next()
    lost._last_purge = 0                                         # force the next send to purge
    lost.send_next()
    assert len(lost._pending) <= 1
    lost.close()
    nobody.close()


# =====================================================================
# UDP proxy: idle mappings are closed
# =====================================================================

def test_udp_proxy_closes_idle_mappings(udp_server, monkeypatch):
    monkeypatch.setattr(proxy_module, "UDP_IDLE_TIMEOUT_S", 0.3)
    proxy = UDPChaosProxy(ChaosEngine(), upstream_port=udp_server.port, listen_port=0)
    proxy.start()
    try:
        for _ in range(4):
            c = UDPClient(port=proxy.port)
            assert c.send_burst(2, ack_wait_s=1.0)["acks_received"] == 2
            c.close()
        assert proxy.get_status()["active_mappings"] == 4
        assert wait_until(lambda: proxy.get_status()["active_mappings"] == 0, timeout=4.0)
        assert proxy.get_status()["stats"]["mappings_closed"] == 4
        assert wait_until(lambda: not any(t.is_alive() for t in proxy._return_threads), timeout=3.0)
        fresh = UDPClient(port=proxy.port)                        # the proxy still works afterwards
        assert fresh.send_burst(3, ack_wait_s=1.0)["acks_received"] == 3
        fresh.close()
    finally:
        proxy.stop()


def test_udp_proxy_caps_the_number_of_mappings(udp_server, monkeypatch):
    monkeypatch.setattr(proxy_module, "MAX_UDP_MAPPINGS", 2)
    proxy = UDPChaosProxy(ChaosEngine(), upstream_port=udp_server.port, listen_port=0)
    proxy.start()
    clients = [UDPClient(port=proxy.port) for _ in range(4)]
    try:
        for c in clients:
            c.send_burst(1, ack_wait_s=1.0)
        assert proxy.get_status()["active_mappings"] <= 2
    finally:
        for c in clients:
            c.close()
        proxy.stop()


# =====================================================================
# TCP server limits
# =====================================================================

def test_tcp_server_refuses_connections_beyond_its_limit():
    server = TCPServer(port=0, max_clients=2)
    server.start()
    try:
        a, b = TCPClient(port=server.port), TCPClient(port=server.port)
        assert a.connect() and b.connect()
        assert a.ping()["ok"] and b.ping()["ok"]
        assert wait_until(lambda: server.get_status()["active_connections"] == 2)
        c = TCPClient(port=server.port, timeout=1.0)
        c.connect()
        assert c.ping()["ok"] is False
        assert server.get_status()["stats"]["rejected_full"] == 1
        a.close()
        assert wait_until(lambda: server.get_status()["active_connections"] == 1)
        d = TCPClient(port=server.port)
        assert d.connect() and d.ping()["ok"]                    # room again once one leaves
        for x in (b, c, d):
            x.close()
    finally:
        server.stop()


def test_connection_arriving_during_stop_is_closed(tcp_server):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    client = socket.create_connection(listener.getsockname())
    accepted, addr = listener.accept()
    tcp_server.stop()
    tcp_server._handle_client(accepted, addr)
    assert tcp_server.get_status()["active_connections"] == 0
    client.settimeout(2)
    assert client.recv(1) == b""
    client.close()
    listener.close()


# =====================================================================
# Chaos engine history is bounded
# =====================================================================

def test_chaos_engine_history_is_bounded():
    engine = ChaosEngine()
    for i in range(700):
        engine.set_latency(i % 10)
    assert len(engine.history) == 500
    assert [h["action"] for h in engine.history][-1] == "set_latency"


# =====================================================================
# History recorder: one bad record does not block the rest
# =====================================================================

class _Store:
    def __init__(self):
        self.saved = []

    def save_experiment(self, r):
        if r["id"] == "bad":
            raise RuntimeError("disk full")
        self.saved.append(r["id"])

    def save_metric_samples(self, s):
        return len(s)

    def save_events(self, e):
        return 0

    def save_investigation(self, d, sid):
        pass

    def save_recovery_action(self, r):
        pass

    def prune(self, days):
        pass


def test_one_failing_record_does_not_block_the_others():
    store = _Store()
    runner = type("R", (), {"history": [{"id": "bad"}, {"id": "good1"}, {"id": "good2"}]})()
    collector = type("C", (), {"store": type("S", (), {"servers": lambda self: []})(),
                               "get_events": lambda self, limit=200: []})()
    gate = type("G", (), {"all": lambda self: []})()
    flow = type("F", (), {"result_for_proposal": lambda self, pid: None})()
    recorder = HistoryRecorder(store, collector, runner, flow, gate)
    added = recorder.sync()
    assert store.saved == ["good1", "good2"] and added["experiments"] == 2
    assert recorder.failed_saves == 1 and "disk full" in recorder.last_error[1]
    recorder.sync()                                             # the bad one is retried, the good ones are not repeated
    assert store.saved == ["good1", "good2"] and recorder.failed_saves == 2


# =====================================================================
# Free local AI: context-size safety
# =====================================================================

def test_local_model_gets_smaller_results_and_fewer_tool_calls():
    local = NetworkDoctorAgent(OllamaClient(http=object()), tools=None)
    cloud = NetworkDoctorAgent(ClaudeClient(client=object()), tools=None)
    assert local.max_result_chars == 3500 and local.max_tool_calls == 10
    assert cloud.max_result_chars == 12000 and cloud.max_tool_calls == 12
    assert NetworkDoctorAgent(OllamaClient(http=object()), tools=None, max_tool_calls=6).max_tool_calls == 6


def test_long_results_are_shortened_to_fit():
    big = {"data": "x" * 20000}
    text = _to_json(big, 3500)
    assert len(text) <= 3500
    data = json.loads(text)
    assert data["truncated"] is True and "context window" in data["note"]
    assert json.loads(_to_json({"a": 1}, 3500)) == {"a": 1}


def test_thinking_text_is_removed():
    assert strip_thinking("<think>secret reasoning</think>\n## Result\nok") == "## Result\nok"
    assert strip_thinking("<THINK>unfinished thought") == ""
    assert strip_thinking("plain answer") == "plain answer"


def test_recovery_explanation_respects_the_size_limit():
    big = {"latency": {"evidence_id": "E5", "tool": "measure_latency", "result": {"x": "y" * 9000}}}
    result = {"proposal": {"id": "rec-1", "action": "remove_latency", "server": "s", "status": "executed",
                           "result": {"changed": True}},
              "verdict": "improved", "explanation": "ok", "before": big, "after": big}
    small = _explanation_request([result], entry_limit=1000)
    large = _explanation_request([result], entry_limit=2500)
    assert len(small) < len(large) < 9000


# =====================================================================
# New features (requirement gaps G1 to G4)
# =====================================================================

@pytest.fixture
def lab():
    lab = NetworkLab(base_port=22101)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    lab.start_all()
    yield lab
    lab.shutdown()


def test_tcp_delivery_measurement(lab):
    r = diagnostics.measure_tcp_delivery(lab.get_node("tcp-server-1"), count=40)
    assert r["sent"] == 40 and r["delivered"] == 40 and r["loss_pct"] == 0.0
    assert "not measured" in r["basis"]
    lab.stop_node("tcp-server-1")
    down = diagnostics.measure_tcp_delivery(lab.get_node("tcp-server-1"), count=5, timeout_s=1.0)
    assert down["delivered"] == 0 and down["errors"]
    with pytest.raises(ValueError):
        diagnostics.measure_tcp_delivery(lab.get_node("udp-server-1"))


def test_concurrent_clients_share_a_rate_limit(lab):
    node = lab.get_node("tcp-server-1")
    free = diagnostics.measure_concurrent_throughput(node, clients=3, duration_s=0.6)
    assert free["ok"] and len(free["per_client_msgs_per_s"]) == 3
    node.engine.set_rate_limit(6)
    limited = diagnostics.measure_concurrent_throughput(node, clients=3, duration_s=1.5)
    assert limited["total_msgs_per_s"] < 0.1 * free["total_msgs_per_s"]
    assert limited["total_msgs_per_s"] <= 12
    assert limited["avg_per_client_msgs_per_s"] < limited["total_msgs_per_s"]


def test_experiment_1_includes_a_tcp_comparison(lab):
    from experiments.runner import ExperimentRunner
    r = ExperimentRunner(lab).run("udp_loss", {"count": 40}, seed=4)
    assert r["problem"]["udp_loss"]["missing_count"] > 0
    assert r["problem"]["tcp_delivery"]["delivered"] == 40
    labels = [row["label"] for row in r["comparison"]]
    assert "TCP comparison: messages delivered" in labels
    no_tcp = ExperimentRunner(lab).run("udp_loss", {"count": 20, "compare_tcp": 0})
    assert "tcp_delivery" not in no_tcp["problem"]


def test_experiment_4_includes_several_clients(lab):
    from experiments.runner import ExperimentRunner
    r = ExperimentRunner(lab).run("rate_limit", {"rate": 5, "duration": 1.0, "clients": 3})
    base, prob = r["baseline"]["concurrent"], r["problem"]["concurrent"]
    assert base["clients"] == 3 and prob["clients"] == 3
    assert prob["total_msgs_per_s"] < 0.1 * base["total_msgs_per_s"]
    assert prob["rtt_avg_ms"] > base["rtt_avg_ms"]
    assert r["effect_observed"] is True


def test_send_message_over_tcp_and_udp(lab):
    tcp = lab.send_message("tcp-client-1", "hello lab", count=3)
    assert tcp["ok"] and tcp["replies"] == 3 and tcp["echo"] == "hello lab"
    udp = lab.send_message("udp-client-1", "hello udp", count=5)
    assert udp["ok"] and udp["sent"] == 5 and udp["acked"] == 5
    assert udp["sequence_numbers"] == sorted(udp["sequence_numbers"])
    lab.get_node("udp-server-1").engine.set_udp_drop(100)
    dropped = lab.send_message("udp-client-1", "into the void", count=3)
    assert dropped["sent"] == 3 and dropped["acked"] == 0 and dropped["ok"] is False


def test_send_message_validation(lab):
    with pytest.raises(ValueError):
        lab.send_message("tcp-client-1", "   ")
    with pytest.raises(ValueError):
        lab.send_message("tcp-client-1", "x" * 1001)
    with pytest.raises(ValueError):
        lab.send_message("tcp-client-1", "hi", count=0)
    with pytest.raises(ValueError):
        lab.send_message("tcp-server-1", "hi")
    with pytest.raises(KeyError):
        lab.send_message("nobody", "hi")
    lab.stop_node("tcp-client-1")
    assert lab.send_message("tcp-client-1", "hi")["error"] == "client is not started"
