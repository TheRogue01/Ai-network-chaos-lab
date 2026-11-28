"""Quick diagnosis: a rule-based network check that needs NO AI and takes seconds.

It uses the same measuring tools as the AI Network Doctor and a fixed set of written rules
(below). It is a fast fallback when the AI is slow or unavailable, and a baseline to compare
the AI against (see benchmark_ai.py).

The rules (every threshold is a plain number you can change here):

  1. A server whose process is not running                          -> "server down"      -> restart_server
  2. A server that answers directly but not through its link        -> "link down"        -> restore_link
  3. A router hop that does not answer while the server after it does -> "router hop down" -> restore_link
  4. UDP loss of at least LOSS_PCT percent through a link            -> "message drops"    -> disable_udp_drops
     (through a router: the router's loss must exceed its server link's loss by LOSS_PCT points)
  5. TCP throughput below FAST_LINK_MSGS_PER_S with ONE client: something slows the link. Then
     three clients are run at once:
       - the link's TOTAL traffic (all clients, background traffic included) grows by less than
         RATE_LIMIT_GAIN x one client's rate                          -> "rate limit" -> remove_rate_limit
         (a rate limit is a shared ceiling: more clients do not get more through)
       - otherwise the extra time is per-message delay:
           minimum round trip >= DELAY_MS             -> "added latency" -> remove_latency
           spread (max - min) >= JITTER_SPREAD_MS     -> "jitter"        -> remove_jitter
  6. A UDP link (no throughput test) with minimum round trip >= DELAY_MS or spread >= JITTER_SPREAD_MS
     -> "added latency" / "jitter".

Like the AI, it only PROPOSES fixes: nothing changes until the user approves one.
UDP loss is application-level (sequence numbers), not physical packet loss.
"""

import time

from ai.agent import _summarize
from monitoring import diagnostics

LOSS_PCT = 5.0
FAST_LINK_MSGS_PER_S = 200.0
RATE_LIMIT_GAIN = 0.8          # 3 clients add less than 0.8 x one client's rate to the link total
CONCURRENT_TEST_S = 1.2
SLOW_LINK_TIMEOUT_S = 10.0
DELAY_MS = 20.0
JITTER_SPREAD_MS = 40.0
LATENCY_SAMPLES = 6


def _link_frames(entry):
    try:
        return entry.proxy.get_status()["stats"]["frames_to_server"]
    except (AttributeError, KeyError, TypeError):
        return None


def _measure_with_link_total(entry, clients):
    """(the test clients' own messages per second, every client's messages per second through the link)"""
    before, started = _link_frames(entry), time.perf_counter()
    result = diagnostics.measure_concurrent_throughput(entry, clients=clients, duration_s=CONCURRENT_TEST_S)
    elapsed, after = time.perf_counter() - started, _link_frames(entry)
    own = result["total_msgs_per_s"]
    total = (after - before) / elapsed if before is not None and after is not None and elapsed > 0 else own
    return own, total


def _finding(problem, node, action, explanation, evidence, severity="high"):
    return {"problem": problem, "node": node.name, "node_kind": node.kind, "action": action,
            "explanation": explanation, "evidence": evidence, "severity": severity}


