"""Approval-based recovery with before/after verification.

SAFETY: approve_and_verify() is the only code path that executes a recovery action, and it is
called by the human (a button click or a typed 'y'). The AI can only propose.
Both measurements are made by the program with the Doctor's own tools, so the comparison
does not depend on the AI's opinion.
"""

import json
import threading
import time
from dataclasses import dataclass

from ai.agent import _summarize
from ai.recovery import ACTIONS

IMPROVE_RATIO = 0.6
WORSE_RATIO = 1.4

VERDICT_LABEL = {
    "improved": "Improved",
    "no_change": "No measurable change",
    "worse": "Got worse",
    "inconclusive": "Inconclusive",
    "failed": "Action failed",
}


class RecoveryFlowError(Exception):
    """The recovery flow cannot run right now (for example another one is already running)."""


# =====================================================================
# the judging rules
# =====================================================================

def judge_number(before, after, lower_is_better, min_abs):
    """improved / worse / no_change / inconclusive for a numeric metric."""
    if before is None or after is None:
        return "inconclusive"
    if lower_is_better:
        if after <= before * IMPROVE_RATIO and (before - after) >= min_abs:
            return "improved"
        if after >= before * WORSE_RATIO and (after - before) >= min_abs:
            return "worse"
    else:
        if after >= before * WORSE_RATIO and (after - before) >= min_abs:
            return "improved"
        if after <= before * IMPROVE_RATIO and (before - after) >= min_abs:
            return "worse"
    return "no_change"


def judge_bool(before, after):
    """For a yes/no metric where yes is good."""
    if before is None or after is None:
        return "inconclusive"
    if not before and after:
        return "improved"
    if before and not after:
        return "worse"
    return "no_change"


@dataclass(frozen=True)
class Plan:
    tests: tuple         # ((test key, extra tool arguments), ...)
    primary: str         # what the primary metric is called
    kind: str            # "low" (lower is better), "high" (higher is better) or "bool"
    path: dict           # protocol (or "any") -> (test key, dotted field)
    min_abs: float = 0.0
    unit: str = ""


PLANS = {
    "remove_latency": Plan((("latency", {"samples": 5}),), "Average round-trip time", "low",
                           {"any": ("latency", "rtt_avg_ms")}, 10.0, "ms"),
    "remove_jitter": Plan((("latency", {"samples": 10}),), "Round-trip jitter", "low",
                          {"any": ("latency", "rtt_jitter_ms")}, 5.0, "ms"),
    "disable_udp_drops": Plan((("udp_loss", {"count": 100}),), "UDP message loss", "low",
                              {"any": ("udp_loss", "loss_pct")}, 5.0, "%"),
    "restore_link": Plan((("connection", {}), ("latency", {"samples": 5})),
                         "Server reachable through the link", "bool",
                         {"any": ("connection", "via_link.reachable")}),
    "restart_server": Plan((("connection", {}), ("latency", {"samples": 5})),
                           "Server reachable through the link", "bool",
                           {"any": ("connection", "via_link.reachable")}),
    "remove_rate_limit": Plan((("throughput", {"duration_s": 2.0}), ("latency", {"samples": 5})),
                              "Messages per second", "high",
                              {"tcp": ("throughput", "msgs_per_s"),
                               "udp": ("throughput", "delivered_msgs_per_s")}, 5.0, "msg/s"),
}

# test key -> the Doctor tool that performs it
TEST_TOOLS = {
    "latency": "measure_latency",
    "udp_loss": "check_udp_message_loss",
    "throughput": "analyze_throughput",
    "connection": "test_server_connection",
}

# rows shown in the before/after table: (label, field, unit)
ROWS = {
    "latency": [("Probes answered", "successful", ""), ("Average RTT", "rtt_avg_ms", "ms"),
                ("Maximum RTT", "rtt_max_ms", "ms"), ("Jitter", "rtt_jitter_ms", "ms"),
                ("Failed probes", "failure_pct", "%")],
    "udp_loss": [("Messages sent", "sent", ""), ("Received by server", "received_by_server", ""),
                 ("Message loss", "loss_pct", "%")],
    "throughput_tcp": [("Messages per second", "msgs_per_s", "msg/s"),
                       ("Bytes per second", "bytes_per_s", "B/s"), ("Average RTT", "rtt_avg_ms", "ms")],
    "throughput_udp": [("Offered datagrams per second", "offered_msgs_per_s", "msg/s"),
                       ("Delivered datagrams per second", "delivered_msgs_per_s", "msg/s"),
                       ("Message loss", "loss_pct", "%")],
    "connection": [("Reachable through the link", "via_link.reachable", ""),
                   ("Reachable directly", "direct.reachable", ""),
                   ("Round trip through the link", "via_link.rtt_ms", "ms")],
}


