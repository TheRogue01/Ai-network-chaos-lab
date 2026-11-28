# Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `OSError: [WinError 10048]` or "address already in use" | Another Streamlit or demo is still running and holds the ports | Close other terminals (Ctrl+C), or find the process: `Get-NetTCPConnection -LocalPort 9001` |
| `selfcheck.py` warns that default ports are in use | A running Streamlit app | Stop it with Ctrl+C before running demos or tests |
| `ModuleNotFoundError` | Virtual environment not active, or package missing | `.venv\Scripts\Activate.ps1`, then `pip install -r requirements.txt` |
| PowerShell refuses to activate the environment | Script execution policy | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| A backend change has no effect in the dashboard | The shared lab lives for the whole Streamlit process | Stop Streamlit (Ctrl+C) and run `streamlit run app.py` again |
| Streamlit rejects an argument such as `width="stretch"` or `run_every` | Older Streamlit version | `pip install --upgrade streamlit` and send me the error if it persists |
| Doctor page says "No API key found" | `.env` missing, wrong name, or Streamlit not restarted | `Copy-Item .env.example .env`, edit it, restart Streamlit |
| "The API key was rejected" | Key copied incompletely or deleted | Create a new key in the Claude Console and update `.env` |
| "Your API credit balance is too low" | No prepaid credit | Add credit in the Claude Console billing page |
| "Model not found" | Wrong `CHAOS_LAB_MODEL` in `.env` | Remove that line or pick a model from the Doctor page dropdown |
| Reports page is empty | Nothing run yet, or the recorder has not saved yet | Wait 5 seconds, run an experiment, or press Save now |
| "database is locked" (Windows) | A DB viewer has `data\chaos_lab.db` open | Close the viewer |
| `chaos_lab.db-wal` and `-shm` files appear | SQLite write-ahead log | Normal; they are cleaned up when the app closes |
| One test fails once, passes on re-run | Timing (Windows timers, busy computer) | Re-run that test: `pytest tests/test_x.py::test_name` |
| A test fails repeatedly | A real problem | Run `pytest -x -vv tests/test_x.py`, send me the full output |
| Windows Firewall asks about Python | Python opens loopback sockets | Allow it (traffic never leaves the computer) |
| Charts are empty right after start | The collector has just started | Wait 10 to 20 seconds with traffic running |
| UDP loss looks noisy second to second | Few datagrams per second | Use the delivery table or a 100-message experiment for stable numbers |
| PDF shows `?` for a symbol | The built-in PDF font supports Latin-1 only | Expected; symbols are simplified |
| Doctor page says "Ollama is not running" | Ollama is not installed or not started | Install it from https://ollama.com, start it, reload the page |
| "The model ... is not installed" | The model was not downloaded | `ollama pull qwen3:8b` (several GB, needs internet once) |
| The local AI is very slow | Large model on a CPU | Use `qwen3:4b`, close other programs, or wait: an investigation can take several minutes on a CPU |
| The local AI gives a weak diagnosis | Small models are less capable than Claude | Run the investigation again, try `qwen3:8b` or `llama3.1:8b`, and always check the evidence before approving |
| "does not support tool calling" | The chosen model cannot call tools | Choose `qwen3:8b`, `qwen3:4b` or `llama3.1:8b` |
