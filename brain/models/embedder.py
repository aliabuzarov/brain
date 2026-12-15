"""Embedding interface and local Ollama implementation."""

from __future__ import annotations

from typing import Protocol

from ..config import Config
from .ollama import LocalOllama


class Embedder(Protocol):
    name: str  # full spec, e.g. "ollama:bge-m3" — stored in the DB to detect model changes

    @property
    def dim(self) -> int: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class OllamaEmbedder:
    def __init__(self, cfg: Config):
        self.name = cfg.embedder
        self._ollama = LocalOllama(self.name, cfg)
        self._dim: int | None = None

    def verify(self) -> None:
        self._ollama.verify("embedding")

    @property
    def dim(self) -> int:
        if self._dim is None:
            self._dim = len(self.embed(["dimension probe"])[0])
        return self._dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = self._ollama.embed(texts)
        if vectors:
            self._dim = len(vectors[0])
        return vectors


def make_embedder(cfg: Config) -> OllamaEmbedder:
    return OllamaEmbedder(cfg)
