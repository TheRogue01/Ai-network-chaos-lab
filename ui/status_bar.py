"""The live status line at the top of every page."""

import streamlit as st

from ai import settings
from ui.theme import pill_row


def _alive(obj):
    thread = getattr(obj, "_thread", None)
    return bool(thread and thread.is_alive())


def _scale_kind(active, total):
    if total == 0:
        return "neutral"
    if active == total:
        return "ok"
    return "warn" if active else "bad"


def build_items(lab, collector, history, show_problems=True):
    """The pills as (text, kind) pairs. Pure function, so it is easy to test."""
    summary = lab.get_summary()
    items = [
        (f"Servers {summary['servers_online']}/{summary['servers_total']} online",
         _scale_kind(summary["servers_online"], summary["servers_total"])),
        (f"Clients {summary['clients_active']}/{summary['clients_total']} active",
         _scale_kind(summary["clients_active"], summary["clients_total"])),
    ]
    if summary.get("routers_total"):
        items.append((f"Routers {summary['routers_online']}/{summary['routers_total']} online",
                      _scale_kind(summary["routers_online"], summary["routers_total"])))
    items += [
        ("Monitoring running" if _alive(collector) else "Monitoring stopped",
         "ok" if _alive(collector) else "bad"),
        ("History saving" if _alive(history) else "History not running",
         "ok" if _alive(history) else "warn"),
        settings.ai_status(),
    ]
    if show_problems:
        links = lab.links() if hasattr(lab, "links") else lab.servers()
        states = [n.link_state for n in links if n.status == "online"]
        down = sum(1 for s in states if s == "down")
        degraded = sum(1 for s in states if s == "degraded")
        if down:
            items.append((f"{down} link(s) down", "bad"))
        if degraded:
            items.append((f"{degraded} link(s) degraded", "warn"))
        if states and not down and not degraded:
            items.append(("All links healthy", "ok"))
    return items


def render(lab, collector, history, show_problems=True):
    st.markdown(f'<div class="statusbar">{pill_row(build_items(lab, collector, history, show_problems))}</div>',
                unsafe_allow_html=True)
