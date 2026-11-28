"""The Reports and History page."""

import time
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import config
from history.pdf_report import experiment_pdf, investigation_pdf
from ui import charts
from ui.common import events_to_df, flash, show_flash
from ui.experiments_page import _show_result

RANGES = {"Last 15 minutes": 900, "Last hour": 3600, "Last 24 hours": 86400, "Everything": None}
CSV_LABELS = {
    "experiments": "Experiments",
    "experiment_metrics": "Experiment metrics",
    "investigations": "AI investigations",
    "recovery_actions": "Recovery actions",
    "metric_samples": "Monitoring samples",
    "events": "Events",
}


def _when(t):
    return "" if t is None else datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")


def _size(n):
    return f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / (1024 * 1024):.1f} MB"


def _recovery_text(row):
    if row["problem_left_active"]:
        return "left active"
    if row["recovery_verified"] is None:
        return "n/a"
    return "verified" if row["recovery_verified"] else "NOT verified"


def _experiments_tab(store):
    rows = store.list_experiments()
    if not rows:
        st.info("No experiments saved yet. Run one on the Chaos Experiments page.")
        return
    st.dataframe(pd.DataFrame([{
        "Time": _when(r["started_at"]), "Scenario": r["scenario_name"], "Target": r["target_server"],
        "Seed": r["seed"], "Problem measurable": "yes" if r["effect_observed"] else "NO",
        "Recovery": _recovery_text(r), "Duration (s)": round(r["duration_s"] or 0, 1),
    } for r in rows]), width="stretch", hide_index=True)

    by_id = {r["id"]: r for r in rows}
    chosen = st.selectbox("Open an experiment", list(by_id), key="hist_exp",
                          format_func=lambda i: f"{_when(by_id[i]['started_at'])} · "
                                                f"{by_id[i]['scenario_name']} · seed {by_id[i]['seed']} · {i[:6]}")
    exp = store.get_experiment(chosen)
    _show_result(exp)
    st.download_button("Download PDF report", experiment_pdf(exp),
                       file_name=f"experiment_{exp['scenario_id']}_{exp['id']}.pdf",
                       mime="application/pdf", key=f"hist_pdf_{exp['id']}")


def _compare_tab(store):
    rows = store.list_experiments()
    if len(rows) < 2:
        st.info("Run at least two experiments to compare them.")
        return
    by_id = {r["id"]: r for r in rows}

    def label(i):
        r = by_id[i]
        return f"{_when(r['started_at'])} · {r['scenario_name']} · seed {r['seed']} · {i[:6]}"

    chosen = st.multiselect("Experiments to compare (2 to 4)", list(by_id), default=list(by_id)[:2],
                            max_selections=4, format_func=label, key="hist_cmp")
    phase = st.radio("Show", ["problem", "baseline", "recovery", "change"], horizontal=True,
                     format_func=lambda p: {"problem": "With problem", "baseline": "Baseline",
                                            "recovery": "After recovery",
                                            "change": "Change (problem minus baseline)"}[p], key="hist_phase")
    if len(chosen) < 2:
        st.caption("Select at least two experiments.")
        return
    table = store.compare_experiments(chosen, phase)
    if table.empty:
        st.caption("No metrics to compare.")
        return
    st.dataframe(table.round(2), width="stretch")
    st.caption("Experiments of different scenarios share only the metrics they have in common.")

    metrics = store.experiment_metrics_df(chosen)
    label_pick = st.selectbox("Chart one metric", sorted(metrics["label"].unique()), key="hist_metric")
    sub = metrics[metrics["label"] == label_pick]
    fig = go.Figure()
    for column, name, color in (("baseline", "Baseline", "#00d4aa"), ("problem", "With problem", "#ff4d6d"),
                                ("recovery", "After recovery", "#4cc9f0")):
        fig.add_trace(go.Bar(x=[f"{r.scenario_name} (seed {r.seed}, {r.experiment_id[:4]})"
                                for r in sub.itertuples()], y=sub[column], name=name, marker_color=color))
    fig.update_layout(barmode="group", height=320, margin=dict(l=10, r=10, t=30, b=10),
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                      font=dict(color="#e6edf7"), legend=dict(orientation="h", y=1.15, x=0))
    fig.update_yaxes(gridcolor="#1f2a44", title=sub["unit"].iloc[0] if len(sub) else None)
    st.plotly_chart(fig, width="stretch", key="hist_cmp_chart")


