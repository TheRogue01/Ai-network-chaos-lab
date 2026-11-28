# Demonstration script

Plan for 12 minutes (a 5-minute version is at the end). Follow it with the dashboard open and the status bar visible.

**Shortcut:** the page **Guided Demo** runs this whole story in eight one-click steps and shows what to say at each step. Use it when you are nervous or short of time; use the table below when you want to drive the pages yourself.

## A. Before you present (30 minutes ahead)

1. Close every other Python or Streamlit window. Plug in the power cable. Turn off notifications.
2. Terminal in the project folder: `.venv\Scripts\Activate.ps1`.
3. `python selfcheck.py --ai` must end with ALL CHECKS PASSED. If the AI step fails, see the fallback plan below.
4. `streamlit run app.py`. Browser maximized, zoom 90%.
5. Network Topology: sidebar, Demo helper, **Start all devices**.
6. TCP/UDP Traffic: set 10 messages per second, **Start all**. Let it run at least 2 minutes so charts have history.
7. Run two scripted experiments earlier (for example "UDP message loss" and "High latency") so the Reports page has content.
8. AI Network Doctor: **Test the connection** once (with the free local model, start Ollama first and let it answer once so the model is loaded).
9. Have the screenshots folder and `pytest` summary screenshot ready as a backup.

## B. Live demonstration

| Time | Do | Say |
|---|---|---|
| 0:00 | Network Topology | "This is a virtual network running on my computer: servers, clients, and links. The colors come from real socket state. TCP and UDP here are real sockets, not drawings." |
| 1:00 | Overview Dashboard (traffic running) | "Every card and chart is measured: one small real probe per second through each link, plus counters from the servers and proxies. Nothing is generated for show." Point at the status bar. |
| 2:30 | Sidebar, Demo helper: inject **500 ms added latency**, stay on Overview | "I add half a second of delay to one link." Wait about 20 seconds while talking. "The red marker is the moment I injected it, the dashed line is the configured delay, and the measured round trip follows it: cause and effect on one chart." Press **Reset lab** (a green marker appears). |
| 4:00 | TCP/UDP Traffic, **Send a message** from a TCP client, then from a UDP client | "My own text goes over a real socket: TCP echoes it back with the round-trip time, UDP sends numbered datagrams and counts the acknowledgements." |
| 4:30 | Chaos Experiments, Scripted: **UDP message loss**, Run | "This is a repeatable experiment: clean start, fixed random seed, baseline, problem, recovery." When it finishes: "30 of 100 numbered messages are missing. This is application-level loss counted from sequence numbers. I do not claim it is physical packet loss. The same 100 messages over TCP all arrive: TCP is a reliable byte stream, UDP gives no delivery guarantee." Point at "problem measurable" and "recovery verified". |
| 6:00 | Demo helper: inject **server stopped**, then AI Network Doctor, **Run quick diagnosis** | "Before the AI: written rules, a few seconds, no model. It tests the server through the link and directly; neither answers, so it is the server." Reset. |
| 6:30 | Demo helper: inject **200 ms latency plus 40% UDP drop**. Optionally switch off "Show problem indicator" first. | "Now I break something and I will not tell the AI what." |
| 7:00 | AI Network Doctor, **Investigate** | While it works: "It chooses its own tools. Each call is a real measurement. Its tools return measurements only, never the injected settings." Read two tool calls aloud as they appear. |
| 8:30 | Read the diagnosis, open **Evidence** | "Every claim cites an evidence id, and here is the raw result behind it." |
| 9:30 | Proposals, then **Approve and apply** the first | "The AI can only propose. Nothing has changed yet." Approve. "Before the fix the program measures, applies a predefined action, and measures again. The verdict comes from a written rule, not from the AI." Show the verification card. |
| 10:30 | Approve the second proposal, read the Doctor's explanation | "Now the AI explains using the new evidence." Open Overview: healthy again. |
| 10:50 | Network Topology: **Add multi-hop demo**, inject **300 ms latency on router-1**, quick diagnosis or the AI | "Now the path has two hops. Like traceroute, it measures every hop; the delay is added at router-1, so the fix goes to router-1 and not the server." |
| 11:15 | Reports and History | "Everything is saved. I can compare experiments and export CSV or a PDF report." Open one PDF. |
| 11:45 | Show the `pytest` and `selfcheck` screenshots | "The project has automated tests, including acceptance tests for each required scenario. The limits are documented in the README." |

