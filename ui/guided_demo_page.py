"""Guided Demo: the whole project in eight one-click steps, with talking points.

Made for presenting: every step does one thing for real (start the network, send messages, break
something, diagnose it, fix it with your approval), shows the measured result, and gives you two
or three sentences to say. Run the steps in order; "Reset the lab" at the end makes it repeatable.
"""

import time

import pandas as pd
import streamlit as st

from ai import settings
from ai.quick_diagnosis import run_quick_diagnosis
from ai.recovery_flow import RecoveryFlowError
from monitoring import diagnostics
from ui import charts
from ui.common import chaos_markers, frames_for
from ui.lab_controls import inject_problem, reset_lab

VERDICT = {"improved": "✅ Improved", "no_change": "⚠️ No measurable change", "worse": "❌ Got worse",
           "inconclusive": "❔ Inconclusive", "failed": "❌ The action failed"}


# ---------- what each step does (returns a result to show) ----------

def _step_start(ctx):
    lab, traffic = ctx["lab"], ctx["traffic"]
    reset_lab(lab, traffic)
    started = lab.start_all()
    traffic.start_all(rate_per_s=5.0)
    s = lab.get_summary()
    return {"lines": [f"{s['servers_online']} of {s['servers_total']} servers online, "
                      f"{s['clients_active']} of {s['clients_total']} clients active.",
                      "Background traffic: 5 messages per second from every client."],
            "ok": all(started.values())}


def _step_messages(ctx):
    lab = ctx["lab"]
    tcp_client = next((c.name for c in lab.clients() if c.protocol == "tcp"), None)
    udp_client = next((c.name for c in lab.clients() if c.protocol == "udp"), None)
    lines, ok = [], True
    if tcp_client:
        r = lab.send_message(tcp_client, "hello from the guided demo", count=3)
        ok &= r["ok"]
        lines.append(f"TCP {tcp_client}: {r['replies']} of 3 echoes came back, average round trip "
                     f"{r['rtt_avg_ms']:.1f} ms." if r.get("replies") else f"TCP {tcp_client}: {r.get('error')}")
    if udp_client:
        r = lab.send_message(udp_client, "numbered datagram", count=20)
        ok &= r["ok"]
        lines.append(f"UDP {udp_client}: {r['acked']} of {r['sent']} datagrams acknowledged "
                     "(each carries a sequence number)." if "acked" in r else f"UDP {udp_client}: {r.get('error')}")
    return {"lines": lines, "ok": ok}


def _latency_figure(ctx):
    frames = frames_for(ctx["collector"], 3, "tcp")
    return charts.latency_chart(frames, markers=chaos_markers(ctx["lab"], since=time.time() - 180))


def _step_latency(ctx):
    lab = ctx["lab"]
    what = inject_problem(lab, "high_latency")
    node = next(s for s in lab.servers() if s.protocol == "tcp")
    lat = diagnostics.measure_latency(node, samples=3)
    return {"lines": [f"Injected: {what}.",
                      f"Measured right after: average round trip {lat['rtt_avg_ms']:.0f} ms "
                      f"(it was a few ms before)."],
            "chart": True, "ok": True}


def _quick(ctx, problem):
    lab = ctx["lab"]
    reset_lab(lab)
    what = inject_problem(lab, problem)
    time.sleep(0.3)
    report = run_quick_diagnosis(ctx["tools"])
    lines = [f"Injected: {what}.", f"Quick diagnosis ({report['duration_s']:.1f} s, no AI): {report['summary']}."]
    lines += [f"- {f['problem']} on {f['node']}: {f['explanation']}" for f in report["findings"]]
    lines += [f"- measured: {c['summary']}" for c in report["checks"] if c["tool"] == "measurement"]
    return {"lines": lines, "findings": report["findings"], "ok": not report["healthy"]}


def _step_server_failure(ctx):
    return _quick(ctx, "server_failure")


def _step_rate_limit(ctx):
    return _quick(ctx, "rate_limit")


