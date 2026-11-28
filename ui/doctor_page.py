"""AI Network Doctor page: setup, investigation, approval, verification, tool explorer."""

import json
import time
from datetime import datetime

import pandas as pd
import streamlit as st

from ai import settings
from ai.agent import NetworkDoctorAgent
from ai.llm_client import make_client
from ai.quick_diagnosis import run_quick_diagnosis
from ai.recovery_flow import RecoveryFlowError
from ai.tools import TOOL_DEFAULTS, TOOL_KIND
from experiments.runner import format_value
from history.registry import register_investigation

STATE_ICON = {"done": "✅", "todo": "⬜", "waiting": "⏳"}
VERDICT_BADGE = {
    "improved": "✅ Improved",
    "no_change": "⚠️ No measurable change",
    "worse": "❌ Got worse",
    "inconclusive": "❔ Inconclusive",
    "failed": "❌ The action failed",
}


def _model_options():
    options = list(settings.KNOWN_MODELS)
    current = settings.get_model()
    if current not in options:
        options.insert(0, current)
    return options


def _model_label(name):
    return settings.KNOWN_MODELS.get(name, {}).get("label", name)


def _inputs(schema, prefix):
    values = {}
    for pname, spec in schema["input_schema"]["properties"].items():
        key = f"{prefix}_{pname}"
        help_text = spec.get("description")
        if "enum" in spec:
            values[pname] = st.selectbox(pname, spec["enum"], key=key, help=help_text)
        elif spec.get("type") == "integer":
            low, high = spec.get("minimum", 0), spec.get("maximum", 1000)
            default = min(max(int(TOOL_DEFAULTS.get(pname, low)), low), high)
            values[pname] = st.number_input(pname, min_value=low, max_value=high, value=default,
                                            step=1, key=key, help=help_text)
        elif spec.get("type") == "number":
            low, high = float(spec.get("minimum", 0)), float(spec.get("maximum", 100))
            default = min(max(float(TOOL_DEFAULTS.get(pname, low)), low), high)
            values[pname] = st.number_input(pname, min_value=low, max_value=high, value=default,
                                            step=0.5, key=key, help=help_text)
        else:
            values[pname] = st.text_input(pname, key=key, help=help_text)
    return values


def _render_event(ev):
    """Shows investigation events live inside a status box."""
    kind = ev["type"]
    if kind == "assistant_text":
        st.markdown(f"💬 {ev['text']}")
    elif kind == "tool_call":
        st.markdown(f"🔧 **{ev['name']}** `{json.dumps(ev['input'])}`")
    elif kind == "tool_result":
        st.caption(f"↳ {ev['evidence_id']}: {ev['summary']} ({ev['duration_s']:.1f} s)")
    elif kind == "guard":
        st.warning(ev["text"])
    elif kind == "error":
        st.error(ev["text"])
    elif kind == "model_answer":
        st.caption(f"⏱ the model answered round {ev['round']} in {ev['seconds']:.0f} s")


def _progress(status, action):
    """An event handler that also keeps the status box title up to date:
    which round the model is on, how many tools have run, and the time so far."""
    started = time.monotonic()

    def on_event(ev):
        _render_event(ev)
        elapsed = time.monotonic() - started
        if ev["type"] == "round":
            status.update(label=f"{action}: round {ev['round']}, asking the model "
                                f"({ev['tool_calls']} of up to {ev['max_tool_calls']} tool calls done, "
                                f"{elapsed:.0f} s so far)")
        elif ev["type"] == "tool_call":
            status.update(label=f"{action}: running {ev['name']} ({elapsed:.0f} s so far)")
    return on_event


