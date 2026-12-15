"""Client for a trusted Ollama daemon on a direct loopback socket."""

from __future__ import annotations

import ipaddress
import json
import math
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal

import httpx

from ..config import Config


class LocalInferenceError(RuntimeError):
    """A user-facing diagnostic that contains no configuration values or request data."""


_ORIGIN = re.compile(r"http://(localhost|[0-9.]+|\[[0-9a-f:]+\])(?::([1-9][0-9]{0,4}))?/?")
_COMPONENT = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
_MODEL = re.compile(rf"(?:[A-Za-z0-9][A-Za-z0-9_-]*/)?({_COMPONENT})(?::({_COMPONENT}))?")
_DIGEST = re.compile(r"(?:sha256:)?[0-9a-f]{64}")
_DURATION_PART = re.compile(r"([0-9]+(?:\.[0-9]*)?|\.[0-9]+)(ns|us|µs|μs|ms|s|m|h)")
_DURATION = re.compile(rf"[+-]?(?:0|(?:{_DURATION_PART.pattern})+)")
_UNIT_NS = {"ns": 1, "us": 1_000, "µs": 1_000, "μs": 1_000, "ms": 1_000_000,
            "s": 10**9, "m": 60 * 10**9, "h": 3600 * 10**9}
_POLICY_ERROR = "Cannot verify that the local Ollama daemon has cloud features disabled."
_MODEL_ERROR = "Cannot verify the configured Ollama model as installed locally."
_INFERENCE_ERROR = "The local Ollama inference request failed."


def _loopback_origin(url: str) -> str:
    match = _ORIGIN.fullmatch(url) if isinstance(url, str) else None
    error = "ollama_url must be a direct HTTP loopback origin without credentials, paths or queries."
    if not match:
        raise LocalInferenceError(error)
    host, port = match.groups()
    if port and int(port) > 65535:
        raise LocalInferenceError(error)
    if host == "localhost":
        # Preserve the legacy default without relying on DNS or /etc/hosts.
        host = "127.0.0.1"
    literal = host.strip("[]")
    try:
        addr = ipaddress.ip_address(literal)
    except ValueError:
        raise LocalInferenceError(error) from None
    canonical = f"[{addr}]" if addr.version == 6 else str(addr)
    if not addr.is_loopback or host != canonical:
        raise LocalInferenceError(error)
    return f"http://{host}:{port}" if port else f"http://{host}"


def _local_tag(spec: str) -> str:
    provider, _, model = spec.partition(":") if isinstance(spec, str) else ("", "", "")
    if provider in {"openai", "anthropic"}:
        raise LocalInferenceError("Legacy cloud model providers are unsupported. Configure local Ollama models.")
    match = _MODEL.fullmatch(model) if provider == "ollama" else None
    if not match:
        raise LocalInferenceError("Inference models must use ollama:<local-model> with an optional exact tag.")
    name, tag = match.groups()
    tag = tag.lower() if tag else "latest"
    if name.lower().endswith("-cloud") or tag in {"cloud", "local"} or tag.endswith("-cloud"):
        raise LocalInferenceError("Ollama cloud or routing aliases are unsupported. Configure an installed local model tag.")
    return model if ":" in model else f"{model}:latest"


def _valid_duration(value: str) -> bool:
    if not _DURATION.fullmatch(value):
        return False
    # Go durations are signed 64-bit nanoseconds. Sum exact magnitudes without float rounding.
    remaining = 2**63 if value.startswith("-") else 2**63 - 1
    for quantity, unit in _DURATION_PART.findall(value):
        numerator, denominator = Decimal(quantity).as_integer_ratio()
        remaining -= numerator * _UNIT_NS[unit] // denominator
        if remaining < 0:
            return False
    return True


def validate_config(cfg: Config) -> str:
    if cfg.inference_config_error:
        raise LocalInferenceError(cfg.inference_config_error)
    _local_tag(cfg.embedder)
    _local_tag(cfg.llm)
    duration = cfg.keep_alive
    valid_duration = isinstance(duration, str) and _valid_duration(duration)
    # Ollama clamps negative seconds to indefinite and converts other seconds to int64 nanoseconds.
    valid_seconds = type(duration) in (int, float) and -sys.float_info.max <= duration < 2**63 / 1e9
    if not (valid_duration or valid_seconds):
        raise LocalInferenceError("keep_alive must be a duration string or a finite number of seconds.")
    return _loopback_origin(cfg.ollama_url)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON fields")
    return result


def _json_request(client: httpx.Client, method: str, path: str, error: str, **kwargs) -> dict:
    try:
        response = client.request(method, path, **kwargs)
        response.raise_for_status()
        data = response.json(object_pairs_hook=_unique_fields)
    except (httpx.HTTPError, ValueError, RecursionError):
        raise LocalInferenceError(error) from None
    if not isinstance(data, dict) or "error" in data:
        raise LocalInferenceError(error)
    return data


