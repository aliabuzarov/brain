"""Embedder interface + providers. Select with `embedder = "<provider>:<model>"` in config."""

from __future__ import annotations

from typing import Protocol

import httpx

from ..config import Config


class Embedder(Protocol):
    name: str  # full spec, e.g. "ollama:bge-m3" — stored in the DB to detect model changes

    @property
    def dim(self) -> int: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class OllamaEmbedder:
    def __init__(self, model: str, url: str, keep_alive: str):
        self.name = f"ollama:{model}"
        self.model, self.url, self.keep_alive = model, url, keep_alive
        self._dim: int | None = None
        self._http = httpx.Client(timeout=httpx.Timeout(600, connect=5))

    @property
    def dim(self) -> int:
        if self._dim is None:
            self._dim = len(self.embed(["dimension probe"])[0])
        return self._dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        r = self._http.post(f"{self.url}/api/embed", json={
            "model": self.model, "input": texts, "keep_alive": self.keep_alive, "truncate": True,
        })
        r.raise_for_status()
        vecs = r.json()["embeddings"]
        self._dim = len(vecs[0])
        return vecs


class OpenAIEmbedder:
    """Cloud embeddings — only used if the user explicitly sets embedder = "openai:..."."""

    def __init__(self, model: str, api_key: str):
        if not api_key:
            raise RuntimeError("embedder is openai:* but OPENAI_API_KEY is not set")
        self.name = f"openai:{model}"
        self.model = model
        self._dim: int | None = None
        self._http = httpx.Client(timeout=120, headers={"Authorization": f"Bearer {api_key}"})

    @property
    def dim(self) -> int:
        if self._dim is None:
            self._dim = len(self.embed(["dimension probe"])[0])
        return self._dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        r = self._http.post("https://api.openai.com/v1/embeddings",
                            json={"model": self.model, "input": texts})
        r.raise_for_status()
        vecs = [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
        self._dim = len(vecs[0])
        return vecs


def make_embedder(cfg: Config) -> Embedder:
    provider, _, model = cfg.embedder.partition(":")
    if provider == "ollama":
        return OllamaEmbedder(model, cfg.ollama_url, cfg.keep_alive)
    if provider == "openai":
        return OpenAIEmbedder(model, cfg.openai_api_key)
    raise ValueError(f"unknown embedder provider: {provider!r}")
