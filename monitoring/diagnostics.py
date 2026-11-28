"""On-demand diagnostic measurements. Every number is measured with real traffic.

These functions use temporary clients, so they never disturb the lab's own clients.
They are the building blocks of the AI Network Doctor's tools (Days 9-11).
"""

import threading
import time
import uuid

from monitoring.probes import wait_for_ack
from monitoring.stats import summarize
from network.tcp_client import TCPClient
from network.udp_client import UDPClient


def _token():
    return uuid.uuid4().hex[:6]


def _unique(items, limit=3):
    seen = []
    for item in items:
        if item and item not in seen:
            seen.append(item)
        if len(seen) >= limit:
            break
    return seen


def _wait_for_acks(client, timeout_s):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if client.stats["acks_received"] >= client.stats["sent"]:
            break
        time.sleep(0.01)
    time.sleep(0.05)


def _ack_wait_for(node):
    """How long to wait for replies: the added delay of every hop on the path, plus a second."""
    engines = node.path_engines() if hasattr(node, "path_engines") else [node.engine]
    extra = 0.0
    for engine in engines:
        cfg = engine.get_config()
        extra += cfg["latency_ms"] + cfg["jitter_ms"]
    return extra / 1000.0 + 1.0


# =====================================================================
# 1. Latency
# =====================================================================

def measure_latency(node, samples=10, timeout_s=2.0, interval_s=0.05):
    """Round-trip time through the node's link, measured with `samples` real probes."""
    rtts, errors = [], []
    if node.protocol == "tcp":
        client = TCPClient(port=node.proxy_port, name="diag-latency", timeout=timeout_s)
        try:
            for _ in range(samples):
                if not client.connected and not client.connect():
                    errors.append(client.last_error)
                else:
                    r = client.ping()
                    if r["ok"]:
                        rtts.append(r["rtt_ms"])
                    else:
                        errors.append(r["error"])
                time.sleep(interval_s)
        finally:
            client.close()
    else:
        client = UDPClient(port=node.proxy_port, name="diag-latency", session_id=f"diag-lat-{_token()}")
        try:
            for _ in range(samples):
                seq = client.send_next(payload_size=16)
                rtt = wait_for_ack(client, seq, timeout_s) if seq is not None else None
                if rtt is not None:
                    rtts.append(rtt)
                else:
                    errors.append("no ack within timeout (datagram or ack lost)")
                time.sleep(interval_s)
        finally:
            client.close()

    s = summarize(rtts)
    failed = samples - len(rtts)
    return {
        "target": node.name,
        "protocol": node.protocol,
        "samples": samples,
        "successful": len(rtts),
        "failed": failed,
        "failure_pct": (100.0 * failed / samples) if samples else 0.0,
        "rtt_avg_ms": s["avg"],
        "rtt_min_ms": s["min"],
        "rtt_max_ms": s["max"],
        "rtt_jitter_ms": s["jitter"],
        "rtt_p95_ms": s["p95"],
        "errors": _unique(errors),
    }


# =====================================================================
# 2. UDP message loss (application-level)
# =====================================================================

def measure_udp_loss(node, count=100, interval_s=0.002, payload_size=64):
    """Send `count` numbered datagrams through the link and compare with what the server received.

    Loss is application-level and sequence-number based. `drops_during_test` shows how many
    datagrams the chaos proxy deliberately dropped (counted for ALL traffic on this link
    during the test). Loss with zero deliberate drops points to another cause, such as a
    stopped server.
    """
    if node.protocol != "udp":
        raise ValueError(f"{node.name} is not a UDP server")
    before = node.engine.get_stats()
    client = UDPClient(port=node.proxy_port, name="diag-udp-loss", session_id=f"diag-loss-{_token()}")
    try:
        for seq in range(1, count + 1):
            client.send_datagram(seq, payload_size)
            if interval_s > 0:
                time.sleep(interval_s)
        _wait_for_acks(client, _ack_wait_for(node))
        report = node.server.get_session_report(client.session_id, expected_total=count)
        acks = client.stats["acks_received"]
    finally:
        client.close()
    after = node.engine.get_stats()

    received = report["received_unique"] if report else 0
    missing = count - received
    drops = {
        "random": after["udp_dropped_random"] - before["udp_dropped_random"],
        "rate_limit": after["udp_dropped_rate_limit"] - before["udp_dropped_rate_limit"],
        "link_down": after["udp_dropped_link_down"] - before["udp_dropped_link_down"],
    }
    drops["total"] = drops["random"] + drops["rate_limit"] + drops["link_down"]
    return {
        "target": node.name,
        "server_status": node.status,
        "sent": count,
        "received_by_server": received,
        "missing_count": missing,
        "loss_pct": (100.0 * missing / count) if count else 0.0,
        "acks_received": acks,
        "drops_during_test": drops,
        "basis": "application-level, sequence-number based (not physical packet loss)",
    }