def _has_remote_fields(data: dict) -> bool:
    return any(data.get(key, "") != "" for key in ("remote_host", "remote_model"))


class LocalOllama:
    def __init__(self, spec: str, cfg: Config):
        self._origin = validate_config(cfg)
        self._tag = _local_tag(spec)
        # Ollama treats this suffix as a hard local routing constraint on the API request.
        self._model = f"{self._tag}:local"
        self._keep_alive = cfg.keep_alive

    @contextmanager
    def _verified(self, capability: str) -> Iterator[tuple[httpx.Client, list[str]]]:
        with httpx.Client(base_url=self._origin, trust_env=False, follow_redirects=False,
                          timeout=httpx.Timeout(600, connect=5)) as client:
            policy = _json_request(client, "GET", "/api/status", _POLICY_ERROR, timeout=3).get("cloud")
            if not isinstance(policy, dict):
                raise LocalInferenceError(_POLICY_ERROR)
            if policy.get("disabled") is False:
                raise LocalInferenceError("Ollama cloud features are enabled. Disable them in the Ollama daemon.")
            if policy.get("disabled") is not True or policy.get("source") not in ("env", "config", "both"):
                raise LocalInferenceError(_POLICY_ERROR)

            models = _json_request(client, "GET", "/api/tags", _MODEL_ERROR, timeout=3).get("models")
            if not isinstance(models, list) or any(not isinstance(item, dict) for item in models):
                raise LocalInferenceError(_MODEL_ERROR)
            matches = [item for item in models if self._tag in (item.get("name"), item.get("model"))]
            if len(matches) != 1:
                raise LocalInferenceError(_MODEL_ERROR)
            item = matches[0]
            digest = item.get("digest")
            if (item.get("name") != self._tag or item.get("model", self._tag) != self._tag
                    or not isinstance(digest, str) or not _DIGEST.fullmatch(digest) or _has_remote_fields(item)):
                raise LocalInferenceError(_MODEL_ERROR)

            metadata = _json_request(client, "POST", "/api/show", _MODEL_ERROR,
                                     json={"model": self._model}, timeout=3)
            capabilities = metadata.get("capabilities")
            if (_has_remote_fields(metadata) or not isinstance(capabilities, list)
                    or not all(isinstance(value, str) for value in capabilities) or capability not in capabilities):
                raise LocalInferenceError(_MODEL_ERROR)
            yield client, capabilities

    def verify(self, capability: str) -> None:
        with self._verified(capability):
            pass

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        with self._verified("embedding") as (client, _):
            response = _json_request(client, "POST", "/api/embed", _INFERENCE_ERROR, json={
                "model": self._model, "input": texts, "keep_alive": self._keep_alive, "truncate": True,
            })
        vectors = response.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise LocalInferenceError(_INFERENCE_ERROR)
        dim = len(vectors[0]) if isinstance(vectors[0], list) else 0
        if not dim or any(not isinstance(vector, list) or len(vector) != dim or any(
            type(value) not in (int, float) or abs(value) > 3.4e38 or not math.isfinite(value) for value in vector
        ) for vector in vectors):
            raise LocalInferenceError(_INFERENCE_ERROR)
        return vectors

    def stream(self, system: str, prompt: str) -> Iterator[str]:
        with self._verified("completion") as (client, capabilities):
            body = {
                "model": self._model, "stream": True, "keep_alive": self._keep_alive,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                # num_predict caps runaway generations (small models sometimes loop on CPU)
                "options": {"temperature": 0.2, "num_predict": 1024, "num_ctx": 8192},
            }
            if "thinking" in capabilities:
                body["think"] = False
            try:
                with client.stream("POST", "/api/chat", json=body) as response:
                    response.raise_for_status()
                    for line in response.iter_lines():
                        if not line:
                            continue
                        event = json.loads(line, object_pairs_hook=_unique_fields)
                        if not isinstance(event, dict) or "error" in event or _has_remote_fields(event):
                            raise LocalInferenceError(_INFERENCE_ERROR)
                        done = event.get("done", False)
                        if not isinstance(done, bool):
                            raise LocalInferenceError(_INFERENCE_ERROR)
                        message = event.get("message", {})
                        content = message.get("content", "") if isinstance(message, dict) else None
                        if not isinstance(content, str):
                            raise LocalInferenceError(_INFERENCE_ERROR)
                        if content:
                            yield content
                        if done:
                            return
                    raise LocalInferenceError("The local Ollama response ended before generation finished.")
            except (httpx.HTTPError, ValueError, RecursionError):
                raise LocalInferenceError(_INFERENCE_ERROR) from None
