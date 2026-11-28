# Architecture

## 1. The big picture

```
 UI layer        ui/ (Streamlit pages, charts, theme)
                   |
 Application     network/lab.py        virtual servers and clients (the "topology")
                 monitoring/           measure: collector, probes, diagnostics
                 experiments/          scripted, repeatable scenarios
                 ai/                   AI Network Doctor: tools, agent, recovery gate and flow
                 history/              SQLite, recorder, PDF
                   |
 Network layer   chaos/proxy.py        a "link" in front of every server (applies the problems)
                 chaos/engine.py       the problem settings and per-message decisions
                 network/              real TCP and UDP servers and clients
                   |
                 real sockets on 127.0.0.1
```

## 2. How a message travels

```
client --> chaos proxy --> server
              |
              asks the ChaosEngine for every message:
                link up?  -> if not, cut the TCP connection / drop the datagram
                rate limit? -> TCP waits in line (shaping), UDP excess is dropped (policing)
                drop?     -> UDP only: discard with the configured probability (seeded random)
                delay?    -> wait latency + random jitter before forwarding
```

- **TCP** messages are framed: a 4-byte length header, then a JSON payload. TCP is a byte stream, so the receiver reads exactly the announced number of bytes.
- **UDP** datagrams carry a session id, a sequence number and a timestamp. The server finds missing numbers. An `end` message (sent three times, because it can be lost too) tells the server how many were sent.
- Replies (TCP responses, UDP acks) travel back unchanged. Delay is added in the client-to-server direction, so round-trip time rises by about the configured latency.

## 3. Measuring

- **Probes:** every second a small real message is sent through each link. The reply time is the latency measurement; a missing reply is a failed probe.
- **Counters:** byte and message counters of proxies and servers, differenced between samples, give throughput and message rates. UDP "drop in that second" comes from the proxy's own counters.
- **Health** is a plain rule: offline, unreachable (latest probe failed), degraded (recent failures or slow), healthy.
- **Diagnostics** (latency test, UDP loss test, throughput test, direct-versus-through-link connection test) use temporary clients, so they never disturb the lab's own clients. They are also the AI's tools.

## 4. Experiments

Each run: clean link and fixed seed, baseline measurement, injected problem, measurement, check "did the problem show up?", recovery, measurement, check "did the numbers come back?". Monitoring probes are paused during a run so they do not use up random numbers or rate-limit tokens, which is what makes the same seed give the same simulated drops.

## 5. The AI Network Doctor

```
Claude  --asks for tool calls-->  agent loop  --runs-->  NetworkDoctorTools (validated, never raises)
   ^                                  |                         |
   +-------- results with ids --------+                         +-- measuring tools: real traffic through lab links
                                                                +-- apply_recovery_action: creates a PROPOSAL only
```

- The agent adds an evidence id (E1, E2, ...) to every tool result; the system prompt requires citing them.
- Limits: tool-call budget, input-token budget, hard iteration cap.
- Evidence-first rule enforced in code: no proposal before two successful measurements.
- Tool results hide the injected settings (no answer key).
- **Approval gate:** `RecoveryGate.propose()` is all the AI can reach. `approve()` (the only code that executes a recovery action) is called by the user's button.
- **Recovery flow:** approve, measure before, apply the predefined action, measure after, apply a documented rule for the verdict, then ask the AI to explain using the new evidence.

## 6. Threads (what runs at the same time)

| Thread(s) | Purpose |
|---|---|
| Streamlit script thread | draws the pages; fragments re-run every 1 to 5 seconds |
| TCP server accept thread and one thread per client | serve connections |
| UDP server receive thread | receive datagrams |
| Proxy threads (accept, relay per connection, UDP loop, delay scheduler) | forward traffic with the chaos applied |
| Metrics collector thread and one probe thread per server | sample every second |
| Traffic generator thread per client | steady traffic (optional) |
| History recorder thread | saves new data to SQLite every few seconds |

Shared state is protected by locks; counters are read as snapshots.

## 7. Key design decisions

| Decision | Why |
|---|---|
| Chaos applied by a proxy on each link instead of operating-system tools | Safe and portable: it can only affect lab traffic, and it needs no administrator rights. Cost: it simulates problems at the application level. |
| Everything on loopback, only 127.x.x.x allowed | Experiments can never reach the real network. |
| Length-prefixed framing for TCP | TCP has no message boundaries. |
| UDP loss counted from sequence numbers and labeled application-level | It is exactly what is measured; no claim about physical loss. |
| Rate limit: TCP queues (shaping), UDP drops excess (policing) | Mirrors how the two behave under traffic shaping and policing. |
| Verdicts from written rules, not from the AI | The proof of recovery must be measured and explainable. |
| Proposals separate from approval | The AI can never act alone. |
| SQLite and a recorder thread | One file, no server, and saving can never break the lab. |

## 8. Possible extensions

- Per-client chaos instead of per-server links; more topologies (several hops).
- A real packet capture view (for example with Wireshark) to compare simulated and real traffic.
- More recovery actions, scheduled experiments, and exportable dashboards.
- Evaluating several models on the same scenarios and comparing diagnosis quality and cost.
