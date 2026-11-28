"""TCP/UDP Traffic page."""

import pandas as pd
import streamlit as st

from ui import charts
from ui.common import (
    chaos_markers,
    flash,
    fmt_ms,
    frames_for,
    make_live_runners,
    show_flash,
)


# ---------- generator callbacks ----------

def _start(traffic, name, rate, payload):
    try:
        traffic.start(name, rate, payload)
        flash("success", f"Traffic started from {name}.")
    except (ValueError, KeyError) as exc:
        flash("error", str(exc))


def _stop(traffic, name):
    traffic.stop(name)
    flash("info", f"Traffic stopped on {name}.")


def _start_all(traffic, rate, payload):
    try:
        traffic.start_all(rate, payload)
        flash("success", "Traffic started from every client.")
    except (ValueError, KeyError) as exc:
        flash("error", str(exc))


def _stop_all(traffic):
    traffic.stop_all()
    flash("info", "All traffic stopped.")


# ---------- live body ----------

def _udp_rows(lab):
    rows = []
    for node in lab.clients():
        if node.protocol != "udp" or node.client is None:
            continue
        summary = node.client.get_summary()
        sent = summary["sent"]
        report = None
        if sent:
            report = node.server_node.server.get_session_report(node.client.session_id,
                                                                expected_total=sent)
        received = report["received_unique"] if report else 0
        rows.append({
            "client": node.name,
            "server": node.server_node.name,
            "sent": sent,
            "received by server": received,
            "missing": sent - received,
            "loss % (app-level)": round(100.0 * (sent - received) / sent, 1) if sent else 0.0,
            "duplicates": report["duplicates"] if report else 0,
            "out of order": report["out_of_order"] if report else 0,
            "acked": summary["acks_received"],
            "avg RTT": fmt_ms(summary["rtt_avg_ms"]),
            "jitter": fmt_ms(summary["rtt_jitter_ms"]),
        })
    return rows


def _body(lab, collector, traffic, window_min):
    # ----- generator status -----
    status = traffic.status()
    rows = []
    for node in lab.clients():
        job = status.get(node.name)
        running = bool(job and job["running"])
        rows.append({
            "client": node.name,
            "protocol": node.protocol.upper(),
            "status": node.status,
            "generator": f"running at {job['rate_per_s']:g}/s" if running else "stopped",
            "sent": job["sent"] if job else 0,
            "ok": job["ok"] if job else 0,
            "failed": job["failed"] if job else 0,
            "last error": (job["last_error"] or "") if job else "",
        })
    st.markdown("**Generator status**")
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

    # ----- TCP -----
    st.subheader("TCP connections")
    tcp_rows = []
    for node in lab.clients():
        if node.protocol != "tcp":
            continue
        info = node.client.get_status() if node.client is not None else None
        tcp_rows.append({
            "client": node.name,
            "server": node.server_node.name,
            "connection": node.status,
            "responses": info["stats"]["responses_received"] if info else 0,
            "avg RTT": fmt_ms(info["rtt_avg_ms"]) if info else "—",
            "last RTT": fmt_ms(info["rtt_last_ms"]) if info else "—",
            "max RTT": fmt_ms(info["rtt_max_ms"]) if info else "—",
            "errors": info["stats"]["errors"] if info else 0,
            "last error": (info["last_error"] or "") if info else "",
        })
    if tcp_rows:
        st.dataframe(pd.DataFrame(tcp_rows), width="stretch", hide_index=True)
        tcp_frames = frames_for(collector, window_min, "tcp")
        left, right = st.columns(2)
        with left:
            st.markdown("**TCP latency** (probe round-trip time)")
            st.plotly_chart(charts.latency_chart(tcp_frames, markers=chaos_markers(lab)), width="stretch", key="tr_tcp_latency")
        with right:
            st.markdown("**TCP throughput**")
            st.plotly_chart(charts.throughput_chart(tcp_frames), width="stretch", key="tr_tcp_thr")
    else:
        st.info("No TCP clients in the lab.")

    # ----- UDP -----
    st.subheader("UDP delivery")
    udp_rows = _udp_rows(lab)
    if udp_rows:
        st.dataframe(pd.DataFrame(udp_rows), width="stretch", hide_index=True)
        st.caption("'Received by server' is counted by the server from sequence numbers. "
                   "This is application-level loss. With high latency, datagrams still in flight "
                   "show up as missing until they arrive.")
        udp_frames = frames_for(collector, window_min, "udp")
        left, right = st.columns(2)
        with left:
            st.markdown("**UDP datagrams per second** (offered vs delivered)")
            st.plotly_chart(charts.udp_rates_chart(udp_frames), width="stretch", key="tr_udp_rates")
        with right:
            st.markdown("**Simulated UDP drop** (application-level)")
            st.plotly_chart(charts.udp_loss_chart(udp_frames), width="stretch", key="tr_udp_loss")
    else:
        st.info("No started UDP clients. Start them on the Network Topology page.")


