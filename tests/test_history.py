import time
from types import SimpleNamespace

import pytest

from ai.recovery_flow import RecoveryFlow
from ai.tools import NetworkDoctorTools
from experiments.runner import ExperimentRunner
from history import registry
from history.db import SAMPLE_COLUMNS, HistoryStore
from history.pdf_report import experiment_pdf, investigation_pdf
from history.recorder import HistoryRecorder
from monitoring.metrics import MetricsStore
from network.lab import NetworkLab


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def store(tmp_path):
    s = HistoryStore(tmp_path / "history.db")
    yield s
    s.close()


@pytest.fixture(autouse=True)
def clean_registry():
    registry.clear()
    yield
    registry.clear()


# ---------- sample data in the shapes the app produces ----------

def sample_experiment(exp_id="aaaa1111", seed=42, loss=30.0, left_active=False):
    return {
        "id": exp_id, "scenario_id": "udp_loss", "scenario_name": "UDP message loss",
        "description": "Introduce simulated drops.", "expectation": "Fewer messages arrive.",
        "protocol": "udp", "target_server": "udp-server-1", "seed": seed,
        "params": {"drop_pct": loss, "count": 100.0},
        "started_at": time.time() - 100, "finished_at": time.time() - 90, "duration_s": 10.5,
        "config_applied": {"latency_ms": 0.0, "udp_drop_pct": loss, "link_up": True},
        "server_stopped": False,
        "baseline": {"udp_loss": {"loss_pct": 0.0}}, "problem": {"udp_loss": {"loss_pct": loss}},
        "recovery": None if left_active else {"udp_loss": {"loss_pct": 0.0}},
        "comparison": [
            {"label": "Message loss", "unit": "%", "baseline": 0.0, "problem": loss,
             "recovery": None if left_active else 0.0, "change": loss, "change_pct": None},
            {"label": "Server process running", "unit": "", "baseline": True, "problem": False,
             "recovery": True, "change": None, "change_pct": None},
        ],
        "effect_observed": True, "effect_text": "message loss rose from 0.0% to 30.0%",
        "recovery_verified": None if left_active else True,
        "verify_text": None if left_active else "loss after recovery 0.0%",
        "problem_left_active": left_active, "link_counters": {"udp_evaluated": 100},
        "timeline": [{"t_offset_s": 0.1, "message": "start"}],
        "events": [{"time": time.time() - 95, "level": "info", "source": "x", "message": "m"}],
        "basis": "application-level simulation; sequence-number based",
    }


def sample_investigation(inv_id="iiii1111"):
    return {
        "id": inv_id, "question": "tcp is slow", "model": "claude-sonnet-5-5",
        "started_at": time.time() - 60, "finished_at": time.time() - 30, "stop_reason": "completed",
        "error": None, "tool_calls": 3,
        "usage": {"requests": 3, "input_tokens": 3000, "output_tokens": 300}, "est_cost_usd": 0.009,
        "final_report": "## Result\nworked", "proposal_ids": ["rec-1"],
        "reports": ["## Observations\n- slow [E1]\n## Evidence\n- **E1** `measure_latency`", "## Result\nworked"],
        "evidence": [{"id": "E1", "tool": "get_network_status", "input": {}, "ok": True,
                      "duration_s": 0.1, "summary": "2 servers", "result": {"servers": []}}],
        "events": [{"t": 0.1, "type": "user", "text": "x"}],
    }


def sample_recovery(session="s1", proposal="rec-1", inv_id="iiii1111"):
    return {
        "session_id": session, "proposal_id": proposal, "investigation_id": inv_id,
        "action": "remove_latency", "server": "tcp-server-1", "title": "Remove artificial latency",
        "reason": "RTT high [E1]", "status": "executed", "created_at": time.time() - 20,
        "decided_at": time.time() - 10, "decided_by": "user", "action_result": {"changed": True},
        "verdict": "improved", "explanation": "Average RTT: 200 ms before, 1 ms after.",
        "comparison": [{"test": "latency", "label": "Average RTT", "unit": "ms",
                        "before": 200.0, "after": 1.0, "change": -199.0}],
        "before_after": {"before": {}, "after": {}}, "evidence_ids": {"before": ["E2"], "after": ["E3"]},
    }


