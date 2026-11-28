"""SQLite history store: experiments, investigations, recovery actions, metrics, events."""

import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from experiments.runner import format_value

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS experiments (
    id TEXT PRIMARY KEY,
    scenario_id TEXT, scenario_name TEXT, description TEXT, expectation TEXT,
    protocol TEXT, target_server TEXT, seed INTEGER,
    params TEXT, config_applied TEXT, server_stopped INTEGER,
    started_at REAL, finished_at REAL, duration_s REAL,
    baseline TEXT, problem TEXT, recovery TEXT, comparison TEXT,
    effect_observed INTEGER, effect_text TEXT,
    recovery_verified INTEGER, verify_text TEXT,
    problem_left_active INTEGER, link_counters TEXT,
    timeline TEXT, events TEXT, basis TEXT
);
CREATE INDEX IF NOT EXISTS idx_experiments_started ON experiments (started_at);

CREATE TABLE IF NOT EXISTS experiment_metrics (
    experiment_id TEXT, label TEXT, unit TEXT,
    baseline REAL, problem REAL, recovery REAL,
    baseline_text TEXT, problem_text TEXT, recovery_text TEXT,
    PRIMARY KEY (experiment_id, label)
);

CREATE TABLE IF NOT EXISTS investigations (
    id TEXT PRIMARY KEY,
    session_id TEXT, question TEXT, model TEXT,
    started_at REAL, finished_at REAL, stop_reason TEXT, error TEXT,
    tool_calls INTEGER, input_tokens INTEGER, output_tokens INTEGER, est_cost_usd REAL,
    reports TEXT, evidence TEXT, proposal_ids TEXT, events TEXT, saved_at REAL
);

CREATE TABLE IF NOT EXISTS recovery_actions (
    session_id TEXT, proposal_id TEXT, investigation_id TEXT,
    action TEXT, server TEXT, title TEXT, reason TEXT, status TEXT,
    created_at REAL, decided_at REAL, decided_by TEXT, action_result TEXT,
    verdict TEXT, explanation TEXT, comparison TEXT, before_after TEXT, evidence_ids TEXT,
    PRIMARY KEY (session_id, proposal_id)
);

CREATE TABLE IF NOT EXISTS metric_samples (
    t REAL, server TEXT, protocol TEXT, status TEXT, health TEXT,
    probe_rtt_ms REAL, probe_ok INTEGER, bytes_per_s REAL,
    delivered_msgs_per_s REAL, offered_msgs_per_s REAL, udp_loss_pct REAL,
    connections INTEGER, errors_total INTEGER,
    cfg_latency_ms REAL, cfg_jitter_ms REAL, cfg_udp_drop_pct REAL,
    cfg_rate_limit_msgs_per_s REAL, cfg_link_up INTEGER,
    PRIMARY KEY (server, t)
);
CREATE INDEX IF NOT EXISTS idx_samples_t ON metric_samples (t);

