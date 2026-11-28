"""Shared settings for AI Network Chaos Lab.
Everything runs locally on loopback (127.0.0.1) so experiments
can never touch your real network."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
REPORTS_DIR = BASE_DIR / "reports"
DB_PATH = DATA_DIR / "chaos_lab.db"

HOST = "127.0.0.1"

# Default lab ports (each virtual node gets its own port)
TCP_SERVER_PORT = 9001
UDP_SERVER_PORT = 9002
CHAOS_PROXY_TCP_PORT = 9101
CHAOS_PROXY_UDP_PORT = 9102

APP_NAME = "AI Network Chaos Lab"
APP_TAGLINE = "Simulate. Break. Diagnose. Recover."

DATA_DIR.mkdir(exist_ok=True)
REPORTS_DIR.mkdir(exist_ok=True)
