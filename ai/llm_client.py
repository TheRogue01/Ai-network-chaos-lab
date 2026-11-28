"""A thin wrapper around the Anthropic SDK: friendly errors and usage tracking."""

import json
import re
import time
import uuid
from types import SimpleNamespace

import anthropic
import httpx

from ai import settings


class LLMError(Exception):
    """A problem talking to the Claude API, worded so a student can act on it."""


def response_text(response):
    """All text blocks of a response, joined."""
    return "".join(b.text for b in response.content if getattr(b, "type", None) == "text")


def tool_uses(response):
    """The tool_use blocks (tool calls) in a response."""
    return [b for b in response.content if getattr(b, "type", None) == "tool_use"]


class ClaudeClient:
    # How much of each tool result the model sees, and a sensible tool-call budget.
    max_result_chars = 12000
    recommended_tool_calls = 12

    def __init__(self, api_key=None, model=None, client=None, max_retries=2, timeout_s=60.0):
        self.api_key = api_key or settings.get_api_key()
        self.model = model or settings.get_model()
        self._client = client                      # tests inject a fake here
        self._max_retries = max_retries
        self._timeout_s = timeout_s
        self.usage = {"requests": 0, "input_tokens": 0, "output_tokens": 0}

    @property
    def is_configured(self):
        return self._client is not None or bool(self.api_key)

    def _sdk(self):
        if self._client is None:
            if not self.api_key:
                raise LLMError("No API key found. Copy .env.example to .env, put your key after "
                               "ANTHROPIC_API_KEY=, and restart the app.")
            self._client = anthropic.Anthropic(api_key=self.api_key, max_retries=self._max_retries,
                                               timeout=self._timeout_s)
        return self._client

    def create_message(self, messages, system=None, tools=None, max_tokens=1500):
        sdk = self._sdk()
        kwargs = {"model": self.model, "max_tokens": max_tokens, "messages": messages}
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        try:
            response = sdk.messages.create(**kwargs)
        except anthropic.AuthenticationError:
            raise LLMError("The API key was rejected. Check that you copied the whole key into .env "
                           "and that it has not been deleted.") from None
        except anthropic.PermissionDeniedError:
            raise LLMError("This API key is not allowed to use that model or feature.") from None
        except anthropic.NotFoundError:
            raise LLMError(f"The model '{self.model}' was not found. Check CHAOS_LAB_MODEL in .env "
                           f"or pick another model.") from None
        except anthropic.RateLimitError:
            raise LLMError("The API rate limit was reached. Wait a minute and try again.") from None
        except anthropic.APITimeoutError:
            raise LLMError("The Claude API did not answer in time. Try again.") from None
        except anthropic.APIConnectionError:
            raise LLMError("Could not reach the Claude API. Check your internet connection.") from None
        except anthropic.APIStatusError as exc:
            if exc.status_code == 402 or "credit balance" in str(exc).lower():
                raise LLMError("Your API credit balance is too low. Add credits in the Claude Console "
                               "(Settings, Billing).") from None
            raise LLMError(f"Claude API error {exc.status_code}: {getattr(exc, 'message', exc)}") from None

        usage = getattr(response, "usage", None)
        if usage is not None:
            self.usage["input_tokens"] += getattr(usage, "input_tokens", 0) or 0
            self.usage["output_tokens"] += getattr(usage, "output_tokens", 0) or 0
        self.usage["requests"] += 1
        return response

    def estimated_cost(self):
        return settings.estimate_cost(self.model, self.usage["input_tokens"], self.usage["output_tokens"])

    def test_connection(self):
        """One tiny request. Costs a fraction of a cent."""
        try:
            response = self.create_message(
                [{"role": "user", "content": "Reply with the single word OK."}], max_tokens=20)
        except LLMError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "reply": response_text(response).strip(),
            "model": self.model,
            "input_tokens": self.usage["input_tokens"],
            "output_tokens": self.usage["output_tokens"],
            "est_cost_usd": self.estimated_cost(),
        }


