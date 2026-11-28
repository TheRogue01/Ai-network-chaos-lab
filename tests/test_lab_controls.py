import time
from types import SimpleNamespace

import pytest

from network.lab import NetworkLab
from network.traffic import TrafficGenerator
from ui import status_bar, theme
from ui.lab_controls import DEMO_SCENARIOS, inject_problem, reset_lab


def wait_until(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def lab():
    lab = NetworkLab(base_port=20801)
    lab.add_server("tcp-server-1", "tcp")
    lab.add_server("udp-server-1", "udp")
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    lab.start_all()
    yield lab
    lab.shutdown()


def test_every_demo_problem_can_be_injected(lab):
    tcp, udp = lab.get_node("tcp-server-1"), lab.get_node("udp-server-1")
    assert set(DEMO_SCENARIOS) == {"udp_loss", "high_latency", "rate_limit", "link_down",
                                   "server_failure", "combined", "router_latency", "router_down"}

    assert "udp-server-1" in inject_problem(lab, "udp_loss")
    assert udp.engine.get_config()["udp_drop_pct"] == 30
    reset_lab(lab)

    inject_problem(lab, "high_latency")
    assert tcp.engine.get_config()["latency_ms"] == 500
    reset_lab(lab)

    inject_problem(lab, "rate_limit")
    assert tcp.engine.get_config()["rate_limit_msgs_per_s"] == 3
    reset_lab(lab)

    inject_problem(lab, "link_down")
    assert tcp.engine.get_config()["link_up"] is False
    reset_lab(lab)

    inject_problem(lab, "server_failure")
    assert tcp.status == "offline"
    reset_lab(lab)

    inject_problem(lab, "combined")
    cfg = udp.engine.get_config()
    assert cfg["latency_ms"] == 200 and cfg["udp_drop_pct"] == 40


def test_injection_is_validated(lab):
    with pytest.raises(ValueError):
        inject_problem(lab, "meteor_strike")
    lab.stop_node("udp-server-1")
    with pytest.raises(ValueError, match="offline"):
        inject_problem(lab, "udp_loss")
    with pytest.raises(ValueError, match="needs a TCP server"):
        inject_problem(NetworkLab(), "high_latency")


def test_reset_restores_a_healthy_lab(lab):
    tcp, udp = lab.get_node("tcp-server-1"), lab.get_node("udp-server-1")
    tcp.engine.set_latency(300)
    udp.engine.set_udp_drop(40)
    tcp.engine.set_link(False)
    lab.stop_node("udp-server-1")
    assert wait_until(lambda: lab.get_node("tcp-client-1").status == "disconnected")

    report = reset_lab(lab)
    assert tcp.engine.is_clean() and udp.engine.is_clean()
    assert tcp.status == "online" and udp.status == "online"
    assert lab.get_summary()["clients_active"] == 2
    assert set(report["chaos_cleared"]) == {"tcp-server-1", "udp-server-1"}
    assert report["servers_started"] == ["udp-server-1"]
    assert "tcp-client-1" in report["clients_started"]
    assert report["failed"] == []


def test_reset_on_a_healthy_lab_changes_nothing(lab):
    report = reset_lab(lab)
    assert report == {"chaos_cleared": [], "servers_started": [], "clients_started": [], "failed": []}


def test_reset_stops_generated_traffic(lab):
    traffic = TrafficGenerator(lab)
    traffic.start("tcp-client-1", rate_per_s=20)
    assert wait_until(lambda: traffic.is_running("tcp-client-1"))
    reset_lab(lab, traffic)
    assert traffic.is_running("tcp-client-1") is False


def test_pills_are_escaped_and_validated():
    assert "&lt;b&gt;" in theme.pill("<b>x</b>", "ok") and "<b>" not in theme.pill("<b>x</b>", "ok")
    assert "pill-neutral" in theme.pill("x", "not-a-kind")
    assert theme.pill_row([("a", "ok"), ("b", "bad")]).count("<span") == 2


def alive():
    return SimpleNamespace(_thread=SimpleNamespace(is_alive=lambda: True))


def test_status_bar_items_describe_the_lab(lab, monkeypatch):
    monkeypatch.setattr("ai.settings.ai_status", lambda: ("AI ready (local model)", "info"))
    items = dict(status_bar.build_items(lab, alive(), alive()))
    assert items["Servers 2/2 online"] == "ok"
    assert items["Clients 2/2 active"] == "ok"
    assert items["Monitoring running"] == "ok" and items["History saving"] == "ok"
    assert items["AI ready (local model)"] == "info" and items["All links healthy"] == "ok"

    lab.stop_node("udp-server-1")
    items = dict(status_bar.build_items(lab, SimpleNamespace(_thread=None), alive()))
    assert items["Servers 1/2 online"] == "warn"
    assert items["Monitoring stopped"] == "bad"


def test_status_bar_shows_and_hides_the_problem_indicator(lab):
    lab.get_node("tcp-server-1").engine.set_latency(100)
    shown = dict(status_bar.build_items(lab, alive(), alive(), show_problems=True))
    assert shown["1 link(s) degraded"] == "warn"
    hidden = [text for text, _ in status_bar.build_items(lab, alive(), alive(), show_problems=False)]
    assert not any("link" in text for text in hidden)
