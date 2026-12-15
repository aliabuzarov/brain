"""Generation interface and local Ollama implementation."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Protocol

from ..config import Config
from .ollama import LocalOllama


class LLM(Protocol):
    name: str

    def stream(self, system: str, prompt: str) -> Iterator[str]:
        """Yield the answer text incrementally."""
        ...


class OllamaLLM:
    def __init__(self, spec: str, cfg: Config):
        self.name = spec
        self._ollama = LocalOllama(spec, cfg)

    def verify(self) -> None:
        self._ollama.verify("completion")

    def stream(self, system: str, prompt: str) -> Iterator[str]:
        yield from self._ollama.stream(system, prompt)


def make_llm(spec: str, cfg: Config) -> OllamaLLM:
    return OllamaLLM(spec, cfg)