def _show_actions(actions):
    for a in actions:
        with st.container(border=True):
            st.markdown(f"**{a['proposal_id']}** · {a['title']} on `{a['server']}` · status **{a['status']}**")
            st.caption(f"The Doctor's reason: {a['reason'] or '(none)'}")
            if a["verdict"]:
                st.markdown(f"Verdict: **{a['verdict']}**. {a['explanation'] or ''}")
            if a["comparison"]:
                st.dataframe(pd.DataFrame([{"Test": c["test"], "Metric": c["label"],
                                            "Before": c["before"], "After": c["after"]}
                                           for c in a["comparison"]]), width="stretch", hide_index=True)


def _investigations_tab(store):
    rows = store.list_investigations()
    if not rows:
        st.info("No AI investigations saved yet. Run one on the AI Network Doctor page.")
        return
    st.dataframe(pd.DataFrame([{
        "Time": _when(r["started_at"]), "Id": r["id"], "Model": r["model"], "Stop reason": r["stop_reason"],
        "Tool calls": r["tool_calls"], "Proposals": len(r["proposal_ids"]),
        "Est. cost ($)": None if r["est_cost_usd"] is None else round(r["est_cost_usd"], 4),
        "Symptom": r["question"] or "",
    } for r in rows]), width="stretch", hide_index=True)

    by_id = {r["id"]: r for r in rows}
    chosen = st.selectbox("Open an investigation", list(by_id), key="hist_inv",
                          format_func=lambda i: f"{_when(by_id[i]['started_at'])} · {i}")
    inv = store.get_investigation(chosen)
    for i, report in enumerate(inv["reports"]):
        st.markdown("##### Diagnosis" if i == 0 else f"##### Report {i + 1}")
        st.markdown(report)
    with st.expander(f"Evidence ({len(inv['evidence'])} tool results)"):
        st.dataframe(pd.DataFrame([{"id": e["id"], "tool": e["tool"], "ok": e["ok"], "summary": e["summary"]}
                                   for e in inv["evidence"]]), width="stretch", hide_index=True)
    actions = store.list_recovery_actions(investigation_id=chosen)
    st.markdown("**Recovery actions from this investigation**")
    if actions:
        _show_actions(actions)
    else:
        st.caption("None.")
    st.download_button("Download PDF report", investigation_pdf(inv, actions[::-1]),
                       file_name=f"investigation_{inv['id']}.pdf", mime="application/pdf",
                       key=f"hist_inv_pdf_{inv['id']}")


def _recovery_tab(store):
    actions = store.list_recovery_actions()
    if not actions:
        st.info("No recovery actions yet. They appear when you approve or reject a proposal.")
        return
    st.dataframe(pd.DataFrame([{
        "Proposed": _when(a["created_at"]), "Action": a["action"], "Server": a["server"],
        "Status": a["status"], "Verdict": a["verdict"] or "", "Explanation": a["explanation"] or "",
        "Investigation": a["investigation_id"] or "",
    } for a in actions]), width="stretch", hide_index=True)