def _setup_section(ready):
    provider = settings.get_provider()
    with st.expander("AI setup", expanded=not ready):
        if provider == "ollama":
            st.markdown("**Free local AI (Ollama):** it runs on your own computer. No account, no key, no cost.")
            if ready:
                st.success(f"Ollama is running at {settings.get_ollama_url()}.")
            else:
                st.warning("Ollama is not running. The simulator works without it, but the Doctor needs it.")
                st.code("# 1. Install Ollama from https://ollama.com and start it\n"
                        "# 2. Download the model once (several GB):\n"
                        "ollama pull qwen3:8b\n"
                        "# 3. Reload this page", language="powershell")
            options = list(settings.OLLAMA_MODELS)
            current = settings.get_ollama_model()
            if current not in options:
                options.insert(0, current)
            model = st.selectbox("Local model", options, index=options.index(current),
                                 format_func=lambda m: settings.OLLAMA_MODELS.get(m, m), key="doctor_model")
            st.caption("Free local models are weaker than Claude, so diagnoses can be less reliable or "
                       "less consistent. Your approval and the measured before/after check still protect you.")
            button_label, spinner_text = "Test the connection", "Asking the local model to say OK..."
        elif provider == "gemini":
            st.markdown("**Free online AI (Google Gemini):** no download. It needs the internet and a free "
                        "API key from Google AI Studio. The free tier limits how many requests you can send "
                        "per minute and per day.")
            key = settings.get_gemini_key()
            if key:
                st.success(f"Gemini API key found ({settings.mask_key(key)}). The free tier costs nothing.")
            else:
                st.warning("No Gemini API key found. The simulator works without it, but the Doctor needs one.")
                st.code(f"# 1. Make a free key at {settings.GEMINI_KEY_PAGE}\n"
                        "# 2. Put these lines in the .env file in the project folder:\n"
                        "CHAOS_LAB_PROVIDER=gemini\nGEMINI_API_KEY=your-key-here\n"
                        "# 3. Restart Streamlit", language="powershell")
            options = list(settings.GEMINI_MODELS)
            current = settings.get_gemini_model()
            if current not in options:
                options.insert(0, current)
            model = st.selectbox("Gemini model", options, index=options.index(current),
                                 format_func=lambda m: settings.GEMINI_MODELS.get(m, m), key="doctor_model")
            st.caption("Only the Doctor's questions and the lab's measurements are sent to Google. The key is never "
                       "written to a log or a report. If you see a 'free limit' message, wait a minute and try again.")
            button_label, spinner_text = "Test the connection (free)", "Asking Gemini to say OK..."
        else:
            key = settings.get_api_key()
            if key:
                st.success(f"API key found ({settings.mask_key(key)}). Claude is a paid service.")
            else:
                st.warning("No API key found. The simulator works without it, but the Doctor needs one.")
                st.code("Copy-Item .env.example .env\nnotepad .env      # put your key after ANTHROPIC_API_KEY=\n"
                        "# then restart Streamlit", language="powershell")
            options = _model_options()
            model = st.selectbox("Claude model", options, index=options.index(settings.get_model()),
                                 format_func=_model_label, key="doctor_model")
            info = settings.KNOWN_MODELS.get(model)
            if info:
                st.caption(f"Reported price: ${info['input_per_mtok']:g} per million input tokens, "
                           f"${info['output_per_mtok']:g} per million output tokens. "
                           f"Check the official page: {settings.PRICING_URL}")
            button_label, spinner_text = ("Test the connection (costs a fraction of a cent)",
                                          "Asking Claude to say OK...")
        if st.button(button_label, disabled=not ready, key="doctor_test"):
            with st.spinner(spinner_text):
                result = make_client(model).test_connection()
            if result["ok"]:
                cost = result["est_cost_usd"]
                st.success(f"The AI answered: {result['reply']!r} "
                           f"({result['input_tokens']} in / {result['output_tokens']} out tokens"
                           f"{', free' if not cost else f', about ${cost:.5f}'}).")
            else:
                st.error(result["error"])
    return st.session_state.get("doctor_model", settings.active_model())


