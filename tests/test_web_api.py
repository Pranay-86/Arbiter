"""
Web interface: authentication, policy disclosure, changes and undo.

Covers the criticisms "no authentication, no session management" and
"build a UI for the audit log — let users see what happened, why, and
optionally undo it".
"""

import http.client
import json
import os
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

_PORT = 8793


class _FakeAgent:
    on_event = None
    cancel_requested = False
    last_trace = None

    def run(self, text):
        return "ok"


def run(t):
    from config.config_loader import cfg
    from core import journal
    from interface import web_server

    sandbox = Path(tempfile.mkdtemp())
    os.environ["ARBITER__LOGGING__LOG_DIR"] = str(sandbox / "logs")
    cfg.reload()
    journal._initialized = False

    web_server._agent = _FakeAgent()
    web_server._auth_token = "test-token-abc"
    srv = ThreadingHTTPServer(("127.0.0.1", _PORT), web_server.ArbiterHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(0.3)
    base = f"http://127.0.0.1:{_PORT}"

    def get(path, token=None):
        req = urllib.request.Request(base + path)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def post(path, payload, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", _PORT, timeout=10)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        conn.request("POST", path, json.dumps(payload), headers)
        resp = conn.getresponse()
        body = resp.read().decode()
        conn.close()
        return resp.status, body

    try:
        t.section("authentication")
        t.check("unauthenticated request rejected", get("/api/policy")[0] == 401)
        status, body = get("/api/policy", token="test-token-abc")
        t.check("bearer token accepted", status == 200, status)
        t.check("query-string token accepted",
                get("/api/policy?token=test-token-abc")[0] == 200)
        t.check("wrong token rejected", get("/api/policy", token="nope")[0] == 401)
        t.check("index stays public so the page can load", get("/")[0] == 200)

        t.section("policy disclosure")
        pol = json.loads(body)
        t.check("execution mode reported",
                pol.get("mode") in ("autonomous", "guarded", "dry_run", "readonly"), pol)
        t.check("filesystem jail reported", "filesystem_jail" in pol)
        t.check("write roots reported", isinstance(pol.get("write_roots"), list))
        t.check("auth state reported", pol.get("auth") is True)
        sb = pol.get("sandbox") or {}
        t.check("sandbox described", isinstance(sb, dict) and "mechanism" in sb, sb)
        t.check("sandbox states what it contains", "memory" in (sb.get("contains") or []))
        t.check("sandbox states what it does NOT contain",
                "network access" in (sb.get("does_not_contain") or []), sb)

        t.section("changes and undo over HTTP")
        target = sandbox / "web_undo.txt"
        target.write_text("ORIGINAL", encoding="utf-8")
        inv, rev = journal.plan_inverse("write_file", {"path": str(target)})
        target.write_text("CLOBBERED", encoding="utf-8")
        journal.record("write_file", {"path": str(target)}, inv, rev, task_id="WEB1")

        status, body = get("/api/changes", token="test-token-abc")
        rows = json.loads(body)
        t.check("changes listed", status == 200 and rows, rows[:1])
        t.check("reversibility exposed", rows[0].get("reversible") is True)
        t.check("tool name exposed", rows[0].get("tool") == "write_file")

        status, body = post("/api/undo", {"task_id": "WEB1"}, token="test-token-abc")
        result = json.loads(body)
        t.check("undo endpoint reports success", len(result.get("undone", [])) == 1, result)
        t.check("file restored through the API",
                target.read_text() == "ORIGINAL", target.read_text())
        t.check("undo requires authentication",
                post("/api/undo", {"count": 1})[0] == 401)

        # ---- notification handshake over HTTP --------------------------- #
        # The banner speaks in verbs and the store speaks in statuses. A
        # mismatch here is invisible in unit tests and shows up as "Later"
        # silently destroying the notice, so it is checked end to end.
        t.section("completion notices")
        from core import notifications
        notifications._PATH = sandbox / "notifications.json"
        note = notifications.push("mission", "Research complete: EEG",
                                  "6 findings", body="THE REPORT",
                                  ref="mtest", path="/tmp/r.docx")

        status, body = get("/api/notifications", token="test-token-abc")
        payload = json.loads(body)
        t.check("unread notices served", status == 200
                and len(payload.get("unread", [])) == 1, payload.get("unread"))
        t.check("body travels with the notice",
                payload["unread"][0].get("body") == "THE REPORT")
        t.check("proactive line offered", bool(payload.get("line")), payload.get("line"))

        status, body = post("/api/notifications", {"action": "later", "id": note["id"]},
                            token="test-token-abc")
        t.check("'later' accepted", status == 200, body)
        t.check("'later' keeps it pending, does not delete it",
                len(notifications.unread()) == 1, notifications.unread())

        post("/api/notifications", {"action": "view", "id": note["id"]},
             token="test-token-abc")
        t.check("'view' clears it", len(notifications.unread()) == 0)
        t.check("notices require authentication",
                get("/api/notifications")[0] == 401)

        # ---- standing interests ----------------------------------------- #
        t.section("standing interests")
        from agent import interests
        interests._PATH = sandbox / "interests.json"
        status, body = post("/api/interests", {"action": "add", "topic": "EU AI Act"},
                            token="test-token-abc")
        t.check("interest added", status == 200
                and json.loads(body).get("topic") == "EU AI Act", body)
        status, body = get("/api/interests", token="test-token-abc")
        rows = json.loads(body)
        t.check("interest listed", status == 200 and len(rows) == 1, rows)
        t.check("field the GUI reads is present", "hits" in rows[0], sorted(rows[0]))
        post("/api/interests", {"action": "remove", "topic": "EU AI Act"},
             token="test-token-abc")
        t.check("interest removed",
                len(json.loads(get("/api/interests", token="test-token-abc")[1])) == 0)

        # ---- "Finish now" must produce the report ------------------------ #
        # The regression the user actually hit: this button closed the
        # mission and wrote nothing.
        t.section("finish now")
        status, body = post("/api/missions", {"action": "finish", "id": "nope"},
                            token="test-token-abc")
        t.check("finish action is routed, not rejected as unknown",
                "unknown action" not in body, body)
    finally:
        srv.shutdown()
        web_server._auth_token = None
        os.environ.pop("ARBITER__LOGGING__LOG_DIR", None)
        cfg.reload()
        journal._initialized = False
        shutil.rmtree(str(sandbox), ignore_errors=True)
