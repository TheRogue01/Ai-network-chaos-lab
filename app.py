import streamlit as st

import config
from ui import (
    chaos_page,
    doctor_page,
    experiments_page,
    guided_demo_page,
    history_page,
    overview_page,
    status_bar,
    theme,
    topology_page,
    traffic_page,
)
from ui.common import REFRESH_OPTIONS, WINDOWS
from ui.lab_controls import DEMO_SCENARIOS, inject_problem, reset_lab
from ui.state import (
    get_collector,
    get_doctor_tools,
    get_history,
    get_lab,
    get_recovery_flow,
    get_runner,
    get_traffic,
)

st.set_page_config(page_title=config.APP_NAME, page_icon="🛰️", layout="wide")
theme.inject_theme()

PAGES = [
    "Guided Demo",
    "Overview Dashboard",
    "Network Topology",
    "TCP/UDP Traffic",
    "Chaos Experiments",
    "AI Network Doctor",
    "Reports and History",
]

lab = get_lab()
collector = get_collector()
traffic = get_traffic()
runner = get_runner()
history = get_history()          # starts saving everything to SQLite


# ---------- Demo helper callbacks ----------

def _inject(key):
    try:
        st.toast(f"Injected: {inject_problem(lab, key)}", icon="💥")
    except ValueError as exc:
        st.toast(str(exc), icon="⚠️")


def _reset():
    report = reset_lab(lab, traffic)
    parts = []
    if report["chaos_cleared"]:
        parts.append(f"problems cleared on {', '.join(report['chaos_cleared'])}")
    if report["servers_started"]:
        parts.append(f"servers started: {', '.join(report['servers_started'])}")
    if report["clients_started"]:
        parts.append(f"clients reconnected: {', '.join(report['clients_started'])}")
    if report["failed"]:
        st.toast("Could not restore: " + "; ".join(report["failed"]), icon="⚠️")
    else:
        st.toast("Lab reset: " + ("; ".join(parts) if parts else "it was already healthy"), icon="✅")


def _start_all():
    results = lab.start_all()
    failed = [name for name, ok in results.items() if not ok]
    st.toast(f"Could not start: {', '.join(failed)}" if failed else "All devices started.",
             icon="⚠️" if failed else "✅")


with st.sidebar:
    st.title("🛰️ Chaos Lab")
    st.caption(config.APP_TAGLINE)
    page = st.radio("Navigation", PAGES, index=1, label_visibility="collapsed")
    st.divider()
    live = st.toggle("Live refresh", value=True, key="live")
    refresh_s = st.selectbox("Refresh every", REFRESH_OPTIONS, index=1,
                             format_func=lambda s: f"{s} s", key="refresh_s")
    window_label = st.selectbox("History window", list(WINDOWS), index=1, key="window")
    window_min = WINDOWS[window_label]
    st.divider()
    with st.expander("Demo helper"):
        st.caption("Inject a problem directly (the AI Doctor is not told), or bring everything back to healthy.")
        st.button("Start all devices", on_click=_start_all, key="demo_start_all")
        scenario = st.selectbox("Problem", list(DEMO_SCENARIOS), key="demo_problem",
                                format_func=lambda k: DEMO_SCENARIOS[k])
        c1, c2 = st.columns(2)
        c1.button("Inject", on_click=_inject, args=(scenario,), key="demo_inject")
        c2.button("Reset lab", on_click=_reset, key="demo_reset")
        st.toggle("Show problem indicator in the status bar", value=True, key="show_problems")
    st.divider()
    st.caption("Lab network: loopback only (127.0.0.1)")
    with st.expander("About this project"):
        st.markdown(
            "**AI Network Chaos Lab** simulates a small network on this computer (loopback only), "
            "breaks it on purpose, and lets an AI agent diagnose it with real measurements.\n\n"
            "- UDP loss here is *application-level* (counted from sequence numbers), not physical packet loss.\n"
            "- TCP retransmissions are not measured.\n"
            "- The AI can only use a fixed list of tools and can only *propose* fixes. You approve them."
        )
        st.caption("Final version. Documentation: README.md and the docs folder.")

st.title(page)
status_bar.render(lab, collector, history, st.session_state.get("show_problems", True))

if page == "Guided Demo":
    guided_demo_page.render(lab, collector, traffic, get_doctor_tools(), get_recovery_flow())
elif page == "Overview Dashboard":
    overview_page.render(lab, collector, live, refresh_s, window_min)
elif page == "Network Topology":
    topology_page.render(lab)
elif page == "TCP/UDP Traffic":
    traffic_page.render(lab, collector, traffic, live, refresh_s, window_min)
elif page == "Chaos Experiments":
    tab_scripted, tab_manual = st.tabs(["Scripted experiments", "Manual controls"])
    with tab_scripted:
        experiments_page.render(runner, traffic)
    with tab_manual:
        chaos_page.render(lab, collector)
elif page == "AI Network Doctor":
    doctor_page.render(lab, get_doctor_tools(), get_recovery_flow())
else:
    history_page.render(history)
