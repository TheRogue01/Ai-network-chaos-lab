"""Run ONE lab node as its own process, so TCP and UDP can be shown between separate
terminal windows (separate programs talking over real sockets).

Open one terminal per node, activate the virtual environment in each, then for example:

  Terminal 1:  python lab_node.py tcp-server --port 9201
  Terminal 2:  python lab_node.py tcp-client --port 9201 --count 10 --interval 0.5

  Terminal 1:  python lab_node.py udp-server --port 9202
  Terminal 2:  python lab_node.py udp-client --port 9202 --count 100

Put a chaos link (proxy) in the middle, as a third process:

  Terminal 1:  python lab_node.py udp-server --port 9202
  Terminal 2:  python lab_node.py udp-proxy  --listen 9302 --to 9202 --drop 30 --seed 42
  Terminal 3:  python lab_node.py udp-client --port 9302 --count 100

  Terminal 1:  python lab_node.py tcp-server --port 9201
  Terminal 2:  python lab_node.py tcp-proxy  --listen 9301 --to 9201 --latency 500
  Terminal 3:  python lab_node.py tcp-client --port 9301 --count 5

Stop a server or proxy with Ctrl+C (or give it --duration SECONDS).
Only loopback addresses (127.x.x.x) are allowed, so nothing ever leaves this computer.
UDP loss is application-level: counted from sequence numbers in the lab, not physical packet loss.
These standalone nodes are separate from the dashboard; use ports the dashboard does not use
(the dashboard uses 9001, 9002, 9101 and 9102).
"""

import argparse
import sys
import time

from chaos.engine import ChaosEngine
from chaos.proxy import TCPChaosProxy, UDPChaosProxy
from network.nodes import validate_ip, validate_port
from network.tcp_client import TCPClient
from network.tcp_server import TCPServer
from network.udp_client import UDPClient
from network.udp_server import UDPServer


def say(text):
    print(text, flush=True)


def wait_until_stopped(duration, tick=None):
    """Sleep until Ctrl+C or until `duration` seconds have passed. Calls tick() once a second."""
    end = time.monotonic() + duration if duration else None
    try:
        while end is None or time.monotonic() < end:
            time.sleep(1.0)
            if tick:
                tick()
    except KeyboardInterrupt:
        say("\nStopping (Ctrl+C).")


# =====================================================================
# servers
# =====================================================================

def run_tcp_server(args):
    server = TCPServer(host=args.host, port=args.port, name="tcp-server")
    server.start()
    say(f"TCP server listening on {server.host}:{server.port}. Press Ctrl+C to stop.")
    last = {"messages": 0, "connections": -1}

    def tick():
        st = server.get_status()
        messages, connections = st["stats"]["messages_received"], st["active_connections"]
        if messages != last["messages"] or connections != last["connections"]:
            say(f"  connections now: {connections} | messages received: {messages} | "
                f"total connections so far: {st['stats']['connections_total']}")
            last.update(messages=messages, connections=connections)

    wait_until_stopped(args.duration, tick)
    server.stop()
    say("TCP server stopped.")
    return 0


def run_udp_server(args):
    server = UDPServer(host=args.host, port=args.port, name="udp-server")
    server.start()
    say(f"UDP server listening on {server.host}:{server.port}. Press Ctrl+C to stop.")
    reported = set()
    activity = {}                 # session -> (datagrams seen, time that number last changed)

    def tick():
        now = time.monotonic()
        for session in server.get_status()["sessions"]:
            sid = session["session"]
            report = server.get_session_report(sid)
            if report is None or sid in reported:
                continue
            seen, since = activity.get(sid, (None, now))
            if report["datagrams_total"] != seen:
                activity[sid] = (report["datagrams_total"], now)
                since = now
            told_total = report["expected_source"] == "client_end_message"
            quiet = now - since >= 2.0
            if not (told_total or quiet):
                continue
            reported.add(sid)
            missing = report["missing"][:20]
            more = " ..." if report["missing_count"] > len(missing) else ""
            basis = ("" if told_total else
                     " [the client's end message was lost too, so the count is based on the highest "
                     "sequence number seen; losses at the very end cannot be detected]")
            say(f"  session {sid}: expected {report['expected']}, received {report['received_unique']}, "
                f"missing {report['missing_count']} ({report['loss_pct']:.1f}% application-level loss)"
                + (f", missing numbers {missing}{more}" if missing else "") + basis)

    wait_until_stopped(args.duration, tick)
    server.stop()
    say("UDP server stopped.")
    return 0


# =====================================================================
# chaos proxies (a "link" in the middle)
# =====================================================================

def _engine(args):
    engine = ChaosEngine(seed=args.seed, name="chaos:standalone")
    if args.latency:
        engine.set_latency(args.latency)
    if args.jitter:
        engine.set_jitter(args.jitter)
    if args.drop:
        engine.set_udp_drop(args.drop)
    if args.rate:
        engine.set_rate_limit(args.rate)
    return engine


