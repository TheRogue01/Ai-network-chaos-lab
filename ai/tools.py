"""The AI Network Doctor's tools.

Eight functions, each with a JSON schema in the format the Claude API expects.
Rules:
 - Measuring tools only send small test messages through the lab's own links.
 - get_network_status and the others are read-only.
 - apply_recovery_action only creates a PROPOSAL; the human must approve it.
 - Tool outputs contain MEASUREMENTS, not the injected settings (no answer key),
   unless reveal_injected_settings=True (debugging only).
 - call() never raises: problems come back as {"error": ...} so the model can recover.
"""

import json
import time

from ai.recovery import ACTIONS, RecoveryGate
from monitoring import diagnostics

MAX_RESULT_CHARS = 12000

TOOL_KIND = {
    "get_network_status": "read-only",
    "measure_latency": "measures (sends small test messages)",
    "check_udp_message_loss": "measures (sends numbered test datagrams)",
    "inspect_connections": "read-only",
    "analyze_throughput": "measures (sends test traffic for a few seconds)",
    "test_server_connection": "measures (sends a few test messages)",
    "trace_path": "measures (a few test messages to every hop)",
    "get_experiment_history": "read-only",
    "apply_recovery_action": "proposal only: needs the user's approval",
}
TOOL_DEFAULTS = {"samples": 5, "count": 50, "duration_s": 2.0, "limit": 5}


class ToolInputError(Exception):
    """The model sent arguments that cannot be used."""


def _r(value, digits=1):
    return None if value is None else round(value, digits)


def _int(value, name, default, low, high):
    if value is None:
        return default
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        raise ToolInputError(f"{name} must be a number") from None
    return max(low, min(high, number))


def _float(value, name, default, low, high):
    if value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ToolInputError(f"{name} must be a number") from None
    return max(low, min(high, number))