# =====================================================================
# Free local model through Ollama (no account, no API key, no cost)
# =====================================================================

def _field(obj, name, default=None):
    """Read a field from a dict or an object (messages may contain either)."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def to_ollama_tools(tools):
    """Claude-style tool definitions -> Ollama (function-calling) format."""
    return [{"type": "function",
             "function": {"name": t["name"], "description": t.get("description", ""),
                          "parameters": t["input_schema"]}} for t in tools or []]


def to_ollama_messages(messages, system=None):
    """Claude-style conversation (text, tool_use and tool_result blocks) -> Ollama chat messages."""
    out = [{"role": "system", "content": system}] if system else []
    tool_names = {}                               # tool_use id -> tool name
    for message in messages:
        role, content = message["role"], message["content"]
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        texts, calls = [], []
        for block in content:
            kind = _field(block, "type")
            if kind == "text":
                texts.append(_field(block, "text", ""))
            elif kind == "tool_use":
                name, args = _field(block, "name"), _field(block, "input", {}) or {}
                tool_names[_field(block, "id")] = name
                calls.append({"type": "function", "function": {"name": name, "arguments": args}})
            elif kind == "tool_result":
                out.append({"role": "tool", "tool_name": tool_names.get(_field(block, "tool_use_id"), "tool"),
                            "content": str(_field(block, "content", ""))})
        if role == "assistant":
            entry = {"role": "assistant", "content": "".join(texts)}
            if calls:
                entry["tool_calls"] = calls
            out.append(entry)
        elif texts:
            out.append({"role": role, "content": "\n\n".join(texts)})
    return out


_THINK_RE = re.compile(r"<think>.*?(</think>|$)", re.DOTALL | re.IGNORECASE)


def strip_thinking(text):
    """Remove <think>...</think> reasoning that some local models put into their answer."""
    return _THINK_RE.sub("", text or "").strip()


def from_ollama_message(data):
    """Ollama /api/chat reply -> a response shaped like Claude's (content blocks, stop_reason, usage)."""
    message = data.get("message") or {}
    blocks = []
    text = strip_thinking(message.get("content") or "")
    if text:
        blocks.append(SimpleNamespace(type="text", text=text))
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        arguments = function.get("arguments") or {}
        if isinstance(arguments, str):                       # some models send JSON text
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = {}
        blocks.append(SimpleNamespace(type="tool_use", id=f"call_{uuid.uuid4().hex[:10]}",
                                      name=function.get("name", ""), input=arguments))
    if any(b.type == "tool_use" for b in blocks):
        stop = "tool_use"
    elif data.get("done_reason") == "length":
        stop = "max_tokens"
    else:
        stop = "end_turn"
    usage = SimpleNamespace(input_tokens=data.get("prompt_eval_count") or 0,
                            output_tokens=data.get("eval_count") or 0)
    return SimpleNamespace(content=blocks, stop_reason=stop, usage=usage)


