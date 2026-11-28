"""AI accuracy benchmark: how often does each diagnosis method find the right fix?

For every problem (the Demo helper's problems plus "healthy", where the right answer is
"no fix"), the benchmark injects the problem into a private lab, runs

  - the quick diagnosis (written rules, no AI), and optionally
  - the AI Network Doctor (a full investigation with the model you choose),

and compares the fixes each one PROPOSES with the expected fixes. Nothing is applied: every AI
proposal is rejected straight after it is recorded, and the lab is reset between runs.

A run is
  correct    the proposed fixes are exactly the expected ones
  partial    every expected fix was proposed, plus something extra
  wrong      an expected fix is missing (or, for "healthy", anything was proposed)
"""

import csv
import statistics
import time
from datetime import datetime
from pathlib import Path

from ai.agent import NetworkDoctorAgent
from ai.quick_diagnosis import run_quick_diagnosis
from ai.tools import NetworkDoctorTools
from network.lab import NetworkLab
from ui.lab_controls import DEMO_SCENARIOS, inject_problem, reset_lab

EXPECTED_FIXES = {
    "healthy": set(),
    "udp_loss": {("udp-server-1", "disable_udp_drops")},
    "high_latency": {("tcp-server-1", "remove_latency")},
    "rate_limit": {("tcp-server-1", "remove_rate_limit")},
    "link_down": {("tcp-server-1", "restore_link")},
    "server_failure": {("tcp-server-1", "restart_server")},
    "combined": {("udp-server-1", "disable_udp_drops"), ("udp-server-1", "remove_latency")},
    "router_latency": {("router-1", "remove_latency")},
    "router_down": {("router-1", "restore_link")},
}
PROBLEMS = list(EXPECTED_FIXES)
assert set(PROBLEMS) - {"healthy"} == set(DEMO_SCENARIOS), "keep EXPECTED_FIXES in step with DEMO_SCENARIOS"


def judge(problem, proposed):
    expected = EXPECTED_FIXES[problem]
    proposed = set(proposed)
    if proposed == expected:
        return "correct"
    if expected and expected <= proposed:
        return "partial"
    return "wrong"