def _step_ai(ctx):
    lab, tools = ctx["lab"], ctx["tools"]
    if not settings.ai_ready():
        result = _quick(ctx, "combined")
        result["lines"].insert(0, "The AI is not running (start Ollama to use it), so the quick diagnosis "
                                  "answered instead.")
        return result
    reset_lab(lab)
    what = inject_problem(lab, "combined")
    from ai.agent import NetworkDoctorAgent
    from ai.llm_client import make_client
    from history.registry import register_investigation
    agent = NetworkDoctorAgent(make_client(st.session_state.get("doctor_model") or settings.active_model()), tools)
    status = ctx["status"]

    def on_event(ev):
        if ev.get("type") == "round":
            status.update(label=f"The AI is investigating: round {ev['round']} "
                                f"({ev['tool_calls']} tool calls so far)...")
        elif ev.get("type") == "tool_call":
            st.write(f"🔧 running {ev.get('name')} {ev.get('input') or ''}")

    inv = agent.investigate("Something is wrong with the UDP traffic.", on_event=on_event)
    register_investigation(inv)
    st.session_state.setdefault("doctor_runs", []).append({"agent": agent, "inv": inv})
    st.session_state["doctor_view"] = inv.id
    lines = [f"Injected: {what}.",
             f"The AI ran {inv.tool_calls} tools in {inv.rounds} rounds "
             f"({(inv.finished_at or time.time()) - inv.started_at:.0f} s, stop reason: {inv.stop_reason})."]
    if inv.reports:
        lines.append(inv.reports[0])
    findings = [{"problem": p["title"], "node": p["server"], "action": p["action"], "proposal_id": p["id"],
                 "explanation": p["reason"], "evidence": []} for p in agent.proposals_of(inv)
                if p["status"] == "awaiting_approval"]
    return {"lines": lines, "findings": findings, "ok": inv.stop_reason == "completed",
            "markdown": True}


def _step_multihop(ctx):
    lab = ctx["lab"]
    reset_lab(lab)
    what = inject_problem(lab, "router_latency")
    router = lab.get_node("router-1")
    trace = diagnostics.trace_path(router, samples=3)
    table = [{"hop": h["hop"], "address": h["address"], "answered": f"{h['answered']}/{h['sent']}",
              "round trip (ms)": None if h["rtt_avg_ms"] is None else round(h["rtt_avg_ms"], 1),
              "delay added here (ms)": None if h["added_ms"] is None else round(h["added_ms"], 1)}
             for h in trace["hops"]]
    report = run_quick_diagnosis(ctx["tools"])
    return {"lines": [f"Injected: {what}.", f"Trace: {trace['summary']}.",
                      f"Quick diagnosis: {report['summary']}."],
            "table": table, "findings": report["findings"], "ok": True}


def _step_reset(ctx):
    report = reset_lab(ctx["lab"], ctx["traffic"])
    changed = report["chaos_cleared"] + report["servers_started"] + report["clients_started"]
    return {"lines": ["Everything is healthy again" + (f" (restored: {', '.join(changed)})." if changed else ".")
                      , "Traffic generators stopped. Run the demo again from step 1 at any time."],
            "ok": not report["failed"]}


STEPS = [
    ("Start the network", _step_start,
     ["Two servers, several clients, and a **chaos link** (a proxy) in front of every server: all on "
      "127.0.0.1 with real sockets.",
      "The clients connect to the link, the link forwards to the server, so we can break the path on purpose."]),
    ("Prove it is real traffic", _step_messages,
     ["TCP: each message is framed with a 4-byte length prefix and echoed back; we measure the round trip.",
      "UDP: no connection and no guarantee, so every datagram carries a sequence number and the server "
      "acknowledges it. Missing numbers = loss (application-level).",
      "You can show these exact bytes in Wireshark (docs/WIRESHARK_GUIDE.md)."]),
    ("Break it: add 500 ms of latency", _step_latency,
     ["The link now holds every message for 500 ms before forwarding it.",
      "On the chart, the ▼ marker is the moment we injected it and the dashed line is the configured "
      "delay: cause and effect on one picture."]),
    ("Server failure: diagnose without AI", _step_server_failure,
     ["We stop the server process. The quick diagnosis tests the server through its link AND directly.",
      "Neither works, so it is the server, not the link. The fix is only a proposal until you approve it."]),
    ("Rate limit or latency? Tell them apart", _step_rate_limit,
     ["Both make a link slow. The trick: run one client, then three at once.",
      "With latency, three clients get three times as much through. With a rate limit they share one "
      "ceiling, so the total stays the same. That is how it knows."]),
    ("The AI Network Doctor on a combined problem", _step_ai,
     ["Now two problems at once: 200 ms latency and 40% UDP drop.",
      "The AI decides which measuring tools to run, cites the evidence ids, and proposes fixes. It cannot "
      "change anything itself: approve its proposal and the lab re-measures before and after.",
      "It runs locally with Ollama, for free."]),
    ("Multi-hop: which hop is slow?", _step_multihop,
     ["Path: client → router-1 → the server's link → server.",
      "Like traceroute, we measure the round trip to every hop; the difference between two hops is the "
      "delay added there. The fix goes to the right hop."]),
    ("Reset the lab", _step_reset,
     ["Every problem is cleared, stopped servers restart and clients reconnect.",
      "The history of everything we did is saved in SQLite: see Reports and History (CSV/PDF export)."]),
]


