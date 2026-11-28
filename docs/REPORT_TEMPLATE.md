# Report template

Fill every section with your own words and your own measured numbers. The prompts under each heading say what to cover.

## Title page

**AI Network Chaos Lab: Simulate. Break. Diagnose. Recover.**

Student: Ubaydullaev Abdulakhad
Student ID: 25014134
Course: Computer Networks, Sejong University
Instructor: [instructor name]
Date: [date]

## Abstract (150 to 200 words)

What the system does, how it is built, what you measured, and what you learned. Mention the real TCP and UDP sockets, the chaos engine, the AI agent with approval-based recovery, and the honest limits.

## 1. Introduction

- The problem: why network failures are hard to reproduce and diagnose.
- Objectives (the eight modules).
- What is in scope and what is not (loopback simulation only).

## 2. Background

Short explanations in your own words, with references:

- TCP as a byte stream and why message framing is needed (RFC 9293).
- UDP: no connection, no delivery guarantee (RFC 768). Sequence numbers to detect loss.
- Latency, jitter, throughput, packet loss. (Jitter definition: RFC 3550. Say how yours differs.)
- Traffic shaping versus policing.
- What an AI agent is: a loop in which a language model chooses tools and uses their results.

## 3. System design

- Architecture diagram (from the README) and a paragraph per layer.
- The message path: client, chaos proxy, server.
- Why the chaos is applied by proxies, and what that means for realism.

## 4. Implementation

For each module, 1 or 2 paragraphs and, where helpful, a short code excerpt (not whole files):

- TCP framing (`network/protocol.py`).
- UDP sessions, sequence numbers, missing-message detection.
- Chaos engine and proxies (latency, jitter, drops, token-bucket rate limit, link control).
- Monitoring: probes, counters, health rule.
- Experiment runner: seeds, baseline, problem, recovery, self-checks.
- Dashboard.
- History and reports.

## 5. The AI Network Doctor

- The 12-step workflow and who does each step.
- The nine tools, and why each tool is safe.
- The quick (rule-based) diagnosis, and the benchmark comparing it with the AI (`benchmark_ai.py`).
- Safety design: closed tool list, proposals only, approval gate, evidence-first rule, hidden injected settings, token and tool-call limits.
- Recovery verification: before and after measurements and the written verdict rules.
- Cost: how it is tracked and what you observed (use your real token and cost figures).

## 6. Experiments and results

For each of the five scenarios: what was done, the parameters, the results table, a screenshot, and your interpretation.

| Scenario | Metric | Baseline | With problem | After recovery | Interpretation |
|---|---|---|---|---|---|
| 1. UDP message loss | Message loss % | | | | |
| 1. TCP comparison | TCP messages delivered (same count) | | | | |
| 2. High latency | Average RTT (ms) | | | | |
| 3. Server failure | Successful pings; reachable via link / directly | | | | |
| 4. Rate limiting | Messages per second; average RTT | | | | |
| 4. Several clients | Messages per second each; average RTT | | | | |
| 5. AI recovery | RTT and message loss before and after | | | | |

Also report:

- Repeatability: two runs with the same seed and what happened.
- AI behavior: which problems it diagnosed correctly, where it was wrong or inconsistent, how many tool calls and what it cost.

## 7. Testing

- The four layers and the commands.
- Results: the number of tests, the self-check output, the acceptance tests, and the manual checklist (attach the filled-in `docs/TEST_PLAN.md`).
- Problems you found and fixed during testing (be specific).

## 8. Limitations and honest notes

- Simulation on one computer; application-level loss; no retransmission measurements.
- AI variability.
- Timing effects on Windows.
- What you would do with more time.

## 9. Conclusion and future work

What was achieved against the objectives, what you learned about networks and about building with AI, and two or three concrete next steps.

## References

- RFC 9293, Transmission Control Protocol (TCP).
- RFC 768, User Datagram Protocol.
- RFC 3550, RTP: A Transport Protocol for Real-Time Applications.
- Anthropic, tool use documentation: https://platform.claude.com/docs/en/build-with-claude/tool-use/overview
- Anthropic, pricing: https://platform.claude.com/docs/en/about-claude/pricing
- Documentation of Python, Streamlit, Plotly, NetworkX, pandas, SQLite and ReportLab.

## Appendix

A. User guide (copy from the README). B. Screenshots with captions. C. Test plan with ticks. D. Project structure.

## Writing tips

- Every number in the report must come from your own runs. If a result surprises you, report it and explain it.
- Put one sentence under each screenshot: what was done, what it shows, what it proves.
- Explain the limits in your own words. It shows understanding.
