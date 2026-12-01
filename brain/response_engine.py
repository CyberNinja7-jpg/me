"""Call the model and parse its responses. Providers: Anthropic, Gemini, OpenAI-compatible, mock."""
import json
import re
import time
import urllib.error
import urllib.request

from config import settings


class ProviderError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status

    @property
    def retryable(self):
        return self.status is None or self.status in (408, 409, 429, 500, 502, 503, 504, 529)


def _post_json(url, headers, body, timeout=120):
    data = json.dumps(body).encode("utf-8")
    hdrs = {"Content-Type": "application/json"}
    hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ProviderError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:500]}", status=e.code)
    except urllib.error.URLError as e:
        raise ProviderError(f"network error: {e.reason}")
    except (TimeoutError, OSError) as e:
        raise ProviderError(f"network error: {e}")


class Provider:
    name = "base"
    last_usage = None

    def complete(self, system, messages, model, max_tokens):
        raise NotImplementedError


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(self, api_key, base_url=None):
        self.api_key = api_key
        self.base_url = (base_url or "https://api.anthropic.com").rstrip("/")

    def complete(self, system, messages, model, max_tokens):
        if not self.api_key:
            raise ProviderError("No API key set. Put RAHL_API_KEY=... in .env")
        body = {"model": model, "max_tokens": max_tokens, "messages": messages}
        if system:
            body["system"] = system
        data = _post_json(f"{self.base_url}/v1/messages",
                          {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}, body)
        self.last_usage = data.get("usage")
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


class OpenAIProvider(Provider):
    """Works with OpenAI and any OpenAI-compatible server (Ollama, LM Studio, vLLM...)."""
    name = "openai"

    def __init__(self, api_key="", base_url=None):
        self.api_key = api_key
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")

    def complete(self, system, messages, model, max_tokens):
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        full = ([{"role": "system", "content": system}] if system else []) + list(messages)
        data = _post_json(f"{self.base_url}/chat/completions", headers,
                          {"model": model, "messages": full, "max_tokens": max_tokens})
        self.last_usage = data.get("usage")
        try:
            content = data["choices"][0]["message"]["content"] or ""
            if isinstance(content, list):
                content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
            return content
        except (KeyError, IndexError, TypeError):
            raise ProviderError(f"unexpected response: {str(data)[:300]}")


class GeminiProvider(Provider):
    """Google Gemini through its native generateContent API (key in the x-goog-api-key header)."""
    name = "gemini"

    def __init__(self, api_key, base_url=None):
        self.api_key = api_key
        self.base_url = (base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")

    @staticmethod
    def _contents(messages):
        out = []
        for m in messages:
            role = "model" if m.get("role") == "assistant" else "user"
            text = m.get("content")
            text = text if isinstance(text, str) else json.dumps(text)
            if out and out[-1]["role"] == role:                 # Gemini wants alternating turns: merge neighbours
                out[-1]["parts"][0]["text"] += "\n\n" + text
            else:
                out.append({"role": role, "parts": [{"text": text}]})
        if not out or out[0]["role"] != "user":
            out.insert(0, {"role": "user", "parts": [{"text": "(start)"}]})
        return out

    def complete(self, system, messages, model, max_tokens):
        if not self.api_key:
            raise ProviderError("No API key set. Put RAHL_API_KEY=... (your Gemini key) in the environment")
        model = model[len("models/"):] if model.startswith("models/") else model
        body = {"contents": self._contents(messages), "generationConfig": {"maxOutputTokens": max_tokens}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        data = _post_json(f"{self.base_url}/models/{model}:generateContent", {"x-goog-api-key": self.api_key}, body)
        self.last_usage = data.get("usageMetadata")
        cands = data.get("candidates") or []
        if not cands:
            fb = data.get("promptFeedback") or {}
            raise ProviderError(f"Gemini returned no answer (blocked: {fb.get('blockReason', 'unknown')}): {str(data)[:300]}")
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        if not text:
            raise ProviderError(f"Gemini returned an empty answer (finishReason={cands[0].get('finishReason')})")
        return text


class MockProvider(Provider):
    """Scripted provider for offline demos and tests."""
    name = "mock"

    def __init__(self, responses=None, responder=None):
        """responses: scripted replies in order. responder(system, messages) -> str|dict overrides them."""
        self.responses = list(responses or [])
        self.responder = responder
        self.calls = []

    def complete(self, system, messages, model, max_tokens):
        self.calls.append({"system": system, "messages": [dict(m) for m in messages], "model": model})
        if self.responder is not None:
            r = self.responder(system, messages)
            if r is not None:
                return r if isinstance(r, str) else json.dumps(r)
        if self.responses:
            r = self.responses.pop(0)
            return r if isinstance(r, str) else json.dumps(r)
        return json.dumps({"thought": "script exhausted", "final": "Done."})


def build_provider(name=None, api_key=None, base_url=None):
    name = (name or settings.PROVIDER).lower()
    key = settings.API_KEY if api_key is None else api_key
    url = base_url if base_url is not None else settings.API_BASE_URL
    if name == "anthropic":
        return AnthropicProvider(key, url or None)
    if name in ("gemini", "google"):
        return GeminiProvider(key, url or None)
    if name in ("openai", "ollama", "local"):
        return OpenAIProvider(key, url or None)
    if name == "mock":
        return MockProvider()
    raise ValueError(f"unknown provider: {name}")


def extract_json(text):
    """Find and parse the first balanced JSON object in text. Returns dict/list or None."""
    if not text:
        return None
    text = re.sub(r"```(?:json)?", "", text)
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except ValueError:
                        break
        start = text.find("{", start + 1)
    return None


class ResponseEngine:
    """Sends messages to a provider with retries and tracks usage."""

    def __init__(self, provider, model, max_tokens=None, retries=2, token_manager=None):
        self.provider = provider
        self.model = model
        self.max_tokens = max_tokens or settings.MAX_TOKENS
        self.retries = retries
        self.token_manager = token_manager
        self.calls = 0

    def complete(self, system, messages):
        last = None
        for attempt in range(self.retries + 1):
            try:
                text = self.provider.complete(system, messages, self.model, self.max_tokens)
                self.calls += 1
                if self.token_manager:
                    self.token_manager.record(
                        self.token_manager.count_messages(messages) + self.token_manager.estimate(text))
                return text
            except ProviderError as e:
                last = e
                if not e.retryable or attempt == self.retries:
                    break
                time.sleep(min(1.5 ** attempt, 5))
        raise last

    def ask(self, prompt, system=""):
        return self.complete(system, [{"role": "user", "content": prompt}])
