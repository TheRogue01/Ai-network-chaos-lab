"""Run: python demo_metrics.py   (stop Streamlit first so ports are free)
Generates real traffic, applies chaos in stages, prints the collected metrics,
then runs the four diagnostic measurements. Takes about 40 seconds."""

import json
import threading
import time

from monitoring import diagnostics
from monitoring.metrics import MetricsCollector
from network.lab import NetworkLab

lab = NetworkLab(seed=42, base_port=19001)
lab.add_server("tcp-server-1", "tcp")
lab.add_server("udp-server-1", "udp")
lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
lab.add_client("udp-client-1", "udp", "udp-server-1")
lab.start_all()
tcp_node = lab.get_node("tcp-server-1")
udp_node = lab.get_node("udp-server-1")

collector = MetricsCollector(lab, interval_s=1.0, probe_interval_s=0.5)
collector.start()

# ---------- background traffic so the counters have something to measure ----------
stop = threading.Event()


def tcp_load():
    node = lab.get_node("tcp-client-1")
    while not stop.is_set():
        if node.status == "connected":
            node.client.send_text("load" * 10)
        else:
            node.start()                 # try to reconnect
            stop.wait(0.5)
        stop.wait(0.05)


def udp_load():
    node = lab.get_node("udp-client-1")
    while not stop.is_set():
        if node.client is not None:
            node.client.send_next()
        stop.wait(0.02)


for target in (tcp_load, udp_load):
    threading.Thread(target=target, daemon=True).start()


def stage(title, seconds):
    print(f"\n>>> {title} ({seconds}s)")
    time.sleep(seconds)


stage("Stage 1: baseline", 5)

tcp_node.engine.set_latency(300)
stage("Stage 2: 300 ms latency on tcp-server-1", 5)
tcp_node.engine.clear_all()

udp_node.engine.set_udp_drop(30)
stage("Stage 3: 30% simulated UDP drop on udp-server-1", 5)
udp_node.engine.clear_all()

lab.stop_node("tcp-server-1")
stage("Stage 4: tcp-server-1 stopped", 4)
lab.start_node("tcp-server-1")
stage("Stage 5: tcp-server-1 restarted", 5)

stop.set()
t0 = collector.store.get_series("tcp-server-1")[0]["t"]
columns = ["status", "health", "probe_rtt_ms", "bytes_per_s", "delivered_msgs_per_s",
           "udp_loss_pct", "connections", "cfg_latency_ms", "cfg_udp_drop_pct"]
for server in ("tcp-server-1", "udp-server-1"):
    df = collector.store.to_dataframe(server)
    df.insert(0, "sec", (df["t"] - t0).round(0).astype(int))
    print(f"\n===== Collected metrics: {server} =====")
    print(df[["sec"] + columns].round(1).to_string(index=False))

print("\n===== Latest events (newest first) =====")
for ev in collector.get_events(limit=8):
    print(f"[{ev['level']:7}] {ev['source']}: {ev['message']}")

collector.stop()

print("\n===== Diagnostics =====")
print("\nmeasure_latency(tcp-server-1):")
print(json.dumps(diagnostics.measure_latency(tcp_node, samples=8), indent=2))

udp_node.engine.set_udp_drop(30)
print("\nmeasure_udp_loss(udp-server-1) with 30% simulated drop:")
print(json.dumps(diagnostics.measure_udp_loss(udp_node, count=100), indent=2))
udp_node.engine.clear_all()

print("\nmeasure_throughput(tcp-server-1):")
print(json.dumps(diagnostics.measure_throughput(tcp_node, duration_s=1.5), indent=2))

tcp_node.engine.set_link(False)
print("\ntest_server_connection(tcp-server-1) with the LINK disconnected:")
print(json.dumps(diagnostics.test_server_connection(tcp_node), indent=2))
tcp_node.engine.set_link(True)

lab.stop_node("tcp-server-1")
print("\ntest_server_connection(tcp-server-1) with the SERVER stopped:")
print(json.dumps(diagnostics.test_server_connection(tcp_node), indent=2))

lab.shutdown()
print("\nDone.")
