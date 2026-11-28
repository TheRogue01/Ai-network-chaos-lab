"""Run: python demo_experiments.py   (stop Streamlit first so ports are free)
Runs all five demonstration scenarios and prints the before / during / after tables.
Takes roughly 2 to 3 minutes."""

from experiments.runner import ExperimentRunner, comparison_text
from network.lab import NetworkLab

lab = NetworkLab(base_port=19001)
lab.add_server("tcp-server-1", "tcp")
lab.add_server("udp-server-1", "udp")
lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
lab.add_client("udp-client-1", "udp", "udp-server-1")
lab.start_all()
runner = ExperimentRunner(lab)


def banner(text):
    print("\n" + "=" * 78)
    print(text)
    print("=" * 78)


def run(scenario_id, **kwargs):
    result = runner.run(scenario_id, progress=lambda m: print(f"  - {m}"), **kwargs)
    print()
    print(comparison_text(result))
    return result


banner("1. UDP message loss (30% simulated drop, 100 numbered messages)")
first = run("udp_loss", seed=42)

banner("1b. Same scenario, same seed again: repeatability check")
second = run("udp_loss", seed=42)
a = first["problem"]["udp_loss"]["missing_count"]
b = second["problem"]["udp_loss"]["missing_count"]
print(f"\nMissing messages, run 1: {a}   run 2: {b}   -> {'identical' if a == b else 'DIFFERENT'}")

banner("2. High latency (500 ms)")
run("high_latency")

banner("3. Server failure")
run("server_failure")

banner("4. Rate limiting (5 messages/s)")
run("rate_limit")

banner("5. Known combined problem, left active for the AI Network Doctor")
run("known_problem")
cfg = lab.get_node("udp-server-1").engine.get_config()
print(f"\nProblem still active on udp-server-1: latency {cfg['latency_ms']:g} ms, "
      f"UDP drop {cfg['udp_drop_pct']:g}%")
lab.get_node("udp-server-1").engine.clear_all()
print("(Cleared manually for the demo.)")

lab.shutdown()
print("\nDone.")
