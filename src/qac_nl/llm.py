"""Minimal client for a local Ollama server (stdlib only, no network beyond localhost)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request


class LLMError(RuntimeError):
    pass


class OllamaClient:
    def __init__(self, host: str, model: str, temperature: float = 0.0, timeout: int = 300):
        self.host, self.model, self.temperature, self.timeout = host.rstrip("/"), model, temperature, timeout

    def _post(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(
            self.host + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise LLMError(f"Ollama {path} HTTP {e.code}: {e.read().decode(errors='replace')[:500]}") from e
        except urllib.error.URLError as e:
            raise LLMError(f"Cannot reach Ollama at {self.host} ({e.reason}). Start it with: ollama serve") from e

    def chat_json(self, messages: list[dict], schema: dict) -> dict:
        """Chat with output constrained to a JSON schema; returns the parsed object."""
        body = {
            "model": self.model,
            "messages": messages,
            "format": schema,
            "stream": False,
            "think": False,
            "options": {"temperature": self.temperature, "num_ctx": 8192},
        }
        try:
            resp = self._post("/api/chat", body)
        except LLMError as e:
            if "think" in str(e).lower():  # model doesn't support the think flag
                body.pop("think")
                resp = self._post("/api/chat", body)
            else:
                raise
        content = resp.get("message", {}).get("content", "")
        try:
            return json.loads(content)
        except json.JSONDecodeError as e:
            raise LLMError(f"Model returned non-JSON output: {content[:300]!r}") from e
