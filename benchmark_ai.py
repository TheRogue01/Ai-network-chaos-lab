"""Benchmark the diagnosis: how often do the quick rules and the AI find the right fix, and how fast?

Examples (in the project folder, with the virtual environment active):

    python benchmark_ai.py --no-ai                 # rules only, about 1 minute, no Ollama needed
    python benchmark_ai.py --runs 3                # rules AND the AI, 3 times per problem
    python benchmark_ai.py --problems high_latency rate_limit --runs 5 --model qwen3:4b

It uses its own private lab on ports 29001 and up, so the dashboard can stay open. Nothing is
applied: every proposed fix is recorded and then rejected. The results go to reports/ as
benchmark_<time>.csv (every run) and benchmark_<time>.md (a summary table for your report).
"""

import argparse
import sys

import config
from ai import settings
from experiments.benchmark import PROBLEMS, run_benchmark, write_reports


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=1, help="runs per problem (default 1)")
    parser.add_argument("--problems", nargs="+", choices=PROBLEMS, default=PROBLEMS, metavar="PROBLEM",
                        help=f"which problems (default: all): {', '.join(PROBLEMS)}")
    parser.add_argument("--no-ai", action="store_true", help="benchmark only the quick rules")
    parser.add_argument("--model", default=None, help="AI model (default: the one in .env)")
    parser.add_argument("--max-tool-calls", type=int, default=None, help="tool call limit per investigation")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")

    make_client = None
    model = None
    if not args.no_ai:
        if not settings.ai_ready():
            print("The AI is not ready (Ollama is not running, or no API key). Start Ollama, or use --no-ai.")
            return 1
        from ai.llm_client import make_client as _make
        model = args.model or settings.active_model()
        make_client = lambda: _make(model)                 # noqa: E731
        print(f"AI model: {model}. An AI investigation usually takes 20 s to a few minutes each.")

    total = len(args.problems) * args.runs * (1 if args.no_ai else 2)
    done = [0]

    def show(row):
        done[0] += 1
        mark = {"correct": "OK  ", "partial": "PART", "wrong": "MISS"}[row["result"]]
        print(f"[{done[0]:>3}/{total}] {mark} {row['method']:5} {row['problem']:15} run {row['run']}  "
              f"{row['seconds']:6.1f} s  proposed: {row['proposed']}", flush=True)

    rows = run_benchmark(args.problems, args.runs, make_client, on_row=show, max_tool_calls=args.max_tool_calls)
    csv_path, md_path, summary = write_reports(rows, config.REPORTS_DIR, model)
    print()
    for s in summary:
        if s["problem"] == "ALL PROBLEMS":
            print(f"{s['method']:5}: {s['correct_pct']}% correct, {s['partial_pct']}% partial, "
                  f"median {s['median_s']} s per diagnosis")
    print(f"\nSaved {md_path}\n  and {csv_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