def make_benchmark_lab(base_port=29001, seed=7):
    """The dashboard's default devices on other ports, so it can run while the dashboard is open."""
    lab = NetworkLab(base_port=base_port, seed=seed)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("tcp-client-2", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    lab.start_all()
    lab.add_multi_hop_demo()
    return lab


def _prepare(lab, problem):
    reset_lab(lab)
    if problem != "healthy":
        inject_problem(lab, problem)
    time.sleep(0.3)


def _row(problem, run, method, proposed, seconds, **extra):
    return {"problem": problem, "run": run, "method": method,
            "expected": "; ".join(sorted(f"{a} on {n}" for n, a in EXPECTED_FIXES[problem])) or "no fix",
            "proposed": "; ".join(sorted(f"{a} on {n}" for n, a in proposed)) or "no fix",
            "result": judge(problem, proposed), "seconds": round(seconds, 1), **extra}


def run_quick(lab, problem, run):
    _prepare(lab, problem)
    started = time.time()
    report = run_quick_diagnosis(NetworkDoctorTools(lab))
    proposed = {(f["node"], f["action"]) for f in report["findings"] if f["action"]}
    return _row(problem, run, "quick", proposed, time.time() - started, tool_calls=len(report["checks"]),
                model_rounds="", stop_reason="completed")


def run_ai(lab, problem, run, make_client, max_tool_calls=None):
    _prepare(lab, problem)
    tools = NetworkDoctorTools(lab)
    agent = NetworkDoctorAgent(make_client(), tools, max_tool_calls=max_tool_calls)
    started = time.time()
    inv = agent.investigate()
    seconds = time.time() - started
    proposals = agent.proposals_of(inv)
    proposed = {(p["server"], p["action"]) for p in proposals}
    for p in proposals:                                   # record only: nothing is applied
        if p["status"] == "awaiting_approval":
            tools.gate.reject(p["id"], rejected_by="benchmark")
    return _row(problem, run, "ai", proposed, seconds, tool_calls=inv.tool_calls,
                model_rounds=inv.rounds, stop_reason=inv.stop_reason)


def run_benchmark(problems=None, runs=1, make_client=None, lab=None, on_row=None, max_tool_calls=None):
    """make_client: a function that returns a new AI client, or None to benchmark only the rules."""
    problems = problems or PROBLEMS
    unknown = set(problems) - set(EXPECTED_FIXES)
    if unknown:
        raise ValueError(f"unknown problems: {', '.join(sorted(unknown))}. Choose from {', '.join(PROBLEMS)}")
    own_lab = lab is None
    lab = lab or make_benchmark_lab()
    rows = []
    try:
        for problem in problems:
            for run in range(1, runs + 1):
                row = run_quick(lab, problem, run)
                rows.append(row)
                if on_row:
                    on_row(row)
                if make_client is not None:
                    row = run_ai(lab, problem, run, make_client, max_tool_calls)
                    rows.append(row)
                    if on_row:
                        on_row(row)
        reset_lab(lab)
    finally:
        if own_lab:
            lab.shutdown()
    return rows


def summarize(rows):
    """Per method and problem: accuracy and time. Plus one 'all problems' line per method."""
    out = []
    methods = sorted({r["method"] for r in rows}, key=lambda m: (m != "quick", m))
    for method in methods:
        mine = [r for r in rows if r["method"] == method]
        groups = [(p, [r for r in mine if r["problem"] == p]) for p in dict.fromkeys(r["problem"] for r in mine)]
        groups.append(("ALL PROBLEMS", mine))
        for problem, group in groups:
            n = len(group)
            correct = sum(r["result"] == "correct" for r in group)
            partial = sum(r["result"] == "partial" for r in group)
            times = [r["seconds"] for r in group]
            out.append({"method": method, "problem": problem, "runs": n,
                        "correct_pct": round(100 * correct / n), "partial_pct": round(100 * partial / n),
                        "wrong_pct": round(100 * (n - correct - partial) / n),
                        "median_s": round(statistics.median(times), 1), "max_s": round(max(times), 1)})
    return out


def write_reports(rows, folder, model=None):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = folder / f"benchmark_{stamp}.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    summary = summarize(rows)
    lines = [f"# Diagnosis benchmark ({datetime.now():%Y-%m-%d %H:%M})", "",
             f"AI model: {model or 'not used (rules only)'} · runs per problem: "
             f"{max(r['run'] for r in rows)} · raw results: `{csv_path.name}`", "",
             "A run is **correct** when the proposed fixes are exactly the expected ones, **partial** when "
             "all expected fixes were proposed plus something extra, otherwise **wrong**. For `healthy` the "
             "expected answer is: propose nothing. Nothing was applied during the benchmark.", "",
             "| Method | Problem | Runs | Correct | Partial | Wrong | Median time | Slowest |",
             "|---|---|---|---|---|---|---|---|"]
    for s in summary:
        name = f"**{s['problem']}**" if s["problem"] == "ALL PROBLEMS" else s["problem"]
        lines.append(f"| {s['method']} | {name} | {s['runs']} | {s['correct_pct']}% | {s['partial_pct']}% | "
                     f"{s['wrong_pct']}% | {s['median_s']} s | {s['max_s']} s |")
    misses = [r for r in rows if r["result"] != "correct"]
    if misses:
        lines += ["", "## Runs that were not correct", "",
                  "| Method | Problem | Run | Expected | Proposed | Stop reason |", "|---|---|---|---|---|---|"]
        lines += [f"| {r['method']} | {r['problem']} | {r['run']} | {r['expected']} | {r['proposed']} | "
                  f"{r['stop_reason']} |" for r in misses]
    md_path = folder / f"benchmark_{stamp}.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return csv_path, md_path, summary
