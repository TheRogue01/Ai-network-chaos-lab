"""Active probes: tiny real messages sent through a server's link once in a while."""

import threading
import time
from collections import deque

from network.tcp_client import TCPClient
from network.udp_client import UDPClient


def wait_for_ack(client, seq, timeout_s, stop_event=None):
    """Return the RTT (ms) of datagram `seq` once its ack arrives, or None on timeout."""
    return client.wait_for_ack(seq, timeout_s, stop_event)


class ProbeWorker:
    """Sends one probe per interval through a server node's link."""

    WINDOW = 10                    # how many recent probes feed the failure percentage
    UDP_RECREATE_AFTER = 500       # start a fresh probe session now and then

    def __init__(self, node, interval_s=1.0, timeout_s=1.5):
        self.node = node
        self.interval_s = interval_s
        self.timeout_s = timeout_s
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._window = deque(maxlen=self.WINDOW)
        self._latest = None
        self._tcp = None
        self._udp = None
        self._udp_generation = 0

    # ---------- lifecycle ----------

    def start(self):
        self._thread = threading.Thread(target=self._run, name=f"probe-{self.node.name}", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        if self._tcp:
            self._tcp.close()
        if self._udp:
            self._udp.close()

    def _run(self):
        while not self._stop.is_set():
            result = self._probe_once()
            with self._lock:
                self._window.append(result)
                self._latest = result
            self._stop.wait(self.interval_s)

    # ---------- one probe ----------

    def _result(self, ok, rtt_ms=None, error=None):
        return {"t": time.time(), "ok": ok, "rtt_ms": rtt_ms, "error": error}

    def _probe_once(self):
        try:
            if self.node.protocol == "tcp":
                return self._probe_tcp()
            return self._probe_udp()
        except Exception as exc:               # a probe must never kill the thread
            return self._result(False, error=f"probe error: {exc}")

    def _probe_tcp(self):
        if self._tcp is None:
            self._tcp = TCPClient(port=self.node.proxy_port, name=f"probe:{self.node.name}",
                                  timeout=self.timeout_s)
        client = self._tcp
        if not client.connected and not client.connect():
            return self._result(False, error=client.last_error)
        r = client.ping()
        if r["ok"]:
            return self._result(True, rtt_ms=r["rtt_ms"])
        return self._result(False, error=r["error"])

    def _probe_udp(self):
        if self._udp is None or self._udp.stats["sent"] >= self.UDP_RECREATE_AFTER:
            if self._udp:
                self._udp.close()
            self._udp_generation += 1
            self._udp = UDPClient(port=self.node.proxy_port, name=f"probe:{self.node.name}",
                                  session_id=f"probe-{self.node.name}-{self._udp_generation}")
        client = self._udp
        seq = client.send_next(payload_size=16)
        if seq is None:
            return self._result(False, error="send failed")
        rtt = wait_for_ack(client, seq, self.timeout_s, self._stop)
        if rtt is None:
            return self._result(False, error="no ack within timeout")
        return self._result(True, rtt_ms=rtt)

    # ---------- reading results ----------

    @property
    def tcp_connected(self):
        return self._tcp is not None and self._tcp.connected

    def snapshot(self):
        with self._lock:
            window = list(self._window)
            latest = self._latest
        failures = sum(1 for r in window if not r["ok"])
        return {
            "latest": latest,
            "window": len(window),
            "fail_pct": (100.0 * failures / len(window)) if window else None,
            "tcp_connected": self.tcp_connected,
        }