# =====================================================================
# 3. Throughput
# =====================================================================

def measure_throughput(node, duration_s=2.0, payload_size=512, max_messages=None):
    """Push traffic through the link for up to `duration_s` and measure what gets through."""
    if node.protocol == "tcp":
        cap = max_messages or 5000
        client = TCPClient(port=node.proxy_port, name="diag-throughput", timeout=5.0)
        if not client.connect():
            return {"target": node.name, "protocol": "tcp", "ok": False, "messages_ok": 0,
                    "elapsed_s": 0.0, "msgs_per_s": 0.0, "bytes_per_s": 0.0,
                    "rtt_avg_ms": None, "error": client.last_error}
        payload = "x" * payload_size
        ok_count, rtts, error = 0, [], None
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < duration_s and ok_count < cap:
            r = client.send_text(payload)
            if not r["ok"]:
                error = r["error"]
                break
            ok_count += 1
            rtts.append(r["rtt_ms"])
        elapsed = time.perf_counter() - t0
        total_bytes = client.stats["bytes_sent"] + client.stats["bytes_received"]
        client.close()
        return {
            "target": node.name,
            "protocol": "tcp",
            "ok": error is None and ok_count > 0,
            "messages_ok": ok_count,
            "elapsed_s": elapsed,
            "msgs_per_s": ok_count / elapsed if elapsed > 0 else 0.0,
            "bytes_per_s": total_bytes / elapsed if elapsed > 0 else 0.0,
            "rtt_avg_ms": summarize(rtts)["avg"],
            "error": error,
        }

    cap = max_messages or 1000
    payload_size = min(payload_size, 1000)
    client = UDPClient(port=node.proxy_port, name="diag-throughput", session_id=f"diag-thr-{_token()}")
    try:
        sent = 0
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < duration_s and sent < cap:
            if client.send_next(payload_size) is None:
                break
            sent += 1
        send_elapsed = time.perf_counter() - t0
        bytes_sent = client.stats["bytes_sent"]
        _wait_for_acks(client, _ack_wait_for(node))
        report = node.server.get_session_report(client.session_id, expected_total=sent) if sent else None
    finally:
        client.close()
    received = report["received_unique"] if report else 0
    return {
        "target": node.name,
        "protocol": "udp",
        "ok": received > 0,
        "sent": sent,
        "received_by_server": received,
        "missing_count": sent - received,
        "loss_pct": (100.0 * (sent - received) / sent) if sent else 0.0,
        "elapsed_s": send_elapsed,
        "offered_msgs_per_s": sent / send_elapsed if send_elapsed > 0 else 0.0,
        "delivered_msgs_per_s": received / send_elapsed if send_elapsed > 0 else 0.0,
        "offered_bytes_per_s": bytes_sent / send_elapsed if send_elapsed > 0 else 0.0,
        "error": None,
        "note": "delivered rate is measured over the sending window",
    }


# =====================================================================
# 3b. TCP delivery of a fixed number of messages (the TCP side of experiment 1)
# =====================================================================

def measure_tcp_delivery(node, count=100, timeout_s=3.0):
    """Send `count` numbered messages over one TCP connection through the link and count
    how many came back with the right echo.

    Every message is confirmed by an application-level reply. TCP's own retransmissions
    happen inside the operating system and are neither visible here nor measured.
    """
    if node.protocol != "tcp":
        raise ValueError(f"{node.name} is not a TCP server")
    client = TCPClient(port=node.proxy_port, name="diag-tcp-delivery", timeout=timeout_s)
    delivered, rtts, errors = 0, [], []
    try:
        if not client.connect():
            errors.append(client.last_error)
        else:
            for i in range(1, count + 1):
                text = f"test message {i}"
                r = client.send_text(text)
                if r["ok"] and (r["response"] or {}).get("echo") == text:
                    delivered += 1
                    rtts.append(r["rtt_ms"])
                    continue
                errors.append(r["error"] or "wrong echo")
                if not client.connected and not client.connect():
                    errors.append(client.last_error)
                    break
    finally:
        client.close()
    s = summarize(rtts)
    return {
        "target": node.name,
        "server_status": node.status,
        "sent": count,
        "delivered": delivered,
        "missing_count": count - delivered,
        "loss_pct": (100.0 * (count - delivered) / count) if count else 0.0,
        "rtt_avg_ms": s["avg"],
        "rtt_max_ms": s["max"],
        "errors": _unique(errors),
        "basis": ("each message confirmed by an application reply; TCP retransmissions happen "
                  "inside the operating system and are not measured"),
    }


