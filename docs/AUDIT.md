# Code audit and fixes (final version)

This document records the full audit of the project after the 14-day build: what was checked, every problem found, how it was proven, and how it was fixed. Each fix has a regression test in `tests/test_hardening.py` (or the test named in the table), so the problem cannot come back unnoticed.

## 1. How the audit was done

1. **Reading the code** line by line, starting with the parts that carry all traffic: TCP framing, TCP server and client, UDP server and client, the chaos engine, and the link proxies. Then the virtual nodes, monitoring, AI agent, recovery, history, and dashboard.
2. **Running every test** with real pytest on Python 3.13, plus a syntax check with Python 3.11 so the code also runs on older Pythons (the project supports 3.10 and newer).
3. **Reproducing each suspected bug** with a small script before calling it a bug. A suspicion that could not be reproduced is not listed.
4. **Cross-checking requirements** against both the master prompt and the original project plan document.
5. **Searching for shortcuts:** placeholders, `TODO`, truncated code, unhandled exceptions. None were found.

Starting point: 211 of 213 automated tests passed. The 2 failures were bug 1 below.

## 2. Problems found and fixed

### High: wrong results or a crash during a demo

| # | Where | Problem | How it was proven | Fix |
|---|---|---|---|---|
| 1 | `chaos/proxy.py` (TCP link) | A connection still being set up when the link was cut was registered *after* the cut, so it survived and the client kept showing "connected". | 2 failing tests; a script showed 0 registered connections at the cut, 1 just after. | After registering a connection, the proxy re-checks the link and its own running state and closes the connection if needed. Test: `test_connection_registered_after_a_link_cut_is_closed`. |
| 2 | `network/tcp_client.py` | One client used by two threads at once (traffic generator plus the dashboard) received each other's replies. | 4 of 400 replies were wrong in a two-thread test. | A lock makes each request and reply one unit. Replies are also checked against the request's sequence number; a mismatch closes the connection. Tests: `test_one_tcp_client_shared_by_two_threads_never_mixes_replies`, `test_tcp_client_rejects_a_reply_with_the_wrong_sequence_number`. |
| 3 | `network/nodes.py` | The status check raised `ValueError` on a socket that was being closed at that moment, which could break the Topology or Overview page. | Reproduced with a closed socket. | The check never raises; a closing socket counts as disconnected. Test: `test_status_check_never_raises`. |
| 4 | `network/udp_server.py` | One datagram with sequence number 50,000,000 froze the delivery report for 2.8 s and built a 50-million-entry list (same for a huge total in an end message). | Reproduced. | Sequence numbers and totals above 1,000,000 are rejected. The missing count is computed arithmetically, and the list of missing numbers is capped at 1,000 (the count stays exact). Tests: `test_huge_sequence_numbers_and_totals_are_rejected`, `test_missing_list_is_capped_but_the_count_is_exact`. |
| 5 | `ai/agent.py`, `ai/llm_client.py` | With the free local model, 12 tool results of up to 12,000 characters exceed its 16k-token context, so Ollama silently drops the oldest part of the conversation, including the instructions. | Size arithmetic: 12 x 12,000 characters is about 36k tokens. | The model client defines how much evidence fits. Local models get results cut to 3,500 characters and a default of 10 tool calls; Claude keeps 12,000 and 12. The before/after evidence sent for the recovery explanation is sized the same way. Tests: `test_local_model_gets_smaller_results_and_fewer_tool_calls`, `test_long_results_are_shortened_to_fit`, `test_recovery_explanation_respects_the_size_limit`. |
| 6 | `ai/llm_client.py` | Qwen3 can put its hidden `<think>` reasoning into the answer text, which would appear in reports. | Known model behavior. | Reasoning blocks are removed. Test: `test_thinking_text_is_removed`. |

### Medium: resources that grow during long demos