def _show_verification(result):
    st.markdown(f"**{VERDICT_BADGE.get(result['verdict'], result['verdict'])}** · {result['explanation']}")
    if result["comparison"]:
        st.dataframe(pd.DataFrame([{
            "Test": r["test"], "Metric": r["label"],
            "Before": format_value(r["before"], r["unit"]),
            "After": format_value(r["after"], r["unit"]),
        } for r in result["comparison"]]), width="stretch", hide_index=True)
    ids = result["evidence_ids"]
    if ids["before"] or ids["after"]:
        st.caption(f"Evidence: before {', '.join(ids['before']) or '-'}; after {', '.join(ids['after']) or '-'}")


def _show_investigation(agent, inv, flow):
    st.markdown(f"#### Investigation {inv.id}")
    steps = agent.workflow_progress(inv)
    if inv.proposal_ids:
        steps = steps + flow.recovery_progress(inv)
    st.markdown("\n".join(f"{STATE_ICON[s['state']]} {s['label']}" for s in steps))

    if inv.error:
        st.error(inv.error)
    for i, report in enumerate(inv.reports):
        if i == 0:
            st.markdown("##### Diagnosis")
        else:
            st.markdown(f"##### Report {i + 1}")
        st.markdown(report)

    cost = inv.est_cost_usd
    took = (inv.finished_at or inv.started_at) - inv.started_at
    st.caption(f"Model {inv.model} · {inv.rounds} model rounds ({inv.model_seconds:.0f} s waiting for it) · "
               f"{inv.tool_calls} tool calls · "
               f"{inv.usage['input_tokens']} input / {inv.usage['output_tokens']} output tokens"
               f"{'' if cost is None else f' · about ${cost:.4f}'} · {took:.0f} s · {inv.stop_reason}")

    with st.expander(f"Evidence behind the reports ({len(inv.evidence)} tool results)"):
        if inv.evidence:
            st.dataframe(pd.DataFrame([{"id": e["id"], "tool": e["tool"], "input": json.dumps(e["input"]),
                                        "ok": e["ok"], "summary": e["summary"]} for e in inv.evidence]),
                         width="stretch", hide_index=True)
            for e in inv.evidence:
                st.markdown(f"**{e['id']}** · {e['tool']}")
                st.json(e["result"], expanded=False)
        else:
            st.caption("No tools were run.")

    # ----- proposals: this is where YOU decide -----
    st.markdown("**Recovery proposals**")
    proposals = agent.proposals_of(inv)
    if not proposals:
        st.caption("No proposals.")
    auto = st.checkbox("Ask the Doctor to explain the results automatically after my last decision",
                       value=True, key=f"auto_{inv.id}")
    changed = False
    for p in proposals:
        with st.container(border=True):
            st.markdown(f"**{p['id']}** · {p['title']} on `{p['server']}`")
            st.caption(f"The Doctor's reason: {p['reason'] or '(none given)'}")
            if p["status"] == "awaiting_approval":
                c1, c2, _ = st.columns([1, 1, 3])
                approve = c1.button("Approve and apply", type="primary", key=f"approve_{p['id']}")
                reject = c2.button("Reject", key=f"reject_{p['id']}")
                if approve:
                    with st.status(f"Applying '{p['title']}' and re-testing...", expanded=True) as status:
                        try:
                            result = flow.approve_and_verify(p["id"], inv=inv, on_step=st.write)
                        except (RecoveryFlowError, ValueError, KeyError) as exc:
                            st.error(str(exc))
                            status.update(label="Could not apply", state="error")
                        else:
                            status.update(label=f"Verdict: {VERDICT_BADGE[result['verdict']]}", state="complete")
                            still_pending = [x for x in agent.proposals_of(inv)
                                             if x["status"] == "awaiting_approval"]
                            if auto and not still_pending and flow.unexplained(inv.id) \
                                    and agent.client.is_configured:
                                st.write("Asking the Doctor to explain the results...")
                                flow.explain(agent, inv, on_event=_progress(status, "Explaining the result"))
                            changed = True
                if reject:
                    flow.reject(p["id"])
                    changed = True
            else:
                st.markdown(f"Status: **{p['status']}**")
                result = flow.result_for_proposal(p["id"])
                if result:
                    _show_verification(result)
    if changed:
        st.rerun()

    pending = [p for p in proposals if p["status"] == "awaiting_approval"]
    if flow.unexplained(inv.id) and not pending:
        if st.button("Ask the Doctor to explain the results", key=f"explain_{inv.id}"):
            with st.status("The Doctor is comparing before and after...", expanded=True) as status:
                flow.explain(agent, inv, on_event=_progress(status, "Comparing before and after"))
                status.update(label="Done", state="complete" if inv.stop_reason == "completed" else "error")
            st.rerun()

    follow = st.text_input("Ask a follow-up question", key=f"fu_{inv.id}",
                           placeholder="e.g. Why do you think it is the link and not the server?")
    if st.button("Send follow-up", key=f"fu_btn_{inv.id}", disabled=not follow.strip()):
        with st.status("The Doctor is thinking...", expanded=True) as status:
            agent.follow_up(inv, follow.strip(), on_event=_progress(status, "Answering"))
            status.update(label="Done", state="complete" if inv.stop_reason == "completed" else "error")
        st.rerun()

    st.download_button("Download investigation (JSON)",
                       json.dumps({**inv.to_dict(), "recovery_results": flow.results_for(inv.id)},
                                  indent=2, default=str),
                       file_name=f"investigation_{inv.id}.json", mime="application/json",
                       key=f"dl_{inv.id}")


