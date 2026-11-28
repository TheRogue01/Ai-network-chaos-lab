"""UDP server for the lab with per-session delivery statistics.

Datagram format (JSON, one datagram = one message):
  {"type": "data", "session": id, "seq": n, "sent_at": t, "payload": "..."}
  {"type": "end",  "session": id, "total_sent": n}
The server replies to every "data" datagram with an ack (if send_acks=True):
  {"type": "ack", "session": id, "seq": n, "sent_at": t, "server_time": t2}

Robustness limits (a lab never needs more, and they stop one bad datagram from
freezing the server): sequence numbers and totals above MAX_SEQ are rejected, at
most MAX_SESSIONS sessions are kept (the least recently used is forgotten first),
and a report lists at most MISSING_LIST_LIMIT missing numbers (the count is exact).
"""

import json
import socket
import threading
import time
from collections import deque

import config
from network.tcp_server import make_listening_socket

MAX_SEQ = 1_000_000
MAX_SESSIONS = 256
MISSING_LIST_LIMIT = 1000

EXPECTED_FROM_CALLER = "caller"
EXPECTED_FROM_END_MESSAGE = "client_end_message"
EXPECTED_FROM_HIGHEST = "highest_seq_seen"


class UDPServer:
    def __init__(self, host=config.HOST, port=config.UDP_SERVER_PORT,
                 name="udp-server", send_acks=True):
        self.host = host
        self.port = port
        self.name = name
        self.send_acks = send_acks
        self._sock = None
        self._thread = None
        self._running = threading.Event()
        self._lock = threading.RLock()
        self._sessions = {}
        self._started_at = None
        self.events = deque(maxlen=200)
        self.stats = self._empty_stats()

    @staticmethod
    def _empty_stats():
        return {
            "datagrams_received": 0,
            "bytes_received": 0,
            "acks_sent": 0,
            "errors": 0,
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
        sock = make_listening_socket(socket.SOCK_DGRAM, self.host, self.port)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)  # 1 MB receive buffer
        except OSError:
            pass
        if hasattr(socket, "SIO_UDP_CONNRESET"):
            # Windows: stop recvfrom() from raising errors caused by ICMP "port unreachable"
            try:
                sock.ioctl(socket.SIO_UDP_CONNRESET, False)
            except (OSError, ValueError):
                pass
        self.port = sock.getsockname()[1]
        sock.settimeout(0.2)
        self._sock = sock
        with self._lock:
            self.stats = self._empty_stats()
            self._sessions = {}
            self._started_at = time.time()
        self._running.set()
        self._thread = threading.Thread(target=self._recv_loop, name=f"{self.name}-recv", daemon=True)
        self._thread.start()
        self._log("info", f"UDP server started on {self.host}:{self.port}")

    def stop(self):
        if not self.is_running:
            return
        self._running.clear()
        try:
            self._sock.close()
        except OSError:
            pass
        if self._thread:
            self._thread.join(timeout=2)
        self._log("warning", "UDP server stopped")

    def reset_sessions(self):
        with self._lock:
            self._sessions = {}
            self.stats = self._empty_stats()

    # ---------- receiving ----------

    def _recv_loop(self):
        while self._running.is_set():
            try:
                data, addr = self._sock.recvfrom(65535)
            except socket.timeout:
                continue
            except ConnectionResetError:
                continue
            except OSError:
                break
            self._handle_datagram(data, addr)

    def _session(self, sid):
        """Get or create a session record. Call with the lock held."""
        if sid in self._sessions:
            self._sessions[sid] = self._sessions.pop(sid)      # mark as most recently used
        else:
            while len(self._sessions) >= MAX_SESSIONS:
                self._sessions.pop(next(iter(self._sessions)))  # forget the least recently used
            self._sessions[sid] = {
                "received": set(),
                "datagrams": 0,
                "duplicates": 0,
                "out_of_order": 0,
                "highest": 0,
                "bytes": 0,
                "expected_total": None,
                "delays_ms": deque(maxlen=2000),
                "first_at": None,
                "last_at": None,
            }
        return self._sessions[sid]

    def _count_error(self, message):
        with self._lock:
            self.stats["errors"] += 1
        self._log("warning", message)

    def _handle_datagram(self, data, addr):
        now = time.time()
        with self._lock:
            self.stats["datagrams_received"] += 1
            self.stats["bytes_received"] += len(data)

        try:
            msg = json.loads(data.decode("utf-8"))
            if not isinstance(msg, dict):
                raise ValueError("not a JSON object")
        except (UnicodeDecodeError, ValueError):
            self._count_error(f"malformed datagram from {addr[0]}:{addr[1]}")
            return

        mtype = msg.get("type")
        sid = msg.get("session")
        if not isinstance(sid, (str, int)) or isinstance(sid, bool) or len(str(sid)) > 64:
            sid = None
        if sid is None or mtype not in ("data", "end"):
            self._count_error(f"unknown datagram type from {addr[0]}:{addr[1]}")
            return

        if mtype == "end":
            total = msg.get("total_sent")
            if isinstance(total, int) and not isinstance(total, bool) and 0 <= total <= MAX_SEQ:
                with self._lock:
                    self._session(sid)["expected_total"] = total
            return

        seq = msg.get("seq")
        if not isinstance(seq, int) or isinstance(seq, bool) or not (1 <= seq <= MAX_SEQ):
            self._count_error("datagram with invalid sequence number")
            return
        sent_at = msg.get("sent_at")

        with self._lock:
            s = self._session(sid)
            s["datagrams"] += 1
            s["bytes"] += len(data)
            if s["first_at"] is None:
                s["first_at"] = now
            s["last_at"] = now
            if seq in s["received"]:
                s["duplicates"] += 1
            else:
                if seq < s["highest"]:
                    s["out_of_order"] += 1
                s["received"].add(seq)
            s["highest"] = max(s["highest"], seq)
            if isinstance(sent_at, (int, float)):
                s["delays_ms"].append(max(0.0, (now - sent_at) * 1000.0))

        if self.send_acks:
            ack = {"type": "ack", "session": sid, "seq": seq,
                   "sent_at": sent_at, "server_time": now}
            try:
                self._sock.sendto(json.dumps(ack).encode("utf-8"), addr)
                with self._lock:
                    self.stats["acks_sent"] += 1
            except OSError:
                pass

    # ---------- reporting ----------

    def get_session_report(self, sid, expected_total=None):
        """Delivery report for one session. Returns None if the session is unknown.

        expected_total priority: argument > client's end message > highest seq seen.
        With only the highest seq, lost messages at the very end are invisible.
        """
        with self._lock:
            s = self._sessions.get(sid)
            if s is None:
                return None
            if expected_total is not None:
                expected, source = expected_total, EXPECTED_FROM_CALLER
            elif s["expected_total"] is not None:
                expected, source = s["expected_total"], EXPECTED_FROM_END_MESSAGE
            else:
                expected, source = s["highest"], EXPECTED_FROM_HIGHEST
            expected = max(0, min(int(expected), MAX_SEQ))
            received = s["received"]
            unique = sum(1 for q in received if q <= expected)
            missing_count = expected - unique
            missing = []
            if missing_count:
                for q in range(1, expected + 1):         # stops early once the list is full
                    if q not in received:
                        missing.append(q)
                        if len(missing) >= MISSING_LIST_LIMIT:
                            break
            delays = list(s["delays_ms"])
            return {
                "session": sid,
                "expected": expected,
                "expected_source": source,
                "received_unique": unique,
                "missing": missing,
                "missing_count": missing_count,
                "missing_list_truncated": missing_count > len(missing),
                "loss_pct": (100.0 * missing_count / expected) if expected else 0.0,
                "duplicates": s["duplicates"],
                "out_of_order": s["out_of_order"],
                "datagrams_total": s["datagrams"],
                "bytes": s["bytes"],
                "delay_avg_ms": (sum(delays) / len(delays)) if delays else None,
                "delay_max_ms": max(delays) if delays else None,
            }

    def get_status(self):
        with self._lock:
            return {
                "name": self.name,
                "host": self.host,
                "port": self.port,
                "running": self.is_running,
                "uptime_s": (time.time() - self._started_at) if self._started_at and self.is_running else 0.0,
                "stats": dict(self.stats),
                "sessions": [
                    {"session": sid, "received_unique": len(s["received"]), "highest": s["highest"]}
                    for sid, s in self._sessions.items()
                ],
            }
