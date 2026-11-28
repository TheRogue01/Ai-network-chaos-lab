"""HistoryRecorder: saves new data from the running app into the SQLite store.

It watches objects the app already has (runner history, recovery flow, recovery gate,
metrics collector, investigation registry) and writes anything new or changed.

Each item is saved on its own: if one record cannot be saved, the others still are,
the failure is retried on the next round, and the latest problem is kept in
`last_error` (shown on the Reports page) instead of disappearing silently.
"""

import threading
import time
import uuid

from history import registry


class HistoryRecorder:
    def __init__(self, store, collector, runner, flow, gate, interval_s=5.0,
                 retention_days=7, session_id=None):
        self.store = store
        self.collector = collector
        self.runner = runner
        self.flow = flow
        self.gate = gate
        self.interval_s = interval_s
        self.retention_days = retention_days
        self.session_id = session_id or uuid.uuid4().hex[:8]
        self._lock = threading.RLock()
        self._saved_experiments = set()
        self._last_sample_t = {}
        self._signatures = {}
        self._last_prune = 0.0
        self._stop = threading.Event()
        self._thread = None
        self.last_error = None            # (time, message) of the most recent failed save
        self.failed_saves = 0

    # ---------- lifecycle ----------

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="history-recorder", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        try:
            self.sync()                   # final save
        except Exception:
            pass

    def _run(self):
        while not self._stop.is_set():
            try:
                self.sync()
            except Exception as exc:              # never let the background thread die
                self._record_error("saving", exc)
            self._stop.wait(self.interval_s)

    def _record_error(self, what, exc):
        self.failed_saves += 1
        self.last_error = (time.time(), f"{what}: {type(exc).__name__}: {exc}")

    def _attempt(self, what, fn):
        """Run one save. Returns True if it worked; a failure is recorded, not raised."""
        try:
            fn()
            return True
        except Exception as exc:
            self._record_error(what, exc)
            return False

    # ---------- the actual saving ----------

    def sync(self):
        """Save everything new. Returns how many rows of each kind were written."""
        with self._lock:
            added = {"experiments": 0, "samples": 0, "events": 0,
                     "investigations": 0, "recovery_actions": 0}

            for result in list(self.runner.history):
                if result["id"] not in self._saved_experiments:
                    if self._attempt(f"experiment {result['id']}", lambda r=result: self.store.save_experiment(r)):
                        self._saved_experiments.add(result["id"])
                        added["experiments"] += 1

            for server in self.collector.store.servers():
                last = self._last_sample_t.get(server, 0.0)
                new = [s for s in self.collector.store.get_series(server) if s["t"] > last]
                if new and self._attempt(f"metric samples of {server}",
                                         lambda n=new: self.store.save_metric_samples(n)):
                    self._last_sample_t[server] = max(s["t"] for s in new)
                    added["samples"] += len(new)

            saved_events = []
            if self._attempt("events", lambda: saved_events.append(
                    self.store.save_events(self.collector.get_events(limit=200)))):
                added["events"] = saved_events[0]

            proposal_to_investigation = {}
            for inv in registry.investigations():
                for pid in inv.proposal_ids:
                    proposal_to_investigation[pid] = inv.id
                data = inv.to_dict()
                signature = (len(data["reports"]), len(data["evidence"]), data["finished_at"],
                             data["stop_reason"], len(data["events"]))
                if self._signatures.get(("investigation", inv.id)) != signature:
                    if self._attempt(f"investigation {inv.id}",
                                     lambda d=data: self.store.save_investigation(d, self.session_id)):
                        self._signatures[("investigation", inv.id)] = signature
                        added["investigations"] += 1

            for p in self.gate.all():
                result = self.flow.result_for_proposal(p["id"])
                signature = (p["status"],
                             result["verdict"] if result else None,
                             result["explained"] if result else None)
                if self._signatures.get(("recovery", p["id"])) == signature:
                    continue
                record = {
                    "session_id": self.session_id,
                    "proposal_id": p["id"],
                    "investigation_id": (result or {}).get("investigation_id")
                                        or proposal_to_investigation.get(p["id"]),
                    "action": p["action"], "server": p["server"], "title": p["title"],
                    "reason": p["reason"], "status": p["status"],
                    "created_at": p["created_at"], "decided_at": p["decided_at"],
                    "decided_by": p["decided_by"], "action_result": p["result"],
                    "verdict": result["verdict"] if result else None,
                    "explanation": result["explanation"] if result else None,
                    "comparison": result["comparison"] if result else None,
                    "before_after": {"before": result["before"], "after": result["after"]} if result else None,
                    "evidence_ids": result["evidence_ids"] if result else None,
                }
                if self._attempt(f"recovery action {p['id']}",
                                 lambda r=record: self.store.save_recovery_action(r)):
                    self._signatures[("recovery", p["id"])] = signature
                    added["recovery_actions"] += 1

            if time.time() - self._last_prune > 3600:
                if self._attempt("pruning old samples", lambda: self.store.prune(self.retention_days)):
                    self._last_prune = time.time()
            return added