class OllamaClient:
    """Same interface as ClaudeClient, but talks to a local Ollama server. Free.

    Local models have a small context window (CHAOS_LAB_OLLAMA_CTX, 16k tokens by default).
    When a conversation is longer, Ollama silently drops its oldest part, including the
    instructions. Smaller tool results and fewer tool calls keep an investigation inside it:
    about 10 x 3,500 characters of evidence plus the instructions and tool list.
    """
    max_result_chars = 3500
    recommended_tool_calls = 10

    def __init__(self, model=None, url=None, http=None, timeout_s=600.0, num_ctx=None, think=None):
        self.model = model or settings.get_ollama_model()
        self.url = (url or settings.get_ollama_url()).rstrip("/")
        self._http = http                              # tests inject a fake here
        self._timeout_s = timeout_s
        self._num_ctx = num_ctx or settings.get_ollama_ctx()
        self.think = settings.get_ollama_think() if think is None else bool(think)
        self._send_think_field = True                  # switched off if the model rejects the field
        self.last_call_s = None                        # how long the latest answer took (seconds)
        self.usage = {"requests": 0, "input_tokens": 0, "output_tokens": 0}

    @property
    def is_configured(self):
        return True

    def create_message(self, messages, system=None, tools=None, max_tokens=1500):
        payload = {
            "model": self.model,
            "messages": to_ollama_messages(messages, system),
            "stream": False,
            # With thinking on, part of the budget goes to hidden reasoning, so allow more.
            "options": {"num_predict": max(max_tokens, 4096 if self.think else 2048),
                        "num_ctx": self._num_ctx, "temperature": 0.2},
        }
        if self._send_think_field:
            payload["think"] = self.think              # false = skip the slow hidden reasoning step
        if tools:
            payload["tools"] = to_ollama_tools(tools)
        started = time.monotonic()
        reply = self._post(payload)
        if reply.status_code == 400 and "think" in payload and "think" in (getattr(reply, "text", "") or "").lower():
            # Older models (or Ollama versions) do not accept the field: ask again without it.
            self._send_think_field = False
            payload = {k: v for k, v in payload.items() if k != "think"}
            reply = self._post(payload)
        self.last_call_s = time.monotonic() - started
        if reply.status_code != 200:
            body = (getattr(reply, "text", "") or "").lower()
            if reply.status_code == 404 or "not found" in body:
                raise LLMError(f"The model '{self.model}' is not installed. Run: ollama pull {self.model}")
            if "tool" in body and "support" in body:
                raise LLMError(f"The model '{self.model}' does not support tool calling. "
                               f"Use qwen3:8b or llama3.1:8b.")
            raise LLMError(f"Ollama error {reply.status_code}: {body[:200]}")
        try:
            response = from_ollama_message(reply.json())
        except ValueError:
            raise LLMError("Ollama sent an answer that could not be read.") from None
        if not response.content:
            response.content = [SimpleNamespace(type="text", text="(The local model returned an empty answer. "
                                                                  "Try again, or choose a larger model.)")]
        self.usage["input_tokens"] += response.usage.input_tokens
        self.usage["output_tokens"] += response.usage.output_tokens
        self.usage["requests"] += 1
        return response

    def _post(self, payload):
        http = self._http or httpx
        try:
            return http.post(f"{self.url}/api/chat", json=payload, timeout=self._timeout_s)
        except httpx.TimeoutException:
            raise LLMError("The local model took too long to answer (over "
                           f"{self._timeout_s / 60:.0f} minutes). A smaller model (qwen3:4b) is faster, "
                           "and closing other programs helps.") from None
        except httpx.HTTPError:
            raise LLMError(f"Cannot reach Ollama at {self.url}. Install it from https://ollama.com, "
                           f"start it, and run: ollama pull {self.model}") from None

    def estimated_cost(self):
        return 0.0                                     # local models are free

    def test_connection(self):
        try:
            response = self.create_message(
                [{"role": "user", "content": "Reply with the single word OK."}], max_tokens=20)
        except LLMError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "reply": response_text(response).strip(), "model": self.model,
                "input_tokens": self.usage["input_tokens"], "output_tokens": self.usage["output_tokens"],
                "est_cost_usd": 0.0}


# =====================================================================
# Free online model: Google Gemini (free tier, needs a free API key and the internet)
# =====================================================================

def to_openai_messages(messages, system=None):
    """Claude-style conversation -> OpenAI-style chat messages (Gemini's compatible endpoint).

    Gemini 3 models attach a 'thought signature' to every tool call and expect it back in
    the next request; it travels in each tool call's extra_content and is kept on the
    tool_use block (see from_openai_message), so the conversation can be replayed exactly."""
    out = [{"role": "system", "content": system}] if system else []
    for message in messages:
        role, content = message["role"], message["content"]
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        texts, calls = [], []
        for block in content:
            kind = _field(block, "type")
            if kind == "text":
                texts.append(_field(block, "text", ""))
            elif kind == "tool_use":
                call = {"id": _field(block, "id"), "type": "function",
                        "function": {"name": _field(block, "name"),
                                     "arguments": json.dumps(_field(block, "input", {}) or {})}}
                extra = _field(block, "extra_content")
                if extra:
                    call["extra_content"] = extra
                calls.append(call)
            elif kind == "tool_result":
                out.append({"role": "tool", "tool_call_id": _field(block, "tool_use_id"),
                            "content": str(_field(block, "content", ""))})
        if role == "assistant":
            entry = {"role": "assistant", "content": "".join(texts) or None}
            if calls:
                entry["tool_calls"] = calls
            out.append(entry)
        elif texts:
            out.append({"role": role, "content": "\n\n".join(texts)})
    return out


