# Screenshot shot list

Put the files in the `screenshots` folder using exactly these names, so your report and slides are easy to assemble.

## Before you start

- Window: browser maximized, zoom 90% (Ctrl and minus once), dark theme (already the default).
- **Never capture your API key.** The Doctor page shows only a masked key, but check before sharing.
- Windows shortcut for a region screenshot: **Win + Shift + S**. For a full-page capture in Edge: **Ctrl + Shift + S**, then "Capture full page".
- Wait for charts to fill in: about 1 to 2 minutes after starting traffic.
- Sidebar, **Demo helper**: `Start all devices`, `Inject` and `Reset lab` make most setups one click. `Reset lab` between shots.

## The list

| # | File name | Page | Setup | What must be visible |
|---|---|---|---|---|
| 1 | `01_topology_healthy.png` | Network Topology | Demo helper: Start all devices | All nodes green, all links green, device table |
| 2 | `02_overview_healthy.png` | Overview | TCP/UDP Traffic page: Start all at 10 messages/s, wait 2 minutes | Healthy cards, filled charts, status bar |
| 3 | `03_traffic_tables.png` | TCP/UDP Traffic | Same as above | TCP connection table, UDP delivery table |
| 4 | `04_scenario1_udp_loss.png` | Chaos Experiments, Scripted | Run "UDP message loss" (defaults) | Baseline vs with problem vs after recovery, "recovery verified" |
| 5 | `05_scenario2_high_latency.png` | Chaos Experiments, Scripted | Run "High latency" (500 ms) | RTT before, during, after; bar chart |
| 6 | `06_overview_latency_live.png` | Overview | Traffic running, Demo helper: Inject "500 ms added latency", wait 20 seconds | RTT jump on the latency chart, card shows the simulated problem |
| 7 | `07_scenario3_server_failure.png` | AI Network Doctor | Demo helper: Inject "server stopped", then Investigate | Live tool log, report with evidence ids, status "offline" |
| 8 | `08_scenario4_rate_limit.png` | Chaos Experiments, Scripted | Run "Rate limiting" | Throughput before and during, RTT rise |
| 9 | `09_doctor_evidence.png` | AI Network Doctor | After an investigation, open "Evidence behind the reports" | Evidence table with ids and raw results |
| 10 | `10_proposals_waiting.png` | AI Network Doctor | Before pressing Approve | Proposal with reason, Approve and Reject buttons, workflow checklist |
| 11 | `11_recovery_verified.png` | AI Network Doctor | After Approve | Verdict, before/after table, evidence ids, the Doctor's explanation |
| 12 | `12_overview_recovered.png` | Overview | After the fix | Cards healthy again, "All links healthy" |
| 13 | `13_reports_history.png` | Reports and History | After several runs | Experiment list, comparison chart |
| 14 | `14_pdf_report.png` | (PDF viewer) | Download an experiment PDF | Summary, before/during/after table, timeline |
| 15 | `15_tests_passing.png` | Terminal | `pytest -q` | The final summary line (all passed) |
| 16 | `16_selfcheck.png` | Terminal | `python selfcheck.py` | All PASS lines and "ALL CHECKS PASSED" |

## Tips for good evidence

- Show the status bar in at least one shot of each page: it proves the monitoring and history are live.
- In shots 7 to 11, keep the same investigation on screen so the story reads in order.
- If a result looks odd (for example "problem measurable: NO"), do not fake it: run the experiment again and capture the real result.
- Write one sentence under each screenshot in your report: what was done, what it shows, what it proves.