## C. If something goes wrong

| Problem | What to do |
|---|---|
| The AI step fails (Ollama not running or model not downloaded; with Claude: no internet, credit, or rate limit) | Say so calmly: "The simulator works without the AI." Show a saved investigation on the Reports page and the Doctor screenshots, and run `python demo_recovery_flow.py` to show approval and verification without the AI. |
| A chart is empty | Traffic is not running: start it, wait 20 seconds, and keep talking about the design. |
| The investigation is slow | Narrate the tool calls; the status line shows the round and how long the model has been thinking. If it takes too long, press **Run quick diagnosis** instead and say the rules are the fast fallback (and the baseline in `benchmark_ai.py`). |
| The Doctor proposes something odd | Press **Reject** and explain: "This is exactly why a human approves every fix." Then show the correct case from a saved run. |
| The page shows a red error | Do not debug live. Restart Streamlit (Ctrl+C, `streamlit run app.py`), press Start all devices, and continue. |
| Ports are in use | A second app is running. Close it (Ctrl+C) and restart. |

## D. Likely questions and honest answers

| Question | Answer |
|---|---|
| How do you know your TCP messages are not merged or cut? | TCP is a byte stream, so I send a 4-byte length first and read exactly that many bytes. Tests send two messages in one write and one message in single-byte pieces. |
| Is the UDP loss real packet loss? | No. It is application-level: a proxy drops datagrams on purpose, and the server counts missing sequence numbers. On loopback the real network almost never loses packets. |
| Why a proxy instead of tools like tc netem or clumsy? | It is safe and portable: it only affects lab traffic and needs no administrator rights. The cost is that problems are simulated at the application layer. |
| How is round-trip time measured? | A timer around a real request and its reply, using a high-resolution clock. |
| Do you measure TCP retransmissions? | No, and I make no claims about them. Python does not expose them without extra tooling or packet capture. |
| What is the difference between shaping and policing in your rate limit? | TCP messages wait in line (shaping): slower but delivered. UDP excess is dropped (policing): fast but lost. |
| How do you make experiments repeatable? | A clean link, a fixed random seed, and paused monitoring probes, so the same seed gives the same simulated drops. |
| Can the AI damage anything? | It can only call nine functions. Eight measure or read. One proposes a fix; only the user's approval executes one of six predefined actions, and only inside the lab. |
| What if the AI is wrong? | The user rejects the proposal. Also the program measures before and after and applies a written rule for the verdict, so a wrong fix shows up as "no change" or "worse". |
| Does the AI see the injected problem? | No. Its tools return measurements, not the settings, so it must reason from evidence. |
| What does it cost? | Nothing by default: the AI is a local model that runs on my computer through Ollama. Claude is an optional paid alternative, billed per token, and the app shows token usage for each run. |
| How do you know recovery worked? | The same tests run right before and right after the fix, and a documented threshold decides improved, no change, or worse. |
| How accurate is the AI? | `benchmark_ai.py` runs every problem several times and counts how often the proposed fixes are exactly right. Show the table it writes to `reports/`, next to the quick rules' result. |
| Can you show the real packets? | Yes, in Wireshark on the loopback adapter: the handshake, the 4-byte length prefix and the UDP sequence numbers (`docs/WIRESHARK_GUIDE.md`). Retransmissions: none on loopback, and the lab does not claim any. |
| How does it find which hop is slow? | It measures the round trip to every hop from the client side; the difference between one hop and the next is the delay added there, like traceroute. |
| What are the limits? | One computer, loopback only, simulated problems, application-level loss, no retransmission data, and an AI that can be inconsistent. |

## E. Five-minute version

1. Topology (30 s): "Real servers, clients, links."
2. Demo helper: inject **server stopped** (30 s).
3. Doctor: **Investigate** (about 90 s): narrate the tools. Show that it separates "link" from "server" with the direct-versus-through-link test.
4. **Approve** the restart (60 s): show the before and after verdict.
5. Reports page and tests screenshot (60 s). Close with the limits.

## F. Optional: separate processes (2 minutes)

If your professor asks whether the nodes are real separate programs, open three terminals and run the commands from `START_HERE.md`, section 7b: a UDP server, a chaos link with `--drop 30`, and a UDP client. The server window lists the missing sequence numbers, and the link window counts what it dropped. Say: "These are three independent operating-system processes talking over real sockets."
