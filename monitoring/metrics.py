"""MetricsStore (time series) and MetricsCollector (background sampler)."""

import threading
import time
from collections import deque

import pandas as pd

from monitoring.probes import ProbeWorker
from monitoring.stats import counter_delta


def _copy_events(dq):
    try:
        return list(dq)
    except RuntimeError:       # deque changed while copying: skip this round
        return []


class MetricsStore:
    """Thread-safe ring buffers of samples, one series per server plus a global series."""

    def __init__(self, history=900):
        self._lock = threading.RLock()
        self._history = history
        self._series = {}
        self._global = deque(maxlen=history)

    def append(self, server, sample):
        with self._lock:
            self._series.setdefault(server, deque(maxlen=self._history)).append(sample)

    def append_global(self, sample):
        with self._lock:
            self._global.append(sample)

    def servers(self):
        with self._lock:
            return list(self._series.keys())

    def get_series(self, server, limit=None):
        with self._lock:
            data = list(self._series.get(server, []))
        return data[-limit:] if limit else data

    def latest(self, server):
        with self._lock:
            series = self._series.get(server)
            return series[-1] if series else None

    def get_global(self, limit=None):
        with self._lock:
            data = list(self._global)
        return data[-limit:] if limit else data

    def to_dataframe(self, server, limit=None):
        df = pd.DataFrame(self.get_series(server, limit))
        if not df.empty:
            df["time"] = pd.to_datetime(df["t"], unit="s")
        return df

    def clear(self):
        with self._lock:
            self._series.clear()
            self._global.clear()


