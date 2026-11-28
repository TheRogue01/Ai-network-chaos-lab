"""Helpers shared by the dashboard pages."""

import math
from datetime import datetime

import pandas as pd
import streamlit as st

REFRESH_OPTIONS = (1, 2, 5)                      # seconds
WINDOWS = {"1 minute": 1, "5 minutes": 5, "15 minutes": 15}
HEALTH_EMOJI = {
    "healthy": "🟢", "online": "🟢", "degraded": "🟡",
    "unreachable": "🔴", "offline": "🔴", "unknown": "⚪",
}


# ---------- flash messages (shown once after a button press) ----------

def flash(kind, text):
    st.session_state["_flash"] = (kind, text)


def show_flash():
    item = st.session_state.pop("_flash", None)
    if item:
        getattr(st, item[0])(item[1])


# ---------- live refresh ----------

def make_live_runners(body):
    """One st.fragment wrapper per refresh interval (fragments must be created once)."""
    return {seconds: st.fragment(body, run_every=seconds) for seconds in REFRESH_OPTIONS}


# ---------- formatting ----------

def _missing(value):
    return value is None or (isinstance(value, float) and math.isnan(value))


def fmt_ms(value):
    return "—" if _missing(value) else f"{value:.1f} ms"


def fmt_rate(bytes_per_s):
    return "—" if _missing(bytes_per_s) else f"{bytes_per_s / 1024:.1f} KB/s"


def fmt_pct(value):
    return "—" if _missing(value) else f"{value:.1f}%"


def health_badge(health):
    return f"{HEALTH_EMOJI.get(health, '⚪')} {health}"


def chaos_summary(cfg):
    """Human-readable list of the simulated problems in a chaos config."""
    parts = []
    if cfg["latency_ms"] > 0:
        parts.append(f"latency {cfg['latency_ms']:g} ms")
    if cfg["jitter_ms"] > 0:
        parts.append(f"jitter up to {cfg['jitter_ms']:g} ms")
    if cfg["udp_drop_pct"] > 0:
        parts.append(f"UDP drop {cfg['udp_drop_pct']:g}%")
    if cfg["rate_limit_msgs_per_s"] is not None:
        parts.append(f"rate limit {cfg['rate_limit_msgs_per_s']:g} msg/s")
    if not cfg["link_up"]:
        parts.append("LINK DOWN")
    return ", ".join(parts) if parts else "none"


def chaos_summary_from_sample(sample):
    cfg = {k[4:]: v for k, v in sample.items() if k.startswith("cfg_")}
    return chaos_summary(cfg)


# ---------- data helpers ----------

def frames_for(collector, window_min, protocol=None):
    """DataFrames of recent samples, one per server (optionally only tcp or udp servers)."""
    limit = int(window_min * 60)
    frames = {}
    for name in collector.store.servers():
        df = collector.store.to_dataframe(name, limit=limit)
        if protocol and (df.empty or df["protocol"].iloc[0] != protocol):
            continue
        frames[name] = df
    return frames


def events_to_df(events):
    rows = [
        {
            "time": datetime.fromtimestamp(e["time"]).strftime("%H:%M:%S"),
            "level": e["level"],
            "source": e["source"],
            "message": e["message"],
        }
        for e in events
    ]
    return pd.DataFrame(rows, columns=["time", "level", "source", "message"])


_CLEARED_WORDS = ("cleared", "removed", "restored", "set to 0 ms", "set to 0%", "started")


def chaos_markers(lab, since=None):
    """Every change made to a link's chaos settings (and every server stop/start), as chart markers.
    kind is "cleared" for changes that remove a problem, otherwise "injected"."""
    out = []
    for node in (lab.links() if hasattr(lab, "links") else lab.servers()):
        for e in list(node.engine.events):
            if since is not None and e["time"] < since:
                continue
            msg = e["message"]
            kind = "cleared" if any(w in msg for w in _CLEARED_WORDS) else "injected"
            out.append({"time": e["time"], "source": node.name, "message": msg, "kind": kind})
    return sorted(out, key=lambda m: m["time"])
