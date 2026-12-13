"""Vera bot HTTP server — standard library only, no installs needed.

    python server.py            # listens on $PORT (default 8080)

Endpoints: POST /v1/context, POST /v1/tick, POST /v1/reply, GET /v1/healthz, GET /v1/metadata,
           POST /v1/teardown (optional, wipes state)
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from vera import llm
from vera.engine import Engine

# --- Fill these in before you submit (or set the env vars on your host) -----------------------
METADATA = {
    "team_name": (os.environ.get("VERA_TEAM_NAME") or "Aftab (23/CS/031)"),
    "team_members": [m.strip() for m in (os.environ.get("VERA_TEAM_MEMBERS") or "Aftab (23/CS/031)").split(",")],
    "contact_email": (os.environ.get("VERA_CONTACT_EMAIL") or "aftab_23cs031@dtu.ac.in"),
    "version": "1.0.0",
    "submitted_at": os.environ.get("VERA_SUBMITTED_AT", "2026-12-13T00:00:00Z"),
}
MAX_BODY = 600 * 1024  # judge caps context payloads at 500 KB

ENGINE = Engine()  


def metadata() -> dict:
    return {**METADATA,
            "model": (f"{llm.MODEL} (reply Q&A only) + deterministic composer" if llm.enabled()
                      else "deterministic rule-based composer (no LLM)"),
            "approach": ("Trigger-routed deterministic composer: one handler per trigger kind reads only the "
                         "pushed category/merchant/trigger/customer contexts, falls back to the merchant's "
                         "strongest real signal when a payload is thin, enforces single CTA + taboo filter + "
                         "consent; rule-based multi-turn router (auto-reply detection, intent->action, opt-out, "
                         "off-topic redirect).")}


class Handler(BaseHTTPRequestHandler):
    server_version = "VeraBot/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quieter logs: one line per request
        sys.stderr.write("%s %s\n" % (self.command, self.path))

    def _send(self, code: int, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("payload too large")
        raw = self.rfile.read(n) if n else b""
        return json.loads(raw.decode("utf-8")) if raw else {}

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        if path == "/v1/healthz":
            return self._send(200, ENGINE.healthz())
        if path == "/v1/metadata":
            return self._send(200, metadata())
        if path in ("", "/"):
            return self._send(200, {"service": "vera-bot", "endpoints": ["/v1/healthz", "/v1/metadata",
                                    "/v1/context", "/v1/tick", "/v1/reply"]})
        return self._send(404, {"error": "not_found"})

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as e:
            return self._send(400, {"accepted": False, "reason": "malformed_json", "details": str(e)})
        try:
            if path == "/v1/context":
                code, out = ENGINE.push_context(body)
                return self._send(code, out)
            if path == "/v1/tick":
                return self._send(200, ENGINE.tick(body))
            if path == "/v1/reply":
                code, out = ENGINE.reply(body)
                return self._send(code, out)
            if path == "/v1/teardown":
                return self._send(200, ENGINE.teardown())
            return self._send(404, {"error": "not_found"})
        except Exception as e:  # never crash the server; tick degrades to no actions
            traceback.print_exc()
            if path == "/v1/tick":
                return self._send(200, {"actions": []})
            if path == "/v1/reply":
                return self._send(200, {"action": "wait", "wait_seconds": 600,
                                        "rationale": f"internal error ({type(e).__name__}); backing off"})
            return self._send(500, {"error": type(e).__name__})


def main():
    port = int(os.environ.get("PORT", "8080"))
    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Vera bot listening on http://0.0.0.0:{port}  (LLM {'on: ' + llm.MODEL if llm.enabled() else 'off'})")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
