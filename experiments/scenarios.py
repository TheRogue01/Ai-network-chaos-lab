"""Repeatable failure scenarios.

Each scenario knows: its parameters, how to inject the problem, how to measure,
how to judge whether the problem was visible, how to recover, and how to verify
that recovery worked. All measurements come from monitoring/diagnostics.py
(real traffic through the lab's links).
"""

from dataclasses import dataclass
from typing import Callable

from monitoring import diagnostics

# ---- documented tolerances used to judge results ----
LOSS_TOLERANCE_PP = 2.0              # recovered if loss is within 2 percentage points of baseline
LATENCY_TOLERANCE_MS = 50.0          # recovered if average RTT is within 50 ms of baseline
THROUGHPUT_RECOVERY_FRACTION = 0.5   # recovered if at least half of baseline messages/s is back
LATENCY_EFFECT_FRACTION = 0.8        # latency problem visible if RTT rose by >= 80% of the injected delay


@dataclass(frozen=True)
class Param:
    key: str
    label: str
    default: float
    minimum: float
    maximum: float
    step: float = 1.0


@dataclass(frozen=True)
class Metric:
    label: str
    measurement: str       # name of a measurement in the phase results
    field: str             # field inside it; dots reach into nested dicts
    unit: str = ""


@dataclass(frozen=True)
class Scenario:
    id: str
    name: str
    description: str
    expectation: str
    protocol: str                      # which kind of server it needs: "tcp" or "udp"
    params: tuple
    metrics: tuple
    apply: Callable                    # (lab, node, p) -> injects the problem
    recover: Callable                  # (lab, node, p) -> removes the problem
    measure: Callable                  # (lab, node, p) -> {measurement name: result}
    effect: Callable                   # (baseline, problem, p) -> (bool, text)
    verify: Callable                   # (baseline, after, p) -> (bool, text)
    keep_active_default: bool = False


# =====================================================================
# helpers
# =====================================================================

def get_value(measurements, metric):
    obj = (measurements or {}).get(metric.measurement)
    for part in metric.field.split("."):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


def _num(measurements, measurement, field):
    obj = (measurements or {}).get(measurement)
    for part in field.split("."):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


def _f(value, unit=""):
    return "n/a" if value is None else f"{value:.1f}{unit}"


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _clear_chaos(lab, node, p):
    node.engine.clear_all()


def _restore_server(lab, node, p):
    node.start()
    for client in lab.clients_behind(node):
        if client.protocol == "tcp" and client.status != "connected":
            client.start()


def build_comparison(scenario, baseline, problem, recovery=None):
    """Rows for the before / during / after table."""
    rows = []
    for m in scenario.metrics:
        b = get_value(baseline, m)
        q = get_value(problem, m)
        r = get_value(recovery, m) if recovery else None
        change = change_pct = None
        if _is_number(b) and _is_number(q):
            change = q - b
            if b != 0:
                change_pct = 100.0 * (q - b) / abs(b)
        rows.append({"label": m.label, "unit": m.unit, "baseline": b, "problem": q,
                     "recovery": r, "change": change, "change_pct": change_pct})
    return rows


# =====================================================================
# 1. UDP message loss
# =====================================================================

def _udp_loss_apply(lab, node, p):
    node.engine.set_udp_drop(p["drop_pct"])


def _first_online_server(lab, protocol):
    for server in lab.servers():
        if server.protocol == protocol and server.status == "online":
            return server
    return None


def _udp_loss_measure(lab, node, p):
    out = {"udp_loss": diagnostics.measure_udp_loss(node, count=int(p["count"]), interval_s=0.001)}
    # Comparable TCP test: the same number of messages over a TCP link. The lab's drop setting
    # targets datagrams; TCP delivers every message in order (its own retransmissions are inside
    # the operating system and are not measured here).
    if int(p.get("compare_tcp", 1)):
        tcp = _first_online_server(lab, "tcp")
        if tcp is not None:
            out["tcp_delivery"] = diagnostics.measure_tcp_delivery(tcp, count=int(p["count"]))
    return out


def _udp_loss_effect(base, prob, p):
    b = _num(base, "udp_loss", "loss_pct")
    q = _num(prob, "udp_loss", "loss_pct")
    missing = _num(prob, "udp_loss", "missing_count")
    ok = b is not None and q is not None and q > b and (missing or 0) > 0
    return ok, f"message loss rose from {_f(b, '%')} to {_f(q, '%')} (injected drop {p['drop_pct']:g}%)"


