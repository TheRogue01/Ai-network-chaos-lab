import socket
import time

import pytest

from network.lab import NetworkLab
from ui.topology import build_topology_figure


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def make_lab():
    lab = NetworkLab(base_port=19001)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("tcp-client-2", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    return lab


@pytest.fixture
def lab():
    lab = make_lab()
    yield lab
    lab.shutdown()


def edges_by_client(lab):
    return {e["client"]: e for e in lab.get_topology()["edges"]}


def test_validation_rules():
    lab = NetworkLab(base_port=19501)
    lab.add_server("s1", "tcp")
    with pytest.raises(ValueError):
        lab.add_server("bad name", "tcp")
    with pytest.raises(ValueError):
        lab.add_server("s1", "tcp")                       # duplicate name
    with pytest.raises(ValueError):
        lab.add_server("s2", "icmp")                      # unknown protocol
    with pytest.raises(ValueError):
        lab.add_server("s3", "tcp", ip="8.8.8.8")         # not loopback
    with pytest.raises(ValueError):
        lab.add_server("s4", "tcp", port=80)              # privileged port
    with pytest.raises(ValueError):
        lab.add_server("s5", "tcp", port=lab.get_node("s1").port)   # port in use by lab
    with pytest.raises(ValueError):
        lab.add_client("c1", "udp", "s1")                 # protocol mismatch
    with pytest.raises(ValueError):
        lab.add_client("c2", "tcp", "nope")               # unknown server
    with pytest.raises(ValueError):
        lab.add_client("c3", "tcp", "s1", ip="10.0.0.5")  # not loopback
    lab.shutdown()


def test_automatic_ports_do_not_overlap(lab):
    ports = []
    for s in lab.servers():
        ports += [s.port, s.proxy_port]
    assert len(ports) == len(set(ports))


def test_server_start_stop_changes_status_and_reachability(lab):
    server = lab.get_node("tcp-server-1")
    assert server.status == "offline"
    assert lab.start_node("tcp-server-1") is True
    assert server.status == "online"
    probe = socket.create_connection(("127.0.0.1", server.proxy_port), timeout=2)   # real socket
    probe.close()
    lab.stop_node("tcp-server-1")
    assert server.status == "offline"
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", server.proxy_port), timeout=1)


def test_tcp_clients_connect_and_carry_real_traffic(lab):
    lab.start_all()
    assert lab.get_node("tcp-client-1").status == "connected"
    result = lab.send_test("tcp-client-1")
    assert result["ok"] and result["rtt_ms"] > 0


def test_udp_client_carries_real_traffic(lab):
    lab.start_all()
    assert lab.get_node("udp-client-1").status == "online"
    result = lab.send_test("udp-client-1", count=10)
    assert result["sent"] == 10
    assert result["acks_received"] == 10
    assert result["ok"]


def test_stopping_a_server_disconnects_its_tcp_clients(lab):
    lab.start_all()
    client = lab.get_node("tcp-client-1")
    assert client.status == "connected"
    lab.stop_node("tcp-server-1")
    assert wait_until(lambda: client.status == "disconnected")
    assert lab.get_node("tcp-server-1").status == "offline"
    assert edges_by_client(lab)["tcp-client-1"]["link_state"] == "server_offline"


def test_link_down_is_visible_and_recoverable(lab):
    lab.start_all()
    server = lab.get_node("tcp-server-1")
    client = lab.get_node("tcp-client-1")
    server.engine.set_link(False)
    assert edges_by_client(lab)["tcp-client-1"]["link_state"] == "down"
    assert wait_until(lambda: client.status == "disconnected")
    server.engine.set_link(True)
    assert lab.start_node("tcp-client-1") is True
    assert client.status == "connected"
    assert edges_by_client(lab)["tcp-client-1"]["link_state"] == "healthy"


def test_chaos_makes_link_degraded(lab):
    lab.start_all()
    assert edges_by_client(lab)["tcp-client-1"]["link_state"] == "healthy"
    lab.get_node("tcp-server-1").engine.set_latency(100)
    assert edges_by_client(lab)["tcp-client-1"]["link_state"] == "degraded"
    lab.get_node("tcp-server-1").engine.clear_all()
    assert edges_by_client(lab)["tcp-client-1"]["link_state"] == "healthy"


def test_removing_a_server_removes_its_clients(lab):
    lab.start_all()
    lab.remove_node("tcp-server-1")
    with pytest.raises(KeyError):
        lab.get_node("tcp-server-1")
    with pytest.raises(KeyError):
        lab.get_node("tcp-client-1")
    assert lab.get_node("udp-client-1").name == "udp-client-1"


def test_start_failure_when_port_is_in_use():
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    busy_port = blocker.getsockname()[1]
    lab = NetworkLab(base_port=19301)
    lab.add_server("busy", "tcp", port=busy_port, proxy_port=19401)
    assert lab.start_node("busy") is False
    node = lab.get_node("busy")
    assert node.status == "offline"
    assert node.last_error
    blocker.close()
    lab.shutdown()


def test_topology_structure(lab):
    topo = lab.get_topology()
    assert len(topo["nodes"]) == 5
    assert len(topo["edges"]) == 3
    for e in topo["edges"]:
        assert {"client", "server", "protocol", "link_state", "client_status", "chaos"} <= set(e)


def test_summary_counts(lab):
    before = lab.get_summary()
    assert before["servers_online"] == 0 and before["clients_active"] == 0
    lab.start_all()
    after = lab.get_summary()
    assert after["servers_total"] == 2 and after["servers_online"] == 2
    assert after["clients_total"] == 3 and after["clients_active"] == 3
    assert after["links"].get("healthy") == 3


def test_topology_figure_builds(lab):
    lab.start_all()
    fig = build_topology_figure(lab.get_topology())
    assert len(fig.data) >= 2


def test_empty_topology_figure_builds():
    fig = build_topology_figure(NetworkLab().get_topology())
    assert fig is not None
