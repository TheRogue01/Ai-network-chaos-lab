# START HERE: AI Network Chaos Lab

Everything in this folder belongs to **one project**. It is a tool that runs **on your own computer**. It is **not** a website you have to publish, and there is **no server to connect to**. Everything is free.

## 0. Already installed an older version? Upgrade in one minute

You do **not** need a new folder, a new `.venv` or new libraries (this version adds no new packages).

1. Stop the dashboard if it runs (Ctrl+C in its terminal).
2. Copy the new `install_chaos_lab.py` into your existing project folder (the one with `app.py` and `.venv`), replacing the old one.
3. In the VS Code terminal of that folder:

```powershell
.venv\Scripts\Activate.ps1
py install_chaos_lab.py --force
python selfcheck.py
streamlit run app.py
```

`--force` overwrites the project's code files with the new ones. It never touches `.venv`, your `.env` (your model choice) or `data\` (your saved history). What is new: `docs/IMPROVEMENTS.md`.

## 1. What you need (all free)

| Thing | Free? | Why |
|---|---|---|
| Windows computer, about 10 GB of free disk space | yes | the lab runs here (the AI model needs most of the space) |
| Python 3.10 or newer (python.org) | free | runs the code |
| VS Code (code.visualstudio.com) | free | to open and run the project |
| Python libraries: Streamlit, Plotly, NetworkX, pandas, reportlab, pytest ... | free | installed with one command |
| **Ollama** (ollama.com) and a local model such as `qwen3:8b` | **free** | the AI Network Doctor runs on your computer, no account, no key |
| Claude API | **paid, and optional** | NOT needed. Do not set it up if you want everything free |

Internet is needed once, to download Python, the libraries, Ollama and the model. After that the whole project runs offline.

## 2. "Is it a website? Do I connect it to a server?"

No. When you run `streamlit run app.py`, Streamlit opens a small web page **on your own computer** (address `http://localhost:8501`) so you can use the dashboard in your browser. The "network" it simulates also lives inside your computer (addresses `127.0.0.1`, which never leave it). Nothing is uploaded and nothing needs hosting. Closing the terminal stops everything.

## 3. Where do the files go?

1. Create an empty folder for the project, for example `C:\Users\YOU\Documents\chaos_lab`.
2. Put the file `install_chaos_lab.py` **inside that empty folder**.
3. Open the folder in VS Code (File, Open Folder), then open a terminal (Terminal, New Terminal).
4. Run the installer. It creates every folder and file of the project in the right place for you. You do not copy anything by hand.

```powershell
python install_chaos_lab.py
```

After this the folder contains `app.py`, `config.py`, `network\`, `chaos\`, `monitoring\`, `experiments\`, `ai\`, `history\`, `ui\`, `tests\`, `docs\` and more. (`AI_Network_Chaos_Lab_COMPLETE.md` is the same project written out as a readable document. You do not need it to run anything.)

## 4. Install and run (PowerShell, in the project folder)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python check_env.py
python selfcheck.py
streamlit run app.py
```

- If PowerShell refuses to activate the environment, run once: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then activate again.
- `(.venv)` must appear at the start of the prompt before you install or run anything. In VS Code choose the `.venv` interpreter (Ctrl+Shift+P, "Python: Select Interpreter").
- `python selfcheck.py` takes 1 to 2 minutes and tests every module with real sockets. If it ends with ALL CHECKS PASSED, the project works on your computer. (A WARN about ports means another copy is still running.)
- `streamlit run app.py` opens the dashboard in your browser. Stop it any time with Ctrl+C in the terminal.

## 5. Turn on the free AI (optional, do it when you reach the AI part)

1. Install Ollama from https://ollama.com and start it.
2. In the terminal run (downloads several GB, once): `ollama pull qwen3:8b`
   - Low on memory? Use `ollama pull qwen3:4b` and add `CHAOS_LAB_OLLAMA_MODEL=qwen3:4b` to a file named `.env` (copy `.env.example` to `.env`).
3. In the dashboard open **AI Network Doctor**, press **Test the connection**.

Honest notes: a local model is weaker and slower than Claude. The lab turns the model's "thinking" off, which makes it several times faster; to turn it back on put `CHAOS_LAB_OLLAMA_THINK=true` in `.env`. Diagnoses can be less reliable, which is why every fix needs your approval and is verified by measurement. Without Ollama everything else in the project still works.

**No download instead: free online AI (Google Gemini).** Make a free key at https://aistudio.google.com/apikey (Google account, no credit card), then put these two lines in a file named `.env` in the project folder and restart Streamlit:

```
CHAOS_LAB_PROVIDER=gemini
GEMINI_API_KEY=paste-your-key-here
```

Gemini runs on Google's servers, so the AI part then needs the internet (the network lab itself still runs only on your computer). The free tier limits requests per minute and per day; if you see a "free limit" message, wait a minute. Keep the key private: never put a `.env` with a real key on GitHub. If you give the key to someone (for example your professor, inside your submission), delete it in AI Studio afterwards.

## 6. Your first 10 minutes

The easiest way: open the page **Guided Demo** (first in the sidebar) and press **Run step 1**, **Run step 2** ... **Run step 8**. Each step really does what it says, shows the measured result, and has the sentences to say in a presentation. By hand:

