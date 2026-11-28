"""Chaos Experiments page: manual controls for one server link at a time.

Everything here acts only on the lab's own chaos engines and servers.
"""

import streamlit as st

from ui.common import chaos_summary, events_to_df, flash, health_badge, show_flash


# ---------- callbacks (run before the page redraws) ----------

def _apply(lab, name):
    node = lab.get_node(name)
    eng = node.engine
    try:
        eng.set_latency(st.session_state[f"lat_{name}"])
        eng.set_jitter(st.session_state[f"jit_{name}"])
        if node.protocol == "udp":
            eng.set_udp_drop(st.session_state[f"drop_{name}"])
        eng.set_rate_limit(st.session_state[f"rate_{name}"] or None)
        flash("success", f"Settings applied to the link of {name}.")
    except ValueError as exc:
        flash("error", str(exc))


def _clear(lab, name):
    lab.get_node(name).engine.clear_all()
    st.session_state[f"lat_{name}"] = 0
    st.session_state[f"jit_{name}"] = 0
    st.session_state[f"drop_{name}"] = 0
    st.session_state[f"rate_{name}"] = 0.0
    flash("success", f"All simulated problems cleared on the link of {name}.")


def _link(lab, name, up):
    lab.get_node(name).engine.set_link(up)
    flash("info" if up else "warning", f"Link of {name} {'restored' if up else 'disconnected'}.")


def _stop_server(lab, name):
    lab.stop_node(name)
    kind = lab.get_node(name).kind
    flash("warning", f"{kind.capitalize()} {name} stopped (simulated {kind} failure).")


def _start_server(lab, name):
    node = lab.get_node(name)
    ok = node.start()
    if not ok:
        flash("error", f"{name} failed to start: {node.last_error}")
        return
    for client in lab.clients_behind(node):
        if client.protocol == "tcp" and client.status != "connected":
            client.start()
    flash("success", f"{node.kind.capitalize()} {name} started; the disconnected TCP clients behind it "
                     "were reconnected.")


# ---------- page ----------

def render(lab, collector):
    show_flash()
    servers = [s.name for s in lab.links()]
    if not servers:
        st.info("No servers yet. Add one on the Network Topology page.")
        return

    name = st.selectbox("Link to experiment on (a server's link, or a router hop)", servers,
                        key="chaos_server",
                        format_func=lambda n: f"{n} (router hop)" if lab.get_node(n).kind == "router" else n)
    node = lab.get_node(name)
    cfg = node.engine.get_config()
    sample = collector.store.latest(name)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Router" if node.kind == "router" else "Server", node.status)
    m2.metric("Link", node.link_state.replace("_", " "))
    m3.metric("Health", health_badge(sample["health"]) if sample else "n/a")
    m4.metric("Active problems", chaos_summary(cfg))

    st.subheader("Network problems")
    left, right = st.columns(2)
    left.slider("Latency added (ms)", 0, 2000, min(int(cfg["latency_ms"]), 2000),
                step=10, key=f"lat_{name}")
    left.slider("Jitter, up to (ms)", 0, 1000, min(int(cfg["jitter_ms"]), 1000),
                step=10, key=f"jit_{name}")
    if node.protocol == "udp":
        right.slider("Simulated UDP message drop (%)", 0, 100, int(round(cfg["udp_drop_pct"])),
                     key=f"drop_{name}")
    else:
        right.slider("Simulated UDP message drop (%)", 0, 100, 0, disabled=True,
                     key=f"drop_{name}_disabled")
        right.caption("UDP drop applies to UDP links only.")
    right.number_input("Rate limit (messages per second, 0 = no limit)", min_value=0.0,
                       max_value=1000.0, value=float(cfg["rate_limit_msgs_per_s"] or 0.0),
                       step=1.0, key=f"rate_{name}")

    a, b, _ = st.columns([1, 1, 3])
    a.button("Apply settings", on_click=_apply, args=(lab, name), key="chaos_apply")
    b.button("Clear all problems", on_click=_clear, args=(lab, name), key="chaos_clear")

    word = "router" if node.kind == "router" else "server"
    st.subheader(f"Link and {word}")
    l1, l2, l3, l4 = st.columns(4)
    l1.button("Disconnect link", on_click=_link, args=(lab, name, False), key="chaos_link_down")
    l2.button("Restore link", on_click=_link, args=(lab, name, True), key="chaos_link_up")
    l3.button(f"Stop {word}", on_click=_stop_server, args=(lab, name), key="chaos_srv_stop")
    l4.button(f"Start {word}", on_click=_start_server, args=(lab, name), key="chaos_srv_start")

    st.subheader("What was changed on this link")
    events = list(node.engine.events)[-10:][::-1]
    if events:
        st.dataframe(events_to_df(events), width="stretch", hide_index=True)
    else:
        st.caption("Nothing changed yet.")

    st.caption("Latency and jitter delay messages in the client-to-server direction. "
               "UDP drop and rate-limit drops are application-level simulation done by the lab's "
               "own proxy, not physical packet loss. Watch the effect on the Overview and "
               "TCP/UDP Traffic pages. Scripted, repeatable experiments arrive on Day 8.")
