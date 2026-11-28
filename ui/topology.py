"""Network diagram: NetworkX graph drawn with Plotly."""

import networkx as nx
import plotly.graph_objects as go

STATUS_COLORS = {
    "online": "#00d4aa",
    "connected": "#00d4aa",
    "offline": "#ff4d6d",
    "disconnected": "#ff4d6d",
}
LINK_STYLE = {                       # state: (color, dash)
    "healthy": ("#00d4aa", "solid"),
    "degraded": ("#ffb703", "solid"),
    "down": ("#ff4d6d", "solid"),
    "server_offline": ("#ff4d6d", "dash"),
    "router_offline": ("#ff4d6d", "dash"),
    "inactive": ("#6b7a99", "dot"),
}
TEXT = "#e6edf7"


def build_graph(topology):
    graph = nx.Graph()
    for node in topology["nodes"]:
        graph.add_node(node["name"], **node)
    for edge in topology["edges"]:
        graph.add_edge(edge["client"], edge["server"], **edge)
    return graph


def _layout(graph):
    """Clients on the left, routers (if any) in the middle, servers on the right."""
    positions = {}
    for column, kind in ((0.0, "client"), (0.5, "router"), (1.0, "server")):
        names = sorted(n for n in graph.nodes if graph.nodes[n]["kind"] == kind)
        count = len(names)
        for i, name in enumerate(names):
            y = 0.0 if count == 1 else 1.0 - 2.0 * i / (count - 1)
            positions[name] = (column, y)
    return positions


def _chaos_text(chaos):
    rate = chaos["rate_limit_msgs_per_s"]
    return (f"latency {chaos['latency_ms']:g} ms, jitter {chaos['jitter_ms']:g} ms, "
            f"UDP drop {chaos['udp_drop_pct']:g}%, "
            f"rate limit {'none' if rate is None else f'{rate:g} msg/s'}, "
            f"link {'up' if chaos['link_up'] else 'DOWN'}")


def build_topology_figure(topology):
    graph = build_graph(topology)
    fig = go.Figure()

    if graph.number_of_nodes() == 0:
        fig.add_annotation(text="No devices yet. Add a server and a client below.",
                           showarrow=False, font=dict(color=TEXT, size=16))
    else:
        pos = _layout(graph)

        # links, one trace per state so each state gets its own color and legend entry
        by_state = {}
        for u, v, data in graph.edges(data=True):
            by_state.setdefault(data["link_state"], []).append((u, v, data))
        for state, items in by_state.items():
            xs, ys = [], []
            for u, v, _ in items:
                xs += [pos[u][0], pos[v][0], None]
                ys += [pos[u][1], pos[v][1], None]
            color, dash = LINK_STYLE.get(state, ("#6b7a99", "solid"))
            fig.add_trace(go.Scatter(
                x=xs, y=ys, mode="lines", hoverinfo="skip",
                line=dict(color=color, width=3, dash=dash),
                name=f"link {state.replace('_', ' ')}",
            ))

        # invisible markers in the middle of each link, for hover details
        mx, my, mtext = [], [], []
        for u, v, d in graph.edges(data=True):
            mx.append((pos[u][0] + pos[v][0]) / 2)
            my.append((pos[u][1] + pos[v][1]) / 2)
            mtext.append(f"{u} -> {v}<br>protocol: {d['protocol'].upper()}<br>"
                         f"link: {d['link_state'].replace('_', ' ')}<br>{_chaos_text(d['chaos'])}")
        fig.add_trace(go.Scatter(
            x=mx, y=my, mode="markers", hovertext=mtext, hoverinfo="text", showlegend=False,
            marker=dict(size=14, color="rgba(0,0,0,0)"),
        ))

        # devices
        xs, ys, colors, symbols, labels, hovers = [], [], [], [], [], []
        for name in sorted(graph.nodes):
            n = graph.nodes[name]
            xs.append(pos[name][0])
            ys.append(pos[name][1])
            colors.append(STATUS_COLORS.get(n["status"], "#6b7a99"))
            symbols.append({"server": "square", "router": "diamond"}.get(n["kind"], "circle"))
            where = f"{n['ip']}:{n['port']}" if n["kind"] in ("server", "router") else n["ip"]
            labels.append(f"<b>{name}</b><br>{where}")
            hover = (f"{name}<br>{n['kind']} ({n['protocol'].upper()})<br>"
                     f"status: {n['status']}<br>{n['detail']}")
            if n["last_error"]:
                hover += f"<br>last error: {n['last_error']}"
            hovers.append(hover)
        fig.add_trace(go.Scatter(
            x=xs, y=ys, mode="markers+text", text=labels, textposition="bottom center",
            textfont=dict(color=TEXT, size=11), hovertext=hovers, hoverinfo="text",
            showlegend=False,
            marker=dict(size=34, color=colors, symbol=symbols, line=dict(width=2, color=TEXT)),
        ))

        fig.add_annotation(x=0, y=1.45, text="CLIENTS", showarrow=False, font=dict(color="#8fa3c4", size=12))
        fig.add_annotation(x=1, y=1.45, text="SERVERS", showarrow=False, font=dict(color="#8fa3c4", size=12))
        if any(graph.nodes[n]["kind"] == "router" for n in graph.nodes):
            fig.add_annotation(x=0.5, y=1.45, text="ROUTERS", showarrow=False,
                               font=dict(color="#8fa3c4", size=12))

    fig.update_layout(
        height=480,
        margin=dict(l=10, r=10, t=10, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=TEXT),
        xaxis=dict(visible=False, range=[-0.4, 1.4]),
        yaxis=dict(visible=False, range=[-1.6, 1.6]),
        legend=dict(orientation="h", y=-0.02, font=dict(color=TEXT)),
    )
    return fig
