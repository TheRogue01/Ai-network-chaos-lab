"""The 'Scripted experiments' tab of the Chaos Experiments page."""

import json
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from experiments.runner import ExperimentError, format_value
from experiments.scenarios import SCENARIOS
from ui.common import events_to_df

TEXT = "#e6edf7"
GRID = "#1f2a44"


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _comparison_frames(result):
    rows = result["comparison"]
    shown = pd.DataFrame([{
        "Metric": r["label"],
        "Baseline": format_value(r["baseline"], r["unit"]),
        "With problem": format_value(r["problem"], r["unit"]),
        "After recovery": format_value(r["recovery"], r["unit"]) if not result["problem_left_active"] else "not run",
        "Change": (f"{r['change']:+.1f}" + (f" ({r['change_pct']:+.0f}%)" if r["change_pct"] is not None else ""))
                  if r["change"] is not None else "",
    } for r in rows])
    raw = pd.DataFrame([{
        "metric": r["label"], "unit": r["unit"], "baseline": r["baseline"],
        "with_problem": r["problem"], "after_recovery": r["recovery"],
        "change": r["change"], "change_pct": r["change_pct"],
    } for r in rows])
    return shown, raw


def _primary_chart(result):
    """Bar chart of the first metric that is numeric before and during the problem."""
    for r in result["comparison"]:
        if _is_number(r["baseline"]) and _is_number(r["problem"]):
            labels = ["Baseline", "With problem"]
            values = [r["baseline"], r["problem"]]
            colors = ["#00d4aa", "#ff4d6d"]
            if _is_number(r["recovery"]):
                labels.append("After recovery")
                values.append(r["recovery"])
                colors.append("#4cc9f0")
            fig = go.Figure(go.Bar(x=labels, y=values, marker_color=colors,
                                   text=[f"{v:.1f}" for v in values], textposition="outside"))
            unit = f" ({r['unit']})" if r["unit"] else ""
            fig.update_layout(height=300, margin=dict(l=10, r=10, t=40, b=10),
                              title=dict(text=f"{r['label']}{unit}", font=dict(color=TEXT, size=14)),
                              paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                              font=dict(color=TEXT))
            fig.update_yaxes(gridcolor=GRID)
            return fig
    return None


def _show_result(result):
    st.subheader(f"{result['scenario_name']} on {result['target_server']}")
    st.caption(f"Run {result['id']} · seed {result['seed']} · {result['duration_s']:.1f} s")

    c1, c2 = st.columns(2)
    with c1:
        st.metric("Problem measurable", "yes ✅" if result["effect_observed"] else "NO ❌")
        st.caption(result["effect_text"])
    with c2:
        if result["problem_left_active"]:
            st.metric("Recovery verified", "not run")
            st.caption("The problem was left active on purpose. Fix it on the Manual controls tab "
                       "(or with the AI Network Doctor from Day 9).")
        else:
            st.metric("Recovery verified", "yes ✅" if result["recovery_verified"] else "NO ❌")
            st.caption(result["verify_text"])

    shown, raw = _comparison_frames(result)
    st.dataframe(shown, width="stretch", hide_index=True)
    fig = _primary_chart(result)
    if fig is not None:
        st.plotly_chart(fig, width="stretch", key=f"exp_chart_{result['id']}")

    with st.expander("Timeline"):
        st.dataframe(pd.DataFrame(result["timeline"]), width="stretch", hide_index=True)
    with st.expander("Events recorded during the run"):
        st.dataframe(events_to_df(result["events"]), width="stretch", hide_index=True)
    with st.expander("Parameters and settings applied"):
        st.json({"params": result["params"], "config_applied": result["config_applied"],
                 "server_stopped": result["server_stopped"], "link_counters": result["link_counters"]})

    d1, d2, _ = st.columns([1, 1, 3])
    d1.download_button("Download JSON", json.dumps(result, indent=2, default=str),
                       file_name=f"experiment_{result['scenario_id']}_{result['id']}.json",
                       mime="application/json", key=f"dl_json_{result['id']}")
    d2.download_button("Download CSV", raw.to_csv(index=False),
                       file_name=f"experiment_{result['scenario_id']}_{result['id']}.csv",
                       mime="text/csv", key=f"dl_csv_{result['id']}")
    st.caption(result["basis"])


def render(runner, traffic):
    by_name = {s.name: s for s in SCENARIOS.values()}
    choice = st.selectbox("Scenario", list(by_name), key="exp_scenario")
    scenario = by_name[choice]
    st.markdown(scenario.description)
    st.caption(f"What you should see: {scenario.expectation}")

    cols = st.columns(len(scenario.params))
    for col, p in zip(cols, scenario.params):
        integer = all(float(x).is_integer() for x in (p.default, p.minimum, p.maximum, p.step))
        cast = int if integer else float
        col.number_input(p.label, min_value=cast(p.minimum), max_value=cast(p.maximum),
                         value=cast(p.default), step=cast(p.step), key=f"exp_{scenario.id}_{p.key}")

    c1, c2 = st.columns(2)
    seed = c1.number_input("Random seed (same seed = same simulated drops)", min_value=0,
                           max_value=100000, value=42, key="exp_seed")
    keep = c2.checkbox("Leave the problem active afterwards (so it can be diagnosed)",
                       value=scenario.keep_active_default, key=f"exp_keep_{scenario.id}")
    st.info("Running an experiment resets the chaos settings on its target link, pauses the "
            "monitoring probes, and stops the traffic generator, so the measurements stay clean.")

    if st.button("Run experiment", type="primary", key="exp_run"):
        traffic.stop_all()
        overrides = {p.key: st.session_state[f"exp_{scenario.id}_{p.key}"] for p in scenario.params}
        try:
            with st.status(f"Running: {scenario.name}", expanded=True) as status:
                result = runner.run(scenario.id, overrides, seed=int(seed),
                                    keep_problem=keep, progress=st.write)
                status.update(label="Experiment finished", state="complete", expanded=False)
            st.session_state["exp_selected"] = result["id"]
        except (ExperimentError, ValueError) as exc:
            st.error(str(exc))

    history = runner.history
    st.divider()
    if not history:
        st.caption("No experiments have been run in this session yet.")
        return

    ids = [r["id"] for r in history][::-1]                    # newest first
    selected = st.session_state.get("exp_selected")
    index = ids.index(selected) if selected in ids else 0
    by_id = {r["id"]: r for r in history}

    def label(run_id):
        r = by_id[run_id]
        when = datetime.fromtimestamp(r["started_at"]).strftime("%H:%M:%S")
        return f"{when} · {r['scenario_name']} · seed {r['seed']} · {run_id}"

    run_id = st.selectbox("Show result", ids, index=index, format_func=label, key="exp_view")
    _show_result(by_id[run_id])
