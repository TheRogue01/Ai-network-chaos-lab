"""Run: python demo_udp.py
Real UDP communication with sequence numbers, ack-based RTT and missing-message detection."""

import time

from network.udp_client import UDPClient
from network.udp_server import UDPServer


def fmt(value):
    return "n/a" if value is None else f"{value:.3f}"


server = UDPServer(port=0)
server.start()
print(f"UDP server listening on {server.host}:{server.port}\n")

# ---- Run 1: send 100 numbered messages normally ----
client = UDPClient(port=server.port, name="client-1")
summary = client.send_burst(100, interval_s=0.001)
time.sleep(0.3)
report = server.get_session_report(client.session_id)
print("=== Run 1: 100 messages, nothing deliberately removed ===")
print(f"sent={summary['sent']}  server received={report['received_unique']}  "
      f"missing={report['missing_count']}  loss={report['loss_pct']:.1f}%  "
      f"(expected from: {report['expected_source']})")
print(f"RTT avg={fmt(summary['rtt_avg_ms'])} ms  min={fmt(summary['rtt_min_ms'])} ms  "
      f"max={fmt(summary['rtt_max_ms'])} ms  jitter={fmt(summary['rtt_jitter_ms'])} ms")

# ---- Run 2: the client skips every 10th number (preview of loss detection) ----
client2 = UDPClient(port=server.port, name="client-2")
for seq in range(1, 101):
    if seq % 10 == 0:
        continue                      # this sequence number is never sent
    client2.send_datagram(seq)
client2.finish(total_sent=100)
time.sleep(0.5)
report2 = server.get_session_report(client2.session_id)
print("\n=== Run 2: client skips every 10th sequence number on purpose ===")
print(f"expected={report2['expected']}  received={report2['received_unique']}  "
      f"missing={report2['missing']}")
print(f"application-level message loss = {report2['loss_pct']:.1f}%")
print("(This is application-level loss counted from sequence numbers,")
print(" not a measurement of physical network packet loss.)")
print("The automatic drop engine arrives on Day 4.")

print("\nServer status:", server.get_status())

client.close()
client2.close()
server.stop()
print("\nDone.")