CREATE TABLE IF NOT EXISTS events (
    t REAL, level TEXT, source TEXT, message TEXT,
    UNIQUE (t, source, message)
);
CREATE INDEX IF NOT EXISTS idx_events_t ON events (t);
"""

SAMPLE_COLUMNS = [
    "t", "server", "protocol", "status", "health", "probe_rtt_ms", "probe_ok", "bytes_per_s",
    "delivered_msgs_per_s", "offered_msgs_per_s", "udp_loss_pct", "connections", "errors_total",
    "cfg_latency_ms", "cfg_jitter_ms", "cfg_udp_drop_pct", "cfg_rate_limit_msgs_per_s", "cfg_link_up",
]
EXPERIMENT_JSON = ("params", "config_applied", "baseline", "problem", "recovery", "comparison",
                   "link_counters", "timeline", "events")
CSV_KINDS = ("experiments", "experiment_metrics", "investigations", "recovery_actions",
             "metric_samples", "events")


def _j(value):
    return None if value is None else json.dumps(value, default=str)


def _l(text):
    return None if text is None else json.loads(text)


def _b(value):
    return None if value is None else int(bool(value))


def _num(value):
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _iso(t):
    return "" if t is None else datetime.fromtimestamp(t).isoformat(sep=" ", timespec="seconds")


class HistoryStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            self._db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                             (str(SCHEMA_VERSION),))
            self._db.commit()

    def close(self):
        with self._lock:
            self._db.close()

    # ---------- small helpers ----------

    def _read(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, params).fetchall()]

    def _upsert(self, table, row):
        columns = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        self._db.execute(f"INSERT OR REPLACE INTO {table} ({columns}) VALUES ({marks})", tuple(row.values()))

    def get_meta(self, key):
        rows = self._read("SELECT value FROM meta WHERE key = ?", (key,))
        return rows[0]["value"] if rows else None

    # =================================================================
    # experiments
    # =================================================================

    def save_experiment(self, r):
        row = {
            "id": r["id"], "scenario_id": r["scenario_id"], "scenario_name": r["scenario_name"],
            "description": r.get("description"), "expectation": r.get("expectation"),
            "protocol": r.get("protocol"), "target_server": r.get("target_server"), "seed": r.get("seed"),
            "params": _j(r.get("params")), "config_applied": _j(r.get("config_applied")),
            "server_stopped": _b(r.get("server_stopped")),
            "started_at": r.get("started_at"), "finished_at": r.get("finished_at"),
            "duration_s": r.get("duration_s"),
            "baseline": _j(r.get("baseline")), "problem": _j(r.get("problem")),
            "recovery": _j(r.get("recovery")), "comparison": _j(r.get("comparison")),
            "effect_observed": _b(r.get("effect_observed")), "effect_text": r.get("effect_text"),
            "recovery_verified": _b(r.get("recovery_verified")), "verify_text": r.get("verify_text"),
            "problem_left_active": _b(r.get("problem_left_active")),
            "link_counters": _j(r.get("link_counters")),
            "timeline": _j(r.get("timeline")), "events": _j(r.get("events")), "basis": r.get("basis"),
        }
        with self._lock:
            self._upsert("experiments", row)
            self._db.execute("DELETE FROM experiment_metrics WHERE experiment_id = ?", (r["id"],))
            for m in r.get("comparison") or []:
                unit = m.get("unit", "")
                self._upsert("experiment_metrics", {
                    "experiment_id": r["id"], "label": m["label"], "unit": unit,
                    "baseline": _num(m.get("baseline")), "problem": _num(m.get("problem")),
                    "recovery": _num(m.get("recovery")),
                    "baseline_text": format_value(m.get("baseline"), unit),
                    "problem_text": format_value(m.get("problem"), unit),
                    "recovery_text": format_value(m.get("recovery"), unit),
                })
            self._db.commit()

    @staticmethod
    def _experiment_from_row(row):
        d = dict(row)
        for key in EXPERIMENT_JSON:
            d[key] = _l(d.get(key))
        for key in ("effect_observed", "problem_left_active", "server_stopped"):
            d[key] = None if d.get(key) is None else bool(d[key])
        d["recovery_verified"] = None if d.get("recovery_verified") is None else bool(d["recovery_verified"])
        return d

    def get_experiment(self, experiment_id):
        rows = self._read("SELECT * FROM experiments WHERE id = ?", (experiment_id,))
        return self._experiment_from_row(rows[0]) if rows else None

    def list_experiments(self, limit=200):
        rows = self._read(
            "SELECT id, scenario_id, scenario_name, protocol, target_server, seed, started_at, duration_s, "
            "effect_observed, recovery_verified, problem_left_active, params "
            "FROM experiments ORDER BY started_at DESC LIMIT ?", (limit,))
        for d in rows:
            d["params"] = _l(d["params"])
            for key in ("effect_observed", "problem_left_active"):
                d[key] = None if d[key] is None else bool(d[key])
            d["recovery_verified"] = None if d["recovery_verified"] is None else bool(d["recovery_verified"])
        return rows

    def experiment_metrics_df(self, ids=None):
        sql = ("SELECT m.experiment_id, e.scenario_name, e.seed, e.started_at, m.label, m.unit, "
               "m.baseline, m.problem, m.recovery FROM experiment_metrics m "
               "JOIN experiments e ON e.id = m.experiment_id")
        params = ()
        if ids:
            sql += " WHERE m.experiment_id IN (" + ",".join("?" for _ in ids) + ")"
            params = tuple(ids)
        sql += " ORDER BY e.started_at DESC, m.rowid"
        columns = ["experiment_id", "scenario_name", "seed", "started_at", "label", "unit",
                   "baseline", "problem", "recovery"]
        return pd.DataFrame(self._read(sql, params), columns=columns)

    def compare_experiments(self, ids, phase="problem"):
        """Metrics side by side: rows are metrics, columns are experiments."""
        if phase not in ("baseline", "problem", "recovery", "change"):
            raise ValueError("phase must be baseline, problem, recovery or change")
        df = self.experiment_metrics_df(ids)
        if df.empty:
            return pd.DataFrame()
        df["change"] = df["problem"] - df["baseline"]
        df["experiment"] = [f"{r.scenario_name} | seed {r.seed} | {r.experiment_id[:6]}"
                            for r in df.itertuples()]
        return df.pivot_table(index=["label", "unit"], columns="experiment", values=phase, aggfunc="first")

    # =================================================================
    # investigations
    # =================================================================

    def save_investigation(self, inv, session_id=""):
        usage = inv.get("usage") or {}
        row = {
            "id": inv["id"], "session_id": session_id, "question": inv.get("question"),
            "model": inv.get("model"), "started_at": inv.get("started_at"),
            "finished_at": inv.get("finished_at"), "stop_reason": inv.get("stop_reason"),
            "error": inv.get("error"), "tool_calls": inv.get("tool_calls"),
            "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
            "est_cost_usd": inv.get("est_cost_usd"), "reports": _j(inv.get("reports") or []),
            "evidence": _j(inv.get("evidence") or []), "proposal_ids": _j(inv.get("proposal_ids") or []),
            "events": _j(inv.get("events") or []), "saved_at": time.time(),
        }
        with self._lock:
            self._upsert("investigations", row)
            self._db.commit()

    @staticmethod
    def _investigation_from_row(row):
        d = dict(row)
        for key in ("reports", "evidence", "proposal_ids", "events"):
            d[key] = _l(d.get(key)) or []
        d["usage"] = {"input_tokens": d.pop("input_tokens"), "output_tokens": d.pop("output_tokens")}
        d["final_report"] = d["reports"][-1] if d["reports"] else ""
        return d

    def get_investigation(self, investigation_id):
        rows = self._read("SELECT * FROM investigations WHERE id = ?", (investigation_id,))
        return self._investigation_from_row(rows[0]) if rows else None

    def list_investigations(self, limit=200):
        rows = self._read(
            "SELECT id, session_id, question, model, started_at, finished_at, stop_reason, tool_calls, "
            "input_tokens, output_tokens, est_cost_usd, proposal_ids FROM investigations "
            "ORDER BY started_at DESC LIMIT ?", (limit,))
        for d in rows:
            d["proposal_ids"] = _l(d["proposal_ids"]) or []
        return rows

    # =================================================================
    # recovery actions
    # =================================================================

    def save_recovery_action(self, rec):
        row = {
            "session_id": rec.get("session_id", ""), "proposal_id": rec["proposal_id"],
            "investigation_id": rec.get("investigation_id"), "action": rec.get("action"),
            "server": rec.get("server"), "title": rec.get("title"), "reason": rec.get("reason"),
            "status": rec.get("status"), "created_at": rec.get("created_at"),
            "decided_at": rec.get("decided_at"), "decided_by": rec.get("decided_by"),
            "action_result": _j(rec.get("action_result")), "verdict": rec.get("verdict"),
            "explanation": rec.get("explanation"), "comparison": _j(rec.get("comparison")),
            "before_after": _j(rec.get("before_after")), "evidence_ids": _j(rec.get("evidence_ids")),
        }
        with self._lock:
            self._upsert("recovery_actions", row)
            self._db.commit()

    def list_recovery_actions(self, investigation_id=None, limit=500):
        sql = "SELECT * FROM recovery_actions"
        params = ()
        if investigation_id is not None:
            sql += " WHERE investigation_id = ?"
            params = (investigation_id,)
        sql += " ORDER BY created_at DESC LIMIT ?"
        rows = self._read(sql, params + (limit,))
        for d in rows:
            for key in ("action_result", "comparison", "before_after", "evidence_ids"):
                d[key] = _l(d.get(key))
        return rows

    # =================================================================
    # metric samples and events
    # =================================================================

    def save_metric_samples(self, samples):
        """Insert samples (duplicates are ignored). Returns how many were new."""
        rows = []
        for s in samples:
            row = []
            for col in SAMPLE_COLUMNS:
                value = s.get(col)
                row.append(int(value) if isinstance(value, bool) else value)
            rows.append(tuple(row))
        if not rows:
            return 0
        marks = ",".join("?" for _ in SAMPLE_COLUMNS)
        with self._lock:
            before = self._db.execute("SELECT COUNT(*) FROM metric_samples").fetchone()[0]
            self._db.executemany(
                f"INSERT OR IGNORE INTO metric_samples ({','.join(SAMPLE_COLUMNS)}) VALUES ({marks})", rows)
            self._db.commit()
            return self._db.execute("SELECT COUNT(*) FROM metric_samples").fetchone()[0] - before

    def sample_servers(self):
        return [r["server"] for r in self._read("SELECT DISTINCT server FROM metric_samples ORDER BY server")]

    def get_metric_samples(self, server=None, since=None, until=None, limit=None):
        sql, params, where = "SELECT * FROM metric_samples", [], []
        if server:
            where.append("server = ?")
            params.append(server)
        if since is not None:
            where.append("t >= ?")
            params.append(since)
        if until is not None:
            where.append("t <= ?")
            params.append(until)
        if where:
            sql += " WHERE " + " AND ".join(where)
        if limit:
            sql += " ORDER BY t DESC LIMIT ?"
            params.append(limit)
        else:
            sql += " ORDER BY t ASC"
        df = pd.DataFrame(self._read(sql, tuple(params)), columns=SAMPLE_COLUMNS)
        if limit:
            df = df.sort_values("t").reset_index(drop=True)
        return df

    def save_events(self, events):
        rows = [(e["time"], e.get("level"), e.get("source"), e.get("message")) for e in events]
        if not rows:
            return 0
        with self._lock:
            before = self._db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            self._db.executemany("INSERT OR IGNORE INTO events (t, level, source, message) VALUES (?,?,?,?)", rows)
            self._db.commit()
            return self._db.execute("SELECT COUNT(*) FROM events").fetchone()[0] - before

    def get_events(self, since=None, until=None, limit=500):
        sql, params, where = "SELECT t, level, source, message FROM events", [], []
        if since is not None:
            where.append("t >= ?")
            params.append(since)
        if until is not None:
            where.append("t <= ?")
            params.append(until)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY t DESC LIMIT ?"
        params.append(limit)
        return [{"time": r["t"], "level": r["level"], "source": r["source"], "message": r["message"]}
                for r in self._read(sql, tuple(params))]

    # =================================================================
    # housekeeping
    # =================================================================

    def prune(self, days=7):
        """Delete metric samples and events older than `days`. Returns the number of rows removed."""
        cutoff = time.time() - days * 86400
        with self._lock:
            before = self._db.total_changes
            self._db.execute("DELETE FROM metric_samples WHERE t < ?", (cutoff,))
            self._db.execute("DELETE FROM events WHERE t < ?", (cutoff,))
            self._db.commit()
            return self._db.total_changes - before

    def counts(self):
        tables = ("experiments", "investigations", "recovery_actions", "metric_samples", "events")
        return {t: self._read(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in tables}

    def file_size_bytes(self):
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                total += p.stat().st_size
        return total

    def clear_all(self):
        with self._lock:
            for table in ("experiments", "experiment_metrics", "investigations", "recovery_actions",
                          "metric_samples", "events"):
                self._db.execute(f"DELETE FROM {table}")
            self._db.commit()

    # =================================================================
    # CSV export
    # =================================================================

    def export_csv(self, kind, since=None, until=None):
        """One table as CSV text. kind is one of CSV_KINDS."""
        if kind not in CSV_KINDS:
            raise ValueError(f"unknown export '{kind}'. Choose one of: {', '.join(CSV_KINDS)}")
        if kind == "experiments":
            rows = self.list_experiments(limit=1_000_000)
            df = pd.DataFrame([{
                "id": r["id"], "started": _iso(r["started_at"]), "scenario": r["scenario_name"],
                "scenario_id": r["scenario_id"], "protocol": r["protocol"], "target_server": r["target_server"],
                "seed": r["seed"], "duration_s": r["duration_s"], "problem_measurable": r["effect_observed"],
                "recovery_verified": r["recovery_verified"], "problem_left_active": r["problem_left_active"],
                "params": json.dumps(r["params"]),
            } for r in rows])
        elif kind == "experiment_metrics":
            df = self.experiment_metrics_df()
            if not df.empty:
                df.insert(3, "started", [_iso(t) for t in df.pop("started_at")])
        elif kind == "investigations":
            rows = self.list_investigations(limit=1_000_000)
            df = pd.DataFrame([{
                "id": r["id"], "started": _iso(r["started_at"]), "model": r["model"],
                "stop_reason": r["stop_reason"], "tool_calls": r["tool_calls"],
                "input_tokens": r["input_tokens"], "output_tokens": r["output_tokens"],
                "est_cost_usd": r["est_cost_usd"], "proposals": ",".join(r["proposal_ids"]),
                "question": r["question"],
            } for r in rows])
        elif kind == "recovery_actions":
            rows = self.list_recovery_actions(limit=1_000_000)
            df = pd.DataFrame([{
                "session": r["session_id"], "proposal": r["proposal_id"],
                "investigation": r["investigation_id"], "action": r["action"], "server": r["server"],
                "status": r["status"], "verdict": r["verdict"], "explanation": r["explanation"],
                "reason": r["reason"], "created": _iso(r["created_at"]), "decided": _iso(r["decided_at"]),
            } for r in rows])
        elif kind == "metric_samples":
            df = self.get_metric_samples(since=since, until=until)
            if not df.empty:
                df.insert(0, "time", [_iso(t) for t in df["t"]])
        else:
            rows = self.get_events(since=since, until=until, limit=1_000_000)
            df = pd.DataFrame([{"time": _iso(e["time"]), "level": e["level"], "source": e["source"],
                                "message": e["message"]} for e in rows])
        return df.to_csv(index=False)

    def export_all(self, directory):
        """Write every table as a CSV file into `directory`. Returns the list of files written."""
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        written = []
        for kind in CSV_KINDS:
            path = directory / f"{kind}.csv"
            path.write_text(self.export_csv(kind), encoding="utf-8")
            written.append(path)
        return written
