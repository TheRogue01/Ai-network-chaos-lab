"""UDP client: numbered datagrams, bursts, and RTT measurement via acks.

Loss figures reported here are application-level (sequence-number based).

Memory stays bounded however long the client runs: only the most recent RTT_WINDOW
round-trip times are kept for statistics (totals are exact counters), and datagrams
still unanswered after PENDING_TTL_S seconds are forgotten (they count as not acked).
The client is safe to use from several threads at once.
"""

import json
import socket
import threading
import time
import uuid
from collections import deque

import config

MAX_DATAGRAM = 1400   # keep under a typical Ethernet MTU to avoid IP fragmentation
RTT_WINDOW = 2000     # recent round-trip times kept for avg/min/max/jitter
PENDING_TTL_S = 30.0  # forget unanswered datagrams after this long


class UDPClient:
    def __init__(self, host=config.HOST, port=config.UDP_SERVER_PORT,
                 name="udp-client", session_id=None):
        self.host = host
        self.port = port
        self.name = name
        self.session_id = session_id or uuid.uuid4().hex[:8]
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind((host, 0))
        self._sock.settimeout(0.2)
        self._next_seq = 1
        self._pending = {}          # seq -> perf_counter() at send time
        self._rtts = {}             # seq -> RTT in ms (only the most recent RTT_WINDOW)
        self._rtt_order = deque()   # seqs in the order their acks arrived
        self._last_purge = time.monotonic()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self.events = deque(maxlen=200)
        self.stats = {
            "sent": 0,
            "bytes_sent": 0,
            "acks_received": 0,
            "unreachable_signals": 0,   # Windows ICMP port-unreachable surfaced by the OS
            "errors": 0,
        }
        self._rx = threading.Thread(target=self._rx_loop, name=f"{name}-rx", daemon=True)
        self._rx.start()

    def _log(self, level, message):
        self.events.append(
            {"time": time.time(), "level": level, "source": self.name, "message": message}
        )

    # ---------- receiving acks ----------

    def _rx_loop(self):
        while not self._stop.is_set():
            try:
                data, _ = self._sock.recvfrom(65535)
            except socket.timeout:
                continue
            except ConnectionResetError:
                with self._lock:
                    self.stats["unreachable_signals"] += 1
                continue
            except OSError:
                break
            t = time.perf_counter()
            try:
                msg = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if (isinstance(msg, dict) and msg.get("type") == "ack"
                    and msg.get("session") == self.session_id):
                seq = msg.get("seq")
                with self._lock:
                    t0 = self._pending.pop(seq, None)
                    if t0 is not None:
                        self._rtts[seq] = (t - t0) * 1000.0
                        self._rtt_order.append(seq)
                        while len(self._rtt_order) > RTT_WINDOW:
                            self._rtts.pop(self._rtt_order.popleft(), None)
                        self.stats["acks_received"] += 1

    # ---------- sending ----------

    def send_datagram(self, seq, payload_size=64, text=None):
        """Send one data datagram with an explicit sequence number.

        Normal code uses send_next(). Tests use this to skip numbers on purpose.
        `text` replaces the filler payload (for messages typed by the user).
        """
        msg = {
            "type": "data",
            "session": self.session_id,
            "seq": seq,
            "sent_at": time.time(),
            "payload": text if text is not None else "x" * payload_size,
        }
        raw = json.dumps(msg).encode("utf-8")
        if len(raw) > MAX_DATAGRAM:
            raise ValueError(f"datagram too large ({len(raw)} > {MAX_DATAGRAM} bytes)")
        with self._lock:
            now = time.perf_counter()
            self._pending[seq] = now
            if time.monotonic() - self._last_purge > 5.0:
                self._purge_pending(now)
        try:
            self._sock.sendto(raw, (self.host, self.port))
        except OSError as exc:
            with self._lock:
                self._pending.pop(seq, None)
                self.stats["errors"] += 1
            self._log("error", f"send failed: {exc}")
            return None
        with self._lock:
            self.stats["sent"] += 1
            self.stats["bytes_sent"] += len(raw)
        return seq

    def _purge_pending(self, now):
        """Forget datagrams that have waited longer than PENDING_TTL_S. Call with the lock held."""
        cutoff = now - PENDING_TTL_S
        for seq in [s for s, t0 in self._pending.items() if t0 < cutoff]:
            del self._pending[seq]
        self._last_purge = time.monotonic()

    def send_next(self, payload_size=64, text=None):
        with self._lock:
            seq = self._next_seq
            self._next_seq += 1
        return self.send_datagram(seq, payload_size, text=text)

    def wait_for_ack(self, seq, timeout_s, stop_event=None):
        """Return the RTT (ms) of datagram `seq` once its ack arrives, or None on timeout."""
        deadline = time.monotonic() + timeout_s
        while True:
            with self._lock:
                rtt = self._rtts.get(seq)
            if rtt is not None:
                return rtt
            if time.monotonic() >= deadline:
                return None
            if stop_event is not None:
                if stop_event.wait(0.005):
                    return None
            else:
                time.sleep(0.005)

    def finish(self, total_sent=None):
        """Tell the server how many datagrams were sent.

        Sent three times because this control message can be lost too.
        """
        if total_sent is None:
            with self._lock:
                total_sent = self._next_seq - 1
        raw = json.dumps({"type": "end", "session": self.session_id,
                          "total_sent": total_sent}).encode("utf-8")
        for _ in range(3):
            try:
                self._sock.sendto(raw, (self.host, self.port))
            except OSError:
                pass
            time.sleep(0.005)

    def send_burst(self, count, interval_s=0.0, payload_size=64, ack_wait_s=1.0):
        """Send `count` numbered datagrams, then the end message, then wait for acks."""
        for _ in range(count):
            self.send_next(payload_size)
            if interval_s > 0:
                time.sleep(interval_s)
        self.finish()
        deadline = time.time() + ack_wait_s
        while time.time() < deadline:
            with self._lock:
                if not self._pending:
                    break
            time.sleep(0.01)
        return self.get_summary()

    # ---------- reporting ----------

    def get_summary(self):
        with self._lock:
            rtts = [self._rtts[k] for k in sorted(self._rtts)]     # at most RTT_WINDOW values
            sent = self.stats["sent"]
            acks = self.stats["acks_received"]
            jitter = None
            if len(rtts) > 1:
                diffs = [abs(rtts[i] - rtts[i - 1]) for i in range(1, len(rtts))]
                jitter = sum(diffs) / len(diffs)
            return {
                "session": self.session_id,
                "sent": sent,
                "acks_received": acks,
                # Counts a loss in EITHER direction (datagram or its ack).
                # The server-side report is the authoritative delivery figure.
                "ack_loss_pct": (100.0 * (sent - acks) / sent) if sent else 0.0,
                "rtt_avg_ms": (sum(rtts) / len(rtts)) if rtts else None,
                "rtt_min_ms": min(rtts) if rtts else None,
                "rtt_max_ms": max(rtts) if rtts else None,
                "rtt_jitter_ms": jitter,
                "unreachable_signals": self.stats["unreachable_signals"],
            }

    def close(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._rx.join(timeout=2)