_RUNNERS = make_live_runners(_body)


def _send_message_form(lab, clients):
    """Type a message and send it through a client's link (real TCP or UDP traffic)."""
    st.subheader("Send a message")
    with st.form("send_message_form"):
        c1, c2 = st.columns([1, 3])
        who = c1.selectbox("From client", clients, key="msg_client")
        text = c2.text_input("Message", value="Hello from the lab", max_chars=lab.MAX_MESSAGE_CHARS,
                             key="msg_text")
        count = st.number_input("Send it this many times", min_value=1, max_value=100, value=1,
                                key="msg_count")
        submitted = st.form_submit_button("Send")
    if not submitted:
        st.caption("TCP: the server echoes each message back and the round-trip time is measured. "
                   "UDP: each copy is a numbered datagram and the server acknowledges what arrives.")
        return
    try:
        with st.spinner("Sending..."):
            result = lab.send_message(who, text, int(count))
    except (ValueError, KeyError) as exc:
        st.error(str(exc))
        return
    if result.get("error") and not result.get("sent"):
        st.error(result["error"])
        return
    if result["protocol"] == "tcp":
        line = (f"TCP: {result['replies']} of {int(count)} messages echoed back correctly. "
                f"Average round trip {fmt_ms(result['rtt_avg_ms'])}, slowest {fmt_ms(result['rtt_max_ms'])}.")
        (st.success if result["ok"] else st.warning)(line)
        if result.get("echo") is not None:
            st.code(f"server replied: {result['echo']}", language="text")
        if result.get("error"):
            st.error(f"Stopped early: {result['error']}")
    else:
        line = (f"UDP: {result['sent']} datagrams sent (sequence numbers "
                f"{result['sequence_numbers'][0]} to {result['sequence_numbers'][-1]}), "
                f"{result['acked']} acknowledged, {result['not_acked']} not acknowledged. "
                f"Average round trip {fmt_ms(result['rtt_avg_ms'])}.") if result["sent"] else "UDP: nothing sent."
        (st.success if result["ok"] else st.warning)(line)
        st.caption("A missing acknowledgement means the datagram or its reply was lost. This is "
                   "application-level loss in the lab, not physical packet loss.")


def render(lab, collector, traffic, live, refresh_s, window_min):
    show_flash()
    clients = [c.name for c in lab.clients()]
    if not clients:
        st.info("No clients yet. Add some on the Network Topology page.")
        return
    _send_message_form(lab, clients)
    st.divider()
    st.subheader("Traffic generator")

    c1, c2, c3 = st.columns(3)
    who = c1.selectbox("Client", clients, key="tg_client")
    rate = c2.slider("Messages per second", 1, 100, 10, key="tg_rate")
    payload = c3.slider("Payload (bytes)", 16, 900, 64, key="tg_payload")

    b1, b2, b3, b4, _ = st.columns([1, 1, 1, 1, 2])
    b1.button("Start", on_click=_start, args=(traffic, who, rate, payload), key="tg_start")
    b2.button("Stop", on_click=_stop, args=(traffic, who), key="tg_stop")
    b3.button("Start all", on_click=_start_all, args=(traffic, rate, payload), key="tg_start_all")
    b4.button("Stop all", on_click=_stop_all, args=(traffic,), key="tg_stop_all")
    st.caption("Clients must be started first (Network Topology page). TCP clients reconnect "
               "automatically while their server is online.")

    if live:
        _RUNNERS[refresh_s](lab, collector, traffic, window_min)
    else:
        _body(lab, collector, traffic, window_min)
        st.button("Refresh now", key="tr_refresh")
