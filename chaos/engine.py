"""Chaos engine: holds the current "problems" and makes per-message decisions.

All effects are application-level and apply only to traffic that passes
through our own chaos proxies on the loopback interface.
"""

import random
import threading
import time
from collections import deque

DEFAULTS = {
    "latency_ms": 0.0,
    "jitter_ms": 0.0,
    "udp_drop_pct": 0.0,
    "rate_limit_msgs_per_s": None,   # None = unlimited
    "link_up": True,
}


class TokenBucket:
    """Message-rate limiter. rate=None means unlimited.

    try_acquire() -> True/False immediately (used for UDP policing).
    acquire()     -> blocks until a token is free (used for TCP shaping).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._rate = None
        self._capacity = 1.0
        self._tokens = 1.0
        self._last = time.monotonic()

    def set_rate(self, rate):
        with self._lock:
            self._rate = rate
            if rate:
                self._capacity = max(1.0, rate * 0.1)   # about 0.1 s worth of burst
                self._tokens = self._capacity
                self._last = time.monotonic()

    def _refill(self):
        now = time.monotonic()
        self._tokens = min(self._capacity, self._tokens + (now - self._last) * self._rate)
        self._last = now

    def try_acquire(self):
        with self._lock:
            if self._rate is None:
                return True
            self._refill()
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return True
            return False

    def acquire(self, stop_event=None):
        """Wait for a token. Returns False if stop_event was set while waiting."""
        while True:
            with self._lock:
                if self._rate is None:
                    return True
                self._refill()
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return True
                wait = (1.0 - self._tokens) / self._rate
            if stop_event is not None and stop_event.wait(min(wait, 0.05)):
                return False
            if stop_event is None:
                time.sleep(min(wait, 0.05))


class ChaosEngine:
    def __init__(self, seed=None, name="chaos-engine"):
        self.name = name
        self._lock = threading.RLock()
        self._rng = random.Random(seed)
        self._cfg = dict(DEFAULTS)
        self._stats = self._empty_stats()
        self._listeners = []
        self.limiter = TokenBucket()
        self.events = deque(maxlen=200)
        self.history = deque(maxlen=500)   # recent configuration changes (bounded)

    @staticmethod
    def _empty_stats():
        return {
            "udp_evaluated": 0,
            "udp_dropped_random": 0,
            "udp_dropped_rate_limit": 0,
            "udp_dropped_link_down": 0,
        }

    # ---------- validation ----------

    @staticmethod
    def _number(value, name, low, high):
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a number") from None
        if not (low <= number <= high):
            raise ValueError(f"{name} must be between {low} and {high}")
        return number

    # ---------- change notifications ----------

    def subscribe(self, callback):
        with self._lock:
            self._listeners.append(callback)

    def unsubscribe(self, callback):
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def _apply(self, changes, action, message, level="warning"):
        with self._lock:
            self._cfg.update(changes)
            snapshot = dict(self._cfg)
            now = time.time()
            self.events.append({"time": now, "level": level, "source": self.name, "message": message})
            self.history.append({"time": now, "action": action, "config": snapshot})
            listeners = list(self._listeners)
        for callback in listeners:       # called outside the lock to avoid deadlocks
            try:
                callback(snapshot)
            except Exception:
                pass

    # ---------- the chaos controls ----------

    def set_latency(self, ms):
        ms = self._number(ms, "latency_ms", 0, 10_000)
        self._apply({"latency_ms": ms}, "set_latency", f"latency set to {ms:g} ms")

    def set_jitter(self, ms):
        ms = self._number(ms, "jitter_ms", 0, 5_000)
        self._apply({"jitter_ms": ms}, "set_jitter", f"jitter set to {ms:g} ms")

    def set_udp_drop(self, pct):
        pct = self._number(pct, "udp_drop_pct", 0, 100)
        self._apply({"udp_drop_pct": pct}, "set_udp_drop",
                    f"simulated UDP message drop set to {pct:g}% (application-level)")

    def set_rate_limit(self, msgs_per_s):
        """None or 0 removes the limit."""
        if msgs_per_s is None or msgs_per_s == 0:
            rate = None
        else:
            rate = self._number(msgs_per_s, "rate_limit_msgs_per_s", 0.001, 100_000)
        self.limiter.set_rate(rate)
        text = "rate limit removed" if rate is None else f"rate limit set to {rate:g} messages/s"
        self._apply({"rate_limit_msgs_per_s": rate}, "set_rate_limit", text)

    def set_link(self, up):
        up = bool(up)
        text = "lab link restored" if up else "lab link DISCONNECTED"
        self._apply({"link_up": up}, "set_link", text, level="info" if up else "error")

    def clear_all(self):
        """Remove every simulated problem (the 'everything is healthy' state)."""
        self.limiter.set_rate(None)
        self._apply(dict(DEFAULTS), "clear_all", "all simulated problems cleared", level="info")

    def reseed(self, seed):
        with self._lock:
            self._rng = random.Random(seed)

    # ---------- decisions used by the proxies ----------

    @property
    def link_up(self):
        with self._lock:
            return self._cfg["link_up"]

    def forward_delay_s(self):
        """Seconds to wait before forwarding one message."""
        with self._lock:
            latency = self._cfg["latency_ms"]
            jitter = self._cfg["jitter_ms"]
            extra = self._rng.uniform(0.0, jitter) if jitter > 0 else 0.0
        return (latency + extra) / 1000.0

    def udp_decision(self):
        """Decide the fate of one UDP datagram.

        Returns None (forward it) or the reason it is dropped:
        "link_down", "random" or "rate_limit".
        """
        with self._lock:
            self._stats["udp_evaluated"] += 1
            if not self._cfg["link_up"]:
                self._stats["udp_dropped_link_down"] += 1
                return "link_down"
            pct = self._cfg["udp_drop_pct"]
            if pct > 0 and self._rng.random() * 100.0 < pct:
                self._stats["udp_dropped_random"] += 1
                return "random"
        if not self.limiter.try_acquire():
            with self._lock:
                self._stats["udp_dropped_rate_limit"] += 1
            return "rate_limit"
        return None

    # ---------- reporting ----------

    def get_config(self):
        with self._lock:
            return dict(self._cfg)

    def is_clean(self):
        return self.get_config() == DEFAULTS

    def get_stats(self):
        with self._lock:
            stats = dict(self._stats)
        stats["udp_dropped_total"] = (
            stats["udp_dropped_random"]
            + stats["udp_dropped_rate_limit"]
            + stats["udp_dropped_link_down"]
        )
        return stats

    def reset_stats(self):
        with self._lock:
            self._stats = self._empty_stats()
