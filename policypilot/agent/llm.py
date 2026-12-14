"""Claude API client with an on-disk response cache.

Every request body is hashed; a repeated request (same model, prompt, tools, history) is served
from store/llm_cache/ instead of being sent again. Re-running the eval after a change that does
not touch a question's requests therefore costs nothing.

Credentials: ANTHROPIC_API_KEY from .env at the repo root (never committed), or any credential
the SDK finds on its own (e.g. an `ant auth login` profile).
"""
from __future__ import annotations

import hashlib
import json
import threading
import time

import anthropic
from dotenv import load_dotenv

from ..paths import ROOT, STORE

MODEL = "claude-opus-5-5"
CACHE = STORE / "llm_cache"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
load_dotenv(ROOT / ".env")

_client: anthropic.Anthropic | None = None
_lock = threading.Lock()
USAGE = {"requests": 0, "cached": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0}


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(max_retries=4)
    return _client


def _key(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def create(**body) -> dict:
    """messages.create with refusal fallback and caching. Returns the response as a plain dict."""
    body.setdefault("model", MODEL)
    key = _key(body)
    path = CACHE / key[:2] / f"{key}.json"
    if path.exists():
        with _lock:
            USAGE["cached"] += 1
        return json.loads(path.read_text(encoding="utf-8"))
    t0 = time.time()
    resp = client().beta.messages.create(
        **body,
        betas=[FALLBACK_BETA],
        fallbacks="default",                 # a policy decline is retried on a fallback model, same call
        cache_control={"type": "ephemeral"},  # prompt caching of the stable prefix (system + tools + history)
    )
    out = resp.to_dict()
    out["_latency_s"] = round(time.time() - t0, 2)
    u = out.get("usage") or {}
    with _lock:
        USAGE["requests"] += 1
        USAGE["input"] += u.get("input_tokens") or 0
        USAGE["output"] += u.get("output_tokens") or 0
        USAGE["cache_read"] += u.get("cache_read_input_tokens") or 0
        USAGE["cache_write"] += u.get("cache_creation_input_tokens") or 0
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def cost_usd(u: dict = USAGE) -> float:
    """Opus 5.5 list prices: $4 / MTok input, $20 output, cache reads $0.20, cache writes 1.25x input."""
    return round((u["input"] * 4 + u["output"] * 20 + u["cache_read"] * 0.2 + u["cache_write"] * 5) / 1e6, 4)
