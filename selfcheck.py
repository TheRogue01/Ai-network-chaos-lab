"""Run: python selfcheck.py [--ai] [--verbose]      (stop Streamlit first so ports are free)

A preflight check before a demo or a final test. It exercises every module with REAL sockets:
TCP, UDP, the virtual lab, chaos controls, monitoring, scripted experiments, the AI tools'
safety rules, approval-based recovery with verification, and history/CSV/PDF export.
It needs no AI and no API key (add --ai to also test the live AI selected in .env).
Takes roughly 1 to 2 minutes. Prints PASS / WARN / FAIL for each step."""

import argparse
import json
import platform
import socket
import sys
import tempfile
import time
import traceback
from pathlib import Path

ctx = {}                      # objects shared between the steps
CHECKS = []


class Warn(Exception):
    """A step that is not a failure but deserves attention."""


def check(name):
    def register(fn):
        CHECKS.append((name, fn))
        return fn
    return register


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


def need(key):
    if key not in ctx:
        raise AssertionError(f"skipped: an earlier step did not produce '{key}'")
    return ctx[key]


# =====================================================================

@check("Python and libraries")
def check_environment():
    from importlib import metadata
    if sys.version_info < (3, 10):
        raise AssertionError(f"Python 3.10 or newer is required (found {platform.python_version()})")
    names = ["streamlit", "plotly", "networkx", "pandas", "anthropic", "httpx", "python-dotenv", "reportlab", "pytest"]  # (anthropic is only a library here: using Claude is optional)
    versions, missing = [], []
    for name in names:
        try:
            versions.append(f"{name} {metadata.version(name)}")
        except metadata.PackageNotFoundError:
            missing.append(name)
    if missing:
        raise AssertionError("missing packages: " + ", ".join(missing) + " (run: pip install -r requirements.txt)")
    return f"Python {platform.python_version()}; " + ", ".join(versions[:4]) + ", ..."


@check("Default lab ports are free")
def check_ports():
    import config
    busy = []
    for port, kind in ((config.TCP_SERVER_PORT, "tcp"), (config.CHAOS_PROXY_TCP_PORT, "tcp"),
                       (config.UDP_SERVER_PORT, "udp"), (config.CHAOS_PROXY_UDP_PORT, "udp")):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM if kind == "tcp" else socket.SOCK_DGRAM)
        try:
            s.bind((config.HOST, port))
        except OSError:
            busy.append(f"{port}/{kind}")
        finally:
            s.close()
    if busy:
        raise Warn("in use: " + ", ".join(busy) + ". Close any running Streamlit (Ctrl+C) before using the default lab.")
    return "ports 9001, 9002, 9101 and 9102 are free"


@check("Database can be created and written")
def check_database():
    from history.db import HistoryStore
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        store = HistoryStore(Path(folder) / "selfcheck.db")
        try:
            store.counts()
        finally:
            store.close()
    return "SQLite store opens and answers queries"


@check("TCP: framing, RTT and failure detection")
def check_tcp():
    from network.tcp_client import TCPClient
    from network.tcp_server import TCPServer
    server = TCPServer(port=0)
    server.start()
    try:
        client = TCPClient(port=server.port)
        assert client.connect(), client.last_error
        rtts = []
        for i in range(3):
            r = client.send_text(f"hello {i}")
            assert r["ok"] and r["response"]["echo"] == f"hello {i}", r
            rtts.append(r["rtt_ms"])
        big = "A" * 100_000
        assert client.send_text(big)["response"]["echo"] == big, "a 100 KB message was not framed correctly"
        server.stop()
        time.sleep(0.2)
        after = client.send_text("anyone there?")
        assert not after["ok"] and not client.connected, "the client did not notice the server stopped"
    finally:
        server.stop()
    return f"3 echoes, a 100 KB message framed correctly, average RTT {sum(rtts) / len(rtts):.2f} ms, failure detected"


@check("UDP: sequence numbers and missing-message detection")
def check_udp():
    from network.udp_client import UDPClient
    from network.udp_server import UDPServer
    server = UDPServer(port=0)
    server.start()
    client = UDPClient(port=server.port)
    try:
        for seq in range(1, 21):
            if seq % 4 != 0:
                client.send_datagram(seq)
        client.finish(total_sent=20)
        assert wait_until(lambda: (server.get_session_report(client.session_id) or {}).get("received_unique") == 15), \
            "the server did not receive the 15 datagrams that were sent"
        report = server.get_session_report(client.session_id, expected_total=20)
        assert report["missing"] == [4, 8, 12, 16, 20], report["missing"]
    finally:
        client.close()
        server.stop()
    return "5 deliberately skipped sequence numbers were detected as missing (25% application-level loss)"


