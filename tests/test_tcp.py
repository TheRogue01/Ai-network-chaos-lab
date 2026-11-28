import socket
import threading
import time

import pytest

from network import protocol
from network.protocol import (
    ConnectionClosed,
    ProtocolError,
    encode_message,
    recv_message,
    send_message,
)
from network.tcp_client import TCPClient
from network.tcp_server import TCPServer


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def server():
    s = TCPServer(port=0, name="test-server")   # port 0 = OS picks a free port
    s.start()
    yield s
    s.stop()


# ---------- framing tests (no server needed) ----------

def test_frame_roundtrip():
    a, b = socket.socketpair()
    send_message(a, {"hello": "world", "n": 1})
    assert recv_message(b) == {"hello": "world", "n": 1}
    a.close(); b.close()


def test_two_messages_in_one_send_are_separated():
    """Proves framing: two messages glued in one TCP write come out as two."""
    a, b = socket.socketpair()
    a.sendall(encode_message({"id": 1}) + encode_message({"id": 2}))
    assert recv_message(b) == {"id": 1}
    assert recv_message(b) == {"id": 2}
    a.close(); b.close()


def test_message_split_into_tiny_pieces_is_reassembled():
    a, b = socket.socketpair()
    data = encode_message({"text": "x" * 50})

    def dribble():
        for i in range(len(data)):
            a.sendall(data[i:i + 1])
            time.sleep(0.001)

    t = threading.Thread(target=dribble)
    t.start()
    assert recv_message(b) == {"text": "x" * 50}
    t.join()
    a.close(); b.close()


def test_oversized_header_rejected():
    a, b = socket.socketpair()
    a.sendall(protocol.HEADER.pack(protocol.MAX_MESSAGE_SIZE + 1))
    with pytest.raises(ProtocolError):
        recv_message(b)
    a.close(); b.close()


def test_peer_close_raises_connection_closed():
    a, b = socket.socketpair()
    a.close()
    with pytest.raises(ConnectionClosed):
        recv_message(b)
    b.close()


# ---------- server + client tests ----------

def test_echo_message(server):
    c = TCPClient(port=server.port)
    assert c.connect()
    r = c.send_text("hello")
    assert r["ok"] and r["response"]["echo"] == "hello"
    assert r["response"]["type"] == "response"
    c.close()


def test_ping_pong(server):
    c = TCPClient(port=server.port)
    c.connect()
    r = c.ping()
    assert r["ok"] and r["response"]["type"] == "pong"
    c.close()


def test_rtt_is_measured(server):
    c = TCPClient(port=server.port)
    c.connect()
    r = c.send_text("timing")
    assert r["rtt_ms"] is not None and r["rtt_ms"] > 0
    assert len(c.rtt_history) == 1
    c.close()


def test_large_message(server):
    c = TCPClient(port=server.port)
    c.connect()
    text = "A" * 200_000
    r = c.send_text(text)
    assert r["ok"] and r["response"]["echo"] == text
    c.close()


def test_unknown_message_type_returns_error(server):
    c = TCPClient(port=server.port)
    c.connect()
    r = c.request({"type": "bogus"})
    assert r["ok"] and r["response"]["type"] == "error"
    c.close()


def test_multiple_clients(server):
    clients = [TCPClient(port=server.port, name=f"c{i}") for i in range(3)]
    assert all(c.connect() for c in clients)
    assert wait_until(lambda: server.get_status()["active_connections"] == 3)
    for c in clients:
        assert c.send_text("hi")["ok"]
    for c in clients:
        c.close()
    assert wait_until(lambda: server.get_status()["active_connections"] == 0)
    assert server.get_status()["stats"]["connections_total"] == 3


def test_server_stats_count_messages(server):
    c = TCPClient(port=server.port)
    c.connect()
    for _ in range(4):
        c.send_text("x")
    st = server.get_status()["stats"]
    assert st["messages_received"] == 4
    assert st["messages_sent"] == 4
    assert st["bytes_received"] > 0
    c.close()


def test_server_failure_detected_by_client(server):
    c = TCPClient(port=server.port)
    c.connect()
    assert c.send_text("before")["ok"]
    server.stop()
    time.sleep(0.2)
    r = c.send_text("after")
    assert r["ok"] is False
    assert c.connected is False
    assert c.last_error is not None


def test_connect_refused_when_server_down(server):
    port = server.port
    server.stop()
    c = TCPClient(port=port, timeout=1.0)
    assert c.connect() is False
    assert "refused" in c.last_error


def test_request_when_not_connected():
    c = TCPClient(port=1)
    r = c.send_text("nobody home")
    assert r["ok"] is False and r["error_kind"] == "not_connected"