def _udp_loss_verify(base, after, p):
    b = _num(base, "udp_loss", "loss_pct")
    a = _num(after, "udp_loss", "loss_pct")
    ok = b is not None and a is not None and a <= b + LOSS_TOLERANCE_PP
    return ok, f"loss after recovery {_f(a, '%')} vs baseline {_f(b, '%')} (tolerance {LOSS_TOLERANCE_PP:g} points)"


# =====================================================================
# 2. High latency
# =====================================================================

def _latency_apply(lab, node, p):
    node.engine.set_latency(p["latency_ms"])


def _latency_measure(lab, node, p):
    return {"latency": diagnostics.measure_latency(node, samples=int(p["samples"]), timeout_s=3.0)}


def _latency_effect(base, prob, p):
    b = _num(base, "latency", "rtt_avg_ms")
    q = _num(prob, "latency", "rtt_avg_ms")
    ok = b is not None and q is not None and q >= b + LATENCY_EFFECT_FRACTION * p["latency_ms"]
    return ok, f"average RTT rose from {_f(b, ' ms')} to {_f(q, ' ms')} (injected {p['latency_ms']:g} ms)"


def _latency_verify(base, after, p):
    b = _num(base, "latency", "rtt_avg_ms")
    a = _num(after, "latency", "rtt_avg_ms")
    ok = b is not None and a is not None and a <= b + LATENCY_TOLERANCE_MS
    return ok, f"average RTT after recovery {_f(a, ' ms')} vs baseline {_f(b, ' ms')} (tolerance {LATENCY_TOLERANCE_MS:g} ms)"


# =====================================================================
# 3. Server failure
# =====================================================================

def _failure_apply(lab, node, p):
    node.stop()


def _failure_measure(lab, node, p):
    return {
        "latency": diagnostics.measure_latency(node, samples=int(p["samples"]), timeout_s=1.0),
        "connection": diagnostics.test_server_connection(node, timeout_s=1.5),
    }


def _failure_effect(base, prob, p):
    ok_pings = _num(prob, "latency", "successful")
    via = _num(prob, "connection", "via_link.reachable")
    direct = _num(prob, "connection", "direct.reachable")
    ok = ok_pings == 0 and via is False and direct is False
    return ok, f"{ok_pings} successful pings, reachable via link: {via}, reachable directly: {direct}"


def _failure_verify(base, after, p):
    samples = _num(after, "latency", "samples")
    ok_pings = _num(after, "latency", "successful")
    via = _num(after, "connection", "via_link.reachable")
    ok = samples is not None and ok_pings == samples and via is True
    return ok, f"{ok_pings}/{samples} pings succeeded after restart, reachable via link: {via}"


# =====================================================================
# 4. Rate limiting
# =====================================================================

def _rate_apply(lab, node, p):
    node.engine.set_rate_limit(p["rate"])


def _rate_measure(lab, node, p):
    out = {
        "throughput": diagnostics.measure_throughput(node, duration_s=p["duration"], payload_size=256),
        "latency": diagnostics.measure_latency(node, samples=5, timeout_s=3.0),
    }
    clients = int(p.get("clients", 3))
    if clients > 1:
        # Several clients share the same limit: each one gets about limit / clients.
        out["concurrent"] = diagnostics.measure_concurrent_throughput(
            node, clients=clients, duration_s=p["duration"], payload_size=256)
    return out


def _rate_effect(base, prob, p):
    b = _num(base, "throughput", "msgs_per_s")
    q = _num(prob, "throughput", "msgs_per_s")
    ok = b is not None and q is not None and b > 0 and q < 0.5 * b
    return ok, f"throughput fell from {_f(b, ' msg/s')} to {_f(q, ' msg/s')} (limit {p['rate']:g} msg/s)"


def _rate_verify(base, after, p):
    b = _num(base, "throughput", "msgs_per_s")
    a = _num(after, "throughput", "msgs_per_s")
    ok = b is not None and a is not None and a >= THROUGHPUT_RECOVERY_FRACTION * b
    return ok, f"throughput after recovery {_f(a, ' msg/s')} vs baseline {_f(b, ' msg/s')} (needs at least {THROUGHPUT_RECOVERY_FRACTION:.0%} of baseline)"


