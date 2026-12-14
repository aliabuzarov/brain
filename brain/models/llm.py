"""LLM interface + providers. Select with `llm = "<provider>:<model>"` (local) or `cloud_llm`."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Protocol

import httpx

from ..config import Config


class LLM(Protocol):
    name: str

    def stream(self, system: str, prompt: str) -> Iterator[str]:
        """Yield the answer text incrementally."""
        ...


class OllamaLLM:
    def __init__(self, model: str, url: str, keep_alive: str):
        self.name = f"ollama:{model}"
        self.model, self.url, self.keep_alive = model, url, keep_alive
        self._http = httpx.Client(timeout=httpx.Timeout(600, connect=5))

    def _can_think(self) -> bool:
        r = self._http.post(f"{self.url}/api/show", json={"model": self.model})
        return r.is_success and "thinking" in r.json().get("capabilities", [])

    def stream(self, system: str, prompt: str) -> Iterator[str]:
        body = {
            "model": self.model, "stream": True, "keep_alive": self.keep_alive,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            # num_predict caps runaway generations (small models sometimes loop on CPU)
            "options": {"temperature": 0.2, "num_predict": 1024, "num_ctx": 8192},
        }
        if self._can_think():
            body["think"] = False  # reasoning traces are slow on CPU and not needed for RAG
        with self._http.stream("POST", f"{self.url}/api/chat", json=body) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if line:
                    msg = json.loads(line)
                    if "error" in msg:
                        raise RuntimeError(msg["error"])
                    if chunk := msg.get("message", {}).get("content"):
                        yield chunk


def _sse(r: httpx.Response) -> Iterator[dict]:
    for line in r.iter_lines():
        if line.startswith("data:") and (data := line[5:].strip()) and data != "[DONE]":
            yield json.loads(data)


class AnthropicLLM:
    def __init__(self, model: str, api_key: str):
        if not api_key:
            raise RuntimeError("cloud_llm is anthropic:* but ANTHROPIC_API_KEY is not set")
        self.name = f"anthropic:{model}"
        self.model = model
        self._http = httpx.Client(timeout=120, headers={
            "x-api-key": api_key, "anthropic-version": "2023-06-01"})

    def stream(self, system: str, prompt: str) -> Iterator[str]:
        body = {"model": self.model, "max_tokens": 2048, "stream": True, "system": system,
                "messages": [{"role": "user", "content": prompt}]}
        with self._http.stream("POST", "https://api.anthropic.com/v1/messages", json=body) as r:
            r.raise_for_status()
            for ev in _sse(r):
                if ev.get("type") == "content_block_delta" and ev["delta"].get("type") == "text_delta":
                    yield ev["delta"]["text"]


class OpenAILLM:
    def __init__(self, model: str, api_key: str):
        if not api_key:
            raise RuntimeError("cloud_llm is openai:* but OPENAI_API_KEY is not set")
        self.name = f"openai:{model}"
        self.model = model
        self._http = httpx.Client(timeout=120, headers={"Authorization": f"Bearer {api_key}"})

    def stream(self, system: str, prompt: str) -> Iterator[str]:
        body = {"model": self.model, "stream": True, "messages": [
            {"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        with self._http.stream("POST", "https://api.openai.com/v1/chat/completions", json=body) as r:
            r.raise_for_status()
            for ev in _sse(r):
                if ev.get("choices") and (text := ev["choices"][0]["delta"].get("content")):
                    yield text


def make_llm(spec: str, cfg: Config) -> LLM:
    provider, _, model = spec.partition(":")
    if provider == "ollama":
        return OllamaLLM(model, cfg.ollama_url, cfg.keep_alive)
    if provider == "anthropic":
        return AnthropicLLM(model, cfg.anthropic_api_key)
    if provider == "openai":
        return OpenAILLM(model, cfg.openai_api_key)
    raise ValueError(f"unknown LLM provider: {provider!r}")
