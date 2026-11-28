"""Run: python demo_chaos.py
Applies each chaos effect to real TCP/UDP traffic and prints what was measured.
Takes roughly 20 to 30 seconds."""

import time

from chaos.engine import ChaosEngine
from chaos.proxy import TCPChaosProxy, UDPChaosProxy
from network.tcp_client import TCPClient
from network.tcp_server import TCPServer
from network.udp_client import UDPClient
from network.udp_server import UDPServer


def stats_line(values):
    values = [v for v in values if v is not None]
    if not values:
        return "no successful responses"
    return f"avg={sum(values)/len(values):8.2f} ms   min={min(values):8.2f} ms   max={max(values):8.2f} ms"


def tcp_rtts(client, count):
    return [client.send_text(f"msg {i}")["rtt_ms"] for i in range(count)]


def received_count(server, session):
    report = server.get_session_report(session)
    return report["received_unique"] if report else 0


# ---------- build the lab ----------
engine = ChaosEngine(seed=42)                 # seed -> repeatable randomness
tcp_server = TCPServer(port=0); tcp_server.start()
udp_server = UDPServer(port=0); udp_server.start()
tcp_proxy = TCPChaosProxy(engine, upstream_port=tcp_server.port, listen_port=0); tcp_proxy.start()
udp_proxy = UDPChaosProxy(engine, upstream_port=udp_server.port, listen_port=0); udp_proxy.start()
print(f"TCP: client -> proxy :{tcp_proxy.port} -> server :{tcp_server.port}")
print(f"UDP: client -> proxy :{udp_proxy.port} -> server :{udp_server.port}\n")

tcp = TCPClient(port=tcp_proxy.port, name="tcp-client")
tcp.connect()

# ---------- 1. baseline ----------
print("=== 1. Baseline (no chaos) ===")
print("TCP RTT:", stats_line(tcp_rtts(tcp, 10)))

# ---------- 2. latency ----------
engine.set_latency(500)
print("\n=== 2. 500 ms artificial latency ===")
print("TCP RTT:", stats_line(tcp_rtts(tcp, 5)))
engine.clear_all()

# ---------- 3. jitter ----------
engine.set_latency(50)
engine.set_jitter(150)
print("\n=== 3. 50 ms latency + up to 150 ms random jitter ===")
print("TCP RTT:", stats_line(tcp_rtts(tcp, 10)))
engine.clear_all()

# ---------- 4. TCP rate limit ----------
engine.set_rate_limit(5)
print("\n=== 4. Rate limit: 5 messages/s (TCP messages queue up) ===")
t0 = time.perf_counter()
rtts = tcp_rtts(tcp, 10)
elapsed = time.perf_counter() - t0
print("TCP RTT:", stats_line(rtts))
print(f"throughput = {10 / elapsed:.2f} messages/s over {elapsed:.2f} s")
engine.clear_all()

# ---------- 5. UDP 30% drop ----------
engine.reseed(42)
engine.reset_stats()
engine.set_udp_drop(30)
print("\n=== 5. 30% application-level UDP drop, 100 numbered messages ===")
udp = UDPClient(port=udp_proxy.port, name="udp-client-1")
summary = udp.send_burst(100, interval_s=0.001, ack_wait_s=0.5)
time.sleep(0.3)
report = udp_server.get_session_report(udp.session_id, expected_total=summary["sent"])
got = report["received_unique"] if report else 0
print(f"sent={summary['sent']}  received by server={got}  "
      f"missing={summary['sent'] - got}  loss={100 * (summary['sent'] - got) / summary['sent']:.1f}%")
print(f"proxy drop counters: {engine.get_stats()}")
print("(Application-level drops made by our own proxy, not physical packet loss.)")
engine.clear_all()

# ---------- 6. UDP rate limit ----------
engine.reset_stats()
engine.set_rate_limit(20)
print("\n=== 6. Rate limit: 20 datagrams/s (excess UDP datagrams are dropped) ===")
udp2 = UDPClient(port=udp_proxy.port, name="udp-client-2")
summary2 = udp2.send_burst(100, interval_s=0.001, ack_wait_s=0.5)
time.sleep(0.3)
got2 = received_count(udp_server, udp2.session_id)
print(f"sent={summary2['sent']}  received by server={got2}  dropped by rate limit="
      f"{engine.get_stats()['udp_dropped_rate_limit']}")
engine.clear_all()

# ---------- 7. link down ----------
print("\n=== 7. Lab link disconnected, then restored ===")
print("before:", tcp.send_text("link check")["ok"])
engine.set_link(False)
r = tcp.send_text("link check")
print("link down  -> ok:", r["ok"], "| error:", r["error"])
tcp2 = TCPClient(port=tcp_proxy.port, name="tcp-client-2")
tcp2.connect()
print("new connection while down -> ok:", tcp2.send_text("hello")["ok"])
engine.set_link(True)
tcp3 = TCPClient(port=tcp_proxy.port, name="tcp-client-3")
tcp3.connect()
print("link restored -> ok:", tcp3.send_text("hello")["ok"])

print("\nChaos engine events:")
for ev in list(engine.events):
    print(f"  [{ev['level']}] {ev['message']}")

for c in (tcp, tcp2, tcp3, udp, udp2):
    c.close()
udp_proxy.stop(); tcp_proxy.stop(); tcp_server.stop(); udp_server.stop()
print("\nDone.")