# =====================================================================
# 5. Known combined problem (for the AI Network Doctor)
# =====================================================================

def _known_apply(lab, node, p):
    node.engine.set_latency(p["latency_ms"])
    node.engine.set_udp_drop(p["drop_pct"])


def _known_measure(lab, node, p):
    return {
        "latency": diagnostics.measure_latency(node, samples=int(p["samples"]), timeout_s=1.0),
        "udp_loss": diagnostics.measure_udp_loss(node, count=int(p["count"]), interval_s=0.001),
    }


def _known_effect(base, prob, p):
    b_rtt = _num(base, "latency", "rtt_avg_ms")
    q_rtt = _num(prob, "latency", "rtt_avg_ms")
    b_loss = _num(base, "udp_loss", "loss_pct")
    q_loss = _num(prob, "udp_loss", "loss_pct")
    lat_ok = b_rtt is not None and q_rtt is not None and q_rtt >= b_rtt + LATENCY_EFFECT_FRACTION * p["latency_ms"]
    loss_ok = b_loss is not None and q_loss is not None and q_loss > b_loss
    return lat_ok and loss_ok, (f"average RTT {_f(b_rtt, ' ms')} -> {_f(q_rtt, ' ms')}, "
                                f"message loss {_f(b_loss, '%')} -> {_f(q_loss, '%')}")


def _known_verify(base, after, p):
    b_rtt = _num(base, "latency", "rtt_avg_ms")
    a_rtt = _num(after, "latency", "rtt_avg_ms")
    b_loss = _num(base, "udp_loss", "loss_pct")
    a_loss = _num(after, "udp_loss", "loss_pct")
    ok = (b_rtt is not None and a_rtt is not None and a_rtt <= b_rtt + LATENCY_TOLERANCE_MS
          and b_loss is not None and a_loss is not None and a_loss <= b_loss + LOSS_TOLERANCE_PP)
    return ok, (f"average RTT after recovery {_f(a_rtt, ' ms')} (baseline {_f(b_rtt, ' ms')}), "
                f"loss {_f(a_loss, '%')} (baseline {_f(b_loss, '%')})")


# =====================================================================
# the registry
# =====================================================================

