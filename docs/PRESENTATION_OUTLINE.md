# Presentation outline

About 14 slides for 10 to 15 minutes. Put your own numbers and screenshots on the slides. Never invent numbers.

| # | Slide | Content | Speaker notes | Visual |
|---|---|---|---|---|
| 1 | Title | AI Network Chaos Lab: Simulate. Break. Diagnose. Recover. Your name, course, date. | One sentence: "A network lab that breaks itself on purpose and an AI that investigates." | Logo or screenshot 2 |
| 2 | Motivation | Network problems are hard to reproduce and diagnose. Engineers need safe practice and evidence. | Why a lab with real sockets and controlled failures is useful. | Simple icon row |
| 3 | Objectives | Real TCP and UDP, chaos engine, live monitoring, repeatable experiments, AI doctor, approval-based recovery, history. | The eight modules from the specification. | Module list |
| 4 | Architecture | Clients, chaos proxies, servers, engine, collector, AI, history. | Walk the message path: client, proxy, server. Everything on loopback. | Diagram from the README |
| 5 | Networking concepts shown | TCP framing, UDP sequence numbers, latency, jitter, shaping versus policing, link versus server failure. | Tie each concept to a feature. | Screenshots 3 and 4 |
| 6 | Chaos engine | Six problems, seeded randomness, per-link control, safety: loopback only. | Explain application-level simulation honestly. | Screenshot 6 |
| 7 | Monitoring | Probes plus counters, health rule, live charts. | "All metrics are measured, none generated." | Screenshot 2 |
| 8 | Repeatable experiments | Baseline, problem, recovery, self-checks, same seed gives same result. | Show the "problem measurable" and "recovery verified" idea. | Screenshots 4 and 5 |
| 9 | The AI agent | The workflow, nine tools, evidence ids, limits. | Observe, choose tools, collect evidence, explain, propose, wait. | Workflow diagram or screenshot 7 |
| 10 | Safety by design | Closed tool list, proposals only, approval gate, no answer key, evidence-first rule, loopback only. | "The AI can never act alone." | Screenshot 10 |
| 11 | Recovery and verification | Approve, measure before, apply, measure after, rule-based verdict, AI explanation. | Verdict from a rule, not the AI. | Screenshot 11 |
| 12 | Results | Table of the five scenarios with your measured baseline, with problem, after recovery. | Read two rows; highlight the surprising one. | Fill from your own runs |
| 13 | Testing | Four layers: unit and integration, self-check, acceptance tests, manual checklist. | Show the passing summary. | Screenshots 15 and 16 |
| 14 | Limits and future work | One computer, simulated, application-level loss, no retransmissions, AI variability. Future: multi-hop topologies, packet capture, model comparison. | Honest limits build trust. | Text |
| 15 | Demo (live) and questions | Switch to the dashboard (see `docs/DEMO_SCRIPT.md`). | Keep slide 15 as a fallback if the demo fails. | Screenshots as backup |

## Results table for slide 12 (fill from your own runs)

| Scenario | Metric | Baseline | With problem | After recovery |
|---|---|---|---|---|
| 1. UDP message loss (30%, 100 messages) | Message loss % | | | |
| 2. High latency (500 ms) | Average RTT (ms) | | | |
| 3. Server failure | Successful pings | | | |
| 4. Rate limiting (5 messages/s) | Messages per second | | | |
| 5. Combined problem, AI recovery | Average RTT (ms) and message loss % | | | |

## Timing guide

- 10 minutes: slides 1, 4, 5, 8, 9, 10, 12, 14 (about 4 minutes), then a 5-minute live demo.
- 15 minutes: all slides (about 8 minutes), then the 12-minute demo cut to 7 minutes.
