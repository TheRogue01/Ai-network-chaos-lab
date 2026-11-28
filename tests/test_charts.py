import pandas as pd
import pytest

from ui import charts
from ui.common import (
    chaos_summary,
    events_to_df,
    fmt_ms,
    fmt_pct,
    fmt_rate,
    health_badge,
)


def make_df(protocol="tcp", n=5, health="healthy", failed_at=None):
    rows = []
    for i in range(n):
        ok = i != failed_at
        rows.append({
            "t": 1_700_000_000.0 + i,
            "protocol": protocol,
            "health": health,
            "probe_ok": ok,
            "probe_rtt_ms": (5.0 + i) if ok else None,
            "bytes_per_s": 2048.0 * (i + 1),
            "udp_loss_pct": 10.0 * i if protocol == "udp" else None,
            "offered_msgs_per_s": 20.0,
            "delivered_msgs_per_s": 15.0,
        })
    return pd.DataFrame(rows)


def test_latency_chart_has_one_trace_per_server():
    fig = charts.latency_chart({"a": make_df(), "b": make_df()})
    assert len(fig.data) == 2


def test_latency_chart_marks_failed_probes():
    fig = charts.latency_chart({"a": make_df(failed_at=2)})
    assert len(fig.data) == 2
    assert fig.data[1].name.endswith("probe failed")


def test_empty_frames_produce_placeholder_figures():
    for build in (charts.latency_chart, charts.throughput_chart, charts.udp_loss_chart,
                  charts.udp_rates_chart, charts.health_timeline):
        fig = build({})
        assert len(fig.layout.annotations) >= 1


def test_throughput_chart_converts_to_kb():
    fig = charts.throughput_chart({"a": make_df()})
    assert list(fig.data[0].y)[0] == pytest.approx(2.0)      # 2048 bytes/s = 2 KB/s


def test_udp_charts_draw_loss_and_rates():
    frames = {"u": make_df("udp")}
    assert len(charts.udp_loss_chart(frames).data) == 1
    assert len(charts.udp_rates_chart(frames).data) == 2


def test_health_timeline_groups_by_state():
    fig = charts.health_timeline({"a": make_df(health="healthy"), "b": make_df(health="degraded")})
    assert {t.name for t in fig.data} == {"healthy", "degraded"}


def test_chaos_summary():
    clean = {"latency_ms": 0, "jitter_ms": 0, "udp_drop_pct": 0,
             "rate_limit_msgs_per_s": None, "link_up": True}
    assert chaos_summary(clean) == "none"
    busy = dict(clean, latency_ms=300, udp_drop_pct=30, link_up=False)
    text = chaos_summary(busy)
    assert "latency 300 ms" in text and "UDP drop 30%" in text and "LINK DOWN" in text


def test_formatters():
    assert fmt_ms(None) == "—"
    assert fmt_ms(12.34) == "12.3 ms"
    assert fmt_rate(2048) == "2.0 KB/s"
    assert fmt_pct(None) == "—"
    assert fmt_pct(33.333) == "33.3%"
    assert health_badge("healthy") == "🟢 healthy"


def test_events_to_df():
    df = events_to_df([{"time": 1_700_000_000.0, "level": "info", "source": "x", "message": "hello"}])
    assert list(df.columns) == ["time", "level", "source", "message"]
    assert len(df) == 1 and df.iloc[0]["message"] == "hello"


# ---------- cause-and-effect markers ----------

def test_latency_chart_draws_injection_and_clear_markers():
    df = make_df()
    markers = [
        {"time": 1_700_000_001.0, "source": "a", "message": "latency set to 300 ms", "kind": "injected"},
        {"time": 1_700_000_003.0, "source": "a", "message": "all simulated problems cleared", "kind": "cleared"},
        {"time": 1_600_000_000.0, "source": "a", "message": "long ago", "kind": "injected"},   # outside
    ]
    fig = charts.latency_chart({"a": df}, markers=markers)
    names = [t.name for t in fig.data]
    assert "problem injected" in names and "problem cleared" in names
    injected = next(t for t in fig.data if t.name == "problem injected")
    assert len(injected.x) == 1 and "300 ms" in injected.text[0]
    assert injected.y[0] > max(df["probe_rtt_ms"])              # drawn above the measurements


def test_latency_chart_shows_the_configured_latency_line():
    df = make_df()
    df["cfg_latency_ms"] = [0, 0, 300, 300, 300]
    fig = charts.latency_chart({"a": df})
    configured = next(t for t in fig.data if t.name == "a configured delay")
    assert configured.y == (0, 0, 300, 300, 300) and configured.line["dash"] == "dash"
    df["cfg_latency_ms"] = 0
    assert all(t.name != "a configured delay" for t in charts.latency_chart({"a": df}).data)
    assert all(t.name != "a configured delay"
               for t in charts.latency_chart({"a": make_df()}, show_configured=True).data)


def test_chaos_markers_come_from_the_lab_engines():
    from network.lab import NetworkLab
    from ui.common import chaos_markers
    lab = NetworkLab(base_port=24901)
    lab.add_server("tcp-server-1", "tcp")
    engine = lab.get_node("tcp-server-1").engine
    engine.set_latency(300)
    engine.set_link(False)
    engine.set_link(True)
    engine.set_latency(0)
    engine.clear_all()
    kinds = [(m["message"], m["kind"]) for m in chaos_markers(lab)]
    assert kinds == [("latency set to 300 ms", "injected"), ("lab link DISCONNECTED", "injected"),
                     ("lab link restored", "cleared"), ("latency set to 0 ms", "cleared"),
                     ("all simulated problems cleared", "cleared")]
    assert chaos_markers(lab, since=10**12) == []