_SCENARIOS = (
    Scenario(
        id="udp_loss",
        name="UDP message loss",
        description="Introduce simulated drops on a UDP link, send numbered UDP test messages, "
                    "and compare how many were sent with how many the server received. The same "
                    "number of messages is also sent over a TCP link for comparison.",
        expectation="The server receives fewer UDP messages than were sent, roughly the drop percentage "
                    "fewer. The missing count equals the datagrams the link deliberately dropped. "
                    "Over TCP every message arrives: TCP is a reliable, ordered byte stream, while UDP "
                    "gives no delivery guarantee, so the application must count and tolerate loss. "
                    "After recovery the UDP loss returns to 0.",
        protocol="udp",
        params=(Param("drop_pct", "Simulated drop (%)", 30, 1, 100, 1),
                Param("count", "Test messages", 100, 10, 500, 10),
                Param("compare_tcp", "Also run the TCP comparison (1 = yes, 0 = no)", 1, 0, 1, 1)),
        metrics=(Metric("Messages sent", "udp_loss", "sent"),
                 Metric("Received by server", "udp_loss", "received_by_server"),
                 Metric("Missing messages", "udp_loss", "missing_count"),
                 Metric("Message loss", "udp_loss", "loss_pct", "%"),
                 Metric("Deliberate drops by the link", "udp_loss", "drops_during_test.total"),
                 Metric("TCP comparison: messages delivered", "tcp_delivery", "delivered"),
                 Metric("TCP comparison: message loss", "tcp_delivery", "loss_pct", "%")),
        apply=_udp_loss_apply, recover=_clear_chaos, measure=_udp_loss_measure,
        effect=_udp_loss_effect, verify=_udp_loss_verify,
    ),
    Scenario(
        id="high_latency",
        name="High latency",
        description="Add artificial delay to a TCP link and watch the response time change.",
        expectation="The average round-trip time rises by about the injected delay, "
                    "then drops back after recovery.",
        protocol="tcp",
        params=(Param("latency_ms", "Added latency (ms)", 500, 10, 2000, 10),
                Param("samples", "Probes per phase", 10, 3, 30, 1)),
        metrics=(Metric("Average RTT", "latency", "rtt_avg_ms", "ms"),
                 Metric("Minimum RTT", "latency", "rtt_min_ms", "ms"),
                 Metric("Maximum RTT", "latency", "rtt_max_ms", "ms"),
                 Metric("Jitter", "latency", "rtt_jitter_ms", "ms"),
                 Metric("Successful probes", "latency", "successful")),
        apply=_latency_apply, recover=_clear_chaos, measure=_latency_measure,
        effect=_latency_effect, verify=_latency_verify,
    ),
    Scenario(
        id="server_failure",
        name="Server failure",
        description="Stop a lab TCP server. The connection test shows whether the problem is the "
                    "link or the server itself.",
        expectation="Pings fail, and the server is unreachable both through its link and directly "
                    "(the link is fine, the server is dead). After recovery the server answers again.",
        protocol="tcp",
        params=(Param("samples", "Pings per phase", 5, 3, 20, 1),),
        metrics=(Metric("Successful pings", "latency", "successful"),
                 Metric("Ping failure rate", "latency", "failure_pct", "%"),
                 Metric("Reachable through the link", "connection", "via_link.reachable"),
                 Metric("Reachable directly", "connection", "direct.reachable"),
                 Metric("Server process running", "connection", "server_process_running")),
        apply=_failure_apply, recover=_restore_server, measure=_failure_measure,
        effect=_failure_effect, verify=_failure_verify,
    ),
    Scenario(
        id="rate_limit",
        name="Rate limiting",
        description="Restrict how many messages per second the link forwards and watch throughput "
                    "and response time, first with one client, then with several clients at once.",
        expectation="Messages per second drop to about the limit, and response time rises because "
                    "messages wait in line. Several clients share the same limit, so each one gets only "
                    "a fraction of it and waits even longer. Everything recovers afterwards.",
        protocol="tcp",
        params=(Param("rate", "Limit (messages/s)", 5, 1, 100, 1),
                Param("duration", "Throughput test length (s)", 1.5, 0.5, 5.0, 0.5),
                Param("clients", "Clients sending at the same time", 3, 1, 10, 1)),
        metrics=(Metric("Messages per second", "throughput", "msgs_per_s", "msg/s"),
                 Metric("Throughput", "throughput", "bytes_per_s", "B/s"),
                 Metric("Messages completed", "throughput", "messages_ok"),
                 Metric("Average RTT", "latency", "rtt_avg_ms", "ms"),
                 Metric("Several clients: messages per second (all together)", "concurrent",
                        "total_msgs_per_s", "msg/s"),
                 Metric("Several clients: messages per second (each, average)", "concurrent",
                        "avg_per_client_msgs_per_s", "msg/s"),
                 Metric("Several clients: average RTT", "concurrent", "rtt_avg_ms", "ms")),
        apply=_rate_apply, recover=_clear_chaos, measure=_rate_measure,
        effect=_rate_effect, verify=_rate_verify,
    ),
    Scenario(
        id="known_problem",
        name="Known combined problem (for the AI Network Doctor)",
        description="Injects extra latency and UDP drops on a UDP link together and, by default, "
                    "leaves them active so the AI Network Doctor can investigate them "
                    "(Days 9 to 11).",
        expectation="Round-trip time and message loss are both clearly worse than the baseline. "
                    "The problem stays active until it is fixed (by you, or by the AI after you approve).",
        protocol="udp",
        params=(Param("latency_ms", "Added latency (ms)", 200, 10, 1000, 10),
                Param("drop_pct", "Simulated drop (%)", 40, 5, 100, 5),
                Param("count", "Test messages", 100, 20, 300, 10),
                Param("samples", "Latency probes", 6, 3, 15, 1)),
        metrics=(Metric("Average RTT", "latency", "rtt_avg_ms", "ms"),
                 Metric("Failed probes", "latency", "failure_pct", "%"),
                 Metric("Message loss", "udp_loss", "loss_pct", "%"),
                 Metric("Missing messages", "udp_loss", "missing_count")),
        apply=_known_apply, recover=_clear_chaos, measure=_known_measure,
        effect=_known_effect, verify=_known_verify,
        keep_active_default=True,
    ),
)

SCENARIOS = {s.id: s for s in _SCENARIOS}
