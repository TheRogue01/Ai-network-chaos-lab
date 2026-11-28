"""Threaded TCP server for the lab.

Protocol (JSON objects, framed by network/protocol.py):
  {"type": "ping", "seq": n}              -> {"type": "pong", ...}
  {"type": "message", "seq": n, "text": s} -> {"type": "response", "echo": s, ...}
Anything else -> {"type": "error", ...}

Robustness: at most MAX_CLIENTS connections at once (extra ones are closed politely),
every send has a timeout so one stuck client cannot freeze its thread forever, and
connections that arrive while the server is stopping are closed instead of leaking.
"""

import os
import socket
import threading
import time
from collections import deque

import config
from network.protocol import (
    ConnectionClosed,
    ProtocolError,
    recv_frame,
    send_message,
)

MAX_CLIENTS = 64
SEND_TIMEOUT_S = 5.0


def make_listening_socket(kind, host, port):
    """A bound socket. On Windows the port is reserved exclusively, so no other
    program can share it; elsewhere SO_REUSEADDR allows a quick restart."""
    sock = socket.socket(socket.AF_INET, kind)
    try:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        elif os.name != "nt" and kind == socket.SOCK_STREAM:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    return sock


def _close_quietly(conn):
    try:
        conn.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        conn.close()
    except OSError:
        pass


class TCPServer:
    def __init__(self, host=config.HOST, port=config.TCP_SERVER_PORT, name="tcp-server",
                 max_clients=MAX_CLIENTS):
        self.host = host
        self.port = port
        self.name = name
        self.max_clients = max_clients
        self._sock = None
        self._accept_thread = None
        self._running = threading.Event()
        self._lock = threading.RLock()
        self._clients = {}              # "ip:port" -> socket
        self._started_at = None
        self.events = deque(maxlen=200)
        self.stats = self._empty_stats()

    @staticmethod
    def _empty_stats():
        return {
            "connections_total": 0,
            "messages_received": 0,
            "messages_sent": 0,
            "bytes_received": 0,
            "bytes_sent": 0,
            "errors": 0,
            "rejected_full": 0,
        }

    @property
    def is_running(self):
        return self._running.is_set()

    def _log(self, level, message):
        with self._lock:
            self.events.append(
                {"time": time.time(), "level": level, "source": self.name, "message": message}
            )

    # ---------- lifecycle ----------

    def start(self):
        if self.is_running:
            return
        sock = make_listening_socket(socket.SOCK_STREAM, self.host, self.port)
        self.port = sock.getsockname()[1]   # useful when port=0 (OS chooses)
        sock.listen(16)
        sock.settimeout(0.5)                # lets the accept loop notice stop()
        self._sock = sock
        with self._lock:
            self.stats = self._empty_stats()
            self._started_at = time.time()
        self._running.set()
        self._accept_thread = threading.Thread(
            target=self._accept_loop, name=f"{self.name}-accept", daemon=True
        )
        self._accept_thread.start()
        self._log("info", f"server started on {self.host}:{self.port}")

    def stop(self):
        """Stop the server and drop every client (simulates a server failure)."""
        if not self.is_running:
            return
        self._running.clear()
        try:
            self._sock.close()
        except OSError:
            pass
        with self._lock:
            clients = list(self._clients.values())
        for conn in clients:
            _close_quietly(conn)
        if self._accept_thread:
            self._accept_thread.join(timeout=2)
        self._log("warning", "server stopped")

    # ---------- internals ----------

    def _accept_loop(self):
        while self._running.is_set():
            try:
                conn, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                full = len(self._clients) >= self.max_clients
                if full:
                    self.stats["rejected_full"] += 1
            if full:
                self._log("warning", f"connection from {addr[0]}:{addr[1]} refused: "
                                     f"{self.max_clients} clients already connected")
                _close_quietly(conn)
                continue
            conn.settimeout(None)
            threading.Thread(
                target=self._handle_client,
                args=(conn, addr),
                name=f"{self.name}-client-{addr[1]}",
                daemon=True,
            ).start()

    def _handle_client(self, conn, addr):
        label = f"{addr[0]}:{addr[1]}"
        with self._lock:
            self._clients[label] = conn
            self.stats["connections_total"] += 1
        if not self._running.is_set():          # stop() ran while this connection was being set up
            with self._lock:
                self._clients.pop(label, None)
            _close_quietly(conn)
            return
        self._log("info", f"client connected: {label}")
        try:
            while self._running.is_set():
                msg, nbytes = recv_frame(conn)
                with self._lock:
                    self.stats["messages_received"] += 1
                    self.stats["bytes_received"] += nbytes
                response = self._build_response(msg)
                conn.settimeout(SEND_TIMEOUT_S)   # a client that never reads cannot block us forever
                sent = send_message(conn, response)
                conn.settimeout(None)             # wait for the next request as long as needed
                with self._lock:
                    self.stats["messages_sent"] += 1
                    self.stats["bytes_sent"] += sent
        except ConnectionClosed:
            self._log("info", f"client disconnected: {label}")
        except ProtocolError as exc:
            with self._lock:
                self.stats["errors"] += 1
            self._log("warning", f"protocol error from {label}: {exc}")
        except (OSError, ValueError) as exc:     # socket.timeout is an OSError
            if self._running.is_set():
                with self._lock:
                    self.stats["errors"] += 1
                self._log("warning", f"socket error with {label}: {exc}")
        finally:
            with self._lock:
                self._clients.pop(label, None)
            _close_quietly(conn)

    @staticmethod
    def _build_response(msg):
        now = time.time()
        if not isinstance(msg, dict):
            return {"type": "error", "error": "message must be a JSON object", "server_time": now}
        mtype = msg.get("type")
        if mtype == "ping":
            return {"type": "pong", "seq": msg.get("seq"), "server_time": now}
        if mtype == "message":
            return {
                "type": "response",
                "seq": msg.get("seq"),
                "echo": msg.get("text", ""),
                "server_time": now,
            }
        return {"type": "error", "error": f"unknown type {mtype!r}", "server_time": now}

    # ---------- reporting (used by the dashboard and AI tools later) ----------

    def get_status(self):
        with self._lock:
            return {
                "name": self.name,
                "host": self.host,
                "port": self.port,
                "running": self.is_running,
                "uptime_s": (time.time() - self._started_at) if self._started_at and self.is_running else 0.0,
                "active_connections": len(self._clients),
                "clients": sorted(self._clients.keys()),
                "stats": dict(self.stats),
            }