class QuickDiagnosis:
    def __init__(self, tools):
        self.tools = tools
        self.lab = tools.lab

    def _check(self, report, on_step, name, args):
        started = time.time()
        result = self.tools.call(name, args)
        line = f"{name}({', '.join(f'{k}={v}' for k, v in args.items())}): {_summarize(name, result)}"
        report["checks"].append({"tool": name, "input": args, "summary": line,
                                 "ok": not result.get("error"), "seconds": round(time.time() - started, 2)})
        if on_step:
            on_step(line)
        return result

    def _note(self, report, on_step, line):
        report["checks"].append({"tool": "measurement", "input": {}, "summary": line, "ok": True, "seconds": 0})
        if on_step:
            on_step(line)

    # ---------- per hop ----------

    def _diagnose_server(self, node, report, on_step):
        findings = []
        if node.status != "online":
            findings.append(_finding(
                "server down", node, "restart_server",
                f"The server process of {node.name} is not running, so nothing can reach it.",
                [f"status of {node.name}: {node.status}"]))
            return findings, None

        conn = self._check(report, on_step, "test_server_connection", {"server": node.name})
        if conn.get("error"):
            return findings, None
        via, direct = conn["via_link"]["reachable"], conn["direct"]["reachable"]
        error = (conn["via_link"].get("error") or "").lower()
        if not via and direct and node.protocol == "tcp" and not any(w in error for w in ("closed", "refused", "reset")):
            # A cut TCP link fails at once (the link closes the connection). A slow answer that only
            # timed out can be a busy link (a rate limit with many senders): give it a longer try.
            again = diagnostics.test_server_connection(node, timeout_s=SLOW_LINK_TIMEOUT_S)
            via = again["via_link"]["reachable"]
            self._note(report, on_step, f"the link of {node.name} timed out; tried again with "
                                        f"{SLOW_LINK_TIMEOUT_S:.0f} s: {'it answered' if via else 'still no answer'}")
        if not via and direct:
            findings.append(_finding(
                "link down", node, "restore_link",
                f"{node.name} answers directly but not through its link: the link is cut, the server is fine.",
                [f"reachable through the link: no; reachable directly: yes"]))
            return findings, None
        if not via and not direct:
            findings.append(_finding(
                "server not answering", node, "restart_server",
                f"{node.name} answers neither through its link nor directly.",
                ["reachable through the link: no; reachable directly: no"]))
            return findings, None

        lat = self._check(report, on_step, "measure_latency", {"server": node.name, "samples": LATENCY_SAMPLES})
        measured = {"latency": lat}
        if node.protocol == "udp":
            loss = self._check(report, on_step, "check_udp_message_loss", {"server": node.name, "count": 60})
            measured["loss"] = loss
            if (loss.get("loss_pct") or 0) >= LOSS_PCT:
                findings.append(_finding(
                    "message drops", node, "disable_udp_drops",
                    f"{loss['missing_count']} of {loss['sent']} numbered datagrams never reached {node.name} "
                    f"({loss['loss_pct']:.0f}% application-level loss).",
                    [f"loss {loss['loss_pct']:.1f}% ({loss['missing_count']}/{loss['sent']} missing)"]))
            findings += self._delay_findings_udp(node, lat)
        else:
            findings += self._delay_findings_tcp(node, node, lat, report, on_step)
        return findings, measured

    def _delay_findings_udp(self, node, lat):
        out = []
        low, high = lat.get("rtt_min_ms"), lat.get("rtt_max_ms")
        if low is None:
            return out
        if low >= DELAY_MS:
            out.append(_finding("added latency", node, "remove_latency",
                                f"Every round trip through {node.name} takes at least {low:.0f} ms "
                                "(a healthy lab link answers in a few ms).",
                                [f"round trip min {low:.0f} ms, avg {lat['rtt_avg_ms']:.0f} ms"]))
        if high - low >= JITTER_SPREAD_MS:
            out.append(_finding("jitter", node, "remove_jitter",
                                f"Round trips through {node.name} vary by {high - low:.0f} ms.",
                                [f"round trip min {low:.0f} ms, max {high:.0f} ms"], severity="medium"))
        return out

    def _delay_findings_tcp(self, node, entry, lat, report, on_step, low=None, high=None):
        """Throughput with one client, then three: tells added delay apart from a rate limit.
        `entry` is where the tests enter the path (the node itself, or a router in front of it).

        The decision uses the link's TOTAL traffic (every client, including background traffic
        the user may be running): a rate limit keeps the total at its ceiling however many
        clients send, while with added delay three more senders add about three times as much."""
        one = self._check(report, on_step, "analyze_throughput", {"server": entry.name, "duration_s": 0.8})
        rate1 = one.get("msgs_per_s") or 0.0
        if one.get("error") or rate1 >= FAST_LINK_MSGS_PER_S:
            return []
        own1, total1 = _measure_with_link_total(entry, 1)
        own3, total3 = _measure_with_link_total(entry, 3)
        gain = total3 - total1
        self._note(report, on_step,
                   f"through {entry.name}: 1 test client {own1:.1f} msg/s (link total {total1:.1f}), "
                   f"3 test clients {own3:.1f} msg/s together (link total {total3:.1f})")
        if own1 > 0 and gain < RATE_LIMIT_GAIN * own1:
            return [_finding("rate limit", node, "remove_rate_limit",
                             f"Adding two more clients did not get more through the link: its total stayed at about "
                             f"{total3:.1f} messages/s (it was {total1:.1f}). A shared ceiling like that is what a "
                             f"message-rate limit looks like.",
                             [f"1 test client: {own1:.1f} msg/s, link total {total1:.1f} msg/s",
                              f"3 test clients: {own3:.1f} msg/s, link total {total3:.1f} msg/s"])]
        ratio = own3 / own1 if own1 > 0 else 0.0
        low = lat.get("rtt_min_ms") if low is None else low
        high = lat.get("rtt_max_ms") if high is None else high
        out = []
        if low is not None and low >= DELAY_MS:
            out.append(_finding("added latency", node, "remove_latency",
                                f"Three clients get about {ratio:.1f} times as much through as one, so this is "
                                f"per-message delay, not a limit; the fastest round trip still takes {low:.0f} ms.",
                                [f"round trip min {low:.0f} ms", f"1 test client: {own1:.1f} msg/s, "
                                                                f"3 test clients: {own3:.1f} msg/s"]))
        if low is not None and high is not None and high - low >= JITTER_SPREAD_MS:
            out.append(_finding("jitter", node, "remove_jitter",
                                f"Round trips vary by {high - low:.0f} ms from one message to the next.",
                                [f"round trip min {low:.0f} ms, max {high:.0f} ms"], severity="medium"))
        return out

    def _diagnose_router(self, router, server_measured, report, on_step, upstream_slow=False):
        findings = []
        if router.status != "online":
            findings.append(_finding(
                "router stopped", router, None,
                f"The router {router.name} is not running, so the clients behind it are cut off. "
                "Start it on the Network Topology page.", [f"status of {router.name}: {router.status}"]))
            return findings
        if router.upstream.status != "online":
            return findings                     # the server finding already explains it
        trace = self._check(report, on_step, "trace_path", {"server": router.name, "samples": 4})
        if trace.get("error"):
            return findings
        hop, after = trace["hops"][0], trace["hops"][1]
        if not hop["reachable"] and after["reachable"]:
            findings.append(_finding(
                "router hop down", router, "restore_link",
                f"{router.name} does not answer, but the server link behind it does: the router hop is cut.",
                [trace["summary"]]))
            return findings
        if not hop["reachable"]:
            return findings                     # the server link is broken: reported for the server
        if router.protocol == "udp":
            loss = self._check(report, on_step, "check_udp_message_loss", {"server": router.name, "count": 60})
            base = (server_measured or {}).get("loss", {}).get("loss_pct") or 0.0
            if (loss.get("loss_pct") or 0) - base >= LOSS_PCT:
                findings.append(_finding(
                    "message drops", router, "disable_udp_drops",
                    f"Through {router.name}, {loss['loss_pct']:.0f}% of datagrams are lost, against {base:.0f}% "
                    f"through {router.upstream.name}'s link alone: the extra loss is on the router hop.",
                    [f"loss via router {loss['loss_pct']:.1f}%", f"loss via the server link {base:.1f}%"]))
        added = hop.get("added_ms") or 0.0
        # When the link behind the router is itself slow (queueing makes its round trips jump around),
        # the router is blamed only if even its fastest round trip is slower than the link's slowest.
        clearly_added = (hop["rtt_min_ms"] or 0) - (after["rtt_max_ms"] or 0)
        if upstream_slow and clearly_added < DELAY_MS:
            if added >= DELAY_MS:
                self._note(report, on_step, f"{router.name} looks slower, but the link behind it is already slow "
                                            f"and varies; the extra time is not clearly added by {router.name}")
            return findings
        if added >= DELAY_MS:
            low = (hop["rtt_min_ms"] or 0) - (after["rtt_min_ms"] or 0)
            high = (hop["rtt_max_ms"] or 0) - (after["rtt_min_ms"] or 0)
            if router.protocol == "tcp":
                findings += self._delay_findings_tcp(router, router, {}, report, on_step, low=low, high=high)
            else:
                findings += self._delay_findings_udp(router, {"rtt_min_ms": low, "rtt_max_ms": high,
                                                              "rtt_avg_ms": added})
        return findings

    # ---------- the whole network ----------

    def run(self, on_step=None):
        started = time.time()
        report = {"started_at": started, "checks": [], "findings": []}
        self._check(report, on_step, "get_network_status", {})
        measured = {}
        for server in self.lab.servers():
            found, measured[server.name] = self._diagnose_server(server, report, on_step)
            report["findings"] += found
        slow = {f["node"] for f in report["findings"]
                if f["action"] in ("remove_latency", "remove_jitter", "remove_rate_limit")}
        for router in (self.lab.routers() if hasattr(self.lab, "routers") else []):
            report["findings"] += self._diagnose_router(router, measured.get(router.upstream.name), report, on_step,
                                                        upstream_slow=router.upstream.name in slow)
        report["healthy"] = not report["findings"]
        report["duration_s"] = round(time.time() - started, 1)
        report["summary"] = ("Everything is healthy: every link answers quickly and no messages are lost."
                             if report["healthy"] else
                             "; ".join(f"{f['problem']} on {f['node']}" for f in report["findings"]))
        return report


def run_quick_diagnosis(tools, on_step=None):
    return QuickDiagnosis(tools).run(on_step)
