"""Run: python check_env.py
Verifies Python version, libraries, and real loopback TCP/UDP sockets."""

import socket
import sys
import threading
from importlib import import_module

from config import HOST


def check_python():
    ok = sys.version_info >= (3, 10)
    print(f"[{'OK' if ok else 'FAIL'}] Python {sys.version.split()[0]}")
    return ok


def check_libs():
    all_ok = True
    for lib in ["streamlit", "plotly", "networkx", "pandas", "pytest", "anthropic", "dotenv"]:
        try:
            import_module(lib)
            print(f"[OK] {lib}")
        except ImportError:
            print(f"[FAIL] {lib} not installed")
            all_ok = False
    return all_ok


def check_tcp():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind((HOST, 0))  # port 0 = OS picks a free port
    server.listen(1)
    port = server.getsockname()[1]
    received = []

    def serve():
        conn, _ = server.accept()
        received.append(conn.recv(1024))
        conn.sendall(b"pong")
        conn.close()

    t = threading.Thread(target=serve)
    t.start()
    client = socket.create_connection((HOST, port), timeout=3)
    client.sendall(b"ping")
    reply = client.recv(1024)
    client.close()
    t.join()
    server.close()
    ok = received == [b"ping"] and reply == b"pong"
    print(f"[{'OK' if ok else 'FAIL'}] TCP loopback round trip")
    return ok


def check_udp():
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind((HOST, 0))
    server.settimeout(3)
    port = server.getsockname()[1]
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    client.sendto(b"hello-udp", (HOST, port))
    try:
        data, _ = server.recvfrom(1024)
        ok = data == b"hello-udp"
    except socket.timeout:
        ok = False
    client.close()
    server.close()
    print(f"[{'OK' if ok else 'FAIL'}] UDP loopback datagram")
    return ok


if __name__ == "__main__":
    results = [check_python(), check_libs(), check_tcp(), check_udp()]
    print("\nALL CHECKS PASSED" if all(results) else "\nSOME CHECKS FAILED - send me the output")
