"""Run: python demo_tcp.py
Shows real TCP communication, RTT measurement, and failure handling."""

import time

from network.tcp_client import TCPClient
from network.tcp_server import TCPServer

server = TCPServer()
server.start()
print(f"Server listening on {server.host}:{server.port}\n")

client = TCPClient(port=server.port, name="client-1")
print("Client connected:", client.connect())

print("\n--- Sending 5 messages ---")
for i in range(1, 6):
    result = client.send_text(f"hello {i}")
    print(f"message {i}: ok={result['ok']}  rtt={result['rtt_ms']:.3f} ms  echo={result['response']['echo']!r}")

ping = client.ping()
print(f"ping: ok={ping['ok']}  rtt={ping['rtt_ms']:.3f} ms")

print("\nServer status:", server.get_status())
print("Client status:", client.get_status())

print("\n--- Simulating server failure ---")
server.stop()
time.sleep(0.3)
result = client.send_text("are you there?")
print("After server stop -> ok:", result["ok"], "| kind:", result["error_kind"], "| error:", result["error"])

print("\n--- Reconnect attempt while server is down ---")
print("connect() returned:", client.connect(), "| last_error:", client.last_error)

print("\n--- Restarting the server and reconnecting ---")
server2 = TCPServer(port=server.port)
server2.start()
print("connect() returned:", client.connect())
result = client.send_text("back online")
print(f"ok={result['ok']}  rtt={result['rtt_ms']:.3f} ms")

client.close()
server2.stop()
print("\nDone.")