def _quick_section(lab, tools, flow):
    st.subheader("Quick diagnosis (no AI, a few seconds)")
    st.caption("Written rules run the same measuring tools the AI uses: a connection test through the link "
               "and directly, round-trip times, UDP loss, and one client against three clients to tell a "
               "rate limit (a shared ceiling) from added delay (each message waits). Works without Ollama. "
               "Like the AI, it only proposes fixes.")
    if st.button("Run quick diagnosis", key="quick_go"):
        with st.status("Measuring...", expanded=True) as status:
            report = run_quick_diagnosis(tools, on_step=st.write)
            status.update(label=f"Quick diagnosis finished in {report['duration_s']:.1f} s", state="complete")
        st.session_state["quick_report"] = report
        st.session_state["quick_proposals"] = {}
    report = st.session_state.get("quick_report")
    if not report:
        return
    if report["healthy"]:
        st.success(report["summary"])
    for i, f in enumerate(report["findings"]):
        with st.container(border=True):
            st.markdown(f"**{f['problem'].capitalize()}** on `{f['node']}` ({f['node_kind']})")
            st.write(f["explanation"])
            st.caption("Evidence: " + "; ".join(f["evidence"]))
            proposals = st.session_state.setdefault("quick_proposals", {})
            pid = proposals.get(i)
            if f["action"] is None:
                st.caption("No automatic fix: do this by hand.")
            elif pid is None:
                if st.button(f"Approve and apply: {f['action'].replace('_', ' ')}", type="primary",
                             key=f"quick_fix_{i}"):
                    with st.status("Applying the fix and re-testing...", expanded=True) as status:
                        try:
                            p = tools.gate.propose(f["action"], f["node"], f"quick diagnosis: {f['explanation']}")
                            proposals[i] = p["id"]
                            result = flow.approve_and_verify(p["id"], on_step=st.write)
                        except (RecoveryFlowError, ValueError, KeyError) as exc:
                            st.error(str(exc))
                            status.update(label="Could not apply", state="error")
                        else:
                            status.update(label=f"Verdict: {VERDICT_BADGE[result['verdict']]}", state="complete")
            if pid is not None:
                result = flow.result_for_proposal(pid)
                if result:
                    _show_verification(result)
    with st.expander(f"What was measured ({len(report['checks'])} checks, {report['duration_s']:.1f} s)"):
        for c in report["checks"]:
            st.write(("✅ " if c["ok"] else "⚠️ ") + c["summary"])