# =====================================================================
# 3c. Several clients at once (experiment 4: a shared rate limit)
# =====================================================================

def measure_concurrent_throughput(node, clients=3, duration_s=1.5, payload_size=256):
    """Run `clients` TCP clients in parallel through the same link for `duration_s` seconds.

    Under a message-rate limit the clients share the allowance, so each one gets roughly
    limit / clients messages per second and has to wait longer for each reply.
    """
    if node.protocol != "tcp":
        raise ValueError(f"{node.name} is not a TCP server")
    clients = max(1, min(int(clients), 10))
    payload = "x" * payload_size
    results = [None] * clients
    start = threading.Event()

    def run(index):
        client = TCPClient(port=node.proxy_port, name=f"diag-concurrent-{index}", timeout=5.0)
        done, rtts, error = 0, [], None
        try:
            if not client.connect():
                error = client.last_error
            else:
                start.wait(5.0)
                t0 = time.perf_counter()
                while time.perf_counter() - t0 < duration_s:
                    r = client.send_text(payload)
                    if not r["ok"]:
                        error = r["error"]
                        break
                    done += 1
                    rtts.append(r["rtt_ms"])
        finally:
            client.close()
        results[index] = {"messages_ok": done, "rtts": rtts, "error": error}

    threads = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(clients)]
    for th in threads:
        th.start()
    time.sleep(0.1)                       # let every client connect before the clock starts
    started = time.perf_counter()
    start.set()
    for th in threads:
        th.join(timeout=duration_s + 15)
    elapsed = max(time.perf_counter() - started, 1e-6)

    finished = [r for r in results if r is not None]
    total = sum(r["messages_ok"] for r in finished)
    all_rtts = [x for r in finished for x in r["rtts"]]
    per_client = [round(r["messages_ok"] / elapsed, 2) for r in finished]
    return {
        "target": node.name,
        "clients": clients,
        "elapsed_s": elapsed,
        "messages_ok": total,
        "total_msgs_per_s": total / elapsed,
        "per_client_msgs_per_s": per_client,
        "avg_per_client_msgs_per_s": (sum(per_client) / len(per_client)) if per_client else 0.0,
        "rtt_avg_ms": summarize(all_rtts)["avg"],
        "errors": _unique([r["error"] for r in finished]),
        "ok": total > 0,
    }


# =====================================================================
# 4. Connection test: through the link and directly to the server
# =====================================================================

def _tcp_check(host, port, timeout_s):
    client = TCPClient(host=host, port=port, name="diag-connect", timeout=timeout_s)
    out = {"connected": False, "reachable": False, "rtt_ms": None, "error": None}
    try:
        if not client.connect():
            out["error"] = client.last_error
            return out
        out["connected"] = True
        r = client.ping()
        out["reachable"] = r["ok"]
        out["rtt_ms"] = r["rtt_ms"]
        out["error"] = r["error"]
        return out
    finally:
        client.close()


def _udp_check(host, port, timeout_s, attempts=4):
    """UDP has no connection, so 'reachable' means: at least one of a few numbered datagrams
    was acknowledged. Several tries keep a merely lossy link from looking cut."""
    client = UDPClient(host=host, port=port, name="diag-connect", session_id=f"diag-con-{_token()}")
    try:
        for attempt in range(1, attempts + 1):
            seq = client.send_next(payload_size=16)
            rtt = wait_for_ack(client, seq, timeout_s / attempts) if seq is not None else None
            if rtt is not None:
                return {"reachable": True, "rtt_ms": rtt, "attempts": attempt, "error": None}
        return {"reachable": False, "rtt_ms": None, "attempts": attempts,
                "error": f"no ack for any of {attempts} datagrams"}
    finally:
        client.close()