def run_proxy(args, kind):
    engine = _engine(args)
    cls = TCPChaosProxy if kind == "tcp" else UDPChaosProxy
    proxy = cls(engine, upstream_host=args.host, upstream_port=args.to,
                listen_host=args.host, listen_port=args.listen, name=f"{kind}-proxy")
    proxy.start()
    cfg = engine.get_config()
    rate = cfg["rate_limit_msgs_per_s"]
    rate_text = "none" if rate is None else f"{rate:g} msg/s"
    say(f"{kind.upper()} chaos link on {args.host}:{proxy.port} -> {args.host}:{args.to}. "
        f"Latency {cfg['latency_ms']:g} ms, jitter {cfg['jitter_ms']:g} ms, "
        f"UDP drop {cfg['udp_drop_pct']:g}%, rate limit {rate_text}. Press Ctrl+C to stop.")
    last = {"seen": -1}

    def tick():
        stats = engine.get_stats()
        px = proxy.get_status()["stats"]
        seen = px.get("datagrams_received", px.get("frames_to_server", 0))
        if seen != last["seen"]:
            if kind == "udp":
                say(f"  datagrams in: {px['datagrams_received']} | forwarded: {px['datagrams_forwarded']} | "
                    f"dropped by the link: {stats['udp_dropped_total']}")
            else:
                say(f"  messages forwarded to the server: {px['frames_to_server']} | "
                    f"replies returned: {px['frames_to_client']}")
            last["seen"] = seen

    wait_until_stopped(args.duration, tick)
    proxy.stop()
    say("Chaos link stopped.")
    return 0


# =====================================================================
# clients
# =====================================================================

def run_tcp_client(args):
    client = TCPClient(host=args.host, port=args.port, name="tcp-client", timeout=args.timeout)
    if not client.connect():
        say(f"Could not connect: {client.last_error}")
        return 1
    say(f"Connected to {args.host}:{args.port}. Sending {args.count} message(s).")
    rtts, failures = [], 0
    for i in range(1, args.count + 1):
        text = f"{args.text} #{i}"
        r = client.send_text(text)
        if r["ok"] and r["response"].get("echo") == text:
            rtts.append(r["rtt_ms"])
            say(f"  message {i}: echo received, round trip {r['rtt_ms']:.2f} ms")
        else:
            failures += 1
            say(f"  message {i}: FAILED ({r['error']})")
            if not client.connected and not client.connect():
                say(f"  cannot reconnect: {client.last_error}")
                break
        if args.interval:
            time.sleep(args.interval)
    client.close()
    if rtts:
        say(f"Done: {len(rtts)} of {args.count} echoed. Round trip average {sum(rtts) / len(rtts):.2f} ms, "
            f"min {min(rtts):.2f} ms, max {max(rtts):.2f} ms.")
    else:
        say("Done: no message was echoed.")
    return 0 if failures == 0 and rtts else 1


def run_udp_client(args):
    client = UDPClient(host=args.host, port=args.port, name="udp-client")
    say(f"Sending {args.count} numbered datagrams to {args.host}:{args.port} (session {client.session_id}).")
    summary = client.send_burst(args.count, interval_s=args.interval, ack_wait_s=args.timeout)
    client.close()
    avg = summary["rtt_avg_ms"]
    say(f"Done: sent {summary['sent']}, acknowledged {summary['acks_received']} "
        f"({summary['ack_loss_pct']:.1f}% not acknowledged: a datagram or its reply was lost). "
        + (f"Round trip average {avg:.2f} ms." if avg is not None else "No round trip measured."))
    say("The server terminal shows exactly which sequence numbers were missing.")
    return 0


# =====================================================================

def build_parser():
    parser = argparse.ArgumentParser(description="Run one AI Network Chaos Lab node as its own process.")
    sub = parser.add_subparsers(dest="role", required=True)

    def common(p):
        p.add_argument("--host", default="127.0.0.1", help="loopback address (default 127.0.0.1)")
        p.add_argument("--duration", type=float, default=0, help="stop after this many seconds (0 = until Ctrl+C)")

    for role in ("tcp-server", "udp-server"):
        p = sub.add_parser(role)
        common(p)
        p.add_argument("--port", type=int, required=True)

    for role in ("tcp-client", "udp-client"):
        p = sub.add_parser(role)
        common(p)
        p.add_argument("--port", type=int, required=True, help="server port, or a proxy port")
        p.add_argument("--count", type=int, default=10)
        p.add_argument("--interval", type=float, default=0.0, help="seconds between messages")
        p.add_argument("--timeout", type=float, default=3.0, help="seconds to wait for replies")
        p.add_argument("--text", default="hello", help="TCP message text")

    for role in ("tcp-proxy", "udp-proxy"):
        p = sub.add_parser(role)
        common(p)
        p.add_argument("--listen", type=int, required=True, help="port the clients connect to")
        p.add_argument("--to", type=int, required=True, help="port of the real server")
        p.add_argument("--latency", type=float, default=0, help="added delay in ms")
        p.add_argument("--jitter", type=float, default=0, help="random extra delay up to this many ms")
        p.add_argument("--drop", type=float, default=0, help="UDP only: simulated drop percentage")
        p.add_argument("--rate", type=float, default=0, help="message-rate limit per second (0 = none)")
        p.add_argument("--seed", type=int, default=None, help="random seed for repeatable drops")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.host = validate_ip(args.host)
        for name in ("port", "listen", "to"):
            if hasattr(args, name):
                validate_port(getattr(args, name))
        if hasattr(args, "count") and not (1 <= args.count <= 100_000):
            raise ValueError("count must be between 1 and 100000")
    except ValueError as exc:
        say(f"Error: {exc}")
        return 2
    runners = {
        "tcp-server": run_tcp_server, "udp-server": run_udp_server,
        "tcp-client": run_tcp_client, "udp-client": run_udp_client,
        "tcp-proxy": lambda a: run_proxy(a, "tcp"), "udp-proxy": lambda a: run_proxy(a, "udp"),
    }
    try:
        return runners[args.role](args)
    except OSError as exc:
        say(f"Error: {exc} (is the port already in use by another program?)")
        return 1
    except ValueError as exc:
        say(f"Error: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