@check("Virtual lab starts and carries real traffic")
def check_lab():
    from network.lab import NetworkLab
    lab = NetworkLab(seed=1, base_port=19001)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("tcp-client-2", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    ctx["lab"] = lab
    failed = [name for name, ok in lab.start_all().items() if not ok]
    assert not failed, f"could not start: {failed}"
    summary = lab.get_summary()
    assert summary["servers_online"] == 2 and summary["clients_active"] == 3, summary
    assert lab.send_test("tcp-client-1")["ok"], "TCP test traffic failed"
    udp = lab.send_test("udp-client-1", count=10)
    assert udp["acks_received"] == 10, udp
    return "2 servers and 3 clients online; TCP and UDP test traffic flows"


@check("Separate processes: lab_node.py over real sockets")
def check_separate_processes():
    import subprocess
    here = Path(__file__).resolve().parent
    env = dict(__import__("os").environ, PYTHONUNBUFFERED="1")
    server = subprocess.Popen([sys.executable, str(here / "lab_node.py"), "tcp-server", "--port", "19811",
                               "--duration", "4"], cwd=here, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
    try:
        time.sleep(1.0)
        client = subprocess.run([sys.executable, str(here / "lab_node.py"), "tcp-client", "--port", "19811",
                                 "--count", "3"], cwd=here, env=env, capture_output=True, text=True, timeout=20)
        server_out, _ = server.communicate(timeout=15)
    finally:
        if server.poll() is None:
            server.kill()
    assert "3 of 3 echoed" in client.stdout, client.stdout or client.stderr
    assert "messages received: 3" in server_out, server_out
    return "a server and a client ran as two separate programs; 3 of 3 messages echoed"


@check("Chaos controls: latency, UDP drop, link cut")
def check_chaos():
    lab = need("lab")
    tcp, udp = lab.get_node("tcp-server-1"), lab.get_node("udp-server-1")
    base = lab.send_test("tcp-client-1")["rtt_ms"]
    tcp.engine.set_latency(200)
    slow = lab.send_test("tcp-client-1")["rtt_ms"]
    tcp.engine.clear_all()
    assert slow >= 150, f"200 ms latency was not visible (measured {slow:.1f} ms)"

    udp.engine.set_udp_drop(100)
    dropped = lab.send_test("udp-client-1", count=10)
    udp.engine.clear_all()
    assert dropped["acks_received"] == 0, dropped

    tcp.engine.set_link(False)
    assert wait_until(lambda: lab.get_node("tcp-client-1").status == "disconnected"), "the cut link was not noticed"
    tcp.engine.set_link(True)
    assert lab.start_node("tcp-client-1") and lab.send_test("tcp-client-1")["ok"], "the link did not recover"
    return f"RTT {base:.1f} -> {slow:.1f} ms with 200 ms latency; 100% UDP drop delivered 0/10; link cut and restored"


@check("Monitoring: probes and health")
def check_monitoring():
    from monitoring.metrics import MetricsCollector
    lab = need("lab")
    collector = MetricsCollector(lab, interval_s=0.5, probe_interval_s=0.3, probe_timeout_s=1.0)
    ctx["collector"] = collector
    latest, healthy = {}, False
    end = time.time() + 10
    while time.time() < end:
        collector.sample_once()
        latest = collector.latest_all()
        if len(latest) == 2 and all(s["health"] == "healthy" for s in latest.values()):
            healthy = True
            break
        time.sleep(0.5)
    assert healthy, f"health after 10 s: {({k: v['health'] for k, v in latest.items()})}"
    return "both servers report healthy, measured by real probes"


@check("Scripted experiments measure, recover and verify")
def check_experiments():
    from experiments.runner import ExperimentRunner
    lab, collector = need("lab"), need("collector")
    runner = ExperimentRunner(lab, collector)
    ctx["runner"] = runner
    a = runner.run("udp_loss", {"count": 40, "drop_pct": 30}, seed=3)
    assert a["effect_observed"] and a["recovery_verified"], (a["effect_text"], a["verify_text"])
    b = runner.run("high_latency", {"latency_ms": 300, "samples": 3})
    assert b["effect_observed"] and b["recovery_verified"], (b["effect_text"], b["verify_text"])
    ctx["experiment"] = a
    return (f"UDP loss {a['problem']['udp_loss']['loss_pct']:.0f}% and 300 ms latency were measured, "
            f"removed, and verified")


@check("AI tools: measurements only, proposals change nothing")
def check_ai_tools():
    from ai.tools import NetworkDoctorTools
    lab, collector, runner = need("lab"), need("collector"), need("runner")
    tools = NetworkDoctorTools(lab, collector, runner)
    ctx["tools"] = tools
    tcp = lab.get_node("tcp-server-1")
    tcp.engine.set_latency(100)
    text = json.dumps(tools.call("get_network_status"))
    assert "link_state" not in text and "latency set to" not in text, "the status tool leaks the injected settings"
    measured = tools.call("measure_latency", {"server": "tcp-server-1", "samples": 3})
    assert measured["rtt_avg_ms"] >= 80, measured
    proposal = tools.call("apply_recovery_action", {
        "action": "remove_latency", "server": "tcp-server-1", "reason": "selfcheck"})
    assert proposal["status"] == "awaiting_user_approval", proposal
    assert tcp.engine.get_config()["latency_ms"] == 100, "a proposal changed the lab"
    ctx["proposal_id"] = proposal["proposal_id"]
    return "the Doctor's tools returned measurements without the answer key; the proposal changed nothing"


@check("Approval-based recovery with before/after verification")
def check_recovery():
    from ai.recovery_flow import RecoveryFlow
    tools, lab = need("tools"), need("lab")
    result = RecoveryFlow(tools, settle_s=0.3).approve_and_verify(need("proposal_id"))
    assert result["verdict"] == "improved", (result["verdict"], result["explanation"])
    assert lab.get_node("tcp-server-1").engine.get_config()["latency_ms"] == 0
    return result["explanation"]


@check("Multi-hop path and quick diagnosis (no AI)")
def check_multihop_and_quick():
    from ai.quick_diagnosis import run_quick_diagnosis
    from monitoring.diagnostics import trace_path
    lab, tools = need("lab"), need("tools")
    for node in lab.links():
        node.engine.clear_all()
    router = lab.add_multi_hop_demo()
    try:
        router.engine.set_latency(150)
        trace = trace_path(router, samples=2)
        assert trace["slowest_hop"].startswith(router.name), trace["summary"]
        report = run_quick_diagnosis(tools)
        found = {(f["node"], f["action"]) for f in report["findings"]}
        assert found == {(router.name, "remove_latency")}, report["summary"]
        took = report["duration_s"]
    finally:
        lab.remove_node(router.name)
    return f"the trace found the slow hop ({router.name}); the quick diagnosis named it in {took:.1f} s"


@check("History: SQLite, CSV and PDF")
def check_history():
    from history.db import HistoryStore
    from history.pdf_report import experiment_pdf
    experiment = need("experiment")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        store = HistoryStore(Path(folder) / "selfcheck.db")
        try:
            store.save_experiment(experiment)
            saved = store.get_experiment(experiment["id"])
            assert saved is not None, "the experiment was not saved"
            assert experiment["scenario_name"] in store.export_csv("experiments")
            pdf = experiment_pdf(saved)
            assert pdf.startswith(b"%PDF") and len(pdf) > 1500, "the PDF looks wrong"
        finally:
            store.close()
    return "an experiment was saved, exported to CSV, and turned into a PDF report"


@check("Live AI connection (only with --ai)")
def check_live_ai():
    if "--ai" not in sys.argv:
        raise Warn("skipped (run with --ai to test the AI selected in .env: free Ollama by default)")
    from ai import settings
    from ai.llm_client import make_client
    if not settings.ai_ready():
        raise AssertionError("the selected AI is not ready (Ollama: is it running and the model downloaded? Gemini: is GEMINI_API_KEY in .env?)")
    result = make_client().test_connection()
    assert result["ok"], result.get("error")
    return f"{settings.get_provider()} model {result['model']} answered {result['reply']!r}"


# =====================================================================

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ai", action="store_true", help="also test the live Claude connection")
    parser.add_argument("--verbose", action="store_true", help="show tracebacks for failures")
    args = parser.parse_args()

    print("AI Network Chaos Lab: preflight check\n")
    counts = {"PASS": 0, "WARN": 0, "FAIL": 0}
    try:
        for name, fn in CHECKS:
            started = time.time()
            try:
                detail, status = fn(), "PASS"
            except Warn as warning:
                detail, status = str(warning), "WARN"
            except Exception as exc:
                detail, status = f"{type(exc).__name__}: {exc}", "FAIL"
                if args.verbose:
                    detail += "\n" + traceback.format_exc()
            counts[status] += 1
            print(f"[{status}] {name} ({time.time() - started:.1f} s)\n       {detail}")
    finally:
        if "collector" in ctx:
            ctx["collector"].stop()
        if "lab" in ctx:
            ctx["lab"].shutdown()

    print(f"\n{counts['PASS']} passed, {counts['WARN']} warnings, {counts['FAIL']} failed")
    if counts["FAIL"]:
        print("SOME CHECKS FAILED: send me this output (run with --verbose for details)")
        sys.exit(1)
    print("ALL CHECKS PASSED" + (" (see the warnings above)" if counts["WARN"] else ""))


if __name__ == "__main__":
    main()
