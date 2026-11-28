"""The diagnosis benchmark: judging, a real rules-only run, an AI run with a scripted model,
the report files and the command line. Real sockets on 127.0.0.1."""

from types import SimpleNamespace

import pytest

import benchmark_ai
from ai.llm_client import ClaudeClient
from experiments import benchmark
from experiments.benchmark import EXPECTED_FIXES, judge, make_benchmark_lab, run_benchmark, summarize, write_reports


def test_judging():
    assert judge("healthy", set()) == "correct"
    assert judge("healthy", {("tcp-server-1", "remove_latency")}) == "wrong"
    assert judge("high_latency", {("tcp-server-1", "remove_latency")}) == "correct"
    assert judge("high_latency", {("tcp-server-1", "remove_latency"), ("tcp-server-1", "remove_jitter")}) == "partial"
    assert judge("high_latency", {("udp-server-1", "remove_latency")}) == "wrong"
    assert judge("router_latency", {("tcp-server-1", "remove_latency")}) == "wrong"     # wrong hop


@pytest.fixture(scope="module")
def lab():
    lab = make_benchmark_lab(base_port=25401)
    yield lab
    lab.shutdown()


def test_rules_only_benchmark_on_a_few_problems(lab, tmp_path):
    seen = []
    rows = run_benchmark(["healthy", "high_latency", "link_down"], runs=1, lab=lab, on_row=seen.append)
    assert [r["method"] for r in rows] == ["quick"] * 3 and seen == rows
    assert all(r["result"] == "correct" for r in rows), rows
    csv_path, md_path, summary = write_reports(rows, tmp_path)
    assert csv_path.exists() and "ALL PROBLEMS" in md_path.read_text(encoding="utf-8")
    overall = next(s for s in summary if s["problem"] == "ALL PROBLEMS")
    assert overall["correct_pct"] == 100 and overall["runs"] == 3


# ---------- a scripted model standing in for the AI ----------

def _reply(blocks, stop):
    return SimpleNamespace(content=blocks, stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=100, output_tokens=20))


def _tool(i, name, **args):
    return SimpleNamespace(type="tool_use", id=f"t{i}", name=name, input=args)


class ScriptedModel:
    """Measures twice, then proposes removing latency on tcp-server-1, whatever the problem is."""

    def __init__(self):
        self.step = 0
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.step += 1
        if self.step == 1:
            return _reply([_tool(1, "measure_latency", server="tcp-server-1", samples=2)], "tool_use")
        if self.step == 2:
            return _reply([_tool(2, "analyze_throughput", server="tcp-server-1", duration_s=0.5)], "tool_use")
        if self.step == 3:
            return _reply([_tool(3, "apply_recovery_action", action="remove_latency",
                                 server="tcp-server-1", reason="slow round trips")], "tool_use")
        return _reply([SimpleNamespace(type="text", text="Done: latency on tcp-server-1.")], "end_turn")


def test_ai_runs_are_judged_and_their_proposals_are_never_applied(lab):
    def make_client():
        return ClaudeClient(model="claude-sonnet-5-5", client=ScriptedModel())

    rows = run_benchmark(["high_latency", "healthy"], runs=1, make_client=make_client, lab=lab)
    ai = {r["problem"]: r for r in rows if r["method"] == "ai"}
    assert ai["high_latency"]["result"] == "correct" and ai["high_latency"]["tool_calls"] >= 2
    assert ai["healthy"]["result"] == "wrong"                 # it proposed a fix on a healthy lab
    assert lab.get_node("tcp-server-1").engine.is_clean()    # reset afterwards, nothing left behind
    by = {(s["method"], s["problem"]): s for s in summarize(rows)}
    assert by[("ai", "ALL PROBLEMS")]["correct_pct"] == 50
    assert by[("quick", "ALL PROBLEMS")]["correct_pct"] == 100


def test_the_expected_fixes_cover_every_demo_problem():
    from ui.lab_controls import DEMO_SCENARIOS
    assert set(EXPECTED_FIXES) == set(DEMO_SCENARIOS) | {"healthy"}
    with pytest.raises(ValueError):
        run_benchmark(["nope"])


def test_the_command_line(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(benchmark_ai.config, "REPORTS_DIR", tmp_path)
    monkeypatch.setattr(benchmark_ai, "run_benchmark",
                        lambda problems, runs, make_client, on_row=None, max_tool_calls=None:
                        [benchmark._row("healthy", 1, "quick", set(), 1.0, tool_calls=3, model_rounds="",
                                        stop_reason="completed")])
    assert benchmark_ai.main(["--no-ai", "--problems", "healthy"]) == 0
    out = capsys.readouterr().out
    assert "quick: 100% correct" in out and list(tmp_path.glob("benchmark_*.md"))
    monkeypatch.setattr(benchmark_ai.settings, "ai_ready", lambda: False)
    assert benchmark_ai.main([]) == 1
