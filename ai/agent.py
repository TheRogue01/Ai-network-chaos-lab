"""The AI Network Doctor agent: Claude + the lab's tools in an investigation loop.

Safety limits: a tool-call budget, an input-token budget, a hard iteration cap,
an evidence-first rule for recovery proposals, and proposals only (never execution).
"""

import json
import time
import uuid

from ai import settings
from ai.llm_client import LLMError, response_text, tool_uses
from ai.prompts import DEFAULT_QUESTION, SYSTEM_PROMPT
from ai.tools import MAX_RESULT_CHARS

# Tools that gather evidence about a problem (get_network_status and history do not count).
EVIDENCE_TOOLS = {"measure_latency", "check_udp_message_loss", "analyze_throughput",
                  "test_server_connection", "inspect_connections", "trace_path"}
MIN_EVIDENCE_BEFORE_PROPOSAL = 2


class Investigation:
    """Everything about one investigation: events, evidence, proposals, report, usage."""

    def __init__(self, question):
        self.id = uuid.uuid4().hex[:8]
        self.question = question
        self.model = None
        self.started_at = time.time()
        self.finished_at = None
        self.events = []
        self.evidence = []
        self.proposal_ids = []
        self.reports = []
        self.final_report = ""
        self.stop_reason = None        # completed, max_iterations, budget, error, no_api_key
        self.error = None
        self.tool_calls = 0
        self.rounds = 0                # how many times the model was asked
        self.model_seconds = 0.0       # total time spent waiting for the model
        self.usage = {"requests": 0, "input_tokens": 0, "output_tokens": 0}
        self.est_cost_usd = None
        self._messages = []            # the conversation sent to Claude (not exported)

    def to_dict(self):
        return {
            "id": self.id,
            "question": self.question,
            "model": self.model,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "stop_reason": self.stop_reason,
            "error": self.error,
            "tool_calls": self.tool_calls,
            "rounds": self.rounds,
            "model_seconds": round(self.model_seconds, 1),
            "usage": dict(self.usage),
            "est_cost_usd": self.est_cost_usd,
            "final_report": self.final_report,
            "reports": list(self.reports),
            "proposal_ids": list(self.proposal_ids),
            "evidence": list(self.evidence),
            "events": list(self.events),
        }


def _summarize(name, result):
    """One line describing a tool result (for the live log)."""
    if result.get("error"):
        return f"error: {result['error']}"
    try:
        if name == "measure_latency":
            avg = result.get("rtt_avg_ms")
            return (f"{result['successful']}/{result['samples']} probes answered, average "
                    + ("n/a" if avg is None else f"{avg} ms"))
        if name == "check_udp_message_loss":
            return f"loss {result['loss_pct']}% ({result['missing_count']}/{result['sent']} missing)"
        if name == "analyze_throughput":
            if result.get("protocol") == "tcp":
                return f"{result['msgs_per_s']} messages/s"
            return (f"offered {result['offered_msgs_per_s']} / delivered "
                    f"{result['delivered_msgs_per_s']} datagrams/s")
        if name == "test_server_connection":
            return (f"via link: {'reachable' if result['via_link']['reachable'] else 'NOT reachable'}, "
                    f"direct: {'reachable' if result['direct']['reachable'] else 'NOT reachable'}")
        if name == "get_network_status":
            states = ", ".join(f"{s['name']}={s['status']}" for s in result["servers"])
            return f"{len(result['servers'])} servers ({states}), {len(result['clients'])} clients"
        if name == "trace_path":
            return result["summary"]
        if name == "inspect_connections":
            return f"{len(result['servers'])} server(s) inspected"
        if name == "get_experiment_history":
            return f"{len(result['experiments'])} experiment(s)"
        if name == "apply_recovery_action":
            return f"proposal {result['proposal_id']} created, awaiting your approval"
    except (KeyError, TypeError):
        pass
    return "ok"


def _to_json(result, limit=MAX_RESULT_CHARS):
    """The tool result as JSON text for the model, cut to `limit` characters if needed."""
    text = json.dumps(result, default=str)
    if len(text) > limit:
        keep = max(200, limit - 120)
        text = json.dumps({"truncated": True,
                           "note": "result shortened to fit the model's context window",
                           "partial_result": text[:keep]})
    return text


