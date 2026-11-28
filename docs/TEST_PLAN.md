# Test plan and requirement traceability

AI Network Chaos Lab: how each requirement of the specification is verified.

## 1. How testing is organized

| Layer | What | Command | Time |
|---|---|---|---|
| 1. Unit and integration | Every module, with real sockets and a scripted fake Claude | `pytest -m "not slow" -q` | several minutes |
| 2. Self-check | Preflight of every module in one run | `python selfcheck.py` (add `--ai` for the live Claude connection) | 1 to 2 minutes |
| 3. Spec acceptance | The five required demonstration scenarios | `pytest -m slow -v` | about 5 minutes |
| 4. Manual acceptance | The checklist in section 3, done in the browser | by hand | 15 minutes |

Run everything: `pytest -v`. Show the slowest tests: `pytest --durations=10`.

## 2. Traceability: specification to implementation to verification

| Specification item | Implemented in | Verified by |
|---|---|---|
| Module 1: topology builder (devices, IPs, ports, status, start/stop) | `network/nodes.py`, `network/lab.py`, `ui/topology_page.py` | `tests/test_lab.py`, selfcheck "Virtual lab", manual 3.2 |
| Module 2: real TCP with message framing | `network/protocol.py`, `network/tcp_server.py`, `network/tcp_client.py` | `tests/test_tcp.py` (framing tests), selfcheck "TCP" |
| Module 3: real UDP, sequence numbers, loss detection | `network/udp_server.py`, `network/udp_client.py` | `tests/test_udp.py`, selfcheck "UDP" |
| Module 4: chaos engine (latency, jitter, drops, rate limit, link, server failure) | `chaos/engine.py`, `chaos/proxy.py` | `tests/test_chaos.py`, selfcheck "Chaos controls" |
| Module 5: real-time dashboard from real measurements | `monitoring/`, `ui/overview_page.py`, `ui/traffic_page.py`, `ui/charts.py` | `tests/test_monitoring.py`, `tests/test_charts.py`, `tests/test_app_smoke.py`, manual 3.3 to 3.4 |
| Module 6: agentic AI with real tools and the 12-step workflow | `ai/tools.py`, `ai/agent.py`, `ai/prompts.py` | `tests/test_ai_tools.py`, `tests/test_agent.py`, `demo_agent.py`, manual 3.6 |
| Module 7: approval-based recovery with verification | `ai/recovery.py`, `ai/recovery_flow.py` | `tests/test_recovery_flow.py`, selfcheck "Approval-based recovery", manual 3.6 |
| Module 8: SQLite history, comparison, CSV and PDF export | `history/` | `tests/test_history.py`, selfcheck "History", manual 3.7 |
| Scenario 1: UDP loss, 30%, 100 messages, plus a comparable TCP test | `experiments/scenarios.py`, `monitoring/diagnostics.py` | `tests/test_spec_acceptance.py::test_scenario_1_*`, `tests/test_hardening.py::test_experiment_1_includes_a_tcp_comparison` |
| Scenario 2: 500 ms latency | `experiments/scenarios.py` | `test_scenario_2_*` |
| Scenario 3: server failure investigated by the AI | `experiments/`, `ai/` | `test_scenario_3_*` (scripted Claude), `demo_agent.py server_failure` (real Claude) |
| Scenario 4: rate limiting, one client and several clients | `experiments/scenarios.py`, `monitoring/diagnostics.py` | `test_scenario_4_*`, `test_hardening.py::test_experiment_4_includes_several_clients` |
| Send-message form (project plan) | `network/lab.py: send_message`, `ui/traffic_page.py` | `test_hardening.py::test_send_message_*`, manual 3.3 |
| Separate processes (project plan) | `lab_node.py` | `tests/test_lab_node.py` (real separate processes), manual 3.10 |
| Robustness fixes from the final audit | see `docs/AUDIT.md` | `tests/test_hardening.py` |
| Scenario 5: AI recovery end to end | `ai/`, `history/` | `test_scenario_5_*` (scripted Claude), `demo_ai_recovery.py` (real Claude) |
| Simulator works without the AI service | the AI is optional everywhere | manual 3.8 (rename `.env`) |
| Simulated drops never labeled as physical loss | wording in UI, results and PDFs ("application-level") | `test_scenario_1_*`, manual 3.9 |
| No TCP retransmission claims | none are made | manual 3.9 (search command) |
| AI cannot run arbitrary commands or change real settings | closed tool list in `ai/tools.py` | `tests/test_ai_tools.py`, manual 3.9 (search command) |
| Recovery requires user approval | `RecoveryGate`: only `approve()` executes | `tests/test_ai_tools.py`, `tests/test_recovery_flow.py` |
| Recovery verified with new measurements | `ai/recovery_flow.py` | `tests/test_recovery_flow.py` |
| Experiments are repeatable | seeds, clean start, paused probes | `tests/test_experiments.py::test_same_seed_*` |
| Improvement 1: faster local AI (thinking off) and live progress | `ai/llm_client.py`, `ai/settings.py`, `ai/agent.py`, `ui/doctor_page.py` | `tests/test_ollama_client.py` (think field, retry without it, rounds and model time) |
| Improvement 2: quick diagnosis without AI | `ai/quick_diagnosis.py`, `ui/doctor_page.py` | `tests/test_quick_diagnosis.py` (every demo problem, jitter, healthy, approved fix), manual 3.11 |
| Improvement 3: cause-and-effect markers on charts | `ui/charts.py`, `ui/common.py: chaos_markers` | `tests/test_charts.py` (markers, configured line, marker kinds) |
| Improvement 4: Wireshark guide and dissector | `docs/WIRESHARK_GUIDE.md`, `wireshark/chaos_lab.lua` | manual 3.12 (the dissector was not run in the build environment) |
| Improvement 5: AI accuracy benchmark | `experiments/benchmark.py`, `benchmark_ai.py` | `tests/test_benchmark.py` (judging, rules run, scripted AI, reports, command line) |
| Improvement 6: multi-hop topology and hop-by-hop trace | `network/nodes.py: RouterNode`, `network/lab.py`, `monitoring/diagnostics.py: trace_path`, `ai/tools.py` | `tests/test_multihop.py` (16 tests) |
| Improvement 7: one-click Guided Demo | `ui/guided_demo_page.py`, `app.py` | `tests/test_guided_demo.py`, `tests/test_app_smoke.py`, manual 3.11 |
| Free online AI option (Google Gemini) | `ai/llm_client.py: GeminiClient`, `ai/settings.py`, `ui/doctor_page.py` | `tests/test_gemini_client.py` (conversion, thought signatures, rate limits, errors, a full investigation with a fake Google server) |