class MetricsCollector:
    """Samples every server link on a timer and stores the results.

    probe_interval_s=None disables the active probes (health is then just online/offline).
    slow_rtt_ms is a display threshold for the 'degraded' health label.
    """

    def __init__(self, lab, interval_s=1.0, probe_interval_s=1.0, probe_timeout_s=1.5,
                 slow_rtt_ms=250.0, history=900):
        self.lab = lab
        self.interval_s = interval_s
        self.probe_interval_s = probe_interval_s
        self.probe_timeout_s = probe_timeout_s
        self.slow_rtt_ms = slow_rtt_ms
        self.store = MetricsStore(history)
        self._lock = threading.RLock()
        self._workers = {}
        self._prev = {}
        self._thread = None
        self._stop = threading.Event()

    # ---------- lifecycle ----------

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="metrics-collector", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        with self._lock:
            for worker in self._workers.values():
                worker.stop()
            self._workers.clear()

    def reset(self):
        """Forget history (use at the start of an experiment)."""
        with self._lock:
            self.store.clear()
            self._prev.clear()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.sample_once()
            except Exception:
                pass
            self._stop.wait(self.interval_s)

    # ---------- probe workers ----------

    def _sync_workers(self):
        if self.probe_interval_s is None:
            for worker in self._workers.values():
                worker.stop()
            self._workers.clear()
            return
        nodes = {n.name: n for n in self._links()}
        for name in list(self._workers):
            if name not in nodes or self._workers[name].node is not nodes[name]:
                self._workers.pop(name).stop()
        for name, node in nodes.items():
            if name not in self._workers:
                worker = ProbeWorker(node, self.probe_interval_s, self.probe_timeout_s)
                worker.start()
                self._workers[name] = worker

    def _links(self):
        """Servers and routers (routers exist only in multi-hop labs)."""
        links = getattr(self.lab, "links", None)
        return links() if links else self.lab.servers()

    # ---------- sampling ----------

    def sample_once(self):
        with self._lock:
            self._sync_workers()
            now = time.time()
            mono = time.monotonic()
            total_bps, errors_total = 0.0, 0
            for node in self._links():
                sample = self._sample_server(node, now, mono)
                self.store.append(node.name, sample)
                total_bps += sample["bytes_per_s"] or 0.0
                errors_total += sample["errors_total"]
            summary = self.lab.get_summary()
            self.store.append_global({
                "t": now,
                "servers_online": summary["servers_online"],
                "servers_total": summary["servers_total"],
                "clients_active": summary["clients_active"],
                "clients_total": summary["clients_total"],
                "total_bytes_per_s": total_bps,
                "errors_total": errors_total,
            })

    def _sample_server(self, node, now, mono):
        """One sample for a server, or for a router (then the counters are the router hop's own)."""
        status = node.status
        px_status = node.proxy.get_status()
        px = px_status["stats"]
        eng = node.engine.get_stats()
        worker = self._workers.get(node.name)
        probe = worker.snapshot() if worker else None
        is_router = getattr(node, "kind", "server") == "router"

        if is_router:
            probe_conn = 1 if (probe and probe["tcp_connected"]) else 0
            if node.protocol == "tcp":
                counters = {"bytes": px["bytes_to_server"] + px["bytes_to_client"],
                            "delivered": px["frames_to_server"], "offered": None, "dropped": 0, "evaluated": 0}
                connections = max(0, px_status["active_connections"] - probe_conn)
                errors = px["upstream_failures"]
            else:
                counters = {"bytes": px["bytes_received"], "delivered": px["datagrams_forwarded"],
                            "offered": px["datagrams_received"], "dropped": eng["udp_dropped_total"],
                            "evaluated": eng["udp_evaluated"]}
                connections = max(0, px_status.get("active_mappings", 0) - (1 if probe else 0))
                errors = px["send_errors"]
        elif node.protocol == "tcp":
            srv = node.server.get_status()
            counters = {
                "bytes": px["bytes_to_server"] + px["bytes_to_client"],
                "delivered": px["frames_to_server"],
                "offered": None,
                "dropped": 0,
                "evaluated": 0,
            }
            probe_conn = 1 if (probe and probe["tcp_connected"]) else 0
            connections = max(0, srv["active_connections"] - probe_conn)
            errors = srv["stats"]["errors"] + px["upstream_failures"]
        else:
            srv = node.server.get_status()
            counters = {
                "bytes": px["bytes_received"],
                "delivered": srv["stats"]["datagrams_received"],
                "offered": px["datagrams_received"],
                "dropped": eng["udp_dropped_total"],
                "evaluated": eng["udp_evaluated"],
            }
            connections = len([s for s in srv["sessions"] if not s["session"].startswith("probe-")])
            errors = srv["stats"]["errors"] + px["send_errors"]

        bytes_per_s = delivered_per_s = offered_per_s = udp_loss = None
        prev = self._prev.get(node.name)
        if prev is not None:
            dt = mono - prev["mono"]
            if dt > 0:
                d = {k: counter_delta(v, prev["counters"][k])
                     for k, v in counters.items() if v is not None}
                bytes_per_s = d["bytes"] / dt
                delivered_per_s = d["delivered"] / dt
                if "offered" in d:
                    offered_per_s = d["offered"] / dt
                if d["evaluated"] > 0:
                    udp_loss = 100.0 * d["dropped"] / d["evaluated"]
        self._prev[node.name] = {"mono": mono, "counters": counters}

        latest = probe["latest"] if probe else None
        probe_ok = latest["ok"] if latest else None
        probe_rtt = latest["rtt_ms"] if (latest and latest["ok"]) else None
        probe_error = latest["error"] if latest else None
        probe_age = (now - latest["t"]) if latest else None
        fail_pct = probe["fail_pct"] if probe else None

        if status == "offline":
            health = "offline"
        elif probe is None:
            health = "online"
        elif latest is None:
            health = "unknown"
        elif not latest["ok"]:
            health = "unreachable"
        elif (fail_pct or 0) > 0 or (probe_rtt is not None and probe_rtt >= self.slow_rtt_ms):
            health = "degraded"
        else:
            health = "healthy"

        cfg = node.engine.get_config()
        return {
            "t": now,
            "server": node.name,
            "kind": "router" if is_router else "server",
            "protocol": node.protocol,
            "status": status,
            "link_state": node.link_state,
            "health": health,
            "probe_ok": probe_ok,
            "probe_rtt_ms": probe_rtt,
            "probe_error": probe_error,
            "probe_age_s": probe_age,
            "probe_fail_pct": fail_pct,
            "bytes_per_s": bytes_per_s,
            "delivered_msgs_per_s": delivered_per_s,
            "offered_msgs_per_s": offered_per_s,
            "udp_loss_pct": udp_loss,
            "udp_dropped_total": eng["udp_dropped_total"],
            "connections": connections,
            "errors_total": errors,
            "cfg_latency_ms": cfg["latency_ms"],
            "cfg_jitter_ms": cfg["jitter_ms"],
            "cfg_udp_drop_pct": cfg["udp_drop_pct"],
            "cfg_rate_limit_msgs_per_s": cfg["rate_limit_msgs_per_s"],
            "cfg_link_up": cfg["link_up"],
        }

    # ---------- reading ----------

    def latest_all(self):
        return {name: self.store.latest(name) for name in self.store.servers()}

    def get_events(self, limit=100):
        """Events from every server, link, chaos engine and client, newest first."""
        events = []
        for node in self.lab.servers():
            events += _copy_events(node.server.events)
            events += _copy_events(node.proxy.events)
            events += _copy_events(node.engine.events)
        for node in (self.lab.routers() if hasattr(self.lab, "routers") else []):
            events += _copy_events(node.proxy.events)
            events += _copy_events(node.engine.events)
        for node in self.lab.clients():
            if node.client is not None:
                events += _copy_events(node.client.events)
        events.sort(key=lambda e: e["time"], reverse=True)
        return events[:limit]
