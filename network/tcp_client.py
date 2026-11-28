"""TCP client that measures round-trip time (RTT) and reports errors cleanly.

request() never raises for network problems. It returns a result dict:
  {"ok": bool, "rtt_ms": float | None, "response": dict | None,
   "error": str | None, "error_kind": str | None}
error_kind is one of: not_connected, timeout, connection_closed,
protocol_error, os_error

Thread safety: one client may be used by several threads at once (for example the
traffic generator and the dashboard's "send a message" form). A lock makes each
request/response pair atomic, so replies can never be handed to the wrong caller.
"""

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


class TCPClient:
    def __init__(self, host=config.HOST, port=config.TCP_SERVER_PORT,
                 name="tcp-client", timeout=3.0):
        self.host = host
        self.port = port
        self.name = name
        self.timeout = timeout
        self._sock = None
        self._seq = 0
        self._io_lock = threading.RLock()        # one request/response at a time
        self.connected = False
        self.last_error = None
        self.rtt_history = deque(maxlen=500)     # milliseconds
        self.events = deque(maxlen=200)
        self.stats = {
            "messages_sent": 0,
            "responses_received": 0,
            "errors": 0,
            "bytes_sent": 0,
            "bytes_received": 0,
        }

    def _log(self, level, message):
        self.events.append(
            {"time": time.time(), "level": level, "source": self.name, "message": message}
        )

    @property
    def sock(self):
        """The current socket, or None. Read-only view for status checks."""
        return self._sock

    # ---------- connection ----------

    def connect(self):
        """Open the TCP connection. Returns True on success."""
        with self._io_lock:
            if self.connected:
                return True
            try:
                sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            except socket.timeout:
                return self._fail("timeout", f"connect to {self.host}:{self.port} timed out")
            except ConnectionRefusedError:
                return self._fail("connection_refused",
                                  f"connection refused by {self.host}:{self.port} (is the server running?)")
            except OSError as exc:
                return self._fail("os_error", f"connect failed: {exc}")
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(self.timeout)
            except OSError as exc:
                try:
                    sock.close()
                except OSError:
                    pass
                return self._fail("os_error", f"connect failed: {exc}")
            self._sock = sock
            self.connected = True
            self.last_error = None
            self._log("info", f"connected to {self.host}:{self.port}")
            return True

    def close(self):
        """Close the connection. Safe to call from any thread, any number of times."""
        sock = self._sock
        self._sock = None
        was_connected = self.connected
        self.connected = False
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if was_connected:
            self._log("info", "connection closed by client")

    def _fail(self, kind, message):
        self.stats["errors"] += 1
        self.last_error = message
        self._log("error", message)
        self.close()
        return False

    # ---------- requests ----------

    def request(self, payload):
        """Send one message and wait for one response. Measures RTT."""
        with self._io_lock:
            sock = self._sock
            if not self.connected or sock is None:
                return self._result(False, error="not connected", kind="not_connected")

            t0 = time.perf_counter()
            try:
                sent = send_message(sock, payload)
                self.stats["messages_sent"] += 1
                self.stats["bytes_sent"] += sent
                response, received = recv_frame(sock)
            except socket.timeout:
                # A late reply would desynchronise the stream, so drop the connection.
                self._fail("timeout", f"no response within {self.timeout}s")
                return self._result(False, error="response timeout", kind="timeout")
            except ConnectionClosed:
                self._fail("connection_closed", "server closed the connection")
                return self._result(False, error="server closed the connection", kind="connection_closed")
            except ProtocolError as exc:
                self._fail("protocol_error", f"protocol error: {exc}")
                return self._result(False, error=str(exc), kind="protocol_error")
            except (OSError, ValueError) as exc:          # ValueError: socket closed by another thread
                self._fail("os_error", f"socket error: {exc}")
                return self._result(False, error=str(exc), kind="os_error")

            rtt_ms = (time.perf_counter() - t0) * 1000.0

            # The server echoes the sequence number; a mismatch means the stream is out of step.
            sent_seq = payload.get("seq") if isinstance(payload, dict) else None
            got_seq = response.get("seq") if isinstance(response, dict) else None
            if sent_seq is not None and got_seq is not None and got_seq != sent_seq:
                message = f"reply sequence {got_seq} does not match request {sent_seq}"
                self._fail("protocol_error", f"protocol error: {message}")
                return self._result(False, error=message, kind="protocol_error")

            self.rtt_history.append(rtt_ms)
            self.stats["responses_received"] += 1
            self.stats["bytes_received"] += received
            return self._result(True, rtt_ms=rtt_ms, response=response)

    def _next_seq(self):
        with self._io_lock:
            self._seq += 1
            return self._seq

    def send_text(self, text):
        return self.request({"type": "message", "seq": self._next_seq(), "text": text})

    def ping(self):
        return self.request({"type": "ping", "seq": self._next_seq()})

    @staticmethod
    def _result(ok, rtt_ms=None, response=None, error=None, kind=None):
        return {"ok": ok, "rtt_ms": rtt_ms, "response": response,
                "error": error, "error_kind": kind}

    # ---------- reporting ----------

    def get_status(self):
        history = list(self.rtt_history)
        return {
            "name": self.name,
            "target": f"{self.host}:{self.port}",
            "connected": self.connected,
            "last_error": self.last_error,
            "stats": dict(self.stats),
            "rtt_last_ms": history[-1] if history else None,
            "rtt_avg_ms": (sum(history) / len(history)) if history else None,
            "rtt_max_ms": max(history) if history else None,
        }