class NetworkDoctorTools:
    def __init__(self, lab, collector=None, runner=None, gate=None, reveal_injected_settings=False):
        self.lab = lab
        self.collector = collector
        self.runner = runner
        self.gate = gate or RecoveryGate(lab)
        self.reveal = reveal_injected_settings
        self.call_log = []
        self._handlers = {
            "get_network_status": self.get_network_status,
            "measure_latency": self.measure_latency,
            "check_udp_message_loss": self.check_udp_message_loss,
            "inspect_connections": self.inspect_connections,
            "analyze_throughput": self.analyze_throughput,
            "test_server_connection": self.test_server_connection,
            "get_experiment_history": self.get_experiment_history,
            "apply_recovery_action": self.apply_recovery_action,
            "trace_path": self.trace_path,
        }

    # =================================================================
    # schemas (what Claude sees)
    # =================================================================

    def tool_schemas(self):
        names = [n.name for n in self.lab.links()]
        server = {"type": "string",
                  "description": "Name of a lab server, or of a router (a hop placed in front of a server)."}
        if names:
            server["enum"] = names

        def schema(name, description, properties, required=()):
            return {"name": name, "description": description,
                    "input_schema": {"type": "object", "properties": properties,
                                     "required": list(required)}}

        actions_text = "; ".join(f"{a.id} ({a.title})" for a in ACTIONS.values())
        return [
            schema("get_network_status",
                   "Overview of every lab server and client: online/offline state, the latest monitored "
                   "health, round-trip time, throughput, UDP loss in the last second, connection counts, "
                   "error counters, and recent event log lines. Start here. Read-only.",
                   {}),
            schema("measure_latency",
                   "Actively measure round-trip time to a server through its link by sending small test "
                   "messages. Returns average, min, max, jitter, p95 and how many probes failed. "
                   "Does not change any settings.",
                   {"server": server,
                    "samples": {"type": "integer", "minimum": 1, "maximum": 20,
                                "description": "Number of probes (default 5)."}},
                   ["server"]),
            schema("check_udp_message_loss",
                   "Send numbered UDP test datagrams to a UDP server and compare how many were sent with "
                   "how many the server received (application-level, sequence-number based loss, not "
                   "physical packet loss). Also reports how many datagrams the link itself dropped. "
                   "UDP servers only. Does not change any settings.",
                   {"server": server,
                    "count": {"type": "integer", "minimum": 10, "maximum": 200,
                              "description": "Number of test datagrams (default 50)."}},
                   ["server"]),
            schema("inspect_connections",
                   "Show connection and traffic counters for a server (or all servers): active TCP "
                   "connections, UDP sessions, message counts, error counters, link-side counters, and "
                   "the lab clients attached to it. Read-only.",
                   {"server": server}),
            schema("analyze_throughput",
                   "Push test traffic through a server's link for a few seconds and measure messages per "
                   "second and bytes per second (TCP), or offered versus delivered datagrams per second "
                   "(UDP). Does not change any settings.",
                   {"server": server,
                    "duration_s": {"type": "number", "minimum": 0.5, "maximum": 5,
                                   "description": "Test length in seconds (default 2)."}},
                   ["server"]),
            schema("test_server_connection",
                   "Check whether a server answers through its link AND directly (bypassing the link). "
                   "Answers directly but not through the link: the link has a problem. Neither answers: "
                   "the server itself is down. Does not change any settings.",
                   {"server": server},
                   ["server"]),
            schema("trace_path",
                   "Hop-by-hop trace, like traceroute: measures the round-trip time to every hop from the "
                   "given entry point (a router or a server link) to the server, and reports how much delay "
                   "each hop ADDS and where the path stops answering. Use it to find WHERE on a multi-hop "
                   "path a problem is. Does not change any settings.",
                   {"server": server,
                    "samples": {"type": "integer", "minimum": 1, "maximum": 10,
                                "description": "Probes per hop (default 3)."}},
                   ["server"]),
            schema("get_experiment_history",
                   "List recent experiments the user ran in the lab (scenario, target, whether a problem "
                   "was left active, whether recovery was verified). Read-only.",
                   {"limit": {"type": "integer", "minimum": 1, "maximum": 20,
                              "description": "How many entries (default 5)."}}),
            schema("apply_recovery_action",
                   "PROPOSE a predefined recovery action for a server. It is NOT executed: the human user "
                   "must approve it first. Returns a proposal id with status awaiting_user_approval. Never "
                   "assume the fix was applied; after the user approves, re-test with the measuring tools. "
                   f"Available actions: {actions_text}.",
                   {"action": {"type": "string", "enum": list(ACTIONS),
                               "description": "Which predefined action to propose."},
                    "server": server,
                    "reason": {"type": "string",
                               "description": "One sentence citing the evidence for this action."}},
                   ["action", "server", "reason"]),
        ]

    # =================================================================
    # calling tools
    # =================================================================

    def call(self, name, arguments=None):
        """Run a tool. Never raises; problems come back as {"error": ...}."""
        arguments = arguments if isinstance(arguments, dict) else {}
        started = time.time()
        handler = self._handlers.get(name)
        if handler is None:
            result = {"error": f"unknown tool '{name}'", "available_tools": sorted(self._handlers)}
        else:
            try:
                result = handler(**arguments)
            except ToolInputError as exc:
                result = {"error": str(exc)}
            except TypeError as exc:
                result = {"error": f"invalid arguments for {name}: {exc}"}
            except Exception as exc:
                result = {"error": f"tool failed: {exc}"}
        self.call_log.append({
            "time": started,
            "name": name,
            "input": dict(arguments),
            "ok": not result.get("error"),
            "duration_s": round(time.time() - started, 2),
            "summary": json.dumps(result, default=str)[:200],
        })
        return result

    def call_json(self, name, arguments=None):
        """Like call(), but returns a JSON string capped in size (what goes back to Claude)."""
        text = json.dumps(self.call(name, arguments), default=str)
        if len(text) > MAX_RESULT_CHARS:
            text = json.dumps({"truncated": True, "partial_result": text[:MAX_RESULT_CHARS - 200]})
        return text

    def reset_log(self):
        self.call_log = []

    # =================================================================
    # helpers
    # =================================================================

    def _node(self, server):
        valid = ", ".join(n.name for n in self.lab.links())
        if not server:
            raise ToolInputError(f"the 'server' argument is required. Valid servers and routers: {valid}")
        try:
            node = self.lab.get_node(server)
        except KeyError:
            raise ToolInputError(f"unknown server or router '{server}'. Valid: {valid}") from None
        if node.kind not in ("server", "router"):
            raise ToolInputError(f"'{server}' is a client, not a server or router")
        return node

    @staticmethod
    def _round_dict(d, digits=1):
        return {k: (round(v, digits) if isinstance(v, float) else v) for k, v in d.items()}

    # =================================================================
    # the tools
    # =================================================================

    def get_network_status(self):
        latest = self.collector.latest_all() if self.collector else {}
        now = time.time()

        def metrics(name):
            s = latest.get(name)
            if not s:
                return None
            return {
                "monitored_health": s["health"],
                "probe_rtt_ms": _r(s["probe_rtt_ms"]),
                "probe_error": s["probe_error"],
                "probe_fail_pct_recent": _r(s["probe_fail_pct"]),
                "throughput_bytes_per_s": _r(s["bytes_per_s"]),
                "delivered_msgs_per_s": _r(s["delivered_msgs_per_s"]),
                "offered_msgs_per_s": _r(s["offered_msgs_per_s"]),
                "udp_loss_pct_last_second": _r(s["udp_loss_pct"]),
                "connections": s["connections"],
                "errors_total": s["errors_total"],
                "seconds_since_sample": _r(now - s["t"]),
            }

        servers = []
        for node in self.lab.servers():
            entry = {"name": node.name, "protocol": node.protocol,
                     "address": f"{node.ip}:{node.port}", "status": node.status, "metrics": metrics(node.name)}
            if self.reveal:
                entry["engine_config"] = node.engine.get_config()
            servers.append(entry)

        routers = []
        for node in self.lab.routers():
            entry = {"name": node.name, "protocol": node.protocol, "address": f"{node.ip}:{node.port}",
                     "forwards_to": node.upstream.name, "status": node.status,
                     "metrics_through_this_router": metrics(node.name)}
            if self.reveal:
                entry["engine_config"] = node.engine.get_config()
            routers.append(entry)

        clients = [{"name": c.name, "protocol": c.protocol, "server": c.server_node.name,
                    "status": c.status, "last_error": c.last_error} for c in self.lab.clients()]

        events = []
        if self.collector:
            for e in self.collector.get_events(limit=40):
                if e["source"].startswith("chaos:") and not self.reveal:
                    continue                      # the injection log is the answer key
                events.append({"seconds_ago": _r(now - e["time"]), "level": e["level"],
                               "source": e["source"], "message": e["message"]})
                if len(events) >= 15:
                    break

        out = {
            "servers": servers,
            "clients": clients,
            "recent_events": events,
            "note": "metrics come from the monitoring collector (about one sample per second)",
        }
        if routers:
            out["routers"] = routers
            out["note"] += ("; clients attached to a router reach the server through two hops: "
                            "the router, then the server's own link")
        return out

    def measure_latency(self, server=None, samples=None):
        node = self._node(server)
        n = _int(samples, "samples", 5, 1, 20)
        result = diagnostics.measure_latency(node, samples=n, timeout_s=2.0)
        return self._round_dict(result)

    def check_udp_message_loss(self, server=None, count=None):
        node = self._node(server)
        if node.protocol != "udp":
            raise ToolInputError(f"{node.name} is a TCP {node.kind}. UDP message loss only applies to UDP "
                                 f"servers and routers.")
        n = _int(count, "count", 50, 10, 200)
        result = diagnostics.measure_udp_loss(node, count=n, interval_s=0.002)
        if not self.reveal:
            result["drops_during_test"] = {"total": result["drops_during_test"]["total"]}
        return self._round_dict(result)

    def inspect_connections(self, server=None):
        nodes = [self._node(server)] if server else self.lab.links()
        out = []
        for node in nodes:
            if node.kind == "router":
                out.append(self._inspect_router(node))
                continue
            st = node.server.get_status()
            px = node.proxy.get_status()["stats"]
            entry = {"server": node.name, "protocol": node.protocol, "status": node.status}
            if node.protocol == "tcp":
                entry["server_side"] = {
                    "active_connections": st["active_connections"],
                    "remote_endpoints": st["clients"],
                    "connections_total": st["stats"]["connections_total"],
                    "messages_received": st["stats"]["messages_received"],
                    "errors": st["stats"]["errors"],
                }
                entry["link_side"] = {
                    "connections_total": px["connections_total"],
                    "frames_to_server": px["frames_to_server"],
                    "frames_to_client": px["frames_to_client"],
                    "upstream_failures": px["upstream_failures"],
                    "rejected_link_down": px["rejected_link_down"],
                }
            else:
                sessions = [{"session": s["session"], "received_unique": s["received_unique"],
                             "highest_seq": s["highest"]} for s in st["sessions"]]
                eng = node.engine.get_stats()
                entry["server_side"] = {
                    "datagrams_received": st["stats"]["datagrams_received"],
                    "acks_sent": st["stats"]["acks_sent"],
                    "errors": st["stats"]["errors"],
                    "session_count": len(sessions),
                    "sessions": sessions[:10],
                }
                entry["link_side"] = {
                    "datagrams_in": px["datagrams_received"],
                    "datagrams_forwarded": px["datagrams_forwarded"],
                    "datagrams_returned": px["datagrams_returned"],
                    "send_errors": px["send_errors"],
                    "datagrams_dropped_by_link": eng["udp_dropped_total"],
                }
                if self.reveal:
                    entry["link_side"]["drop_breakdown"] = {
                        k: eng[k] for k in ("udp_dropped_random", "udp_dropped_rate_limit",
                                            "udp_dropped_link_down")}
            entry["lab_clients"] = [{"name": c.name, "status": c.status, "last_error": c.last_error}
                                    for c in self.lab.clients() if c.server_node is node]
            out.append(entry)
        return {"servers": out}

    def _inspect_router(self, node):
        st = node.proxy.get_status()
        px = st["stats"]
        entry = {"router": node.name, "protocol": node.protocol, "status": node.status,
                 "forwards_to": node.upstream.name}
        if node.protocol == "tcp":
            entry["hop_side"] = {"active_connections": st["active_connections"],
                                 "connections_total": px["connections_total"],
                                 "messages_forwarded": px["frames_to_server"],
                                 "replies_returned": px["frames_to_client"],
                                 "upstream_failures": px["upstream_failures"],
                                 "rejected_link_down": px["rejected_link_down"]}
        else:
            entry["hop_side"] = {"datagrams_in": px["datagrams_received"],
                                 "datagrams_forwarded": px["datagrams_forwarded"],
                                 "datagrams_returned": px["datagrams_returned"],
                                 "datagrams_dropped_on_this_hop": node.engine.get_stats()["udp_dropped_total"]}
        entry["lab_clients"] = [{"name": c.name, "status": c.status, "last_error": c.last_error}
                                for c in self.lab.clients() if c.server_node is node]
        return entry

    def trace_path(self, server=None, samples=None):
        node = self._node(server)
        n = _int(samples, "samples", 3, 1, 10)
        result = diagnostics.trace_path(node, samples=n, timeout_s=2.0)
        result["hops"] = [self._round_dict(h) for h in result["hops"]]
        return result

    def analyze_throughput(self, server=None, duration_s=None):
        node = self._node(server)
        d = _float(duration_s, "duration_s", 2.0, 0.5, 5.0)
        result = diagnostics.measure_throughput(node, duration_s=d, payload_size=256)
        return self._round_dict(result)

    def test_server_connection(self, server=None):
        node = self._node(server)
        result = diagnostics.test_server_connection(node, timeout_s=2.0)
        for part in ("via_link", "direct"):
            result[part] = self._round_dict(result[part])
        return result

    def get_experiment_history(self, limit=None):
        n = _int(limit, "limit", 5, 1, 20)
        runs = list(self.runner.history) if self.runner else []
        now = time.time()
        entries = [{
            "id": r["id"],
            "scenario": r["scenario_name"],
            "target_server": r["target_server"],
            "minutes_ago": _r((now - r["started_at"]) / 60.0),
            "problem_left_active": r["problem_left_active"],
            "recovery_verified": r["recovery_verified"],
        } for r in runs[-n:]][::-1]
        return {"experiments": entries,
                "note": "this is what the user ran in the lab, newest first"}

    def apply_recovery_action(self, action=None, server=None, reason=""):
        if not action:
            raise ToolInputError("the 'action' argument is required. Allowed: " + ", ".join(ACTIONS))
        self._node(server)
        try:
            proposal = self.gate.propose(action, server, reason)
        except ValueError as exc:
            raise ToolInputError(str(exc)) from None
        return {
            "status": "awaiting_user_approval",
            "proposal_id": proposal["id"],
            "action": proposal["action"],
            "server": proposal["server"],
            "title": proposal["title"],
            "message": ("The user has NOT approved this yet and nothing has been changed. "
                        "Tell the user what you propose and why, then wait. "
                        "After approval, re-test with the measuring tools."),
        }
