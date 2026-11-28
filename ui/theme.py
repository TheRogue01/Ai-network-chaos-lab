"""One stylesheet for the whole app, plus small HTML helpers for status pills."""

import html

import streamlit as st

PILL_KINDS = ("ok", "warn", "bad", "info", "neutral")

CSS = """
<style>
.block-container { padding-top: 1.4rem; padding-bottom: 3rem; max-width: 1500px; }
[data-testid="stSidebar"] { border-right: 1px solid #1f2a44; }
[data-testid="stMetric"] {
    background: #111a2e; border: 1px solid #1f2a44; border-radius: 10px; padding: 10px 14px;
}
[data-testid="stMetricLabel"] { color: #8fa3c4; }
h1 { font-weight: 700; letter-spacing: 0.2px; }
h2, h3 { font-weight: 600; }
button[data-baseweb="tab"] { font-weight: 600; }
footer { visibility: hidden; }

.pill {
    display: inline-block; padding: 2px 10px; margin: 0 6px 6px 0; border-radius: 999px;
    font-size: 0.78rem; font-weight: 600; border: 1px solid transparent;
}
.pill-ok      { background: rgba(0,212,170,.14);   color: #00d4aa; border-color: rgba(0,212,170,.40); }
.pill-warn    { background: rgba(255,183,3,.14);   color: #ffb703; border-color: rgba(255,183,3,.40); }
.pill-bad     { background: rgba(255,77,109,.14);  color: #ff4d6d; border-color: rgba(255,77,109,.40); }
.pill-info    { background: rgba(76,201,240,.14);  color: #4cc9f0; border-color: rgba(76,201,240,.40); }
.pill-neutral { background: rgba(143,163,196,.14); color: #8fa3c4; border-color: rgba(143,163,196,.35); }
.statusbar { padding: 4px 0 2px 0; }
</style>
"""


def inject_theme():
    st.markdown(CSS, unsafe_allow_html=True)


def pill(text, kind="neutral"):
    """A small rounded status label (the text is HTML-escaped)."""
    if kind not in PILL_KINDS:
        kind = "neutral"
    return f'<span class="pill pill-{kind}">{html.escape(str(text))}</span>'


def pill_row(items):
    """items: iterable of (text, kind)."""
    return "".join(pill(text, kind) for text, kind in items)
