"""Overview Dashboard page."""

import streamlit as st

from ui import charts
from ui.common import (
    chaos_markers,
    chaos_summary_from_sample,
    events_to_df,
    flash,
    fmt_ms,
    fmt_pct,
    fmt_rate,
    frames_for,
    health_badge,
    make_live_runners,
    show_flash,
)


def _body(lab, collector, window_min):
    summary = lab.get_summary()
    latest = collector.latest_all()
    glob = collector.store.get_global(limit=1)
    total_bps = glob[0]["total_bytes_per_s"] if glob else None
    errors = glob[0]["errors_total"] if glob else 0
    attention = sum(1 for s in latest.values() if s["health"] in ("degraded", "unreachable", "offline"))

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Servers online", f"{summary['servers_online']} / {summary['servers_total']}")
    c2.metric("Clients active", f"{summary['clients_active']} / {summary['clients_total']}")
    c3.metric("Total throughput", fmt_rate(total_bps))
    c4.metric("Servers needing attention", attention)
    c5.metric("Errors counted", errors)

    st.subheader("Server health")
    if not latest:
        st.info("Collecting the first samples...")
    names = sorted(latest)
    for start in range(0, len(names), 3):
        cols = st.columns(3)
        for col, name in zip(cols, names[start:start + 3]):
            s = latest[name]
            with col, st.container(border=True):
                st.markdown(f"**{name}** · {s['protocol'].upper()}")
                st.markdown(f"### {health_badge(s['health'])}")
                m1, m2 = st.columns(2)
                m1.metric("Round-trip time", fmt_ms(s["probe_rtt_ms"]))
                m2.metric("Throughput", fmt_rate(s["bytes_per_s"]))
                extra = f"Connections: {s['connections']} · errors: {s['errors_total']}"
                if s["protocol"] == "udp":
                    extra += f" · UDP drop (last second): {fmt_pct(s['udp_loss_pct'])}"
                st.caption(extra)
                st.caption(f"Simulated problems: {chaos_summary_from_sample(s)}")
                if s["probe_ok"] is False and s["probe_error"]:
                    st.caption(f"Last probe failed: {s['probe_error']}")

    frames = frames_for(collector, window_min)
    left, right = st.columns(2)
    with left:
        st.markdown("**Latency** (probe round-trip time)")
        st.plotly_chart(charts.latency_chart(frames, markers=chaos_markers(lab)), width="stretch",
                        key="ov_latency")
        st.caption("▼ a problem was injected · ▲ a problem was cleared (hover for details) · "
                   "dashed line = latency configured on that link, so you can see cause and effect.")
    with right:
        st.markdown("**Throughput** (bytes through each link)")
        st.plotly_chart(charts.throughput_chart(frames), width="stretch", key="ov_throughput")

    udp_frames = frames_for(collector, window_min, "udp")
    if udp_frames:
        left, right = st.columns(2)
        with left:
            st.markdown("**UDP datagrams** (offered vs delivered)")
            st.plotly_chart(charts.udp_rates_chart(udp_frames), width="stretch", key="ov_udp_rates")
        with right:
            st.markdown("**Simulated UDP drop** (application-level)")
            st.plotly_chart(charts.udp_loss_chart(udp_frames), width="stretch", key="ov_udp_loss")

    st.markdown("**Health timeline**")
    st.plotly_chart(charts.health_timeline(frames), width="stretch", key="ov_health")

    st.subheader("Network events")
    st.dataframe(events_to_df(collector.get_events(limit=12)), width="stretch", hide_index=True)


_RUNNERS = make_live_runners(_body)


def _start_all(lab):
    results = lab.start_all()
    failed = [name for name, ok in results.items() if not ok]
    flash("warning" if failed else "success",
          f"Could not start: {', '.join(failed)}" if failed else "All devices started.")


def render(lab, collector, live, refresh_s, window_min):
    show_flash()
    summary = lab.get_summary()
    if summary["servers_total"] > 0 and summary["servers_online"] == 0:
        st.warning("No servers are online yet.")
        st.button("Start all devices", on_click=_start_all, args=(lab,))
    if live:
        _RUNNERS[refresh_s](lab, collector, window_min)
    else:
        _body(lab, collector, window_min)
        st.button("Refresh now")
    st.caption("All values come from real measurements. Latency is measured with one small probe "
               "per second through each link; UDP drop is counted by the lab's own proxy "
               "(application-level, not physical packet loss).")
