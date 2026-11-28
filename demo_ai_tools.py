"""Run: python demo_ai_tools.py   (stop Streamlit first so ports are free)
Runs every Doctor tool directly (no AI, no API key needed) against a lab with a known
problem, and shows that recovery needs approval. Takes about 40 seconds."""

import json
import time

from ai.tools import NetworkDoctorTools
from experiments.runner import ExperimentRunner
from monitoring.metrics import MetricsCollector
from network.lab import NetworkLab

lab = NetworkLab(base_port=19001)
lab.add_server("tcp-server-1", "tcp")
lab.add_server("udp-server-1", "udp")
lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
lab.add_client("udp-client-1", "udp", "udp-server-1")
lab.start_all()
udp = lab.get_node("udp-server-1")

collector = MetricsCollector(lab, interval_s=1.0, probe_interval_s=0.5)
collector.start()
tools = NetworkDoctorTools(lab, collector, ExperimentRunner(lab, collector))


def show(title, result, limit=1500):
    print(f"\n----- {title} -----")
    text = json.dumps(result, indent=2, default=str)
    print(text if len(text) <= limit else text[:limit] + "\n  ...(shortened)")


print("Healthy lab for 3 seconds, then a hidden problem is injected on udp-server-1...")
time.sleep(3)
udp.engine.set_latency(200)
udp.engine.set_udp_drop(40)
print("(The Doctor is NOT told about this. Hidden from it: "
      f"{json.dumps(udp.engine.get_config())})")
time.sleep(5)

show("get_network_status", tools.call("get_network_status"), limit=2500)
show("measure_latency(udp-server-1)", tools.call("measure_latency", {"server": "udp-server-1", "samples": 5}))
show("check_udp_message_loss(udp-server-1)", tools.call("check_udp_message_loss", {"server": "udp-server-1", "count": 50}))
show("inspect_connections(udp-server-1)", tools.call("inspect_connections", {"server": "udp-server-1"}))
show("analyze_throughput(tcp-server-1)", tools.call("analyze_throughput", {"server": "tcp-server-1", "duration_s": 1}))
show("test_server_connection(udp-server-1)", tools.call("test_server_connection", {"server": "udp-server-1"}))
show("get_experiment_history", tools.call("get_experiment_history"))

print("\n" + "=" * 70)
print("Recovery needs approval")
print("=" * 70)
proposal = tools.call("apply_recovery_action", {
    "action": "remove_latency", "server": "udp-server-1",
    "reason": "Round-trip time is far above the baseline."})
show("apply_recovery_action (what the AI gets back)", proposal)
print("\nLink settings right after the proposal (nothing changed):", json.dumps(udp.engine.get_config()))

print("\nThe USER approves the proposal...")
done = tools.gate.approve(proposal["proposal_id"], approved_by="user (demo)")
show("approval result", {k: done[k] for k in ("id", "action", "server", "status", "result")})
print("\nLink settings after approval:", json.dumps(udp.engine.get_config()))

collector.stop()
lab.shutdown()
print("\nDone.")
