"""Submission entry point required by challenge-brief.md §7.1.

compose(category, merchant, trigger, customer) -> {body, cta, send_as, suppression_key, rationale}
Deterministic (no randomness, no LLM in this path) and runs in milliseconds.
"""
from __future__ import annotations

from vera.composer import compose as _compose


def compose(category: dict, merchant: dict, trigger: dict, customer: dict | None = None) -> dict:
    out = _compose(category, merchant, trigger, customer)
    return {k: out[k] for k in ("body", "cta", "send_as", "suppression_key", "rationale")}
