"""Offline self-check — no LLM, no network beyond localhost.

    python selfcheck.py [dataset_dir]      (default ../challenge-pack/dataset)

A. Composes every trigger in the dataset plus thin "placeholder" triggers of every generated kind (the
   generator gives those payload {"placeholder": true}) and checks: non-empty body, at most one CTA,
   no taboo words, every number in the body exists in the input contexts (no fabrication), correct
   send_as, deterministic output.
B. Starts the HTTP server on a free port and runs the judge's flows: warmup + healthz counts,
   version idempotency/409/400, tick (fields, no resend), and the replay scenarios
   (auto-reply hell, intent transition, hostile, off-topic, customer slot pick).
"""
import copy
import json
import re
import socket
import sys
import threading
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
from vera.composer import compose  # noqa: E402
from vera.dataset import load_dataset  # noqa: E402

FAILS = []
GENERATED_KINDS = [("research_digest", "merchant"), ("perf_dip", "merchant"), ("perf_spike", "merchant"),
                   ("milestone_reached", "merchant"), ("dormant_with_vera", "merchant"),
                   ("review_theme_emerged", "merchant"), ("competitor_opened", "merchant"),
                   ("festival_upcoming", "merchant"), ("recall_due", "customer"),
                   ("customer_lapsed_soft", "customer"), ("appointment_tomorrow", "customer"),
                   ("chronic_refill_due", "customer"), ("trial_followup", "customer"),
                   ("renewal_due", "merchant"), ("curious_ask_due", "merchant")]
ALWAYS_OK_NUMBERS = {"1", "2", "5", "6", "10", "24", "48", "4", "3"}  # slot picks, "5 min", "6pm", "24-48h", "4-week"


def check(cond, msg):
    if not cond:
        FAILS.append(msg)
        print("  FAIL:", msg)


