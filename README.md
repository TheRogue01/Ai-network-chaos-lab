# AI Network Chaos Lab

**Simulate. Break. Diagnose. Recover.**

An interactive network simulation and diagnostic platform. It runs a small network of virtual servers and clients on your computer using **real TCP and UDP sockets**, breaks it on purpose in controlled ways, measures what happens, and lets an **AI agent** investigate the problem with real diagnostic tools, explain the likely cause, and propose a fix that **you approve** before anything changes. After the fix, the lab re-tests and compares before and after.

> Built for a Computer Networks course. Everything runs on one computer over the loopback interface (127.0.0.1). It never touches your real network.

**Author:** Ubaydullaev Abdulakhad · Computer Networks (Fall 2026), Sejong University · Assignment No. 4

## Why it is useful

When a network "feels slow" or "drops things", the hard part is not fixing it but finding **what** is wrong and **where**: added delay, an unstable link, lost messages, a rate limit, a cut link, a crashed server, or one bad hop in a longer path. Real networks are a bad place to practise that, because you cannot break them on purpose.

This lab gives you a safe network you **can** break. You inject a fault, watch it on live charts, and then diagnose it in three ways: by hand, with fixed rules (seconds, no AI), or with an AI agent that measures, reasons from evidence and proposes a fix. Every fix needs your approval and is checked by measuring before and after. That makes it useful for:

- **learning TCP and UDP** by seeing their behaviour, not just reading about it (TCP delivers everything in order; UDP needs sequence numbers to even notice loss);
- **practising network troubleshooting** on repeatable, measurable problems;
- **testing an AI agent safely**: it can only run measuring tools and propose fixes, never change the network by itself.

## How it works in 30 seconds

1. **A real network on your computer.** TCP and UDP servers and clients talk over real sockets on 127.0.0.1. Between each client and its server sits a **chaos link** (a proxy).
2. **Break it.** The chaos link can add latency or jitter, drop UDP messages, limit the message rate, or cut the connection. Servers can be stopped.
3. **See it.** A monitor sends test messages every second and draws round-trip time, throughput and UDP delivery live, with a marker at the moment each problem started.
4. **Diagnose it.** The quick diagnosis (rules) or the AI Network Doctor (an agent with nine measuring tools) works out the cause and the place.
5. **Fix it, with your approval.** You press Approve; the lab applies the fix, measures again and says whether it really improved.

## TCP and UDP: what the project demonstrates

| | TCP | UDP |
|---|---|---|
| Connection | a real connection per client (three-way handshake, visible in Wireshark) | none: every datagram stands alone |
| Message boundaries | TCP is a byte stream, so every message carries a **4-byte length prefix** (our framing protocol) | each datagram is one message |
| Lost data | never lost: TCP delivers everything, in order | the lab numbers every datagram and the server acknowledges it, so missing numbers show the loss |
| Effect of the chaos link | messages arrive late, never missing | messages arrive late **or not at all** |

The UDP-loss experiment runs the same test over TCP for comparison, and the Wireshark guide (`docs/WIRESHARK_GUIDE.md`) shows the real packets.

## Built with Agentic AI

Agentic AI was used in two ways:

- **As a development partner:** the project was designed, written, tested and debugged together with an AI coding agent (Claude), step by step over two weeks, including an audit, about 300 automated tests, and fixes for problems found while running it.
- **Inside the application:** the AI Network Doctor is itself an agent. It decides which measuring tools to call, collects evidence (every claim cites an evidence id such as E3), explains the likely cause and proposes a fix through a safe, approval-only interface.

## Highlights