def test_server_connection(node, timeout_s=3.0):
    """Can we reach the server through its link, and directly (bypassing the link)?

    - reachable directly but not through the link  -> the link has a problem
    - not reachable either way                     -> the server itself is down
    """
    direct_host, direct_port = getattr(node, "server_address", (node.ip, node.port))
    if node.protocol == "tcp":
        via_link = _tcp_check("127.0.0.1", node.proxy_port, timeout_s)
        direct = _tcp_check(direct_host, direct_port, timeout_s)
    else:
        via_link = _udp_check("127.0.0.1", node.proxy_port, timeout_s)
        direct = _udp_check(direct_host, direct_port, timeout_s)
    return {
        "target": node.name,
        "protocol": node.protocol,
        "server_process_running": node.server.is_running,
        "link_listener_running": node.proxy.is_running,
        "via_link": via_link,
        "direct": direct,
    }


# =====================================================================
# 5. Hop-by-hop trace (like traceroute) for multi-hop paths
# =====================================================================

def _probe_hop(protocol, host, port, samples, timeout_s):
    """Round-trip times of `samples` small messages sent to one hop."""
    rtts, error = [], None
    if protocol == "tcp":
        client = TCPClient(host=host, port=port, name="diag-trace", timeout=timeout_s)
        try:
            if not client.connect():
                return [], client.last_error
            for _ in range(samples):
                r = client.ping()
                if r["ok"]:
                    rtts.append(r["rtt_ms"])
                else:
                    error = r["error"]
                    if not client.connected and not client.connect():
                        break
        finally:
            client.close()
    else:
        client = UDPClient(host=host, port=port, name="diag-trace", session_id=f"diag-trace-{_token()}")
        try:
            for _ in range(samples):
                seq = client.send_next(payload_size=16)
                rtt = client.wait_for_ack(seq, timeout_s) if seq is not None else None
                if rtt is None:
                    error = "no ack within timeout"
                else:
                    rtts.append(rtt)
        finally:
            client.close()
    return rtts, error


def trace_path(node, samples=3, timeout_s=3.0):
    """Measure the round-trip time to every hop of the path, from the entry point to the server.

    Like traceroute: each hop is asked directly, and every hop's measurement includes the hops
    after it. So the delay ADDED by a hop is its round-trip time minus the next hop's. A hop that
    does not answer while the hop after it does is where the path is broken.
    """
    path = node.path() if hasattr(node, "path") else [(f"{node.name} link", "127.0.0.1", node.proxy_port),
                                                      (node.name, node.ip, node.port)]
    hops = []
    for label, host, port in path:
        rtts, error = _probe_hop(node.protocol, host, port, samples, timeout_s)
        s = summarize(rtts)
        hops.append({"hop": label, "address": f"{host}:{port}", "answered": len(rtts), "sent": samples,
                     "reachable": bool(rtts), "rtt_avg_ms": s["avg"], "rtt_min_ms": s["min"],
                     "rtt_max_ms": s["max"], "error": None if rtts else error})
    for i, hop in enumerate(hops):
        after = hops[i + 1] if i + 1 < len(hops) else None
        if hop["rtt_avg_ms"] is None:
            hop["added_ms"] = None
        elif after is None:
            hop["added_ms"] = hop["rtt_avg_ms"]
        elif after["rtt_avg_ms"] is not None:
            hop["added_ms"] = max(0.0, hop["rtt_avg_ms"] - after["rtt_avg_ms"])
        else:
            hop["added_ms"] = None

    broken = None
    for i, hop in enumerate(hops[:-1]):            # the last hop is the server itself
        if not hop["reachable"] and all(h["reachable"] for h in hops[i + 1:]):
            broken = hop["hop"]
            break
    server_down = not hops[-1]["reachable"]
    timed = [h for h in hops if h["added_ms"] is not None]
    slowest = max(timed, key=lambda h: h["added_ms"]) if timed else None
    if broken:
        summary = f"the path is broken at {broken}: it does not answer, but everything after it does"
    elif server_down:
        summary = "the server at the end of the path does not answer: the server is down"
    elif slowest and slowest["added_ms"] >= 20:
        summary = f"most delay is added at {slowest['hop']} (about {slowest['added_ms']:.0f} ms)"
    else:
        summary = "every hop answers quickly"
    return {"target": node.name, "protocol": node.protocol, "hops": hops, "broken_at": broken,
            "server_down": server_down, "slowest_hop": slowest["hop"] if slowest else None,
            "summary": summary}