def _get(evidence, dotted):
    """Read a dotted field from a recorded test result (None if missing or the test failed)."""
    if not evidence or not evidence.get("ok"):
        return None
    obj = evidence["result"]
    for part in dotted.split("."):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


def _fmt(value, unit=""):
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.1f}" + (unit if unit == "%" else (f" {unit}" if unit else ""))
    return f"{value}" + (f" {unit}" if unit else "")


# =====================================================================
# the flow
# =====================================================================

class RecoveryFlow:
    def __init__(self, tools, settle_s=0.5):
        self.tools = tools
        self.gate = tools.gate
        self.lab = tools.lab
        self.settle_s = settle_s
        self._lock = threading.Lock()
        self._results = []

    # ---------- reading ----------

    def results(self):
        return list(self._results)

    def results_for(self, investigation_id):
        return [r for r in self._results if r["investigation_id"] == investigation_id]

    def result_for_proposal(self, proposal_id):
        for r in self._results:
            if r["proposal"]["id"] == proposal_id:
                return r
        return None

    def unexplained(self, investigation_id):
        return [r for r in self.results_for(investigation_id) if not r["explained"]]

    def recovery_progress(self, inv):
        """Steps 9 to 12 of the workflow for this investigation. State: done or todo."""
        results = self.results_for(inv.id)
        executed = [r for r in results if r["verdict"] != "failed"]
        explained = bool(executed) and not self.unexplained(inv.id)
        return [
            {"label": "Execute the approved action", "state": "done" if results else "todo"},
            {"label": "Re-run the relevant tests", "state": "done" if executed else "todo"},
            {"label": "Compare before and after", "state": "done" if executed else "todo"},
            {"label": "Explain whether the recovery worked", "state": "done" if explained else "todo"},
        ]

    # ---------- the user's decisions ----------

    def reject(self, proposal_id):
        return self.gate.reject(proposal_id, rejected_by="user")

    def approve_and_verify(self, proposal_id, inv=None, on_step=None):
        if not self._lock.acquire(blocking=False):
            raise RecoveryFlowError("another recovery is already running")
        try:
            proposal = self.gate.get(proposal_id)
            if proposal is None:
                raise KeyError(f"no proposal '{proposal_id}'")
            if proposal["status"] != "awaiting_approval":
                raise ValueError(f"proposal {proposal_id} is already {proposal['status']}")
            node = self.lab.get_node(proposal["server"])
            plan = PLANS[proposal["action"]]

            t0 = time.time()
            timeline = []

            def note(message):
                timeline.append({"t_offset_s": round(time.time() - t0, 2), "message": message})
                if on_step:
                    on_step(message)

            note("Taking 'before' measurements...")
            before = self._run_tests(plan, node, inv, "before fix")

            note(f"Applying the approved action: {proposal['title']} on {node.name}...")
            done = self.gate.approve(proposal_id, approved_by="user")

            after, comparison, verdict, explanation = None, [], "failed", ""
            if done["status"] != "executed":
                explanation = f"The action failed: {(done.get('result') or {}).get('error', 'unknown error')}"
                note(explanation)
            else:
                time.sleep(self.settle_s)
                note("Re-running the same tests...")
                after = self._run_tests(plan, node, inv, "after fix")
                verdict, explanation = self._judge(plan, node.protocol, done, before, after)
                comparison = self._comparison(plan, node.protocol, before, after)
                note(f"Verdict: {VERDICT_LABEL[verdict]}. {explanation}")

            result = {
                "investigation_id": inv.id if inv is not None else None,
                "proposal": done,
                "verdict": verdict,
                "explanation": explanation,
                "before": before,
                "after": after,
                "comparison": comparison,
                "evidence_ids": {
                    "before": [e["evidence_id"] for e in before.values() if "evidence_id" in e],
                    "after": [e["evidence_id"] for e in (after or {}).values() if "evidence_id" in e],
                },
                "timeline": timeline,
                "started_at": t0,
                "duration_s": time.time() - t0,
                "explained": False,
            }
            self._results.append(result)
            return result
        finally:
            self._lock.release()

    # ---------- internals ----------

    def _record(self, inv, tool, args, result, seconds, phase):
        ok = not result.get("error")
        summary = f"({phase}) {_summarize(tool, result)}"
        entry = {"tool": tool, "input": args, "ok": ok, "result": result, "summary": summary}
        if inv is not None:
            entry["evidence_id"] = f"E{len(inv.evidence) + 1}"
            inv.evidence.append({"id": entry["evidence_id"], "tool": tool, "input": args, "ok": ok,
                                 "duration_s": round(seconds, 2), "summary": summary, "result": result})
        return entry

    def _run_tests(self, plan, node, inv, phase):
        out = {}
        for key, extra in plan.tests:
            tool = TEST_TOOLS[key]
            args = {"server": node.name, **extra}
            started = time.time()
            result = self.tools.call(tool, args)
            out[key] = self._record(inv, tool, args, result, time.time() - started, phase)
        return out

    @staticmethod
    def _judge(plan, protocol, done, before, after):
        test, field = plan.path.get(protocol) or plan.path["any"]
        b = _get(before.get(test), field)
        a = _get(after.get(test), field)
        if plan.kind == "bool":
            verdict = judge_bool(b, a)
        else:
            verdict = judge_number(b, a, plan.kind == "low", plan.min_abs)
        text = f"{plan.primary}: {_fmt(b, plan.unit)} before, {_fmt(a, plan.unit)} after."
        if (done.get("result") or {}).get("changed") is False:
            text += " The action did not change anything (the setting was already in that state)."
        return verdict, text

    @staticmethod
    def _comparison(plan, protocol, before, after):
        rows = []
        for key, _ in plan.tests:
            row_key = f"{key}_{protocol}" if key == "throughput" else key
            for label, field, unit in ROWS[row_key]:
                b = _get(before.get(key), field)
                a = _get(after.get(key), field)
                change = None
                if isinstance(b, (int, float)) and isinstance(a, (int, float)) \
                        and not isinstance(b, bool) and not isinstance(a, bool):
                    change = a - b
                rows.append({"test": key, "label": label, "unit": unit,
                             "before": b, "after": a, "change": change})
        return rows

    # ---------- the AI explanation (step 12) ----------

    def explain(self, agent, inv, on_event=None):
        """Ask the Doctor to explain whether the approved recovery worked, from the new evidence."""
        results = self.unexplained(inv.id)
        if not results:
            raise RecoveryFlowError("there is nothing new to explain")
        # Keep the new evidence small enough for the model's context (local models: about 1,700 chars each).
        entry_limit = max(600, min(2500, getattr(agent, "max_result_chars", 5000) // 2))
        agent.follow_up(inv, _explanation_request(results, entry_limit), on_event=on_event)
        if inv.stop_reason == "completed":
            for r in results:
                r["explained"] = True
        return inv


def _compact(entries, limit=2500):
    out = {}
    for key, e in entries.items():
        label = f"{e.get('evidence_id', key)} {e['tool']}"
        text = json.dumps(e["result"], default=str)
        out[label] = json.loads(text) if len(text) <= limit else text[:limit] + "...(shortened)"
    return out


def _explanation_request(results, entry_limit=2500):
    lines = [
        "The user APPROVED the proposal(s) below and the lab executed them. The relevant tests were "
        "re-run automatically right before and right after each action, using the same tools you use. "
        "The new results carry evidence ids. Now that the fix has been applied and re-measured, you may "
        "state results, but only from this new evidence.",
        "",
    ]
    for r in results:
        p = r["proposal"]
        lines.append(f"### {p['id']}: {p['action']} on {p['server']} (status: {p['status']})")
        lines.append(f"Action result: {json.dumps(p.get('result'), default=str)}")
        if r["verdict"] == "failed":
            lines.append(f"The action FAILED: {r['explanation']}")
        else:
            lines.append("BEFORE: " + json.dumps(_compact(r["before"], entry_limit), default=str))
            lines.append("AFTER: " + json.dumps(_compact(r["after"], entry_limit), default=str))
            lines.append(f"Automatic verdict (a simple documented rule, not an opinion): "
                         f"{VERDICT_LABEL[r['verdict']]}. {r['explanation']}")
        lines.append("")
    lines += [
        "Write a short report with exactly these headings, in this order:",
        "## Result",
        "(state plainly: the recovery worked, partly worked, or did not work, and cite evidence ids)",
        "## Before vs after",
        "(the key numbers, before and after, with evidence ids)",
        "## Still unusual",
        "(anything the new measurements show that still looks wrong, or 'nothing')",
        "## Next step",
        "(if another fix is justified, call apply_recovery_action for it, which again needs the "
        "user's approval; otherwise say no further action is needed)",
        "Rules: use only facts from tool results, mention that UDP loss is application-level, and "
        "do not claim anything the measurements do not show.",
    ]
    return "\n".join(lines)


def result_text(result):
    """Plain-text version of one verification result (for the terminal demos)."""
    p = result["proposal"]
    lines = [f"{p['id']}: {p['title']} on {p['server']}  [{p['status']}]",
             f"Verdict: {VERDICT_LABEL[result['verdict']]}. {result['explanation']}"]
    if result["comparison"]:
        lines.append(f"  {'metric':34}{'before':>14}{'after':>14}")
        for row in result["comparison"]:
            lines.append(f"  {row['label']:34}{_fmt(row['before'], row['unit']):>14}"
                         f"{_fmt(row['after'], row['unit']):>14}")
    return "\n".join(lines)
