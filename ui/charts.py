"""Plotly chart builders for the dashboard (dark theme)."""

from datetime import datetime

import plotly.graph_objects as go

TEXT = "#e6edf7"
GRID = "#1f2a44"
PALETTE = ["#00d4aa", "#4cc9f0", "#ffb703", "#b388ff", "#ff7b9c", "#90be6d"]
HEALTH_COLORS = {
    "healthy": "#00d4aa", "online": "#00d4aa", "degraded": "#ffb703",
    "unreachable": "#ff4d6d", "offline": "#8b1e3f", "unknown": "#6b7a99",
}


def _x(df):
    """Local clock times for the x axis."""
    return [datetime.fromtimestamp(t) for t in df["t"]]


def _style(fig, ytitle=None, height=300):
    fig.update_layout(
        height=height,
        margin=dict(l=10, r=10, t=30, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=TEXT),
        legend=dict(orientation="h", y=1.18, x=0),
        hovermode="x unified",
    )
    fig.update_xaxes(gridcolor=GRID)
    fig.update_yaxes(gridcolor=GRID, title=ytitle, zeroline=False)
    return fig


def _placeholder(fig, message="No data yet"):
    fig.add_annotation(text=message, showarrow=False, font=dict(color="#8fa3c4", size=14),
                       xref="paper", yref="paper", x=0.5, y=0.5)
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)


def latency_chart(frames, markers=None, show_configured=True):
    """Round-trip time per link.

    markers: optional list of {"time", "source", "message", "kind": "injected" | "cleared"}
    (see ui.common.chaos_markers), drawn as triangles on top so cause and effect line up.
    show_configured: a dashed line with the latency configured on each link (cfg_latency_ms),
    so you can compare what was injected with what was measured.
    """
    fig = go.Figure()
    has_data = False
    t_min, t_max, y_max = None, None, 0.0
    for i, (name, df) in enumerate(frames.items()):
        if df.empty or "probe_rtt_ms" not in df:
            continue
        has_data = True
        t_min = df["t"].min() if t_min is None else min(t_min, df["t"].min())
        t_max = df["t"].max() if t_max is None else max(t_max, df["t"].max())
        rtts = [v for v in df["probe_rtt_ms"] if v is not None and v == v]
        if rtts:
            y_max = max(y_max, max(rtts))
        color = PALETTE[i % len(PALETTE)]
        fig.add_trace(go.Scatter(
            x=_x(df), y=df["probe_rtt_ms"], mode="lines+markers", name=name,
            line=dict(color=color, width=2), marker=dict(size=4), connectgaps=False))
        failed = df[df["probe_ok"] == False]          # noqa: E712 (column may hold None)
        if not failed.empty:
            fig.add_trace(go.Scatter(
                x=_x(failed), y=[0] * len(failed), mode="markers", name=f"{name} probe failed",
                marker=dict(symbol="x", size=9, color="#ff4d6d")))
        if show_configured and "cfg_latency_ms" in df and (df["cfg_latency_ms"].fillna(0) > 0).any():
            configured = df["cfg_latency_ms"].fillna(0)
            y_max = max(y_max, float(configured.max()))
            fig.add_trace(go.Scatter(
                x=_x(df), y=configured, mode="lines", name=f"{name} configured delay",
                line=dict(color=color, width=1, dash="dash", shape="hv"), opacity=0.7))
    if not has_data:
        _placeholder(fig)
        return _style(fig, "Round-trip time (ms)")
    shown = [m for m in (markers or []) if t_min - 1 <= m["time"] <= t_max + 1]
    top = (y_max or 1.0) * 1.08
    for kind, label, symbol, color in (("injected", "problem injected", "triangle-down", "#ff4d6d"),
                                       ("cleared", "problem cleared", "triangle-up", "#00d4aa")):
        group = [m for m in shown if m["kind"] == kind]
        if group:
            fig.add_trace(go.Scatter(
                x=[datetime.fromtimestamp(m["time"]) for m in group], y=[top] * len(group),
                mode="markers", name=label, marker=dict(symbol=symbol, size=12, color=color),
                text=[f"{m['source']}: {m['message']}" for m in group], hoverinfo="text+x"))
    return _style(fig, "Round-trip time (ms)")


def throughput_chart(frames):
    fig = go.Figure()
    has_data = False
    for i, (name, df) in enumerate(frames.items()):
        if df.empty or "bytes_per_s" not in df:
            continue
        has_data = True
        fig.add_trace(go.Scatter(
            x=_x(df), y=df["bytes_per_s"] / 1024.0, mode="lines", name=name,
            line=dict(color=PALETTE[i % len(PALETTE)], width=2), fill="tozeroy"))
    if not has_data:
        _placeholder(fig)
    return _style(fig, "Throughput (KB/s)")


def udp_loss_chart(frames):
    fig = go.Figure()
    has_data = False
    for i, (name, df) in enumerate(frames.items()):
        if df.empty or "udp_loss_pct" not in df or not df["udp_loss_pct"].notna().any():
            continue
        has_data = True
        fig.add_trace(go.Bar(x=_x(df), y=df["udp_loss_pct"], name=name,
                             marker_color=PALETTE[i % len(PALETTE)]))
    if not has_data:
        _placeholder(fig, "No UDP loss data yet")
    else:
        fig.update_yaxes(range=[0, 100])
    return _style(fig, "UDP drop in that second (%)")


def udp_rates_chart(frames):
    fig = go.Figure()
    has_data = False
    for i, (name, df) in enumerate(frames.items()):
        if df.empty or "offered_msgs_per_s" not in df or not df["offered_msgs_per_s"].notna().any():
            continue
        has_data = True
        color = PALETTE[i % len(PALETTE)]
        fig.add_trace(go.Scatter(x=_x(df), y=df["offered_msgs_per_s"], mode="lines",
                                 name=f"{name} offered", line=dict(color=color, width=2, dash="dot")))
        fig.add_trace(go.Scatter(x=_x(df), y=df["delivered_msgs_per_s"], mode="lines",
                                 name=f"{name} delivered", line=dict(color=color, width=2)))
    if not has_data:
        _placeholder(fig, "No UDP traffic yet")
    return _style(fig, "Datagrams per second")


def health_timeline(frames):
    fig = go.Figure()
    points = {}
    for name, df in frames.items():
        if df.empty:
            continue
        for t, health in zip(df["t"], df["health"]):
            xs, ys = points.setdefault(health, ([], []))
            xs.append(datetime.fromtimestamp(t))
            ys.append(name)
    for state, (xs, ys) in points.items():
        fig.add_trace(go.Scatter(
            x=xs, y=ys, mode="markers", name=state,
            marker=dict(symbol="square", size=11, color=HEALTH_COLORS.get(state, "#6b7a99"))))
    if not points:
        _placeholder(fig)
    _style(fig, None, height=200)
    fig.update_yaxes(type="category")
    fig.update_layout(hovermode="closest")
    return fig
