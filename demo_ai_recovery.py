"""Run: python demo_ai_recovery.py [--yes]      (stop Streamlit first so ports are free)

Your scenario 5, end to end, with the real AI:
  1. a known problem is injected (the Doctor is not told)
  2. the Doctor investigates with its tools and proposes fixes
  3. YOU approve or reject each proposal in the terminal (type y or n; --yes approves all)
  4. approved fixes are applied, the tests are re-run, before and after are compared
  5. the Doctor explains whether the recovery worked
Uses the AI selected in .env (free local Ollama by default). Takes about 2 to 3 minutes."""

import json
import sys
import time

from ai import settings
from ai.agent import NetworkDoctorAgent
from ai.llm_client import make_client
from ai.recovery_flow import RecoveryFlow, result_text
from ai.tools import NetworkDoctorTools
from experiments.runner import ExperimentRunner
from monitoring.metrics import MetricsCollector
from network.lab import NetworkLab

AUTO_YES = "--yes" in sys.argv

if not settings.ai_ready():
    raise SystemExit("The AI is not ready. Free option: install Ollama (https://ollama.com), run 'ollama pull qwen3:8b', start Ollama, and try again.")


def show(event):
    kind = event["type"]
    if kind == "tool_call":
        print(f"  [{event['t']:5.1f}s] tool call: {event['name']} {event['input']}")
    elif kind == "tool_result":
        print(f"           {event['evidence_id']}: {event['summary']}")
    elif kind == "assistant_text":
        print(f"  [{event['t']:5.1f}s] Doctor says: {event['text']}")
    elif kind in ("guard", "error"):
        print(f"  [{event['t']:5.1f}s] {kind.upper()}: {event['text']}")


lab = NetworkLab(base_port=19001)
lab.add_server("tcp-server-1", "tcp")
lab.add_server("udp-server-1", "udp")
lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
lab.add_client("udp-client-1", "udp", "udp-server-1")
lab.start_all()
collector = MetricsCollector(lab, interval_s=1.0, probe_interval_s=0.5)
collector.start()
runner = ExperimentRunner(lab, collector)
time.sleep(3)

print("Injecting the known problem on udp-server-1 (the Doctor is not told)...")
runner.run("known_problem", {"count": 60, "samples": 4})
time.sleep(4)

tools = NetworkDoctorTools(lab, collector, runner)
flow = RecoveryFlow(tools)
agent = NetworkDoctorAgent(make_client(), tools)

print(f"\nThe Doctor starts investigating (model {agent.client.model})...\n")
inv = agent.investigate(on_event=show)
print("\n" + "=" * 70 + "\nDIAGNOSIS\n" + "=" * 70)
print(inv.final_report or f"(no report: {inv.error})")

pending = [p for p in agent.proposals_of(inv) if p["status"] == "awaiting_approval"]
if not pending:
    print("\nThe Doctor proposed no fixes.")
for p in pending:
    print("\n" + "-" * 70)
    print(f"Proposal {p['id']}: {p['title']} on {p['server']}")
    print(f"Doctor's reason: {p['reason']}")
    answer = "y" if AUTO_YES else input("Approve and apply this fix? [y/N] ").strip().lower()
    if answer == "y":
        print("Approved. Testing before, applying, testing after...")
        result = flow.approve_and_verify(p["id"], inv=inv, on_step=lambda m: print("  -", m))
        print(result_text(result))
    else:
        flow.reject(p["id"])
        print("Rejected. Nothing was changed.")

if flow.unexplained(inv.id):
    print("\nAsking the Doctor to explain whether the recovery worked...\n")
    flow.explain(agent, inv, on_event=show)
    print("=" * 70 + "\nRECOVERY REPORT\n" + "=" * 70)
    print(inv.final_report)

print("\nFinal link settings:")
for name in ("tcp-server-1", "udp-server-1"):
    print(f"  {name}: {json.dumps(lab.get_node(name).engine.get_config())}")
cost = inv.est_cost_usd
print(f"\nTool calls: {inv.tool_calls} · tokens: {inv.usage['input_tokens']} in / "
      f"{inv.usage['output_tokens']} out" + (f" · about ${cost:.4f}" if cost is not None else ""))

collector.stop()
lab.shutdown()
