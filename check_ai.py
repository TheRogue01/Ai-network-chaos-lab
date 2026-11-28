"""Run: python check_ai.py   (stop Streamlit first so ports are free)

Checks, in order:
  1. the AI you selected in .env is available (free local Ollama by default, free online Gemini, or Claude)
  2. it answers a tiny request
  3. it can call one of the Doctor's tools and use the result (a real tool-use round trip)
Free with Ollama. With Claude the total cost is a fraction of a cent."""

import sys
import time

from ai import settings
from ai.llm_client import LLMError, make_client, response_text, tool_uses
from ai.tools import NetworkDoctorTools
from monitoring.metrics import MetricsCollector
from network.lab import NetworkLab

print("=== 1. The selected AI ===")
if not settings.ai_ready():
    if settings.get_provider() == "ollama":
        print("FAIL: Ollama is not running. Install it from https://ollama.com, start it, and run: "
              f"ollama pull {settings.get_ollama_model()}")
    elif settings.get_provider() == "gemini":
        print(f"FAIL: no Gemini API key found. Make a free key at {settings.GEMINI_KEY_PAGE} "
              "and put it in .env after GEMINI_API_KEY=")
    else:
        print("FAIL: no API key found. Copy .env.example to .env, put your key after ANTHROPIC_API_KEY=")
    sys.exit(1)
print(f"OK: provider {settings.get_provider()}, model {settings.active_model()}")

client = make_client()

print("\n=== 2. Simple request ===")
result = client.test_connection()
if not result["ok"]:
    print("FAIL:", result["error"])
    sys.exit(1)
print(f"OK: the AI replied {result['reply']!r}")

print("\n=== 3. Tool-use round trip ===")
lab = NetworkLab(base_port=19001)
lab.add_server("tcp-server-1", "tcp")
lab.add_server("udp-server-1", "udp")
lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
lab.start_all()
collector = MetricsCollector(lab, probe_interval_s=None)
collector.sample_once()
time.sleep(1.0)
collector.sample_once()
tools = NetworkDoctorTools(lab, collector)

schemas = [s for s in tools.tool_schemas() if s["name"] in ("get_network_status", "measure_latency")]
messages = [{"role": "user",
             "content": "Is the lab network healthy right now? Use your tool to check, "
                        "then answer in two short sentences."}]
system = "You are a careful network assistant. Use the tools to get facts. Do not guess."

ok = False
try:
    for _ in range(4):
        response = client.create_message(messages, system=system, tools=schemas, max_tokens=700)
        messages.append({"role": "assistant", "content": response.content})
        calls = tool_uses(response)
        if not calls:
            print("\nClaude's answer:\n" + response_text(response).strip())
            ok = True
            break
        results = []
        for call in calls:
            print(f"Claude called tool: {call.name}({dict(call.input)})")
            results.append({"type": "tool_result", "tool_use_id": call.id,
                            "content": tools.call_json(call.name, dict(call.input))})
        messages.append({"role": "user", "content": results})
except LLMError as exc:
    print("FAIL:", exc)

cost = client.estimated_cost()
print(f"\nTokens used: {client.usage['input_tokens']} in / {client.usage['output_tokens']} out"
      + (f", estimated cost about ${cost:.4f}" if cost is not None else ""))

collector.stop()
lab.shutdown()
print("\nALL CHECKS PASSED" if ok else "\nTOOL-USE CHECK FAILED: send me the output")
sys.exit(0 if ok else 1)
