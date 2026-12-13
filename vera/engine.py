"""Stateful engine behind the HTTP API: versioned context store, tick planner, reply router."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

from .composer import compose
from .conversation import ConversationManager
from .util import g, parse_dt

SCOPES = ("category", "merchant", "customer", "trigger")
MAX_ACTIONS = 20


class ContextStore:
    def __init__(self):
        self.lock = threading.RLock()
        self.data: dict[tuple[str, str], dict] = {}

    def put(self, scope: str, cid: str, version: int, payload: dict) -> tuple[int, dict]:
        with self.lock:
            cur = self.data.get((scope, cid))
            if cur and version < cur["version"]:
                return 409, {"accepted": False, "reason": "stale_version", "current_version": cur["version"]}
            if cur and version == cur["version"]:
                # Idempotent re-post of the same version: no-op.
                return 200, {"accepted": True, "ack_id": f"ack_{scope}_{cid}_v{version}", "noop": True,
                             "stored_at": cur["stored_at"]}
            stored_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            self.data[(scope, cid)] = {"version": version, "payload": payload, "stored_at": stored_at}
            return 200, {"accepted": True, "ack_id": f"ack_{scope}_{cid}_v{version}", "stored_at": stored_at}

    def get(self, scope: str, cid: Optional[str]) -> Optional[dict]:
        if not cid:
            return None
        with self.lock:
            rec = self.data.get((scope, cid))
            return rec["payload"] if rec else None

    def counts(self) -> dict:
        with self.lock:
            out = {s: 0 for s in SCOPES}
            for (scope, _), _ in self.data.items():
                out[scope] = out.get(scope, 0) + 1
            return out

    def clear(self):
        with self.lock:
            self.data.clear()


class Engine:
    def __init__(self):
        self.started = time.time()
        self.store = ContextStore()
        self.convs = ConversationManager(self.store)
        self.lock = threading.RLock()
        self.sent_keys: set[str] = set()

    # ------------------------------------------------------------------ context
    def push_context(self, body: Any) -> tuple[int, dict]:
        if not isinstance(body, dict):
            return 400, {"accepted": False, "reason": "invalid_body", "details": "expected a JSON object"}
        scope, cid, version, payload = body.get("scope"), body.get("context_id"), body.get("version"), body.get("payload")
        if scope not in SCOPES:
            return 400, {"accepted": False, "reason": "invalid_scope", "details": f"scope must be one of {SCOPES}"}
        if not cid or not isinstance(cid, str):
            return 400, {"accepted": False, "reason": "invalid_context_id", "details": "context_id required"}
        try:
            version = int(version)
        except (TypeError, ValueError):
            return 400, {"accepted": False, "reason": "invalid_version", "details": "version must be an integer"}
        if not isinstance(payload, dict):
            return 400, {"accepted": False, "reason": "invalid_payload", "details": "payload must be an object"}
        return self.store.put(scope, cid, version, payload)

    # --------------------------------------------------------------------- tick
    def _resolve(self, trigger: dict):
        mid = trigger.get("merchant_id") or g(trigger, "payload", "merchant_id")
        merchant = self.store.get("merchant", mid)
        if not merchant:
            return None
        slug = merchant.get("category_slug") or g(trigger, "payload", "category")
        category = self.store.get("category", slug)
        if not category:
            return None
        cust_id = trigger.get("customer_id") or g(trigger, "payload", "customer_id")
        customer = self.store.get("customer", cust_id) if cust_id else None
        return mid, merchant, category, cust_id, customer

    def tick(self, body: Any) -> dict:
        body = body if isinstance(body, dict) else {}
        now = parse_dt(body.get("now")) or datetime.now(timezone.utc)
        ids = []
        for t in body.get("available_triggers") or []:
            if isinstance(t, str) and t not in ids:
                ids.append(t)
        candidates = []
        for tid in ids:
            trg = self.store.get("trigger", tid)
            if not trg:
                continue
            trg = dict(trg)
            trg.setdefault("id", tid)
            res = self._resolve(trg)
            if not res:
                continue
            mid, merchant, category, cust_id, customer = res
            sup = trg.get("suppression_key") or f"{trg.get('kind')}:{mid}:{tid}"
            with self.lock:
                if sup in self.sent_keys:
                    continue
            if mid in self.convs.opted_out:
                continue
            if trg.get("scope") == "customer" and cust_id and not customer:
                continue  # customer context not pushed yet; wait for it rather than guess
            candidates.append((-(trg.get("urgency") or 0), tid, trg, mid, merchant, category, cust_id, customer, sup))
        candidates.sort(key=lambda c: (c[0], c[1]))

        actions, busy = [], set()
        for _, tid, trg, mid, merchant, category, cust_id, customer, sup in candidates:
            if len(actions) >= MAX_ACTIONS:
                break
            out = compose(category, merchant, trg, customer, now=now)
            recipient = (mid, cust_id if out["send_as"] == "merchant_on_behalf" else None)
            if recipient in busy:
                continue  # one message per recipient per tick — restraint over spam
            busy.add(recipient)
            conv_id = f"conv_{mid}_{tid}"
            if self.convs.exists(conv_id):
                continue
            with self.lock:
                self.sent_keys.add(sup)
            self.convs.start(conv_id, mid, cust_id if out["send_as"] == "merchant_on_behalf" else None, trg,
                             out["body"], out["send_as"])
            actions.append({
                "conversation_id": conv_id,
                "merchant_id": mid,
                "customer_id": cust_id if out["send_as"] == "merchant_on_behalf" else None,
                "send_as": out["send_as"],
                "trigger_id": tid,
                "template_name": out["template_name"],
                "template_params": out["template_params"],
                "body": out["body"],
                "cta": out["cta"],
                "suppression_key": out["suppression_key"],
                "rationale": out["rationale"],
            })
        return {"actions": actions}

    # -------------------------------------------------------------------- reply
    def reply(self, body: Any) -> tuple[int, dict]:
        if not isinstance(body, dict) or not body.get("conversation_id"):
            return 400, {"error": "conversation_id required"}
        return 200, self.convs.respond(body)

    # ------------------------------------------------------------------- health
    def healthz(self) -> dict:
        return {"status": "ok", "uptime_seconds": int(time.time() - self.started),
                "contexts_loaded": self.store.counts()}

    def teardown(self) -> dict:
        self.store.clear()
        self.convs.reset()
        with self.lock:
            self.sent_keys.clear()
        return {"ok": True, "wiped": True}
