import json
import socket
import time

import pytest

from network.udp_client import UDPClient
from network.udp_server import (
    EXPECTED_FROM_CALLER,
    EXPECTED_FROM_END_MESSAGE,
    EXPECTED_FROM_HIGHEST,
    UDPServer,
)


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def server():
    s = UDPServer(port=0, name="test-udp")
    s.start()
    yield s
    s.stop()


@pytest.fixture
def make_client():
    clients = []

    def factory(port, **kwargs):
        c = UDPClient(port=port, **kwargs)
        clients.append(c)
        return c

    yield factory
    for c in clients:
        c.close()


def raw_send(port, message):
    """Send one datagram using a plain socket (bypasses UDPClient)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    data = message if isinstance(message, bytes) else json.dumps(message).encode()
    s.sendto(data, ("127.0.0.1", port))
    s.close()


def data_msg(sid, seq):
    return {"type": "data", "session": sid, "seq": seq, "sent_at": time.time(), "payload": "x"}


def report_ready(server, sid, source):
    r = server.get_session_report(sid)
    return r is not None and r["expected_source"] == source


def test_each_datagram_is_one_message(server):
    raw_send(server.port, data_msg("s1", 1))
    raw_send(server.port, data_msg("s1", 2))
    assert wait_until(lambda: server.get_status()["stats"]["datagrams_received"] == 2)
    assert server.get_session_report("s1")["received_unique"] == 2


def test_no_loss_100_messages(server, make_client):
    c = make_client(server.port)
    summary = c.send_burst(100, interval_s=0.0005)
    assert wait_until(lambda: report_ready(server, c.session_id, EXPECTED_FROM_END_MESSAGE))
    r = server.get_session_report(c.session_id)
    assert summary["sent"] == 100
    assert r["expected"] == 100
    assert r["received_unique"] == 100
    assert r["missing"] == []
    assert r["loss_pct"] == 0.0


def test_missing_messages_detected(server, make_client):
    c = make_client(server.port)
    skipped = {5, 10, 15}
    for seq in range(1, 21):
        if seq not in skipped:
            c.send_datagram(seq)
    c.finish(total_sent=20)
    assert wait_until(lambda: report_ready(server, c.session_id, EXPECTED_FROM_END_MESSAGE))
    assert wait_until(lambda: server.get_session_report(c.session_id)["received_unique"] == 17)
    r = server.get_session_report(c.session_id)
    assert r["missing"] == [5, 10, 15]
    assert r["loss_pct"] == pytest.approx(15.0)


def test_trailing_loss_needs_end_message_or_expected_total(server, make_client):
    c = make_client(server.port)
    for seq in range(1, 9):               # sends 1..8, "loses" 9 and 10
        c.send_datagram(seq)
    assert wait_until(lambda: (server.get_session_report(c.session_id) or {}).get("received_unique") == 8)
    r = server.get_session_report(c.session_id)
    assert r["expected_source"] == EXPECTED_FROM_HIGHEST
    assert r["missing"] == []             # server cannot know about 9 and 10 yet
    r2 = server.get_session_report(c.session_id, expected_total=10)
    assert r2["expected_source"] == EXPECTED_FROM_CALLER
    assert r2["missing"] == [9, 10]


def test_duplicates_and_out_of_order(server):
    for seq in (1, 3, 2, 2):
        raw_send(server.port, data_msg("s2", seq))
        time.sleep(0.02)
    assert wait_until(lambda: server.get_status()["stats"]["datagrams_received"] == 4)
    r = server.get_session_report("s2")
    assert r["received_unique"] == 3
    assert r["duplicates"] == 1
    assert r["out_of_order"] == 1


def test_ack_rtt_measured(server, make_client):
    c = make_client(server.port)
    summary = c.send_burst(10, interval_s=0.001)
    assert summary["acks_received"] == 10
    assert summary["rtt_avg_ms"] is not None and summary["rtt_avg_ms"] > 0
    assert summary["ack_loss_pct"] == 0.0


def test_malformed_datagram_counted_and_server_survives(server, make_client):
    raw_send(server.port, b"this is not json")
    assert wait_until(lambda: server.get_status()["stats"]["errors"] == 1)
    c = make_client(server.port)
    c.send_burst(3)
    assert wait_until(lambda: (server.get_session_report(c.session_id) or {}).get("received_unique") == 3)


def test_sessions_are_separate(server, make_client):
    a = make_client(server.port)
    b = make_client(server.port)
    a.send_burst(5)
    b.send_burst(8)
    assert wait_until(lambda: (server.get_session_report(a.session_id) or {}).get("received_unique") == 5)
    assert wait_until(lambda: (server.get_session_report(b.session_id) or {}).get("received_unique") == 8)
    assert len(server.get_status()["sessions"]) == 2


def test_server_down_means_no_acks(server, make_client):
    port = server.port
    server.stop()
    c = make_client(port)
    summary = c.send_burst(5, ack_wait_s=0.3)
    assert summary["sent"] == 5
    assert summary["acks_received"] == 0
    assert summary["ack_loss_pct"] == 100.0


def test_delay_statistics_present(server, make_client):
    c = make_client(server.port)
    c.send_burst(20, interval_s=0.001)
    assert wait_until(lambda: (server.get_session_report(c.session_id) or {}).get("received_unique") == 20)
    r = server.get_session_report(c.session_id)
    assert r["delay_avg_ms"] is not None
    assert r["delay_max_ms"] >= r["delay_avg_ms"] >= 0
