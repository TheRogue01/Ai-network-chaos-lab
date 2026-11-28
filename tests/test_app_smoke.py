"""Loads the real Streamlit app and checks that every page renders without an exception."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parent.parent / "app.py")
PAGES = [
    "Guided Demo",
    "Overview Dashboard",
    "Network Topology",
    "TCP/UDP Traffic",
    "Chaos Experiments",
    "AI Network Doctor",
    "Reports and History",
]


@pytest.mark.parametrize("page", PAGES)
def test_page_renders_without_exceptions(page):
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    at.sidebar.radio[0].set_value(page).run()
    assert len(at.exception) == 0, [e.value for e in at.exception]
