"""Run: python demo_history.py   (stop Streamlit first so ports are free)

No API key needed. Runs a few experiments and a recovery, saves everything to a SQLite
database (data/demo_history.db), compares the experiments, and exports CSV and PDF files
into reports/demo_history/. Takes about a minute."""

import time

import config
from ai.recovery_flow import RecoveryFlow, result_text
from ai.tools import NetworkDoctorTools
from experiments.runner import ExperimentRunner
from history.db import HistoryStore
from history.pdf_report import experiment_pdf
from history.recorder import HistoryRecorder
from monitoring.metrics import MetricsCollector
from network.lab import NetworkLab

db_path = config.DATA_DIR / "demo_history.db"
for suffix in ("", "-wal", "-shm"):
    path = type(db_path)(str(db_path) + suffix)
    if path.exists():
        path.unlink()
store = HistoryStore(db_path)

lab = NetworkLab(base_port=19001)
lab.add_server("tcp-server-1", "tcp")
lab.add_server("udp-server-1", "udp")
lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
lab.add_client("udp-client-1", "udp", "udp-server-1")
lab.start_all()

collector = MetricsCollector(lab, interval_s=0.5, probe_interval_s=None)
collector.start()
runner = ExperimentRunner(lab, collector)
tools = NetworkDoctorTools(lab, collector, runner)
flow = RecoveryFlow(tools, settle_s=0.2)
recorder = HistoryRecorder(store, collector, runner, flow, tools.gate, interval_s=2.0)
recorder.start()

print("Running experiments...")
a = runner.run("udp_loss", {"count": 60, "drop_pct": 30}, seed=1)
b = runner.run("udp_loss", {"count": 60, "drop_pct": 60}, seed=2)
c = runner.run("high_latency", {"latency_ms": 300, "samples": 4})
print("  done:", [r["scenario_name"] for r in (a, b, c)])

print("\nInjecting latency, then recovering with a proposal that the user approves...")
lab.get_node("tcp-server-1").engine.set_latency(250)
proposal = tools.gate.propose("remove_latency", "tcp-server-1", "round-trip time is far above normal")
print(result_text(flow.approve_and_verify(proposal["id"])))

time.sleep(1.0)
added = recorder.sync()
print("\nRecorder saved (just now):", added)
print("Row counts in the database:", store.counts())

print("\nSaved experiments:")
for row in store.list_experiments():
    print(f"  {row['id'][:6]}  {row['scenario_name']:18} seed {row['seed']:<3} "
          f"measurable={row['effect_observed']} recovery_verified={row['recovery_verified']}")

print("\nComparison of the two UDP loss experiments (value with the problem active):")
print(store.compare_experiments([a["id"], b["id"]], "problem").round(1).to_string())

out = config.REPORTS_DIR / "demo_history"
files = store.export_all(out)
pdf_path = out / f"experiment_{a['scenario_id']}_{a['id']}.pdf"
pdf_path.write_bytes(experiment_pdf(store.get_experiment(a["id"])))
print("\nExported files:")
for f in files + [pdf_path]:
    print("  ", f)

recorder.stop()
collector.stop()
store.close()
lab.shutdown()
print("\nDone. You can open the CSV files in Excel and the PDF in any PDF viewer.")