- **Real communication:** TCP with length-prefixed message framing, and UDP with sequence numbers, sessions and timestamps. Not a fake interface. Send your own messages from the dashboard, or run each node as a separate program with `lab_node.py`.
- **Chaos engine:** latency, jitter, simulated UDP message drops, message-rate limiting, link disconnection, and server failure, all applied by proxies sitting on each link.
- **Live dashboard** (Streamlit and Plotly): health cards, latency and throughput charts, UDP delivery, connection tables, health timeline, event log, network topology diagram.
- **Repeatable experiments:** five scripted scenarios with a fixed random seed, a baseline, an injected problem, automatic recovery, and self-checks ("problem measurable", "recovery verified").
- **Agentic AI Network Doctor** (a free local model through Ollama by default, free online Gemini or paid Claude optional): a tool-using agent with nine safe tools. It observes, picks tools, gathers evidence (every claim cites an evidence id), explains, and proposes a fix. Thinking mode is off by default, so a local model answers several times faster, and the page shows live progress (round, tool, seconds).
- **Quick diagnosis without AI:** written rules run the same measuring tools in a few seconds (no Ollama needed) and tell a rate limit from added latency by comparing one client with three. It doubles as the baseline the AI is benchmarked against.
- **Multi-hop topology:** client → router → server link → server. A hop-by-hop trace (like traceroute) shows WHICH hop is slow or cut, and fixes target that hop.
- **Guided Demo page:** the whole project in eight one-click steps with talking points, for presenting.
- **Cause and effect on the charts:** markers where a problem was injected or cleared, and a dashed line with the configured latency.
- **AI accuracy benchmark:** `benchmark_ai.py` runs every problem N times and reports how often the rules and the AI propose exactly the right fix, and how long they take.
- **Wireshark guide:** capture the lab's real packets on loopback (handshake, 4-byte length prefix, UDP sequence numbers) with an optional dissector (`docs/WIRESHARK_GUIDE.md`).
- **Approval-based recovery:** six predefined actions, nothing runs without your approval, before and after measurements are taken by the program, and the AI explains the result.
- **History and reports:** everything is saved in SQLite. Compare experiments, export CSV, and generate PDF reports.
- **Tested:** unit and integration tests, a one-command preflight (`selfcheck.py`), and acceptance tests for the five required scenarios.

## Screenshots

Screenshots of the running system are in the `screenshots/` folder.

## Architecture

```
                         Streamlit dashboard (ui/)
  Guided Demo | Overview | Topology | Traffic | Chaos Experiments | AI Network Doctor | Reports
                                   |
   +-------------------------------+--------------------------------------+
   |                               |                                      |
 NetworkLab (network/)      MetricsCollector (monitoring/)         AI Network Doctor (ai/)
 virtual servers and        samples every link once a second,      AI model + 9 tools -> evidence ->
 clients, topology          real probes + counters                 proposals -> YOUR approval ->
   |                               |                                 re-test -> before/after verdict
   |  client -> [router] -> [chaos proxy] -> server ^                                |
   |              ^                            |                                 v
   |        ChaosEngine (chaos/)     ExperimentRunner (experiments/)     HistoryRecorder (history/)
   |        latency, jitter, drops,  five repeatable scenarios           SQLite, CSV, PDF
   |        rate limit, link up/down
   +-- real TCP and UDP sockets on 127.0.0.1
```

More detail: `docs/ARCHITECTURE.md`.

## Quick start (Windows, PowerShell)

Requirements: Python 3.10 or newer. Download or clone this repository, open a terminal in the project folder, and run:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
streamlit run app.py
```

(macOS/Linux: `source .venv/bin/activate` instead of the second line.) The dashboard opens in your browser. Start with the **Guided Demo** page.

If PowerShell refuses to activate the environment: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`. To check every module first, run `python selfcheck.py` (1 to 2 minutes; close any running dashboard first).

### No API key needed to try it

The TCP/UDP network, the live charts, the chaos experiments, the **Quick diagnosis**, the **Guided Demo** and the reports all work **without any AI and without any key**. Only the AI Network Doctor's **Investigate** button needs an AI model. Turning it on is optional and free. Choose one:

**Option A: Google Gemini (online, nothing to download, about 2 minutes)**

1. Get a free key at https://aistudio.google.com/apikey (Google account, no credit card).
2. Copy `.env.example` to a new file named `.env` and put these two lines in it:

```
CHAOS_LAB_PROVIDER=gemini
GEMINI_API_KEY=paste-your-key-here
```

3. Restart the dashboard and press **Test the connection** on the AI Network Doctor page.

The free tier limits requests per minute and per day. If you see a "free limit" message, wait a minute.

**Option B: Ollama (fully offline, runs on your own computer)**