def make_sample(server, t, rtt=2.0):
    s = {col: None for col in SAMPLE_COLUMNS}
    s.update({"t": t, "server": server, "protocol": "tcp", "status": "online", "health": "healthy",
              "probe_rtt_ms": rtt, "probe_ok": True, "bytes_per_s": 1000.0, "connections": 1,
              "errors_total": 0, "cfg_latency_ms": 0.0, "cfg_jitter_ms": 0.0, "cfg_udp_drop_pct": 0.0,
              "cfg_rate_limit_msgs_per_s": None, "cfg_link_up": True, "link_state": "healthy"})
    return s


# ---------- stubs for the recorder ----------

class StubRunner:
    def __init__(self):
        self.history = []


class StubFlow:
    def __init__(self):
        self.results = {}

    def result_for_proposal(self, proposal_id):
        return self.results.get(proposal_id)


class StubGate:
    def __init__(self):
        self.proposals = []

    def all(self):
        return list(self.proposals)


class StubCollector:
    def __init__(self):
        self.store = MetricsStore()
        self.events = []

    def get_events(self, limit=100):
        return list(self.events)[:limit]


class StubInvestigation:
    def __init__(self, data):
        self.data = data
        self.id = data["id"]
        self.proposal_ids = data["proposal_ids"]

    def to_dict(self):
        return dict(self.data)


# ---------- the store ----------

def test_schema_is_created_and_data_survives_reopening(tmp_path):
    path = tmp_path / "h.db"
    first = HistoryStore(path)
    assert first.get_meta("schema_version") == "1"
    assert set(first.counts().values()) == {0}
    first.save_experiment(sample_experiment())
    first.close()
    second = HistoryStore(path)
    assert second.counts()["experiments"] == 1
    second.close()


def test_experiment_roundtrip_and_upsert(store):
    exp = sample_experiment()
    store.save_experiment(exp)
    store.save_experiment(exp)                                   # saving again must not duplicate
    assert store.counts()["experiments"] == 1
    loaded = store.get_experiment("aaaa1111")
    for key in ("id", "scenario_id", "scenario_name", "protocol", "target_server", "seed", "params",
                "comparison", "effect_observed", "recovery_verified", "problem_left_active",
                "timeline", "events", "basis"):
        assert loaded[key] == exp[key], key
    left = sample_experiment("bbbb2222", left_active=True)
    store.save_experiment(left)
    assert store.get_experiment("bbbb2222")["recovery_verified"] is None
    summaries = store.list_experiments()
    assert [s["id"] for s in summaries] == ["aaaa1111", "bbbb2222"] or \
           [s["id"] for s in summaries] == ["bbbb2222", "aaaa1111"]
    assert store.get_experiment("missing") is None


def test_experiment_metrics_are_stored_as_numbers(store):
    store.save_experiment(sample_experiment())
    df = store.experiment_metrics_df()
    loss = df[df["label"] == "Message loss"].iloc[0]
    assert loss["problem"] == 30.0 and loss["baseline"] == 0.0
    flag = df[df["label"] == "Server process running"].iloc[0]
    assert flag["baseline"] == 1.0 and flag["problem"] == 0.0     # booleans become 1 and 0


def test_compare_experiments(store):
    store.save_experiment(sample_experiment("aaaa1111", seed=1, loss=30.0))
    store.save_experiment(sample_experiment("bbbb2222", seed=2, loss=60.0))
    table = store.compare_experiments(["aaaa1111", "bbbb2222"], "problem")
    assert table.shape[1] == 2
    assert sorted(table.loc[("Message loss", "%")].tolist()) == [30.0, 60.0]
    change = store.compare_experiments(["aaaa1111", "bbbb2222"], "change")
    assert sorted(change.loc[("Message loss", "%")].tolist()) == [30.0, 60.0]
    with pytest.raises(ValueError):
        store.compare_experiments(["aaaa1111"], "nonsense")


def test_investigation_roundtrip(store):
    inv = sample_investigation()
    store.save_investigation(inv, session_id="s1")
    loaded = store.get_investigation("iiii1111")
    assert loaded["reports"] == inv["reports"] and loaded["final_report"] == "## Result\nworked"
    assert loaded["evidence"][0]["id"] == "E1"
    assert loaded["usage"] == {"input_tokens": 3000, "output_tokens": 300}
    assert loaded["est_cost_usd"] == pytest.approx(0.009)
    assert store.list_investigations()[0]["proposal_ids"] == ["rec-1"]


