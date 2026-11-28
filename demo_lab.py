"""Run: python demo_lab.py   (stop Streamlit first so ports are free)
Builds a virtual network, starts it, and shows how statuses react."""

import time

from network.lab import NetworkLab

lab = NetworkLab(seed=42, base_port=19001)
lab.add_server("tcp-server-1", "tcp")
lab.add_server("udp-server-1", "udp")
lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
lab.add_client("tcp-client-2", "tcp", "tcp-server-1")
lab.add_client("udp-client-1", "udp", "udp-server-1")


def show(title):
    topo = lab.get_topology()
    print(f"\n--- {title} ---")
    for n in topo["nodes"]:
        where = f"{n['ip']}:{n['port']}" if n["kind"] == "server" else n["ip"]
        print(f"{n['kind']:6} {n['name']:14} {n['protocol']:3} {where:18} {n['status']}")
    for e in topo["edges"]:
        print(f"  link {e['client']} -> {e['server']}: {e['link_state']}")


show("Before starting")

print("\nstart_all ->", lab.start_all())
show("After start_all")

print("\nTCP test:", lab.send_test("tcp-client-1"))
print("UDP test:", lab.send_test("udp-client-1", count=10))

tcp_server = lab.get_node("tcp-server-1")
tcp_server.engine.set_latency(300)
show("300 ms latency injected on the TCP server link")
print("TCP test with latency:", lab.send_test("tcp-client-1"))
tcp_server.engine.clear_all()

tcp_server.engine.set_link(False)
time.sleep(0.3)
show("TCP server link DISCONNECTED")
tcp_server.engine.set_link(True)
lab.start_node("tcp-client-1")
lab.start_node("tcp-client-2")
show("Link restored and clients restarted")

lab.stop_node("tcp-server-1")
time.sleep(0.3)
show("TCP server stopped")

lab.start_node("tcp-server-1")
lab.start_node("tcp-client-1")
lab.start_node("tcp-client-2")
show("Server restarted, clients reconnected")

lab.shutdown()
print("\nDone.")
