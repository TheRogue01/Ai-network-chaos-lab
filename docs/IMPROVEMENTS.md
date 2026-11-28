# Seven improvements after the first real use

After running the finished lab on Windows with a free local model (Ollama, `qwen3:4b`), the
slowest and least convincing parts were improved. Every improvement has its own automated tests
(see `docs/TEST_PLAN.md`, rows "Improvement 1" to "Improvement 7").

| # | Improvement | Where | What it changes for you |
|---|---|---|---|
| 1 | Faster local AI and live progress | `ai/llm_client.py`, `ai/settings.py`, `ai/agent.py`, `ui/doctor_page.py` | The lab asks Ollama to answer without its long hidden "thinking" (`"think": false`), which makes a local model several times faster. The page shows the round, the tool being run and how long the model took. |
| 2 | Quick diagnosis without AI | `ai/quick_diagnosis.py`, AI Network Doctor page | Written rules find every demo problem in about 1 to 12 seconds, with no model. Fixes are still only proposals you approve. |
| 3 | Cause and effect on the charts | `ui/charts.py`, `ui/common.py` | The latency chart marks every injected (▼ red) and cleared (▲ green) problem and draws the configured latency as a dashed line. |
| 4 | Wireshark guide | `docs/WIRESHARK_GUIDE.md`, `wireshark/chaos_lab.lua` | Capture the lab's real packets: the TCP handshake, the 4-byte length prefix, UDP sequence numbers, and an honest note on retransmissions. |
| 5 | AI accuracy benchmark | `benchmark_ai.py`, `experiments/benchmark.py` | Measures how often the rules and the AI propose exactly the right fix, and how long each takes. Results go to `reports/` as CSV and a Markdown table for your report. |
| 6 | Multi-hop topology | `network/nodes.py` (`RouterNode`), `network/lab.py`, `monitoring/diagnostics.py` (`trace_path`), `ai/tools.py` | Client → router → server link → server. A traceroute-like trace finds WHICH hop is slow or cut; the AI gets a ninth tool, `trace_path`, and fixes target that hop. |
| 7 | Guided Demo | `ui/guided_demo_page.py` | The whole project in eight one-click steps with talking points, for presenting. |

## 1. Faster local AI

Models such as Qwen 3 "think" (write a long hidden reasoning text) before every answer. With ten
or more model rounds per investigation that made each diagnosis take many minutes on a laptop.
Ollama's chat API accepts `"think": false` to switch this off
(<https://docs.ollama.com/capabilities/thinking>). The lab now sends it by default.

- Turn thinking back on (slower, sometimes more careful): put `CHAOS_LAB_OLLAMA_THINK=true` in `.env`.
- A model that does not support the field answers with an error; the lab then repeats the request
  without it, once, and leaves the field out for the rest of that investigation.
- The answer budget is 2048 tokens without thinking and 4096 with it.
- While the AI works, the status line reads, for example, "Investigating: round 3, asking the model
  (2 of up to 10 tool calls done, 41 s so far)". After each answer the log shows "the model answered
  round 3 in 12.4 s", and the summary shows the total time spent waiting for the model.

## 2. Quick diagnosis (no AI)

Uses the same measuring tools as the AI, then fixed rules (all thresholds are at the top of
`ai/quick_diagnosis.py`):

| Measured | Conclusion | Proposed fix |
|---|---|---|
| server process not running | server down | restart_server |
| answers directly, not through its link | link down | restore_link |
| router does not answer, the server link behind it does | router hop down | restore_link on the router |
| UDP loss of 5% or more | message drops (application-level) | disable_udp_drops |
| TCP slower than 200 messages/s with one client, and adding two more clients does not raise the link's total traffic (background traffic included) | rate limit (a shared ceiling) | remove_rate_limit |
| same, but the extra clients do get more through, and the fastest round trip is 20 ms or more | added latency | remove_latency |
| round trips vary by 40 ms or more | jitter | remove_jitter |

The one-client-versus-three-clients test is the interesting networking idea: added latency delays
each message, so parallel clients get proportionally more through; a rate limit is one shared
budget, so they do not.

On the AI Network Doctor page press **Run quick diagnosis**; each finding has an **Approve and
apply** button that runs the same before/after verification as the AI's proposals.

## 3. Chart markers

Every change to a link's chaos settings is already logged by its chaos engine. The Overview and
TCP pages now put those changes on the latency chart. The dashed line is the configured latency
from the metric samples; the measured round trip sits slightly above it (latency is added in the
client-to-server direction only, plus the normal processing time).

## 4. Wireshark

See `docs/WIRESHARK_GUIDE.md`. The optional Lua dissector was written for this project but could
not be run inside Wireshark in the build environment; the guide works without it.

## 5. Benchmark

```powershell
python benchmark_ai.py --no-ai                  # rules only, about 1 minute
python benchmark_ai.py --runs 3                 # rules and the AI, 3 runs per problem
python benchmark_ai.py --problems high_latency router_latency --runs 5
```

It builds its own lab on ports 29001 and up (the dashboard may stay open), injects each problem,
records the proposed fixes, rejects them (nothing is applied), and resets the lab. A run is
**correct** when the proposed fixes are exactly the expected ones, **partial** when the expected
fixes plus something extra were proposed, otherwise **wrong**. "healthy" is included: the right
answer there is to propose nothing.

In the build environment the rules scored 9 of 9 correct. The AI's score depends on the model and
the computer, which is exactly what the benchmark is for: run it on your own PC and put the table in
your report.

## 6. Multi-hop

On Network Topology press **Add multi-hop demo (router-1)**: router-1 (port 9401) is placed in front
of tcp-server-1's link, and tcp-client-3 connects through it. You can also add your own routers
(tab **Add router**). A router is a second chaos link with its own settings, so every problem can be
put on either hop. Chaos Experiments lists routers as "(router hop)".

`trace_path` measures the round trip from the client side to each hop (router, server link,
server itself); the difference between one hop and the next is the delay added there. A hop that
does not answer while the next one does is where the path is cut. Two Demo helper problems use it:
"300 ms latency on router-1" and "router-1 hop disconnected".

## 7. Guided Demo

The first page in the sidebar. Steps: start the network, prove it is real traffic, add 500 ms of
latency (with chart markers), server failure with the quick diagnosis, rate limit versus latency,
the AI on a combined problem (falls back to the quick diagnosis if Ollama is not running), multi-hop,
reset. Each step runs for real, shows its measured result, and fixes are applied only when you press
**Approve the fix**.

## Later addition: free online AI (Google Gemini)

`CHAOS_LAB_PROVIDER=gemini` plus a free key (`GEMINI_API_KEY`, from https://aistudio.google.com/apikey)
lets the AI Network Doctor run with nothing downloaded. The lab talks to Google's OpenAI-compatible
endpoint (https://ai.google.dev/gemini-api/docs/openai), keeps Gemini 3's "thought signatures" on
every tool call so long investigations work, waits and retries when the free tier says "too many
requests", and explains a bad key or a used-up daily limit in plain words. Default model:
`gemini-3.8-flash`; `gemini-3.5-flash-lite` is the faster choice. Tests: `tests/test_gemini_client.py`
(with a fake Google server).

The quick diagnosis was also made robust against background traffic: it now decides between a rate
limit and added latency from the link's total traffic, so a running traffic generator no longer
makes a rate limit look like latency (`test_rate_limit_is_found_even_with_background_traffic`).