## 3. Manual acceptance checklist

Date: __________   Tester: __________

### 3.1 Start up
- [ ] `python selfcheck.py` ends with ALL CHECKS PASSED
- [ ] `streamlit run app.py` opens the dashboard in dark theme; the status bar shows monitoring running and history saving

### 3.2 Network Topology
- [ ] Start all: servers and clients turn green; links are green
- [ ] Add a server and a client; adding a non-loopback IP is refused with a clear message
- [ ] Stop a server: it turns red and its TCP clients show disconnected

### 3.3 TCP/UDP Traffic
- [ ] Send a message from a TCP client (echo and round-trip time shown) and from a UDP client (sequence numbers and acknowledgements shown)
- [ ] Traffic generator starts and the tables fill in (responses, RTT, UDP sent / received / missing)

### 3.4 Overview Dashboard
- [ ] Health cards, latency chart, throughput chart, UDP charts, health timeline and events update on their own
- [ ] Turning off Live refresh stops the updates

### 3.5 Chaos Experiments
- [ ] Scripted: UDP message loss shows "problem measurable: yes" and "recovery verified: yes"
- [ ] Same seed twice gives the same missing count
- [ ] Manual controls: latency, drop, rate limit, link disconnect, stop and start server all take effect

### 3.6 AI Network Doctor (needs an API key)
- [ ] Test the connection works
- [ ] Inject a problem with the Demo helper, then Investigate: tool calls appear live, the report cites evidence ids
- [ ] Proposals wait for approval; the lab is unchanged until you approve
- [ ] Approve: before and after measurements, a verdict, and the Doctor's explanation appear
- [ ] Reject: nothing changes

### 3.7 Reports and History
- [ ] Experiments and investigations appear; comparison works; PDF and CSV download and open
- [ ] After restarting Streamlit the history is still there

### 3.8 Failure behavior
- [ ] With no API key, the rest of the dashboard works and the Doctor page explains what to do
- [ ] Demo helper: Reset lab brings a broken lab back to healthy

### 3.9 Honesty and safety review (PowerShell, in the project folder)
- [ ] No TCP retransmission claims: `Select-String -Path .\*.py, .\*\*.py -Pattern "retransmi"` shows only comments or documentation
- [ ] No shell or dynamic code execution: `Select-String -Path .\*.py, .\*\*.py -Pattern "subprocess|os\.system|eval\(|exec\("` shows nothing in project code
- [ ] UDP loss is always described as application-level in the UI and PDFs

### 3.10 Separate processes
- [ ] Two terminals: `python lab_node.py tcp-server --port 9201` and `python lab_node.py tcp-client --port 9201 --count 5` show 5 echoes
- [ ] Three terminals with `udp-proxy --drop 30`: the server window lists the missing sequence numbers

### 3.11 Improvements
- [ ] Guided Demo: steps 1 to 8 all finish with a green check; the server-failure fix can be approved and shows "Improved"
- [ ] AI Network Doctor: **Run quick diagnosis** on a healthy lab says healthy; after injecting each Demo helper problem it names the right node and fix
- [ ] Overview: after injecting latency, a red ▼ marker and a dashed configured-latency line appear on the latency chart
- [ ] Network Topology: **Add multi-hop demo** adds router-1 and tcp-client-3; injecting "300 ms latency on router-1" is found on router-1, not on tcp-server-1
- [ ] `python benchmark_ai.py --no-ai` ends with "quick: 100% correct" (or explain any miss) and writes a .md and .csv to `reports\`
- [ ] The AI investigation shows the round number and model time while it runs

### 3.12 Wireshark (optional)
- [ ] Capture on the loopback adapter shows the SYN, SYN-ACK, ACK handshake on port 9101 and again on 9001
- [ ] Follow TCP Stream (hex) shows a 4-byte length before each JSON message
- [ ] With 30% UDP drop, fewer data datagrams appear on port 9002 than on 9102

## 4. Known limitations (state these in your report)

- Everything runs on one computer over loopback: it simulates network behavior, it does not measure a real network.
- UDP loss is application-level and counted from sequence numbers. No physical packet loss is measured. No TCP retransmission counts are measured.
- Timing-based tests can be affected by the Windows timer resolution and by how busy the computer is.
- The AI can be wrong or inconsistent. That is why recovery needs approval and is verified by measurement, not by the AI's opinion.
- The quick diagnosis uses fixed thresholds (in `ai/quick_diagnosis.py`); on a very slow or busy computer a threshold may need adjusting.
- The database is a local file; the retention of metric samples is limited to 7 days.
