"""Run: python demo_agent.py [scenario]      (stop Streamlit first so ports are free)

Scenarios: known_problem (default), server_failure, link_down, high_latency,
           rate_limit, udp_loss, healthy

Injects a problem WITHOUT telling the Doctor, lets it investigate with its real tools,
and prints its report. Uses the AI selected in .env (free local Ollama by default).
The Doctor only PROPOSES fixes. Nothing is applied (approval and re-test come on Day 11)."""

import sys
import time

from ai import settings
from ai.agent import NetworkDoctorAgent
from ai.llm_client import make_client
from ai.tools import NetworkDoctorTools
from experiments.runner import ExperimentRunner
from monitoring.metrics import MetricsCollector
from network.lab import NetworkLab

SCENARIOS = ["known_problem", "server_failure", "link_down", "high_latency",
             "rate_limit", "udp_loss", "healthy"]


def inject(name, lab, runner):
    tcp = lab.get_node("tcp-server-1")
    udp = lab.get_node("udp-server-1")
    if name == "healthy":
        return "nothing was injected"
    if name == "known_problem":
        runner.run("known_problem", {"count": 60, "samples": 4})
        return "latency + UDP drops on udp-server-1 (left active by the scenario)"
    if name == "server_failure":
        lab.stop_node("tcp-server-1")
        return "tcp-server-1 stopped"
    if name == "link_down":
        tcp.engine.set_link(False)
        return "link of tcp-server-1 disconnected"
    if name == "high_latency":
        tcp.engine.set_latency(500)
        return "500 ms latency on tcp-server-1"
    if name == "rate_limit":
        tcp.engine.set_rate_limit(3)
        return "rate limit of 3 messages/s on tcp-server-1"
    if name == "udp_loss":
        udp.engine.set_udp_drop(30)
        return "30% simulated UDP drop on udp-server-1"
    raise SystemExit(f"unknown scenario '{name}'. Choose one of: {', '.join(SCENARIOS)}")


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


scenario = sys.argv[1] if len(sys.argv) > 1 else "known_problem"
if scenario not in SCENARIOS:
    raise SystemExit(f"unknown scenario '{scenario}'. Choose one of: {', '.join(SCENARIOS)}")
if not settings.ai_ready():
    raise SystemExit("The AI is not ready. Free option: install Ollama (https://ollama.com), run 'ollama pull qwen3:8b', start Ollama, and try again.")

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

print(f"Scenario: {scenario}")
print("Injecting:", inject(scenario, lab, runner), "(the Doctor is not told)")
time.sleep(4)

tools = NetworkDoctorTools(lab, collector, runner)
agent = NetworkDoctorAgent(make_client(), tools)
print(f"\nThe Doctor starts investigating (model {agent.client.model})...\n")
inv = agent.investigate(on_event=show)

print("\n" + "=" * 70)
print("FINAL REPORT")
print("=" * 70)
print(inv.final_report or f"(no report: {inv.error})")

print("\nProposals (nothing has been applied):")
for p in agent.proposals_of(inv):
    print(f"  {p['id']}: {p['action']} on {p['server']} [{p['status']}] reason: {p['reason']}")
if not agent.proposals_of(inv):
    print("  none")

cost = inv.est_cost_usd
print(f"\nStop reason: {inv.stop_reason} · {inv.tool_calls} tool calls · "
      f"{inv.usage['input_tokens']} in / {inv.usage['output_tokens']} out tokens"
      + (f" · about ${cost:.4f}" if cost is not None else ""))

collector.stop()
lab.shutdown()