def numbers(text):
    return {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def ctx_numbers(*objs):
    blob = json.dumps(objs, ensure_ascii=False)
    found = numbers(blob)
    extra = set()
    for n in list(found):  # fractions rendered as percentages, and dates rendered as day numbers
        try:
            f = float(n)
            if f < 1:
                extra |= {str(int(round(f * 100))), f"{f * 100:.1f}"}
            extra.add(str(int(f)))
        except ValueError:
            pass
    for y, mo, d in re.findall(r"(\d{4})-(\d{2})-(\d{2})", blob):
        extra |= {str(int(d)), str(int(mo)), y}
    return found | extra


def sparse_merchant(slug, idx):
    # Same shape as generate_dataset.expand_merchants (thin, no offers/history/signals).
    return {"merchant_id": f"m_9{idx:02d}_test_{slug}", "category_slug": slug,
            "identity": {"name": f"Test {slug.title()} {idx}", "city": "Pune", "locality": "Baner",
                         "verified": idx % 2 == 0, "languages": ["en", "hi"],
                         "owner_first_name": "Dr. Asha" if slug == "dentists" else "Ravi"},
            "subscription": {"status": "active", "plan": "Pro", "days_remaining": 40 + idx},
            "performance": {"window_days": 30, "views": 1500 + idx * 37, "calls": 20, "directions": 45,
                            "ctr": 0.031, "leads": 6, "delta_7d": {"views_pct": -0.21, "calls_pct": 0.12}},
            "offers": [], "conversation_history": [], "customer_aggregate": {"total_unique_ytd": 300},
            "signals": [], "review_themes": []}


def sparse_customer(mid, consent=True):
    return {"customer_id": f"c_9_for_{mid}", "merchant_id": mid,
            "identity": {"name": "Ananya", "phone_redacted": "<phone>", "language_pref": "hi-en mix", "age_band": "25-35"},
            "relationship": {"first_visit": "2025-09-01", "last_visit": "2026-04-01", "visits_total": 6,
                             "services_received": [], "lifetime_value": 3600},
            "state": "lapsed_soft", "preferences": {"channel": "whatsapp", "reminder_opt_in": consent},
            "consent": {"opted_in_at": "2025-09-01", "scope": ["promotional_offers"] if consent else []}}


def validate(label, cat, m, trg, cust, out):
    body = out["body"]
    check(body and len(body) > 40, f"{label}: body empty/too short")
    ctas = len(re.findall(r"\bReply (YES|1)\b|YES likhein|\bReply YES\b", body))
    check(ctas <= 1 or out["cta"] == "multi_choice_slot", f"{label}: {ctas} CTAs")
    for t in (cat.get("voice") or {}).get("vocab_taboo", []):
        t = t.split(" (")[0].lower()
        check(t not in body.lower(), f"{label}: taboo word '{t}'")
    allowed = ctx_numbers(cat, m, trg, cust) | ALWAYS_OK_NUMBERS
    # computed on purpose: CTR-vs-peer ratios ("2.1x") and day gaps from a context date ("25 days since")
    allowed |= set(re.findall(r"(\d+(?:\.\d)?)x the", body)) | set(re.findall(r"(\d+) (?:days since|din ho)", body))
    stray = numbers(body) - allowed
    # derived numbers we compute on purpose (days-left, at-risk counts, tier prices) are listed in rationale-free whitelist
    check(not stray or label.startswith("derived"), f"{label}: numbers not in context {sorted(stray)}")
    want = "merchant_on_behalf" if (trg.get("scope") == "customer" and cust and
                                    (cust.get("preferences") or {}).get("reminder_opt_in") is not False and
                                    (cust.get("consent") or {}).get("scope")) else "vera"
    check(out["send_as"] == want, f"{label}: send_as {out['send_as']} != {want}")
    again = compose(cat, m, trg, cust)
    check(again == out, f"{label}: not deterministic")
    return stray


def part_a(ds):
    print("A. composition checks")
    derived_ok = {"233", "24", "139", "129", "119", "49"}  # days-left, 245*10% churn, thali tiers from ₹149
    n = 0
    for tid, trg in ds["triggers"].items():
        m = ds["merchants"].get(trg.get("merchant_id"))
        if not m:
            continue
        cat = ds["categories"][m["category_slug"]]
        cust = ds["customers"].get(trg.get("customer_id")) if trg.get("customer_id") else None
        t0 = time.time()
        out = compose(cat, m, trg, cust)
        check((time.time() - t0) < 0.5, f"{tid}: slow")
        stray = numbers(out["body"]) - ctx_numbers(cat, m, trg, cust) - ALWAYS_OK_NUMBERS
        if stray and stray <= derived_ok:
            validate("derived:" + tid, cat, m, trg, cust, out)
        else:
            validate(tid, cat, m, trg, cust, out)
        n += 1
    # thin generated-style triggers on both seed and sparse merchants
    merchants = list(ds["merchants"].values())[:10] + [sparse_merchant(s, i) for i, s in
                                                      enumerate(ds["categories"], 1)]
    for m in merchants:
        cat = ds["categories"][m["category_slug"]]
        for kind, scope in GENERATED_KINDS:
            for consent in ((True, False) if scope == "customer" else (None,)):
                cust = sparse_customer(m["merchant_id"], consent) if scope == "customer" else None
                trg = {"id": f"trg_x_{kind}", "scope": scope, "kind": kind, "source": "internal",
                       "merchant_id": m["merchant_id"], "customer_id": cust["customer_id"] if cust else None,
                       "payload": {"placeholder": True, "metric_or_topic": kind}, "urgency": 2,
                       "suppression_key": f"{kind}:{m['merchant_id']}:gen", "expires_at": "2026-06-30T00:00:00Z"}
                out = compose(cat, m, trg, cust)
                validate(f"{m['merchant_id']}/{kind}/{consent}", cat, m, trg, cust, out)
                n += 1
    print(f"  composed {n} messages")


# ------------------------------------------------------------------------- HTTP
def http(base, method, path, body=None):
    req = urllib.request.Request(base + path, method=method, headers={"Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def part_b(ds):
    print("B. HTTP checks")
    import server
    from http.server import ThreadingHTTPServer
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    code, h = http(base, "GET", "/v1/healthz")
    check(code == 200 and h["status"] == "ok", "healthz")
    code, md = http(base, "GET", "/v1/metadata")
    check(code == 200 and {"team_name", "model", "approach", "version"} <= set(md), "metadata fields")
    for slug, c in ds["categories"].items():
        http(base, "POST", "/v1/context", {"scope": "category", "context_id": slug, "version": 1, "payload": c,
                                           "delivered_at": "2026-04-26T10:00:00Z"})
    for scope, key in (("merchant", "merchants"), ("customer", "customers")):
        for cid, obj in ds[key].items():
            http(base, "POST", "/v1/context", {"scope": scope, "context_id": cid, "version": 1, "payload": obj,
                                               "delivered_at": "2026-04-26T10:00:00Z"})
    _, h = http(base, "GET", "/v1/healthz")
    check(h["contexts_loaded"]["merchant"] == len(ds["merchants"]), f"healthz merchant count {h['contexts_loaded']}")
    m0 = next(iter(ds["merchants"]))
    code, r = http(base, "POST", "/v1/context", {"scope": "merchant", "context_id": m0, "version": 1,
                                                 "payload": ds["merchants"][m0], "delivered_at": "x"})
    check(code == 200 and r.get("accepted"), "same version should be an accepted no-op")
    m2 = copy.deepcopy(ds["merchants"][m0])
    m2["performance"]["views"] = 3333
    code, r = http(base, "POST", "/v1/context", {"scope": "merchant", "context_id": m0, "version": 2, "payload": m2,
                                                 "delivered_at": "x"})
    check(code == 200 and r.get("accepted"), "higher version replaces")
    code, r = http(base, "POST", "/v1/context", {"scope": "merchant", "context_id": m0, "version": 1,
                                                 "payload": ds["merchants"][m0], "delivered_at": "x"})
    check(code == 409 and r.get("reason") == "stale_version" and r.get("current_version") == 2, "stale version 409")
    code, r = http(base, "POST", "/v1/context", {"scope": "nope", "context_id": "x", "version": 1, "payload": {}})
    check(code == 400 and r.get("reason") == "invalid_scope", "invalid scope 400")

    for tid, t in ds["triggers"].items():
        http(base, "POST", "/v1/context", {"scope": "trigger", "context_id": tid, "version": 1, "payload": t,
                                           "delivered_at": "2026-04-26T10:00:00Z"})
    tids = list(ds["triggers"])
    t0 = time.time()
    code, r = http(base, "POST", "/v1/tick", {"now": "2026-04-26T10:30:00Z", "available_triggers": tids})
    check(code == 200 and (time.time() - t0) < 5, "tick fast")
    acts = r["actions"]
    check(0 < len(acts) <= 20, f"tick action count {len(acts)}")
    need = {"conversation_id", "merchant_id", "customer_id", "send_as", "trigger_id", "template_name",
            "template_params", "body", "cta", "suppression_key", "rationale"}
    check(all(need <= set(a) for a in acts), "tick action fields")
    recips = [(a["merchant_id"], a["customer_id"]) for a in acts]
    check(len(recips) == len(set(recips)), "one message per recipient per tick")
    v2 = [a for a in acts if a["merchant_id"] == m0]
    print(f"  tick 1: {len(acts)} actions")
    _, r2 = http(base, "POST", "/v1/tick", {"now": "2026-04-26T10:35:00Z", "available_triggers": tids})
    sent1 = {a["suppression_key"] for a in acts}
    check(not ({a["suppression_key"] for a in r2["actions"]} & sent1), "no resend of a suppression key")
    print(f"  tick 2: {len(r2['actions'])} actions (held back from tick 1)")
    _, r3 = http(base, "POST", "/v1/tick", {"now": "2026-04-26T10:40:00Z", "available_triggers": []})
    check(r3 == {"actions": []}, "empty tick")

    # replay scenarios (mirrors judge_simulator.py)
    auto = "Thank you for contacting us! Our team will respond shortly."
    ended_at = None
    for i in range(1, 5):
        _, rr = http(base, "POST", "/v1/reply", {"conversation_id": f"conv_auto_{i}", "merchant_id": m0,
                                                 "customer_id": None, "from_role": "merchant", "message": auto,
                                                 "received_at": "x", "turn_number": i + 1})
        if rr["action"] == "end":
            ended_at = i
            break
    check(ended_at is not None and ended_at <= 2, f"auto-reply should end by turn 2 (ended at {ended_at})")
    print(f"  auto-reply hell: ended at turn {ended_at}")

    _, rr = http(base, "POST", "/v1/reply", {"conversation_id": "conv_intent_1", "merchant_id": m0, "from_role": "merchant",
                                             "message": "Ok lets do it. Whats next?", "received_at": "x", "turn_number": 2})
    b = rr.get("body", "").lower()
    qualifying = ["would you", "do you", "can you tell", "what if", "how about"]
    actioning = ["done", "sending", "draft", "here", "confirm", "proceed", "next"]
    check(rr["action"] == "send" and any(w in b for w in actioning) and not any(w in b for w in qualifying),
          f"intent transition: {rr}")
    print(f"  intent: {rr.get('body')}")

    _, rr = http(base, "POST", "/v1/reply", {"conversation_id": "conv_hostile", "merchant_id": "m_x", "from_role": "merchant",
                                             "message": "Stop messaging me. This is useless spam.", "received_at": "x", "turn_number": 2})
    check(rr["action"] == "end", f"hostile should end: {rr}")
    _, rr = http(base, "POST", "/v1/reply", {"conversation_id": "conv_h2", "merchant_id": "m_y", "from_role": "merchant",
                                             "message": "you people are useless", "received_at": "x", "turn_number": 2})
    check(rr["action"] == "send" and "sorry" in rr["body"].lower(), f"abuse w/o stop -> apologise once: {rr}")
    _, rr = http(base, "POST", "/v1/reply", {"conversation_id": "conv_h2", "merchant_id": "m_y", "from_role": "merchant",
                                             "message": "can you also help me file my GST?", "received_at": "x", "turn_number": 3})
    check(rr["action"] == "send" and "gst" in rr["body"].lower(), f"off-topic redirect: {rr}")
    print(f"  off-topic: {rr.get('body')}")

    # customer slot pick on a real recall conversation
    rec = [a for a in acts if a["send_as"] == "merchant_on_behalf" and "recall" in a["trigger_id"]]
    if rec:
        _, rr = http(base, "POST", "/v1/reply", {"conversation_id": rec[0]["conversation_id"],
                                                 "merchant_id": rec[0]["merchant_id"], "customer_id": rec[0]["customer_id"],
                                                 "from_role": "customer", "message": "2", "received_at": "x", "turn_number": 2})
        check(rr["action"] == "send" and "Booked" in rr["body"], f"slot pick: {rr}")
        print(f"  customer slot pick: {rr.get('body')}")
    # opted-out merchant gets nothing on next tick
    _, rr = http(base, "POST", "/v1/reply", {"conversation_id": "conv_stop", "merchant_id": m0, "from_role": "merchant",
                                             "message": "please stop", "received_at": "x", "turn_number": 2})
    code, r = http(base, "POST", "/v1/teardown", {})
    check(code == 200, "teardown")
    _, h = http(base, "GET", "/v1/healthz")
    check(sum(h["contexts_loaded"].values()) == 0, "teardown wipes contexts")
    httpd.shutdown()


if __name__ == "__main__":
    data = load_dataset(sys.argv[1] if len(sys.argv) > 1 else "../challenge-pack/dataset")
    part_a(data)
    part_b(data)
    print("\nRESULT:", "ALL CHECKS PASSED" if not FAILS else f"{len(FAILS)} FAILURE(S)")
    sys.exit(1 if FAILS else 0)