class NetworkDoctorAgent:
    def __init__(self, client, tools, max_tool_calls=None, max_tokens=1800,
                 max_total_input_tokens=250_000, max_result_chars=None):
        self.client = client
        self.tools = tools
        # Defaults come from the model client: a free local model gets smaller results and
        # fewer tool calls so the whole investigation fits in its context window.
        self.max_tool_calls = int(max_tool_calls or getattr(client, "recommended_tool_calls", 12))
        self.max_result_chars = int(max_result_chars or getattr(client, "max_result_chars", MAX_RESULT_CHARS))
        self.max_tokens = max_tokens
        self.max_total_input_tokens = max_total_input_tokens
        self.history = []

    @property
    def max_iterations(self):
        return self.max_tool_calls + 4

    # =================================================================
    # public API
    # =================================================================

    def investigate(self, question=None, on_event=None):
        inv = Investigation(question)
        inv.model = self.client.model
        text = DEFAULT_QUESTION
        if question and question.strip():
            text += f"\n\nThe user reports: {question.strip()}"
        inv._messages.append({"role": "user", "content": text})
        self.history.append(inv)
        self._emit(inv, "user", on_event, text=question or "(no symptom given)")
        self._run(inv, on_event)
        return inv

    def follow_up(self, inv, message, on_event=None):
        """Continue an investigation with a new message from the user."""
        self._append_user(inv, message)
        inv.stop_reason = None
        inv.error = None
        inv.finished_at = None
        self._emit(inv, "user", on_event, text=message)
        self._run(inv, on_event)
        return inv

    def proposals_of(self, inv):
        found = [self.tools.gate.get(pid) for pid in inv.proposal_ids]
        return [p for p in found if p]

    def workflow_progress(self, inv):
        """The investigation steps and where this run stands. State: done, todo or waiting."""
        ok_tools = [e["tool"] for e in inv.evidence if e["ok"]]
        evidence_count = sum(1 for t in ok_tools if t in EVIDENCE_TOOLS)
        proposals = self.proposals_of(inv)
        pending = [p for p in proposals if p["status"] == "awaiting_approval"]
        steps = [
            ("Observe the network (get_network_status)", "done" if "get_network_status" in ok_tools else "todo"),
            ("Select and run diagnostic tools", "done" if evidence_count >= 1 else "todo"),
            (f"Collect enough evidence (at least {MIN_EVIDENCE_BEFORE_PROPOSAL} measurements)",
             "done" if evidence_count >= MIN_EVIDENCE_BEFORE_PROPOSAL else "todo"),
            ("Analyze the evidence and explain the likely cause", "done" if inv.final_report else "todo"),
            ("Recommend a recovery action",
             "done" if (proposals or (inv.final_report and evidence_count >= 1)) else "todo"),
        ]
        if proposals:
            steps.append(("Wait for your approval", "waiting" if pending else "done"))
        return [{"label": label, "state": state} for label, state in steps]

    # =================================================================
    # internals
    # =================================================================

    def _emit(self, inv, kind, on_event, **fields):
        event = {"t": round(time.time() - inv.started_at, 2), "type": kind, **fields}
        inv.events.append(event)
        if on_event:
            try:
                on_event(event)
            except Exception:
                pass

    @staticmethod
    def _append_user(inv, text):
        """Add a user message, merging with the previous one if that was also from the user."""
        if inv._messages and inv._messages[-1]["role"] == "user":
            last = inv._messages[-1]
            if isinstance(last["content"], str):
                last["content"] = last["content"] + "\n\n" + text
            else:
                last["content"] = list(last["content"]) + [{"type": "text", "text": text}]
        else:
            inv._messages.append({"role": "user", "content": text})

    def _run(self, inv, on_event):
        schemas = self.tools.tool_schemas()
        run_calls = 0
        try:
            for _ in range(self.max_iterations):
                if inv.usage["input_tokens"] >= self.max_total_input_tokens:
                    inv.stop_reason = "budget"
                    inv.error = "Stopped: the input-token budget for this investigation was used up."
                    self._emit(inv, "error", on_event, text=inv.error)
                    break

                before = dict(self.client.usage)
                inv.rounds += 1
                self._emit(inv, "round", on_event, round=inv.rounds, max_rounds=self.max_iterations,
                           tool_calls=inv.tool_calls, max_tool_calls=self.max_tool_calls)
                asked = time.monotonic()
                response = self.client.create_message(inv._messages, system=SYSTEM_PROMPT,
                                                      tools=schemas, max_tokens=self.max_tokens)
                model_s = time.monotonic() - asked
                inv.model_seconds += model_s
                self._emit(inv, "model_answer", on_event, round=inv.rounds, seconds=round(model_s, 1))
                for key in ("requests", "input_tokens", "output_tokens"):
                    inv.usage[key] += self.client.usage[key] - before[key]
                inv._messages.append({"role": "assistant", "content": response.content})

                text = response_text(response).strip()
                calls = tool_uses(response)
                if not calls:
                    if getattr(response, "stop_reason", None) == "max_tokens":
                        text += "\n\n_(The answer was cut off because it hit the length limit.)_"
                    inv.final_report = text
                    inv.reports.append(text)
                    inv.stop_reason = "completed"
                    self._emit(inv, "final", on_event, text=text)
                    break
                if text:
                    self._emit(inv, "assistant_text", on_event, text=text)

                results = []
                for call in calls:
                    args = dict(call.input) if isinstance(call.input, dict) else {}
                    if run_calls >= self.max_tool_calls:
                        result = {"error": "Tool call limit reached for this investigation. "
                                           "Write your final report now using the evidence you already have."}
                        self._emit(inv, "guard", on_event,
                                   text=f"Tool call limit ({self.max_tool_calls}) reached; '{call.name}' was not run.")
                    else:
                        run_calls += 1
                        inv.tool_calls += 1
                        result = self._execute(inv, call.name, args, on_event)
                    results.append({"type": "tool_result", "tool_use_id": call.id,
                                    "content": _to_json(result, self.max_result_chars)})
                inv._messages.append({"role": "user", "content": results})
            else:
                inv.stop_reason = "max_iterations"
                inv.error = "Stopped: the investigation hit its step limit without a final report."
                self._emit(inv, "error", on_event, text=inv.error)
        except LLMError as exc:
            inv.error = str(exc)
            inv.stop_reason = "error" if self.client.is_configured else "no_api_key"
            self._emit(inv, "error", on_event, text=inv.error)
        finally:
            inv.finished_at = time.time()
            inv.est_cost_usd = settings.estimate_cost(inv.model, inv.usage["input_tokens"],
                                                      inv.usage["output_tokens"])

    def _execute(self, inv, name, args, on_event):
        """Run one tool call, record it as evidence, and return the result for Claude."""
        self._emit(inv, "tool_call", on_event, name=name, input=args)
        started = time.time()

        good_evidence = sum(1 for e in inv.evidence if e["ok"] and e["tool"] in EVIDENCE_TOOLS)
        if name == "apply_recovery_action" and good_evidence < MIN_EVIDENCE_BEFORE_PROPOSAL:
            result = {"error": (f"Gather more evidence before proposing a fix: run at least "
                                f"{MIN_EVIDENCE_BEFORE_PROPOSAL} measuring tools successfully first "
                                f"(you have {good_evidence}). Then propose again, citing the evidence.")}
            self._emit(inv, "guard", on_event,
                       text="Recovery proposal blocked: not enough evidence collected yet.")
        else:
            result = self.tools.call(name, args)

        ok = not result.get("error")
        evidence_id = f"E{len(inv.evidence) + 1}"
        summary = _summarize(name, result)
        inv.evidence.append({
            "id": evidence_id, "tool": name, "input": args, "ok": ok,
            "duration_s": round(time.time() - started, 2), "summary": summary, "result": result,
        })
        result = dict(result)
        result["evidence_id"] = evidence_id
        if name == "apply_recovery_action" and ok and result.get("proposal_id"):
            if result["proposal_id"] not in inv.proposal_ids:
                inv.proposal_ids.append(result["proposal_id"])
        self._emit(inv, "tool_result", on_event, evidence_id=evidence_id, name=name, ok=ok,
                   summary=summary, duration_s=round(time.time() - started, 2))
        return result