# ---------- page ----------

def _approve(ctx, finding, key):
    tools, flow = ctx["tools"], ctx["flow"]
    with st.status("Applying the fix and re-measuring...", expanded=True) as status:
        try:
            pid = finding.get("proposal_id") or tools.gate.propose(
                finding["action"], finding["node"], f"guided demo: {finding['explanation']}")["id"]
            result = flow.approve_and_verify(pid, on_step=st.write)
        except (RecoveryFlowError, ValueError, KeyError) as exc:
            st.error(str(exc))
            status.update(label="Could not apply", state="error")
            return
        status.update(label=f"Verdict: {VERDICT.get(result['verdict'], result['verdict'])}", state="complete")
    st.session_state.setdefault("guided_fixed", {})[key] = (
        f"{VERDICT.get(result['verdict'], result['verdict'])}: {result['explanation']}")


def _show_result(ctx, i, result):
    for line in result["lines"]:
        if result.get("markdown") and "\n" in line:
            with st.expander("The AI's report", expanded=False):
                st.markdown(line)
        else:
            st.write(line)
    if result.get("table"):
        st.dataframe(pd.DataFrame(result["table"]), width="stretch", hide_index=True)
    if result.get("chart"):
        st.plotly_chart(_latency_figure(ctx), width="stretch", key=f"guided_chart_{i}")
    fixed = st.session_state.get("guided_fixed", {})
    for j, f in enumerate(result.get("findings") or []):
        if not f.get("action"):
            continue
        key = f"{i}_{j}"
        if key in fixed:
            st.success(f"{f['action'].replace('_', ' ')} on {f['node']} · {fixed[key]}")
        elif st.button(f"Approve the fix: {f['action'].replace('_', ' ')} on {f['node']}", type="primary",
                       key=f"guided_fix_{key}"):
            _approve(ctx, f, key)
            st.rerun()


def render(lab, collector, traffic, tools, flow):
    st.caption("Present the whole project in eight clicks. Each step really does what it says and shows the "
               "measured result; the bullet points are what to say. Run them in order.")
    results = st.session_state.setdefault("guided_results", {})
    done = len(results)
    st.progress(min(done / len(STEPS), 1.0), text=f"{done} of {len(STEPS)} steps done")
    if st.button("Start over", key="guided_restart"):
        st.session_state["guided_results"] = {}
        st.session_state["guided_fixed"] = {}
        st.rerun()
    ctx = {"lab": lab, "collector": collector, "traffic": traffic, "tools": tools, "flow": flow}
    next_step = next((i for i in range(len(STEPS)) if i not in results), None)

    for i, (title, action, points) in enumerate(STEPS):
        mark = "✅" if i in results else ("👉" if i == next_step else "⬜")
        with st.expander(f"{mark} Step {i + 1}. {title}", expanded=(i == next_step or i == max(results, default=-1))):
            st.markdown("\n".join(f"- {p}" for p in points))
            if st.button(f"Run step {i + 1}" if i not in results else f"Run step {i + 1} again",
                         type="primary" if i == next_step else "secondary", key=f"guided_run_{i}"):
                with st.status(f"Step {i + 1}: {title}...", expanded=True) as status:
                    ctx["status"] = status
                    try:
                        result = action(ctx)
                    except Exception as exc:                  # show the problem, never crash the talk
                        result = {"lines": [f"This step failed: {exc}"], "ok": False}
                    status.update(label=f"Step {i + 1} done" if result.get("ok") else f"Step {i + 1}: see below",
                                  state="complete" if result.get("ok") else "error")
                results[i] = result
                for key in [k for k in st.session_state.get("guided_fixed", {}) if k.startswith(f"{i}_")]:
                    del st.session_state["guided_fixed"][key]
            if i in results:
                _show_result(ctx, i, results[i])