| # | Where | Problem | Fix |
|---|---|---|---|
| 7 | `chaos/proxy.py` (UDP link) | One socket and one thread per client address were kept forever. 10 diagnostics added 13 threads, and every AI investigation adds more. | Mappings idle for 30 s are closed (their thread ends), with at most 128 at once. Tests: `test_udp_proxy_closes_idle_mappings`, `test_udp_proxy_caps_the_number_of_mappings`. |
| 8 | `network/udp_client.py` | Every round-trip time and every unanswered datagram was kept forever, and the full list was sorted on each dashboard refresh. The sequence counter was not thread-safe, so two threads could send duplicate numbers. | The last 2,000 round-trip times are kept (totals stay exact), unanswered datagrams are forgotten after 30 s, and the counter is locked. Tests: `test_udp_client_memory_is_bounded`, `test_udp_sequence_numbers_are_unique_across_threads`. |
| 9 | `network/udp_server.py` | Every session was kept forever (each probe and diagnostic creates one). | The 256 most recently used sessions are kept. Test: `test_udp_server_keeps_a_bounded_number_of_sessions`. |
| 10 | `network/tcp_server.py` | No limit on simultaneous connections; a client that never reads could block its thread forever; a connection arriving during shutdown could stay open. | At most 64 clients, a 5-second send timeout, and late connections are closed. Tests: `test_tcp_server_refuses_connections_beyond_its_limit`, `test_connection_arriving_during_stop_is_closed`. |
| 11 | `history/recorder.py` | If one record could not be saved, the whole save round stopped, silently, every 5 seconds forever. | Each item is saved on its own, failures are retried, and the latest failure is shown on the Reports page. Test: `test_one_failing_record_does_not_block_the_others`. |
| 12 | `chaos/engine.py` | The list of settings changes grew without limit. | Keeps the last 500. Test: `test_chaos_engine_history_is_bounded`. |

### Low

| # | Where | Problem | Fix |
|---|---|---|---|
| 13 | servers and proxies (Windows) | Another program could bind the same lab port. | The port is reserved exclusively on Windows (`SO_EXCLUSIVEADDRUSE`). |
| 14 | `network/udp_server.py` | An end message accepted `true` as a count. | Booleans are rejected. |

### A problem the tests caught during the fixes

While adding send timeouts to the TCP link proxy, the throughput test started failing about one run in three with "server closed the connection". In the proxy, two threads use each socket at the same time (one sends, one receives). Changing a socket's timeout switches it between blocking and non-blocking for both threads, so the receiving thread briefly saw "no data available" and treated it as a closed connection. The proxy no longer changes timeouts, and a comment in the code explains why. After the change: 0 failures in 25 repeated runs. The TCP server keeps its send timeout safely, because each of its connections is used by one thread only.

## 3. Requirement gaps found and closed

| # | Requirement (source) | Before | Now |
|---|---|---|---|
| G1 | Experiment 1: "Run a comparable TCP test and explain the difference" (project plan, section 13) | UDP only | The UDP loss experiment also sends the same number of messages over a TCP link and reports TCP delivery next to UDP loss, with the explanation. `monitoring/diagnostics.py: measure_tcp_delivery` |
| G2 | Experiment 4: "run multiple clients" under the rate limit (project plan, section 13) | One client | The rate-limit experiment also runs several clients at once (default 3) and shows that they share the limit: total, per-client rate, and round-trip time. `measure_concurrent_throughput` |
| G3 | "Send-message form" on the Traffic page (project plan, section 9) | Fixed quick test only | A form on the TCP/UDP Traffic page sends your own text 1 to 100 times from any client: TCP shows the echo and round-trip times, UDP shows sequence numbers and acknowledgements. `NetworkLab.send_message` |
| G4 | "Make TCP and UDP communication work in separate terminal processes" (project plan, section 18) | One process (threads) | `lab_node.py` runs a TCP/UDP server, client, or chaos link as its own process, so you can show real sockets between separate terminal windows. |
| G5 | Git repository and GitHub publishing (project plan, days 1 and 14) | No instructions | Step-by-step Git and GitHub instructions in `START_HERE.md`. |

Tests: `tests/test_hardening.py` (G1 to G3) and `tests/test_lab_node.py` (G4, using real separate processes).

## 4. Checked and confirmed (no change needed)

- All 8 modules, all 6 pages, the 12-step agent workflow, the 8 tools (9 with `trace_path`, added later; see `docs/IMPROVEMENTS.md`), the approval gate, the 5 scenarios, SQLite history, CSV and PDF export.
- Honest labelling: UDP loss is always called application-level; no TCP retransmission figures are claimed.
- Safety: only loopback addresses are accepted, the AI has a closed list of tools, and only the user's approval executes a predefined recovery action.
- TCP framing handles messages merged or split by TCP, oversized headers, and invalid JSON.
- No placeholders, `TODO`s or truncated code anywhere.

## 5. What could not be checked here

The dashboard needs the Streamlit package, which could not be downloaded in the environment used for the audit. Instead, every page and the main interactions were executed with a recording stand-in against a live lab (25 page runs, no exceptions). The real-Streamlit page tests (`tests/test_app_smoke.py`) run on your computer as part of `pytest`. The live AI (Ollama or Claude) also needs your computer: run `python selfcheck.py --ai` and `python demo_agent.py`.