def test_recovery_actions_are_keyed_by_session(store):
    store.save_recovery_action(sample_recovery(session="s1", proposal="rec-1"))
    store.save_recovery_action(sample_recovery(session="s2", proposal="rec-1", inv_id="other"))
    assert len(store.list_recovery_actions()) == 2                # same proposal id, different sessions
    mine = store.list_recovery_actions(investigation_id="iiii1111")
    assert len(mine) == 1 and mine[0]["verdict"] == "improved"
    assert mine[0]["comparison"][0]["label"] == "Average RTT"


def test_metric_samples_and_pruning(store):
    now = time.time()
    old = make_sample("tcp-server-1", now - 10 * 86400)
    new = [make_sample("tcp-server-1", now - 2), make_sample("tcp-server-1", now - 1, rtt=3.0)]
    assert store.save_metric_samples([old] + new) == 3
    assert store.save_metric_samples(new) == 0                    # duplicates are ignored
    assert store.sample_servers() == ["tcp-server-1"]
    recent = store.get_metric_samples(server="tcp-server-1", since=now - 60)
    assert len(recent) == 2 and recent["probe_rtt_ms"].tolist() == [2.0, 3.0]
    assert recent["cfg_link_up"].tolist() == [1, 1]               # booleans stored as 1 and 0
    assert len(store.get_metric_samples(limit=1)) == 1
    assert store.prune(days=7) >= 1
    assert len(store.get_metric_samples()) == 2


def test_events_are_deduplicated_and_queryable(store):
    events = [{"time": 100.0, "level": "info", "source": "a", "message": "one"},
              {"time": 200.0, "level": "warning", "source": "b", "message": "two"}]
    assert store.save_events(events) == 2
    assert store.save_events(events) == 0
    assert [e["message"] for e in store.get_events()] == ["two", "one"]          # newest first
    assert [e["message"] for e in store.get_events(since=150.0)] == ["two"]


def test_csv_exports(store, tmp_path):
    store.save_experiment(sample_experiment())
    store.save_investigation(sample_investigation(), "s1")
    store.save_recovery_action(sample_recovery())
    store.save_metric_samples([make_sample("tcp-server-1", time.time())])
    store.save_events([{"time": time.time(), "level": "info", "source": "a", "message": "hello"}])
    experiments_csv = store.export_csv("experiments")
    assert experiments_csv.splitlines()[0].startswith("id,started,scenario")
    assert "UDP message loss" in experiments_csv
    assert "Message loss" in store.export_csv("experiment_metrics")
    assert "tool_calls" in store.export_csv("investigations")
    assert "improved" in store.export_csv("recovery_actions")
    assert "tcp-server-1" in store.export_csv("metric_samples")
    assert "hello" in store.export_csv("events")
    with pytest.raises(ValueError):
        store.export_csv("nonsense")
    files = store.export_all(tmp_path / "out")
    assert len(files) == 6 and all(f.exists() and f.stat().st_size > 0 for f in files)


def test_pdf_reports_are_generated(store):
    exp = sample_experiment()
    exp["effect_text"] = "RTT \u2265 200 ms \u2705 <script>alert('x')</script> & more"
    pdf = experiment_pdf(exp)
    assert pdf.startswith(b"%PDF") and len(pdf) > 1500
    assert experiment_pdf(sample_experiment("cccc3333", left_active=True)).startswith(b"%PDF")

    inv = sample_investigation()
    inv["reports"][0] += "\n- **bold** and `code` with \u2192 arrows"
    report = investigation_pdf(inv, [sample_recovery()])
    assert report.startswith(b"%PDF") and len(report) > 1500
    assert investigation_pdf(sample_investigation("iiii2222")).startswith(b"%PDF")


def test_clear_all_empties_the_tables(store):
    store.save_experiment(sample_experiment())
    store.save_events([{"time": 1.0, "level": "info", "source": "a", "message": "x"}])
    store.clear_all()
    assert set(store.counts().values()) == {0}
    store.save_experiment(sample_experiment())                    # the schema still works
    assert store.counts()["experiments"] == 1