1. Install Ollama from https://ollama.com and start it.
2. Download a model once: `ollama pull qwen3:4b` (about 2.5 GB).
3. Put these two lines in `.env`:

```
CHAOS_LAB_PROVIDER=ollama
CHAOS_LAB_OLLAMA_MODEL=qwen3:4b
```

Free models are weaker than large paid ones, so diagnoses can be less reliable. That is why every fix needs your approval and is verified by measurement. (Paid option: Claude, with `CHAOS_LAB_PROVIDER=anthropic` and `ANTHROPIC_API_KEY=...`.)

> **Never upload your `.env` file.** It holds your personal key. It is already listed in `.gitignore`, so Git skips it.

## Using the dashboard

| Page | What to do there |
|---|---|
| **Guided Demo** | Eight steps, one button each, with what to say: start, real traffic, latency, server failure, rate limit vs latency, the AI on a combined problem, multi-hop, reset. |
| **Network Topology** | **Start all** brings the lab online. **Add multi-hop demo** adds router-1 in front of tcp-server-1 (or add your own routers). Add or remove servers and clients, start and stop devices, send a quick test. |
| **TCP/UDP Traffic** | Send your own message from any client (TCP echo with round-trip time, or numbered UDP datagrams with acknowledgements). Start the traffic generator (steady real traffic). Watch the TCP connection table and the UDP delivery table (sent, received, missing). |
| **Overview Dashboard** | Live health cards, latency, throughput, UDP charts, health timeline and events. |
| **Chaos Experiments** | *Scripted experiments:* run one of five repeatable scenarios. *Manual controls:* latency, jitter, UDP drop, rate limit, disconnect the link, stop the server. |
| **AI Network Doctor** | **Run quick diagnosis** (no AI, seconds) or press **Investigate** (the AI). Read the report and evidence, then **Approve** or **Reject** each proposed fix and read the before/after verdict. |
| **Reports and History** | Browse saved experiments, investigations and recovery actions, compare runs, download CSV and PDF. |

The sidebar **Demo helper** injects a known problem with one click (the AI is not told) and resets the lab to healthy.

## The five demonstration scenarios

| # | Scenario | How to run it |
|---|---|---|
| 1 | UDP message loss: 30% simulated drops, 100 numbered messages, compare sent and received; the same 100 messages over TCP for comparison | Chaos Experiments, Scripted, "UDP message loss" |
| 2 | High latency: 500 ms artificial delay, response times change | "High latency" |
| 3 | Server failure: stop a server, ask the AI why the connection fails | Demo helper: inject "server stopped", then AI Network Doctor, Investigate |
| 4 | Rate limiting: restrict forwarding, see the effect on throughput and response time, with one client and with several clients sharing the limit | "Rate limiting" |
| 5 | AI recovery: the AI investigates a known problem, recommends a fix, waits for approval, the fix is applied, the test re-runs, results are compared | Run "Known combined problem" (leave the problem active) or inject "combined", then Investigate and approve |

## How the AI Network Doctor works

```
observe -> identify unusual behavior -> choose tools -> run them (real measurements) -> analyze
-> explain the likely cause -> propose a fix -> WAIT for your approval -> apply the approved action
-> re-run the tests -> compare before and after -> explain whether it worked
```

Its nine tools: `get_network_status`, `measure_latency`, `check_udp_message_loss`, `inspect_connections`, `analyze_throughput`, `test_server_connection`, `trace_path` (hop by hop, for routers), `get_experiment_history`, `apply_recovery_action` (which only creates a proposal).

## Safety and honesty

- **Closed tool list.** The AI cannot run shell commands, read files, or change real network settings. It can only call the nine functions above.
- **Proposals only.** The AI can never execute a recovery. Only the approval step, triggered by you, runs one of six predefined actions.
- **Evidence first.** The program refuses a recovery proposal until at least two measurements have succeeded.
- **No answer key.** The AI's tools return measurements, not the injected settings.
- **Measured verification.** After a fix, the program re-tests with the same tools and applies a documented rule for the verdict. The AI's opinion is never the proof.
- **Honest labels.** UDP loss is **application-level** (counted from sequence numbers), not physical packet loss. TCP retransmissions are **not measured** and no claims are made about them.
- **Loopback only.** Only 127.x.x.x addresses are accepted.