def from_openai_message(data):
    """OpenAI-style chat completion -> a response shaped like Claude's."""
    choices = data.get("choices") or [{}]
    choice = choices[0] or {}
    message = choice.get("message") or {}
    blocks = []
    text = strip_thinking(message.get("content") or "")
    if text:
        blocks.append(SimpleNamespace(type="text", text=text))
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        arguments = function.get("arguments") or {}
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments) if arguments.strip() else {}
            except ValueError:
                arguments = {}
        block = SimpleNamespace(type="tool_use", id=call.get("id") or f"call_{uuid.uuid4().hex[:10]}",
                                name=function.get("name", ""), input=arguments)
        if call.get("extra_content"):
            block.extra_content = call["extra_content"]
        blocks.append(block)
    if any(b.type == "tool_use" for b in blocks):
        stop = "tool_use"
    elif choice.get("finish_reason") == "length":
        stop = "max_tokens"
    else:
        stop = "end_turn"
    usage = data.get("usage") or {}
    return SimpleNamespace(content=blocks, stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=usage.get("prompt_tokens") or 0,
                                                 output_tokens=usage.get("completion_tokens") or 0))


class GeminiClient:
    """Same interface as ClaudeClient, but talks to Google's Gemini API (free tier). Online.

    The free tier allows a limited number of requests per minute and per day. When Google answers
    "too many requests" (HTTP 429), the client waits and tries again a few times before giving up.
    The API key is sent only in the request header to Google, and is never logged or saved.
    """

    def __init__(self, model=None, api_key=None, http=None, timeout_s=120.0, url=None,
                 rate_limit_retries=3, sleep=time.sleep):
        self.model = model or settings.get_gemini_model()
        self._key = api_key if api_key is not None else settings.get_gemini_key()
        self._http = http                              # tests inject a fake here
        self._timeout_s = timeout_s
        self._url = (url or settings.GEMINI_URL).rstrip("/")
        self._retries = rate_limit_retries
        self._sleep = sleep
        self._send_effort = True                       # switched off if the model rejects the field
        self.switched_model = False                    # True after an automatic switch to the lighter model
        self.last_call_s = None
        self.usage = {"requests": 0, "input_tokens": 0, "output_tokens": 0}

    @property
    def is_configured(self):
        return bool(self._key)

    def create_message(self, messages, system=None, tools=None, max_tokens=1500):
        if not self._key:
            raise LLMError("No Gemini API key. Get a free key at " + settings.GEMINI_KEY_PAGE +
                           " and put it in .env after GEMINI_API_KEY=")
        payload = {"model": self.model, "messages": to_openai_messages(messages, system),
                   "max_tokens": max(max_tokens, 2048), "temperature": 0.2}
        if self._send_effort:
            payload["reasoning_effort"] = "low"        # less hidden reasoning = faster answers
        if tools:
            payload["tools"] = to_ollama_tools(tools)  # the same function-calling format
            payload["tool_choice"] = "auto"
        started = time.monotonic()
        reply = self._post_with_retries(payload)
        if reply.status_code == 400 and "reasoning" in (getattr(reply, "text", "") or "").lower():
            self._send_effort = False
            payload = {k: v for k, v in payload.items() if k != "reasoning_effort"}
            reply = self._post_with_retries(payload)
        if reply.status_code == 503 and self.model != settings.GEMINI_FALLBACK_MODEL:
            # Google says the model is overloaded ("high demand"): switch to the lighter model for the
            # rest of this conversation. (Thought signatures belong to one model, so we switch only
            # at the start of a conversation, before any tool call was made.)
            if not any(m.get("role") == "assistant" for m in messages):
                self.model = settings.GEMINI_FALLBACK_MODEL
                payload = {**payload, "model": self.model}
                self.switched_model = True
                reply = self._post_with_retries(payload)
        self.last_call_s = time.monotonic() - started
        if reply.status_code != 200:
            raise LLMError(self._explain_error(reply))
        try:
            data = reply.json()
            if isinstance(data, list):                  # some error paths answer with a list
                data = data[0] if data else {}
            response = from_openai_message(data)
        except (ValueError, AttributeError, IndexError):
            raise LLMError("Gemini sent an answer that could not be read.") from None
        if not response.content:
            response.content = [SimpleNamespace(type="text", text="(Gemini returned an empty answer. Try again.)")]
        self.usage["input_tokens"] += response.usage.input_tokens
        self.usage["output_tokens"] += response.usage.output_tokens
        self.usage["requests"] += 1
        return response

    def _post_with_retries(self, payload):
        reply = None
        for attempt in range(self._retries + 1):
            reply = self._post(payload)
            if reply.status_code not in (429, 500, 503) or attempt == self._retries:
                return reply
            if reply.status_code == 429 and "day" in (getattr(reply, "text", "") or "").lower():
                return reply                           # the daily limit: waiting a minute will not help
            wait = 3.0 * (attempt + 1)
            if reply.status_code == 429:
                try:
                    wait = float(reply.headers.get("retry-after", "")) if hasattr(reply, "headers") else 20.0
                except (TypeError, ValueError):
                    wait = 20.0
                wait = min(max(wait, 5.0), 40.0)
            self._sleep(wait)
        return reply

    def _post(self, payload):
        http = self._http or httpx
        try:
            return http.post(f"{self._url}/chat/completions", json=payload, timeout=self._timeout_s,
                             headers={"Authorization": f"Bearer {self._key}"})
        except httpx.TimeoutException:
            raise LLMError(f"Gemini took too long to answer (over {self._timeout_s:.0f} s). Try again.") from None
        except httpx.HTTPError:
            raise LLMError("Cannot reach the Gemini API. Gemini runs online: check the internet connection.") from None

    def _explain_error(self, reply):
        code = reply.status_code
        body = (getattr(reply, "text", "") or "")[:300]
        low = body.lower()
        if code in (401, 403) or "api key not valid" in low or "api_key_invalid" in low:
            return ("Gemini did not accept the API key. Check GEMINI_API_KEY in .env, or make a new free key at "
                    + settings.GEMINI_KEY_PAGE)
        if code == 429:
            return ("The free Gemini limit was reached (too many requests per minute or per day). Wait a minute "
                    "and try again, choose Gemini 3.5 Flash-Lite, or lower the tool call limit.")
        if code == 503 or "high demand" in low or "unavailable" in low:
            return ("Google's Gemini servers are busy right now (high demand). This is temporary: wait a minute or "
                    "two and try again, or choose another Gemini model in AI setup.")
        if code == 404 or "not found" in low:
            return f"The Gemini model '{self.model}' was not found. Choose another model in AI setup."
        return f"Gemini error {code}: {body[:200]}"

    def estimated_cost(self):
        return 0.0                                     # the free tier costs nothing

    def test_connection(self):
        try:
            response = self.create_message(
                [{"role": "user", "content": "Reply with the single word OK."}], max_tokens=20)
        except LLMError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "reply": response_text(response).strip(), "model": self.model,
                "input_tokens": self.usage["input_tokens"], "output_tokens": self.usage["output_tokens"],
                "est_cost_usd": 0.0}


def make_client(model=None):
    """The AI client selected in .env: free local Ollama (default), free online Gemini, or Claude."""
    provider = settings.get_provider()
    if provider == "anthropic":
        return ClaudeClient(model=model)
    if provider == "gemini":
        return GeminiClient(model=model)
    return OllamaClient(model=model)