1. Sidebar, **Demo helper**, press **Start all devices**.
2. Page **TCP/UDP Traffic**: type a message in **Send a message** and press **Send** (try a TCP and a UDP client). Then press **Start all** in the traffic generator (10 messages per second) and wait a minute.
3. Page **Overview Dashboard**: live charts. Inject a problem from the Demo helper: a red ▼ marker appears on the latency chart at that moment, and a dashed line shows the configured delay.
4. Page **Chaos Experiments**, tab Scripted: run **UDP message loss** (it also runs the same test over TCP for comparison), then **Rate limiting** (one client, then three clients sharing the limit).
5. Page **AI Network Doctor**: press **Run quick diagnosis** (no AI, a few seconds). Approve the fix it proposes and read the before/after verdict.
6. Same page, with Ollama: inject "200 ms latency plus 40% UDP drop", press **Investigate**, watch the live progress, then approve the fixes.
7. Page **Network Topology**: press **Add multi-hop demo (router-1)**, then inject "300 ms latency on router-1" and run the quick diagnosis or the AI: they must find the router hop, not the server.
8. Page **Reports and History**: see everything saved, download a PDF.

**How long does the AI take?** With thinking off (the default now) a 4B model on a laptop without a graphics card usually needs 30 seconds to 3 minutes per investigation; the page shows which round it is on and how long the model has been thinking. The quick diagnosis takes 2 to 12 seconds.

## 7. Which command does what

| Command | What it does |
|---|---|
| `python check_env.py` | checks Python, libraries, and real sockets |
| `python selfcheck.py` | one-command check of every module |
| `pytest -m "not slow" -q` | the automated tests (a few minutes) |
| `pytest -m slow -v` | the five required scenarios as tests (about 5 minutes) |
| `streamlit run app.py` | the dashboard |
| `python demo_*.py` | small command-line demos (see README.md). Stop the dashboard first |
| `python make_submission.py` | builds a clean zip to hand in (it never includes `.env`) |
| `python lab_node.py ...` | runs ONE server, client or chaos link as its own process (see section 7b) |
| `python benchmark_ai.py --no-ai` | how often the quick rules find the right fix (about 1 minute); results in `reports\\` |
| `python benchmark_ai.py --runs 3` | the same for the rules AND the AI, 3 times per problem (needs Ollama; can take 30+ minutes) |

## 7b. Show TCP and UDP between separate programs

The dashboard runs every node inside one program (using threads). To show your professor genuine communication between **separate processes**, open two or three terminals in the project folder, activate `.venv` in each, and run one node per terminal:

```powershell
# Terminal 1                                    # Terminal 2
python lab_node.py tcp-server --port 9201       python lab_node.py tcp-client --port 9201 --count 10 --interval 0.5
```

Add a chaos link as a third program in the middle (30% simulated UDP drop):

```powershell
# Terminal 1
python lab_node.py udp-server --port 9202
# Terminal 2
python lab_node.py udp-proxy --listen 9302 --to 9202 --drop 30 --seed 42
# Terminal 3
python lab_node.py udp-client --port 9302 --count 100
```

The server window prints which sequence numbers went missing. Also try `tcp-proxy --listen 9301 --to 9201 --latency 500` with `tcp-client --port 9301`. Stop servers and links with Ctrl+C. Use ports other than the dashboard's (9001, 9002, 9101, 9102, 9401).

## 7d. See the packets in Wireshark (free, optional)

Follow `docs/WIRESHARK_GUIDE.md`: install Wireshark with Npcap loopback support, capture on "Adapter for loopback traffic capture", filter `tcp.port in {9001 9101 9401} or udp.port in {9002 9102}`, and show the TCP handshake, the 4-byte length prefix and the UDP sequence numbers.

## 7c. Keep your work in Git and publish it on GitHub (free, optional)

Git keeps a history of your project, so you can always go back to a working version. GitHub hosts that history online (needed only if your professor asks for a link).

1. Install Git from https://git-scm.com (free) and restart VS Code.
2. Once, set your name: `git config --global user.name "Your Name"` and `git config --global user.email "you@example.com"`.
3. In the project folder:

```powershell
git init
git add .
git commit -m "AI Network Chaos Lab: working version"
```

`.gitignore` already keeps `.venv`, `.env` (API keys) and the database out of Git. Check with `git status` that `.env` is **not** listed before committing.

4. After every working change: `git add .` then `git commit -m "what changed"`.
5. To publish: create a free account at https://github.com, click **New repository** (do not add a README there), then run the two commands GitHub shows under "push an existing repository", for example:

```powershell
git remote add origin https://github.com/YOUR-NAME/chaos-lab.git
git push -u origin main
```

If Git says the branch is called `master`, use `git branch -M main` first. If asked to sign in, follow the browser window that opens.

## 8. Rules that avoid most problems

- Always activate `.venv` first.
- Run only **one** copy of the dashboard or a demo at a time (they share ports). Ctrl+C to stop.
- After you change a Python file other than in `ui/`, stop the dashboard (Ctrl+C) and start it again.
- Never share `.env` (it is only needed if you choose the paid Claude option).
- If something fails, copy the **whole** error message. See `docs/TROUBLESHOOTING.md`.

## 9. What is inside (short)

`docs/AUDIT.md` lists every problem found in the final code audit and how each was fixed and tested. `docs/IMPROVEMENTS.md` describes the seven improvements of this version.

`network/` real TCP and UDP, virtual nodes. `chaos/` the problems (latency, drops, rate limit, link and server failure). `monitoring/` live measurements. `experiments/` five repeatable scenarios. `ai/` the AI Network Doctor, the quick (no-AI) diagnosis, the safe tools, recovery with your approval. `history/` SQLite, CSV, PDF. `ui/` the dashboard pages. `tests/` automated tests. `docs/` architecture, test plan, demo script, presentation outline, report template. Details: `README.md`.