## Project structure

```
chaos_lab/
  app.py                  Streamlit entry point
  config.py               shared settings (ports, paths)
  selfcheck.py            preflight check of every module
  lab_node.py             run one server, client or chaos link as its own process
  benchmark_ai.py         accuracy and speed of the quick rules and the AI
  make_submission.py      builds a safe submission zip
  network/                TCP and UDP servers and clients, virtual nodes, the lab, traffic generator
  chaos/                  chaos engine and TCP/UDP chaos proxies
  monitoring/             metrics collector, probes, diagnostic measurements
  experiments/            the five scenarios and the experiment runner
  ai/                     settings, AI clients (free Ollama, free Gemini, optional Claude), tools, agent, recovery actions, recovery flow
  history/                SQLite store, recorder, PDF reports
  ui/                     dashboard pages, charts, theme, status bar
  tests/                  automated tests (unit, integration, acceptance)
  docs/                   architecture, test plan, demo script, Wireshark guide, presentation, report, troubleshooting
  wireshark/              optional Wireshark dissector for the lab's TCP framing
  data/  reports/  screenshots/
```

## Testing

```powershell
python selfcheck.py                # preflight of every module (1 to 2 minutes)
pytest -m "not slow" -q            # unit and integration tests
pytest -m slow -v                  # acceptance tests for the five required scenarios
pytest -v                          # everything
```

Requirement-to-test traceability: `docs/TEST_PLAN.md`. The final code audit, with every problem found and how it was fixed and tested: `docs/AUDIT.md`.

## Command-line demos

| Script | Shows | Needs an AI |
|---|---|---|
| `check_env.py` | Python, libraries, real loopback sockets | no |
| `lab_node.py` | One node per process, across separate terminals (see START_HERE.md, section 7b) | no |
| `demo_tcp.py`, `demo_udp.py` | TCP framing and RTT; UDP sequence numbers and loss detection | no |
| `demo_chaos.py`, `demo_lab.py` | Each chaos effect; virtual network statuses | no |
| `demo_metrics.py` | Collected metrics through chaos stages, diagnostic tools | no |
| `demo_experiments.py` | All five scenarios with before/during/after tables | no |
| `demo_ai_tools.py`, `demo_recovery_flow.py`, `demo_history.py` | The AI's tools, approval and verification, history and exports | no |
| `check_ai.py`, `demo_agent.py`, `demo_ai_recovery.py` | The real AI: connection, investigation, full recovery | yes (free with Ollama) |
| `benchmark_ai.py --no-ai` / `benchmark_ai.py --runs 3` | Diagnosis accuracy and speed, written to `reports/` (uses its own ports, the dashboard may stay open) | optional |

Stop the dashboard before running them (they use the same ports).

## Limitations

- It simulates network behavior on one computer; it does not measure a real network.
- UDP loss is application-level; no physical packet loss and no TCP retransmission counts are measured.
- Latency is added in the client-to-server direction, so round-trip time increases by about the configured value.
- The AI can be wrong or inconsistent between runs. That is why recovery needs your approval and is verified by measurement.
- Timing-based results vary with the computer and the Windows timer resolution.

## Troubleshooting

See `docs/TROUBLESHOOTING.md`.

## References

- RFC 9293, Transmission Control Protocol (TCP). RFC 768, User Datagram Protocol (UDP).
- RFC 3550, RTP: A Transport Protocol for Real-Time Applications (definition of interarrival jitter; this project uses a simpler mean absolute difference of consecutive round-trip times).
- Gemini API, OpenAI compatibility (the endpoint the lab uses): https://ai.google.dev/gemini-api/docs/openai
- Ollama documentation, thinking: https://docs.ollama.com/capabilities/thinking (the lab sends `"think": false` by default; set `CHAOS_LAB_OLLAMA_THINK=true` in `.env` to turn it back on).
- Anthropic documentation: tool use https://platform.claude.com/docs/en/build-with-claude/tool-use/overview and pricing https://platform.claude.com/docs/en/about-claude/pricing
- Built with Python, Streamlit, Plotly, NetworkX, pandas, SQLite, ReportLab and the Anthropic API.
