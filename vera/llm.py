"""Optional LLM fallback for open merchant questions in /v1/reply.

Off unless ANTHROPIC_API_KEY is set. Deterministic: temperature 0 + an in-process cache keyed on the
inputs. Every answer is validated: it may only use numbers that appear in the pushed contexts, must
avoid the category's taboo words, and must stay short; otherwise the caller falls back to a rule reply.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from typing import Optional

from .util import g

MODEL = os.environ.get("VERA_LLM_MODEL", "claude-sonnet-5-5")
TIMEOUT_S = float(os.environ.get("VERA_LLM_TIMEOUT", "18"))
_cache: dict[str, Optional[str]] = {}

SYSTEM = """You are Vera, magicpin's WhatsApp assistant for Indian local merchants.
Answer the merchant's question in 1-3 short sentences, then end with exactly one call to action.
Use ONLY facts present in the JSON context. If the answer is not in the context, say you'll check and
offer the next concrete step instead. Never invent numbers, prices, names, studies or competitors.
Peer/colleague tone, no hype, no greeting, no self-introduction. {lang}"""


def enabled() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*\.?\d*", text or "")}


def _call(system: str, prompt: str) -> Optional[str]:
    body = {"model": MODEL, "max_tokens": 300, "temperature": 0, "system": system,
            "messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01",
                 "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            data = json.loads(r.read().decode("utf-8"))
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
        return None


def answer(question: str, category: dict, merchant: dict, trigger: dict, said: list[str],
           hindi: bool = False) -> Optional[str]:
    if not enabled():
        return None
    ctx = {"merchant": {k: merchant.get(k) for k in ("identity", "subscription", "performance", "offers",
                                                      "customer_aggregate", "signals", "review_themes")},
           "category": {k: category.get(k) for k in ("slug", "offer_catalog", "peer_stats", "digest")},
           "trigger": trigger, "vera_already_said": said[-3:]}
    ctx_json = json.dumps(ctx, ensure_ascii=False, default=str)
    lang = "Reply in natural Hindi-English code-mix (Roman script)." if hindi else "Reply in English."
    key = hashlib.sha256((question + ctx_json + lang).encode("utf-8")).hexdigest()
    if key in _cache:
        return _cache[key]
    out = _call(SYSTEM.format(lang=lang), f"CONTEXT:\n{ctx_json}\n\nMERCHANT ASKED: {question}")
    if out:
        allowed = _numbers(ctx_json) | _numbers(question) | {"1", "2", "5", "10", "24", "48"}
        taboos = [str(t).split(" (")[0].lower() for t in g(category, "voice", "vocab_taboo") or []]
        if (_numbers(out) - allowed) or any(t and t in out.lower() for t in taboos) or len(out) > 600:
            out = None
    _cache[key] = out
    return out
