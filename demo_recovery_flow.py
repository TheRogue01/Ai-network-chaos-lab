"""Run: python demo_recovery_flow.py   (stop Streamlit first so ports are free)

No API key needed. Injects a combined problem, then does what the Doctor's proposals would
trigger: approve, take 'before' measurements, apply, re-test, compare. Also shows that a
REJECTED proposal changes nothing. Takes about 1 to 2 minutes."""

import json
import time

from ai.recovery_flow import RecoveryFlow, result_text
from ai.tools import NetworkDoctorTools
from network.lab import NetworkLab

lab = NetworkLab(base_port=19001)
lab.add_server("tcp-server-1", "tcp")
lab.add_server("udp-server-1", "udp")
lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
lab.add_client("udp-client-1", "udp", "udp-server-1")
lab.start_all()
udp = lab.get_node("udp-server-1")
tcp = lab.get_node("tcp-server-1")

tools = NetworkDoctorTools(lab)
flow = RecoveryFlow(tools)

udp.engine.set_latency(200)
udp.engine.set_udp_drop(40)
tcp.engine.set_rate_limit(5)
print("Injected: latency + UDP drops on udp-server-1, a rate limit on tcp-server-1.")
print("Current link settings:", json.dumps(udp.engine.get_config()))

proposals = [
    tools.gate.propose("remove_latency", "udp-server-1", "round-trip time is far above normal"),
    tools.gate.propose("disable_udp_drops", "udp-server-1", "a large share of numbered datagrams is missing"),
    tools.gate.propose("remove_rate_limit", "tcp-server-1", "throughput is capped at a few messages per second"),
]
print("\nProposals created (nothing has been changed yet):")
for p in proposals:
    print(f"  {p['id']}: {p['action']} on {p['server']} [{p['status']}]")
print("Link settings after proposing:", json.dumps(udp.engine.get_config()))

print("\n" + "=" * 70)
print("The user REJECTS the third proposal")
print("=" * 70)
flow.reject(proposals[2]["id"])
print("tcp-server-1 rate limit is still:", tcp.engine.get_config()["rate_limit_msgs_per_s"], "messages/s")

for p in proposals[:2]:
    print("\n" + "=" * 70)
    print(f"The user APPROVES {p['id']}: {p['title']}")
    print("=" * 70)
    result = flow.approve_and_verify(p["id"], on_step=lambda m: print("  -", m))
    print()
    print(result_text(result))

print("\nLink settings now:", json.dumps(udp.engine.get_config()))
time.sleep(0.2)
lab.shutdown()
print("\nDone.")
