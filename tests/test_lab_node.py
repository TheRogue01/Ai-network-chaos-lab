"""lab_node.py runs each node as its OWN operating-system process. These tests start real
separate Python processes and check that they talk to each other over real sockets."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = str(ROOT / "lab_node.py")


def start(*args):
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    return subprocess.Popen([sys.executable, SCRIPT, *args], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def run(*args, timeout=30):
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    return subprocess.run([sys.executable, SCRIPT, *args], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=timeout)


def finish(process, timeout=20):
    out, _ = process.communicate(timeout=timeout)
    return out


def test_tcp_between_separate_processes():
    server = start("tcp-server", "--port", "23201", "--duration", "5")
    time.sleep(1.0)
    client = run("tcp-client", "--port", "23201", "--count", "4")
    out = finish(server)
    assert client.returncode == 0, client.stdout
    assert "4 of 4 echoed" in client.stdout
    assert "messages received: 4" in out


def test_udp_loss_through_a_chaos_link_in_a_third_process():
    server = start("udp-server", "--port", "23202", "--duration", "6")
    link = start("udp-proxy", "--listen", "23302", "--to", "23202", "--drop", "30", "--seed", "7",
                 "--duration", "6")
    time.sleep(1.0)
    client = run("udp-client", "--port", "23302", "--count", "100", "--timeout", "1")
    server_out, link_out = finish(server), finish(link)
    assert "sent 100" in client.stdout
    assert "application-level loss" in server_out, server_out
    received = int(server_out.split("received ")[1].split(",")[0])
    assert 40 <= received <= 90
    assert "dropped by the link" in link_out


def test_added_delay_in_a_separate_link_process():
    server = start("tcp-server", "--port", "23203", "--duration", "6")
    link = start("tcp-proxy", "--listen", "23303", "--to", "23203", "--latency", "200", "--duration", "6")
    time.sleep(1.0)
    client = run("tcp-client", "--port", "23303", "--count", "2")
    finish(server), finish(link)
    average = float(client.stdout.split("Round trip average ")[1].split(" ms")[0])
    assert average >= 180


def test_non_loopback_addresses_are_refused():
    result = run("tcp-server", "--host", "8.8.8.8", "--port", "23204")
    assert result.returncode == 2 and "loopback" in result.stdout


def test_client_reports_a_missing_server():
    result = run("tcp-client", "--port", "23299", "--count", "1", "--timeout", "1")
    assert result.returncode == 1 and "Could not connect" in result.stdout
