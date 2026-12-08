"""Webhook receiver for the Phase 0 spike (#212): logs what Kratos sends and
answers with whatever status was last set through POST /mode {"status": N}."""
import json
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

state = {"status": 200, "calls": []}


class Handler(BaseHTTPRequestHandler):
    def _reply(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._reply(200, state["calls"])

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/mode":
            state["status"] = json.loads(raw)["status"]
            state["calls"].clear()
            return self._reply(200, state)
        state["calls"].append({
            "path": self.path,
            "secret": self.headers.get("X-Kratos-Webhook-Secret"),
            "body": json.loads(raw or b"null"),
            "answered": state["status"],
            "at": round(time.time(), 2),
        })
        self._reply(state["status"], {} if state["status"] < 400 else {"error": "spike"})

    def log_message(self, *args):
        pass


HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