def render(lab, tools, flow):
    ready = settings.ai_ready()
    model = _setup_section(ready)
    _quick_section(lab, tools, flow)

    st.subheader("Investigate the network")
    st.caption("The Doctor decides which tools to run, runs them for real, explains the likely cause "
               "with evidence, and proposes a fix. It cannot change anything by itself: you approve "
               "each fix, then the lab re-tests and compares before and after.")
    symptom = st.text_area("What do you see? (optional)", key="doctor_symptom", height=80,
                           placeholder="e.g. Connections to tcp-server-1 keep failing")
    default_calls = 10 if settings.get_provider() == "ollama" else 12
    max_calls = st.number_input("Tool call limit", min_value=4, max_value=20, value=default_calls,
                                key="doctor_max_calls",
                                help="A free local model works best with 10 or fewer: more evidence "
                                     "than fits in its context window would be silently forgotten.")

    if st.button("Investigate the network", type="primary", disabled=not ready, key="doctor_go"):
        agent = NetworkDoctorAgent(make_client(model), tools, max_tool_calls=int(max_calls))
        with st.status("The Doctor is investigating...", expanded=True) as status:
            inv = agent.investigate(symptom.strip() or None, on_event=_progress(status, "Investigating"))
            register_investigation(inv)
            done = inv.stop_reason == "completed"
            status.update(label="Investigation finished" if done else "Investigation stopped",
                          state="complete" if done else "error")
        st.session_state.setdefault("doctor_runs", []).append({"agent": agent, "inv": inv})
        st.session_state["doctor_view"] = inv.id

    runs = st.session_state.get("doctor_runs", [])
    if runs:
        by_id = {r["inv"].id: r for r in runs}
        ids = [r["inv"].id for r in runs][::-1]
        selected = st.session_state.get("doctor_view")
        index = ids.index(selected) if selected in ids else 0

        def label(run_id):
            inv = by_id[run_id]["inv"]
            when = datetime.fromtimestamp(inv.started_at).strftime("%H:%M:%S")
            return f"{when} · {inv.id} · {inv.stop_reason}"

        run_id = st.selectbox("Show investigation", ids, index=index, format_func=label, key="doctor_pick")
        _show_investigation(by_id[run_id]["agent"], by_id[run_id]["inv"], flow)
    elif not ready:
        st.info("Set up the AI above (it is free with Ollama) to run an investigation.")

    schemas = tools.tool_schemas()
    with st.expander("The Doctor's tools (the complete list of what it may do)"):
        st.caption("There is no shell access, no file access, and no way to change your real network settings.")
        st.dataframe(pd.DataFrame([{
            "tool": s["name"],
            "what it does": s["description"].split(". ")[0],
            "changes anything?": TOOL_KIND[s["name"]],
        } for s in schemas]), width="stretch", hide_index=True)

    with st.expander("Try a tool yourself"):
        by_name = {s["name"]: s for s in schemas}
        chosen = st.selectbox("Tool", list(by_name), key="doctor_tool")
        schema = by_name[chosen]
        st.caption(schema["description"])
        args = _inputs(schema, f"tool_{chosen}")
        if st.button("Run tool", key="doctor_run_tool"):
            with st.spinner("Running..."):
                result = tools.call(chosen, args)
            took = tools.call_log[-1]["duration_s"] if tools.call_log else 0
            st.caption(f"Took {took:.1f} s")
            if result.get("error"):
                st.error(result["error"])
            st.json(result)

    with st.expander("All recovery proposals"):
        proposals = tools.gate.all()
        if proposals:
            st.dataframe(pd.DataFrame(proposals[::-1])[["id", "action", "server", "reason", "status"]],
                         width="stretch", hide_index=True)
        else:
            st.caption("No proposals yet.")
