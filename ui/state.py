"""Shared objects for the whole Streamlit process (created once, reused by every page)."""

import atexit

import streamlit as st

import config
from ai.recovery import RecoveryGate
from ai.recovery_flow import RecoveryFlow
from ai.tools import NetworkDoctorTools
from experiments.runner import ExperimentRunner
from history.db import HistoryStore
from history.recorder import HistoryRecorder
from monitoring.metrics import MetricsCollector
from network.lab import build_default_lab
from network.traffic import TrafficGenerator


@st.cache_resource
def get_lab():
    return build_default_lab()


@st.cache_resource
def get_collector():
    collector = MetricsCollector(get_lab(), interval_s=1.0, probe_interval_s=1.0)
    collector.start()
    return collector


@st.cache_resource
def get_traffic():
    return TrafficGenerator(get_lab())


@st.cache_resource
def get_runner():
    return ExperimentRunner(get_lab(), get_collector())


@st.cache_resource
def get_gate():
    return RecoveryGate(get_lab())


@st.cache_resource
def get_doctor_tools():
    return NetworkDoctorTools(get_lab(), get_collector(), get_runner(), get_gate())


@st.cache_resource
def get_recovery_flow():
    return RecoveryFlow(get_doctor_tools())


@st.cache_resource
def get_history():
    """The history recorder (its .store is the SQLite database). Starts saving immediately."""
    store = HistoryStore(config.DB_PATH)
    recorder = HistoryRecorder(store, get_collector(), get_runner(), get_recovery_flow(), get_gate())
    recorder.start()
    atexit.register(recorder.stop)
    return recorder
