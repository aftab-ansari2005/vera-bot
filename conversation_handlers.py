"""Optional multi-turn entry point (challenge-brief.md §7.4).

respond(state, merchant_message) -> {action: send|wait|end, body?, cta?, wait_seconds?, rationale}

`state` is a dict: {conversation_id, merchant_id, customer_id?, from_role?, contexts?: {category, merchant,
trigger, customer}}. The live HTTP server keeps this state itself; this wrapper is for offline use.
"""
from __future__ import annotations

from vera.engine import ContextStore
from vera.conversation import ConversationManager

_store = ContextStore()
_mgr = ConversationManager(_store)


def respond(state: dict, merchant_message: str) -> dict:
    ctx = state.get("contexts") or {}
    for scope in ("category", "merchant", "trigger", "customer"):
        obj = ctx.get(scope)
        if isinstance(obj, dict):
            cid = obj.get("slug") or obj.get("merchant_id") or obj.get("customer_id") or obj.get("id")
            if cid:
                _store.put(scope, cid, int(state.get("version", 1)), obj)
    cid = state.get("conversation_id", "conv_offline")
    trg = ctx.get("trigger") or {}
    if trg and not _mgr.exists(cid):
        _mgr.start(cid, state.get("merchant_id"), state.get("customer_id"), trg, state.get("last_bot_body", ""),
                   "merchant_on_behalf" if state.get("customer_id") else "vera")
    return _mgr.respond({"conversation_id": cid, "merchant_id": state.get("merchant_id"),
                         "customer_id": state.get("customer_id"), "from_role": state.get("from_role", "merchant"),
                         "message": merchant_message})