def _metrics_tab(store):
    servers = store.sample_servers()
    if not servers:
        st.info("No monitoring samples saved yet. They are saved automatically while the app runs.")
        return
    c1, c2 = st.columns(2)
    server = c1.selectbox("Server", servers, key="hist_server")
    window = c2.selectbox("Time range", list(RANGES), index=1, key="hist_range")
    seconds = RANGES[window]
    since = time.time() - seconds if seconds else None
    df = store.get_metric_samples(server=server, since=since)
    st.caption(f"{len(df)} samples")
    if df.empty:
        return
    if len(df) > 3000:
        df = df.iloc[::len(df) // 3000 + 1]
    frames = {server: df}
    left, right = st.columns(2)
    with left:
        st.markdown("**Latency** (probe round-trip time)")
        st.plotly_chart(charts.latency_chart(frames), width="stretch", key="hist_latency")
    with right:
        st.markdown("**Throughput**")
        st.plotly_chart(charts.throughput_chart(frames), width="stretch", key="hist_throughput")
    if df["protocol"].iloc[0] == "udp":
        left, right = st.columns(2)
        with left:
            st.markdown("**UDP datagrams** (offered vs delivered)")
            st.plotly_chart(charts.udp_rates_chart(frames), width="stretch", key="hist_udp_rates")
        with right:
            st.markdown("**Simulated UDP drop** (application-level)")
            st.plotly_chart(charts.udp_loss_chart(frames), width="stretch", key="hist_udp_loss")
    st.markdown("**Health timeline**")
    st.plotly_chart(charts.health_timeline(frames), width="stretch", key="hist_health")
    st.markdown("**Events in this range**")
    st.dataframe(events_to_df(store.get_events(since=since, limit=100)), width="stretch", hide_index=True)


def _clear(store):
    store.clear_all()
    flash("success", "All saved history was deleted.")


def _export_tab(store):
    st.markdown("Download any table as CSV:")
    cols = st.columns(3)
    for i, (kind, label) in enumerate(CSV_LABELS.items()):
        cols[i % 3].download_button(f"{label} (CSV)", store.export_csv(kind), file_name=f"{kind}.csv",
                                    mime="text/csv", key=f"csv_{kind}")
    st.divider()
    if st.button("Export everything to the reports folder", key="hist_export_all"):
        folder = config.REPORTS_DIR / f"export_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        files = store.export_all(folder)
        st.success(f"Wrote {len(files)} CSV files to {folder}")
    st.caption("PDF reports for a single experiment or investigation are on the Experiments and "
               "AI investigations tabs.")
    st.divider()
    st.markdown("**Danger zone**")
    sure = st.checkbox("I understand this permanently deletes all saved history", key="hist_clear_ok")
    st.button("Clear all history", disabled=not sure, on_click=_clear, args=(store,), key="hist_clear")


def render(history):
    show_flash()
    store = history.store
    counts = store.counts()
    cols = st.columns(6)
    cols[0].metric("Experiments", counts["experiments"])
    cols[1].metric("AI investigations", counts["investigations"])
    cols[2].metric("Recovery actions", counts["recovery_actions"])
    cols[3].metric("Monitoring samples", counts["metric_samples"])
    cols[4].metric("Events", counts["events"])
    cols[5].metric("Database size", _size(store.file_size_bytes()))
    b1, _ = st.columns([1, 5])
    if b1.button("Save now", key="hist_sync"):
        added = history.sync()
        st.toast(f"Saved: {sum(added.values())} new rows")
        st.rerun()
    st.caption(f"Saved automatically every few seconds to {store.path}")
    problem = getattr(history, "last_error", None)
    if problem:
        when, message = problem
        st.warning(f"{getattr(history, 'failed_saves', 1)} save(s) failed (latest at "
                   f"{datetime.fromtimestamp(when).strftime('%H:%M:%S')}): {message}. The lab keeps "
                   "running and the failed item is retried automatically. If it keeps failing, close "
                   "any program that has the database file open.")

    tabs = st.tabs(["Experiments", "Compare", "AI investigations", "Recovery actions",
                    "Metrics and events", "Export"])
    with tabs[0]:
        _experiments_tab(store)
    with tabs[1]:
        _compare_tab(store)
    with tabs[2]:
        _investigations_tab(store)
    with tabs[3]:
        _recovery_tab(store)
    with tabs[4]:
        _metrics_tab(store)
    with tabs[5]:
        _export_tab(store)