# ---------- the recorder ----------

def test_recorder_saves_everything_once_and_updates_changes(store):
    runner, flow, gate, collector = StubRunner(), StubFlow(), StubGate(), StubCollector()
    recorder = HistoryRecorder(store, collector, runner, flow, gate, session_id="sess1")

    runner.history.append(sample_experiment())
    for i in range(3):
        collector.store.append("tcp-server-1", make_sample("tcp-server-1", time.time() - 10 + i))
    now = time.time()                      # recent times: old events would be pruned by the retention rule
    collector.events = [{"time": now - 20, "level": "info", "source": "a", "message": "one"},
                        {"time": now - 10, "level": "info", "source": "a", "message": "two"}]
    data = sample_investigation()
    registry.register_investigation(StubInvestigation(data))
    proposal = {"id": "rec-1", "action": "remove_latency", "server": "tcp-server-1",
                "title": "Remove artificial latency", "reason": "RTT high", "status": "executed",
                "created_at": 1.0, "decided_at": 2.0, "decided_by": "user", "result": {"changed": True}}
    gate.proposals.append(proposal)
    flow.results["rec-1"] = {"investigation_id": "iiii1111", "verdict": "improved", "explanation": "ok",
                             "comparison": [], "before": {}, "after": {},
                             "evidence_ids": {"before": [], "after": []}, "explained": False}

    assert recorder.sync() == {"experiments": 1, "samples": 3, "events": 2,
                               "investigations": 1, "recovery_actions": 1}
    assert recorder.sync() == {"experiments": 0, "samples": 0, "events": 0,
                               "investigations": 0, "recovery_actions": 0}
    action = store.list_recovery_actions()[0]
    assert action["session_id"] == "sess1" and action["investigation_id"] == "iiii1111"
    assert action["verdict"] == "improved"

    data["reports"] = data["reports"] + ["## Result\nanother report"]          # the investigation changed
    assert recorder.sync()["investigations"] == 1
    assert len(store.get_investigation("iiii1111")["reports"]) == 3


def test_recorder_thread_saves_and_makes_a_final_save_on_stop(store):
    collector = StubCollector()
    recorder = HistoryRecorder(store, collector, StubRunner(), StubFlow(), StubGate(), interval_s=0.1)
    collector.store.append("tcp-server-1", make_sample("tcp-server-1", time.time() - 5))
    recorder.start()
    assert wait_until(lambda: store.counts()["metric_samples"] == 1)
    collector.store.append("tcp-server-1", make_sample("tcp-server-1", time.time()))
    recorder.stop()
    assert store.counts()["metric_samples"] == 2


# ---------- with the real lab ----------

def test_a_real_experiment_is_saved_with_the_right_shape(store):
    lab = NetworkLab(base_port=20601)
    lab.add_server("udp-server-1", "udp")
    lab.start_all()
    try:
        runner = ExperimentRunner(lab)
        result = runner.run("udp_loss", {"count": 40, "drop_pct": 30}, seed=5)
        recorder = HistoryRecorder(store, StubCollector(), runner, StubFlow(), StubGate())
        assert recorder.sync()["experiments"] == 1
        saved = store.get_experiment(result["id"])
        assert saved["params"] == result["params"]
        assert saved["recovery_verified"] is True
        assert len(saved["comparison"]) == len(result["comparison"])
        assert experiment_pdf(saved).startswith(b"%PDF")
    finally:
        lab.shutdown()


def test_a_real_recovery_is_saved_with_its_verdict(store):
    lab = NetworkLab(base_port=20701)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.start_all()
    try:
        tools = NetworkDoctorTools(lab)
        flow = RecoveryFlow(tools, settle_s=0.1)
        lab.get_node("tcp-server-1").engine.set_latency(200)
        proposal = tools.gate.propose("remove_latency", "tcp-server-1", "slow")
        flow.approve_and_verify(proposal["id"])
        recorder = HistoryRecorder(store, StubCollector(), StubRunner(), flow, tools.gate)
        assert recorder.sync()["recovery_actions"] == 1
        saved = store.list_recovery_actions()[0]
        assert saved["verdict"] == "improved" and saved["session_id"] == recorder.session_id
        assert saved["comparison"] and saved["status"] == "executed"
    finally:
        lab.shutdown()
