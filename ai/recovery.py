"""Predefined recovery actions and the approval gate.

SAFETY: the AI can only call RecoveryGate.propose(). Only approve(), which is
triggered by the human user, executes an action. The catalog is a closed list:
there is no way to run arbitrary commands or touch real network settings.
"""

import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class RecoveryAction:
    id: str
    title: str
    description: str
    applies_to: str           # "any", "tcp" or "udp"
    kinds: tuple = ("server", "router")   # which kind of node it can be applied to


ACTIONS = {a.id: a for a in (
    RecoveryAction("remove_latency", "Remove artificial latency",
                   "Sets the extra delay on the link (a server's link or a router hop) back to 0 ms.", "any"),
    RecoveryAction("remove_jitter", "Remove artificial jitter",
                   "Sets the random extra delay on the link (a server's link or a router hop) back to 0 ms.", "any"),
    RecoveryAction("disable_udp_drops", "Disable simulated UDP message drops",
                   "Sets the simulated UDP drop percentage on the link to 0.", "udp"),
    RecoveryAction("restore_link", "Restore the lab link",
                   "Reconnects a disconnected link (or router hop) and reconnects the TCP clients behind it.", "any"),
    RecoveryAction("restart_server", "Restart the simulated server",
                   "Stops and starts the lab server (and reconnects the TCP clients behind it).", "any",
                   ("server",)),
    RecoveryAction("remove_rate_limit", "Remove the rate limit",
                   "Removes the messages-per-second limit from the link.", "any"),
)}


def _reconnect_tcp_clients(lab, node):
    """Reconnect the TCP clients whose path goes through `node` (directly or via a router)."""
    behind = lab.clients_behind(node) if hasattr(lab, "clients_behind") else [
        c for c in lab.clients() if c.server_node is node]
    for client in behind:
        if client.protocol == "tcp" and client.status != "connected":
            client.start()


def execute_action(lab, action_id, node):
    """Run one predefined action on one server. Returns {changed, before, after}."""
    eng = node.engine
    cfg = eng.get_config()

    if action_id == "remove_latency":
        before = cfg["latency_ms"]
        if before != 0:
            eng.set_latency(0)
        return {"changed": before != 0, "before": {"latency_ms": before}, "after": {"latency_ms": 0}}

    if action_id == "remove_jitter":
        before = cfg["jitter_ms"]
        if before != 0:
            eng.set_jitter(0)
        return {"changed": before != 0, "before": {"jitter_ms": before}, "after": {"jitter_ms": 0}}

    if action_id == "disable_udp_drops":
        before = cfg["udp_drop_pct"]
        if before != 0:
            eng.set_udp_drop(0)
        return {"changed": before != 0, "before": {"udp_drop_pct": before}, "after": {"udp_drop_pct": 0}}

    if action_id == "remove_rate_limit":
        before = cfg["rate_limit_msgs_per_s"]
        if before is not None:
            eng.set_rate_limit(None)
        return {"changed": before is not None, "before": {"rate_limit_msgs_per_s": before},
                "after": {"rate_limit_msgs_per_s": None}}

    if action_id == "restore_link":
        before = cfg["link_up"]
        if not before:
            eng.set_link(True)
            _reconnect_tcp_clients(lab, node)
        return {"changed": not before, "before": {"link_up": before}, "after": {"link_up": True}}

    if action_id == "restart_server":
        before = node.status
        node.stop()
        if not node.start():
            raise RuntimeError(f"the server did not restart: {node.last_error}")
        _reconnect_tcp_clients(lab, node)
        return {"changed": True, "before": {"status": before}, "after": {"status": node.status}}

    raise ValueError(f"unknown recovery action '{action_id}'")


class RecoveryGate:
    MAX_PENDING = 10

    def __init__(self, lab):
        self.lab = lab
        self._lock = threading.RLock()
        self._proposals = {}
        self._counter = 0

    # ---------- what the AI may do ----------

    def propose(self, action, server, reason=""):
        """Create a proposal. Nothing is executed."""
        if action not in ACTIONS:
            raise ValueError(f"unknown recovery action '{action}'. Allowed: {', '.join(ACTIONS)}")
        try:
            node = self.lab.get_node(server)
        except KeyError:
            raise ValueError(f"unknown server or router '{server}'") from None
        spec = ACTIONS[action]
        if node.kind not in spec.kinds:
            allowed = " or ".join(f"{k}s" for k in spec.kinds)
            raise ValueError(f"'{action}' applies to {allowed} only, but '{server}' is a {node.kind}")
        if spec.applies_to not in ("any", node.protocol):
            raise ValueError(f"'{action}' applies to {spec.applies_to.upper()} links only, "
                             f"but {server} is a {node.protocol.upper()} {node.kind}")
        reason = str(reason or "")[:300]

        with self._lock:
            for p in self._proposals.values():
                if p["status"] == "awaiting_approval" and p["action"] == action and p["server"] == server:
                    return dict(p)                       # identical proposal already waiting
            if sum(1 for p in self._proposals.values() if p["status"] == "awaiting_approval") >= self.MAX_PENDING:
                raise ValueError("too many proposals are already waiting for approval")
            self._counter += 1
            proposal = {
                "id": f"rec-{self._counter}",
                "action": action,
                "server": server,
                "title": spec.title,
                "description": spec.description,
                "reason": reason,
                "status": "awaiting_approval",
                "created_at": time.time(),
                "decided_at": None,
                "decided_by": None,
                "result": None,
            }
            self._proposals[proposal["id"]] = proposal
            return dict(proposal)

    # ---------- what only the human may do ----------

    def approve(self, proposal_id, approved_by="user"):
        with self._lock:
            p = self._proposals.get(proposal_id)
            if p is None:
                raise KeyError(f"no proposal '{proposal_id}'")
            if p["status"] != "awaiting_approval":
                raise ValueError(f"proposal {proposal_id} is already {p['status']}")
            try:
                node = self.lab.get_node(p["server"])
                result = execute_action(self.lab, p["action"], node)
            except Exception as exc:
                p["status"] = "failed"
                p["result"] = {"error": str(exc)}
            else:
                p["status"] = "executed"
                p["result"] = result
            p["decided_at"] = time.time()
            p["decided_by"] = approved_by
            return dict(p)

    def reject(self, proposal_id, rejected_by="user"):
        with self._lock:
            p = self._proposals.get(proposal_id)
            if p is None:
                raise KeyError(f"no proposal '{proposal_id}'")
            if p["status"] != "awaiting_approval":
                raise ValueError(f"proposal {proposal_id} is already {p['status']}")
            p["status"] = "rejected"
            p["decided_at"] = time.time()
            p["decided_by"] = rejected_by
            return dict(p)

    # ---------- reading ----------

    def get(self, proposal_id):
        with self._lock:
            p = self._proposals.get(proposal_id)
            return dict(p) if p else None

    def pending(self):
        with self._lock:
            return [dict(p) for p in self._proposals.values() if p["status"] == "awaiting_approval"]

    def all(self):
        with self._lock:
            return [dict(p) for p in self._proposals.values()]
