"""The Network Topology page."""

import pandas as pd
import streamlit as st

from ui.topology import build_topology_figure


def _flash(kind, text):
    st.session_state["_flash"] = (kind, text)


def _show_flash():
    item = st.session_state.pop("_flash", None)
    if item:
        getattr(st, item[0])(item[1])


def render(lab):
    _show_flash()
    topo = lab.get_topology()
    summary = lab.get_summary()
    nodes = topo["nodes"]

    # ----- metrics -----
    links = summary["links"]
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Servers online", f"{summary['servers_online']} / {summary['servers_total']}")
    c2.metric("Clients active", f"{summary['clients_active']} / {summary['clients_total']}")
    c3.metric("Healthy links", links.get("healthy", 0))
    c4.metric("Degraded links", links.get("degraded", 0))
    c5.metric("Down / offline links", links.get("down", 0) + links.get("server_offline", 0)
              + links.get("router_offline", 0))
    if summary.get("routers_total"):
        st.caption(f"Routers online: {summary['routers_online']} / {summary['routers_total']} "
                   "(multi-hop: clients behind a router reach their server through two chaos links)")

    # ----- global buttons -----
    b1, b2, b3, b4, _ = st.columns([1, 1, 1, 2, 1])
    if b1.button("Start all"):
        results = lab.start_all()
        failed = [name for name, ok in results.items() if not ok]
        _flash("warning" if failed else "success",
               f"Could not start: {', '.join(failed)}" if failed else "All devices started.")
        st.rerun()
    if b2.button("Stop all"):
        lab.stop_all()
        _flash("info", "All devices stopped.")
        st.rerun()
    if b4.button("Add multi-hop demo (router-1)", key="topo_multihop",
                 help="Adds router-1 in front of tcp-server-1 and tcp-client-3 behind it: "
                      "tcp-client-3 -> router-1 -> tcp-server-1 link -> tcp-server-1"):
        try:
            router = lab.add_multi_hop_demo()
            _flash("success", f"{router.name} added in front of {router.upstream.name}, with tcp-client-3 "
                              "behind it. Put a problem on the router (Chaos Experiments, Manual controls) "
                              "and ask the AI Doctor to find which hop it is on.")
        except ValueError as exc:
            _flash("error", str(exc))
        st.rerun()
    if b3.button("Refresh"):
        st.rerun()

    # ----- diagram -----
    st.plotly_chart(build_topology_figure(topo), width="stretch")
    st.caption("Devices: green = online / connected, red = offline / disconnected. "
               "Links: green healthy, amber degraded (chaos active), red down, "
               "red dashed server offline, grey dotted inactive. Hover for details.")

    # ----- device table -----
    rows = []
    for n in nodes:
        rows.append({
            "name": n["name"],
            "kind": n["kind"],
            "protocol": n["protocol"].upper(),
            "ip": n["ip"],
            "port": n["port"] if n["kind"] == "server" else None,
            "link port": n["proxy_port"],
            "status": n["status"],
            "link state": (n["link_state"] or "").replace("_", " "),
            "connects to": n["target"] or "",
            "details": n["detail"],
            "last error": n["last_error"] or "",
        })
    if rows:
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

    # ----- controls -----
    tab_ctl, tab_srv, tab_rtr, tab_cli, tab_test = st.tabs(
        ["Control a device", "Add server", "Add router", "Add client", "Quick traffic test"])

    names = [n["name"] for n in nodes]
    clients = [n["name"] for n in nodes if n["kind"] == "client"]
    servers = [n["name"] for n in nodes if n["kind"] == "server"]
    routers = [n["name"] for n in nodes if n["kind"] == "router"]

    with tab_ctl:
        if not names:
            st.info("No devices yet.")
        else:
            chosen = st.selectbox("Device", names, key="ctl_device")
            a, b, c = st.columns(3)
            if a.button("Start", key="ctl_start"):
                ok = lab.start_node(chosen)
                node = lab.get_node(chosen)
                _flash("success" if ok else "error",
                       f"{chosen} started." if ok else f"{chosen} failed to start: {node.last_error}")
                st.rerun()
            if b.button("Stop", key="ctl_stop"):
                lab.stop_node(chosen)
                _flash("info", f"{chosen} stopped.")
                st.rerun()
            if c.button("Remove", key="ctl_remove"):
                lab.remove_node(chosen)
                _flash("info", f"{chosen} removed.")
                st.rerun()
            st.caption("Stopping a server takes its link down with it. Clients of that server "
                       "show as disconnected. Removing a server also removes its clients.")

    with tab_srv:
        with st.form("add_server_form"):
            name = st.text_input("Name", value=f"server-{len(servers) + 1}")
            protocol = st.selectbox("Protocol", ["tcp", "udp"])
            ip = st.text_input("IP address (loopback only)", value="127.0.0.1")
            port = st.number_input("Server port (0 = automatic)", min_value=0, max_value=65535, value=0)
            proxy_port = st.number_input("Link port (0 = automatic)", min_value=0, max_value=65535, value=0)
            if st.form_submit_button("Add server"):
                try:
                    lab.add_server(name, protocol, ip, port or None, proxy_port or None)
                    _flash("success", f"Server '{name}' added. Press Start to bring it online.")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))

    with tab_rtr:
        if not servers:
            st.info("Add a server first.")
        else:
            st.caption("A router is an extra hop with its own chaos settings, placed in front of a server. "
                       "Clients attached to it reach the server through two links.")
            with st.form("add_router_form"):
                name = st.text_input("Name", value=f"router-{len(routers) + 1}")
                target = st.selectbox("In front of server", servers)
                port = st.number_input("Router port (0 = automatic)", min_value=0, max_value=65535, value=0)
                if st.form_submit_button("Add router"):
                    try:
                        lab.add_router(name, target, port or None)
                        _flash("success", f"Router '{name}' added. Press Start, then attach a client to it.")
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))

    with tab_cli:
        if not servers:
            st.info("Add a server first.")
        else:
            with st.form("add_client_form"):
                name = st.text_input("Name", value=f"client-{len(clients) + 1}")
                target = st.selectbox("Connect to (server, or a router in front of one)", servers + routers)
                ip = st.text_input("Label IP (blank = automatic)", value="")
                if st.form_submit_button("Add client"):
                    try:
                        protocol = lab.get_node(target).protocol
                        lab.add_client(name, protocol, target, ip or None)
                        _flash("success", f"Client '{name}' added. Press Start to connect it.")
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))

    with tab_test:
        if not clients:
            st.info("No clients yet.")
        else:
            who = st.selectbox("Client", clients, key="test_client")
            if st.button("Send test traffic", key="test_send"):
                with st.spinner("Sending..."):
                    result = lab.send_test(who)
                if result.get("error"):
                    st.error(result["error"])
                elif result["protocol"] == "tcp":
                    st.success(f"TCP response received. RTT = {result['rtt_ms']:.2f} ms")
                else:
                    avg = result["rtt_avg_ms"]
                    st.write(f"Sent {result['sent']} datagrams, {result['acks_received']} acked, "
                             f"ack loss {result['ack_loss_pct']:.1f}%, "
                             f"avg RTT {'n/a' if avg is None else f'{avg:.2f} ms'}")
                    st.caption("Ack loss counts a lost datagram or a lost reply. "
                               "It is application-level, not physical packet loss.")
