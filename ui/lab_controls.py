"""One-click helpers for demos: inject a known problem, reset the lab to healthy.

The AI Network Doctor is never told what was injected (its tools show measurements only).
"""

DEMO_SCENARIOS = {
    "udp_loss": "30% simulated UDP drop",
    "high_latency": "500 ms added latency",
    "rate_limit": "rate limit of 3 messages per second",
    "link_down": "link disconnected",
    "server_failure": "server stopped",
    "combined": "200 ms latency plus 40% UDP drop",
    "router_latency": "300 ms latency on router-1 (multi-hop: the AI must find which hop)",
    "router_down": "router-1 hop disconnected (multi-hop)",
}
_NEEDS_PROTOCOL = {"udp_loss": "udp", "combined": "udp", "high_latency": "tcp",
                   "rate_limit": "tcp", "link_down": "tcp", "server_failure": "tcp"}


def _first_server(lab, protocol):
    for node in lab.servers():
        if node.protocol == protocol:
            return node
    return None


def inject_problem(lab, key):
    """Inject one of the DEMO_SCENARIOS. Returns a sentence describing what was done."""
    if key not in DEMO_SCENARIOS:
        raise ValueError(f"unknown demo problem '{key}'")
    if key in ("router_latency", "router_down"):
        router = lab.add_multi_hop_demo()            # creates router-1 and tcp-client-3 if needed
        if key == "router_latency":
            router.engine.set_latency(300)
        else:
            router.engine.set_link(False)
        return f"{DEMO_SCENARIOS[key]}: path tcp-client-3 -> {router.name} -> {router.upstream.name}"
    protocol = _NEEDS_PROTOCOL[key]
    node = _first_server(lab, protocol)
    if node is None:
        raise ValueError(f"this problem needs a {protocol.upper()} server, and the lab has none")
    if key != "server_failure" and node.status != "online":
        raise ValueError(f"{node.name} is offline. Start the devices first.")

    engine = node.engine
    if key == "udp_loss":
        engine.set_udp_drop(30)
    elif key == "high_latency":
        engine.set_latency(500)
    elif key == "rate_limit":
        engine.set_rate_limit(3)
    elif key == "link_down":
        engine.set_link(False)
    elif key == "server_failure":
        node.stop()
    elif key == "combined":
        engine.set_latency(200)
        engine.set_udp_drop(40)
    return f"{DEMO_SCENARIOS[key]} on {node.name}"


def reset_lab(lab, traffic=None):
    """Bring the lab back to a healthy state.

    Stops generated traffic, clears every simulated problem, restarts stopped servers,
    and reconnects clients. Returns what was changed.
    """
    report = {"chaos_cleared": [], "servers_started": [], "clients_started": [], "failed": []}
    if traffic is not None:
        traffic.stop_all()
    for node in (lab.links() if hasattr(lab, "links") else lab.servers()):
        if not node.engine.is_clean():
            node.engine.clear_all()
            report["chaos_cleared"].append(node.name)
        if node.status != "online":
            if node.start():
                report["servers_started"].append(node.name)
            else:
                report["failed"].append(f"{node.name}: {node.last_error}")
    for client in lab.clients():
        if client.status not in ("connected", "online"):
            if client.start():
                report["clients_started"].append(client.name)
            else:
                report["failed"].append(f"{client.name}: {client.last_error}")
    return report
