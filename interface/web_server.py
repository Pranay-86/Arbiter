"""
Arbiter web interface — backend.

Replaces the PyQt6 desktop GUI (`interface/gui_interface.py`, now legacy)
with a local web app styled after Claude's chat interface. Design goals:

  - **Zero new dependencies.** Built entirely on stdlib `http.server`.
    The old GUI required PyQt6 (a ~100MB wheel that can't even run in
    headless environments); this needs nothing beyond what `main.py`
    already needs, and the frontend is one self-contained HTML file
    (no CDN, works offline).
  - **Live progress.** The agent's new `on_event` hook streams
    reasoning/planning/tool activity to the browser over SSE while a
    response is being generated, so the UI can show "Running search_web…"
    activity in real time instead of a frozen spinner.
  - **Same persistence as before.** Reuses `interface/gui_store.py`
    unchanged — conversations saved by the old GUI appear in the new one.
  - **Surfaces the audit log, task graph, and citations** — closing the
    ROBUSTNESS_PLAN backlog item ("nothing surfaces them to the user yet")
    via /api/audit, /api/knowledge, and the per-message debug trace.

Threading model: one ThreadingHTTPServer; agent calls are serialized by
`_agent_lock` (the agent is not thread-safe, same constraint the Qt
worker-thread version had). A second /api/chat while one is running
returns 409 rather than queueing silently.

Security model: binds 127.0.0.1 only. This is a single-user local app —
no auth, same trust boundary as the desktop GUI it replaces.
"""

import hmac
import json
import queue
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from config.config_loader import cfg
from core.logger import get_logger
from interface import gui_store

logger = get_logger("web_server")

_STATIC_DIR = Path(__file__).parent / "web"

# Module-level shared state (one agent, one server per process)
_agent = None
_agent_lock = threading.Lock()      # serializes agent.run()
_busy = threading.Event()           # set while a generation is in flight
_auth_token = None                  # None = auth disabled (loopback only)


def _token_ok(handler) -> bool:
    """
    Constant-time bearer-token check.

    Auth is off by default because the server binds 127.0.0.1 and the
    project is single-user -- but "no authentication, no session management"
    was a fair criticism the moment anyone binds it to another interface.
    Enabling it is now one flag (`--auth`) or one config key, and binding to
    a non-loopback address turns it on automatically rather than leaving the
    machine open.
    """
    if _auth_token is None:
        return True
    header = handler.headers.get("Authorization", "")
    supplied = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not supplied:
        supplied = parse_qs(urlparse(handler.path).query).get("token", [""])[0]
    return hmac.compare_digest(supplied, _auth_token)


# --------------------------------------------------------------------- #
#  Conversation persistence helpers (thin layer over gui_store)          #
# --------------------------------------------------------------------- #

def _new_conversation(first_message: str) -> dict:
    title = first_message.strip().replace("\n", " ")
    if len(title) > 48:
        title = title[:48].rsplit(" ", 1)[0] + "…"
    return {
        "id": uuid.uuid4().hex[:12],
        "title": title or "New conversation",
        "started": time.time(),
        "messages": [],
    }


def _touch_index(conv: dict):
    index = gui_store.load_index()
    entry = {"id": conv["id"], "title": conv["title"], "updated_ts": time.time()}
    index = [e for e in index if e.get("id") != conv["id"]]
    index.insert(0, entry)
    gui_store.save_index(index)


# --------------------------------------------------------------------- #
#  Request handler                                                       #
# --------------------------------------------------------------------- #

class ArbiterHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # ---- plumbing ---------------------------------------------------- #

    def log_message(self, fmt, *args):          # route through our logger
        logger.debug("HTTP %s", fmt % args)

    def _send_json(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0 or length > 10_000_000:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception as exc:
            logger.warning("Bad request body: %s", exc)
            return {}

    # ---- routing ----------------------------------------------------- #

    def _auth_or_reject(self) -> bool:
        """Reject unauthenticated requests. The page itself stays public so
        the browser can load it and prompt for the token."""
        if urlparse(self.path).path in ("/", "/index.html"):
            return True
        if _token_ok(self):
            return True
        logger.warning("Rejected unauthenticated request to %s", self.path)
        self._send_json({"error": "unauthorized: supply the access token"}, 401)
        return False

    def do_GET(self):
        if not self._auth_or_reject():
            return
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                return self._serve_index()
            if path == "/api/conversations":
                return self._send_json(gui_store.load_index())
            if path.startswith("/api/conversations/"):
                conv_id = path.rsplit("/", 1)[1]
                conv = gui_store.load_conversation(conv_id)
                if conv is None:
                    return self._send_json({"error": "not found"}, 404)
                return self._send_json(conv)
            if path == "/api/settings":
                return self._send_json(gui_store.load_settings())
            if path == "/api/status":
                from config.config_loader import cfg
                return self._send_json({
                    "busy": _busy.is_set(),
                    "model": cfg.get("models.default_model", "local"),
                    "name": cfg.get("models.identity_name", "Arbiter"),
                })
            if path == "/api/audit":
                return self._api_audit(qs)
            if path == "/api/knowledge":
                return self._api_knowledge(qs)
            if path == "/api/citations":
                return self._api_citations(qs)
            if path == "/api/changes":
                from core import journal
                limit = min(int((qs.get("limit") or ["50"])[0]), 200)
                return self._send_json(journal.recent(limit=limit))
            if path == "/api/curiosity":
                from agent import curiosity_runtime
                return self._send_json(curiosity_runtime.status())
            if path == "/api/briefing":
                from agent.world_monitor import briefing
                hours = float((qs.get("hours") or ["24"])[0])
                return self._send_json(briefing(hours=hours,
                                                beat=(qs.get("beat") or [""])[0]))
            if path == "/api/missions":
                from agent import missions
                mid = (qs.get("id") or [""])[0]
                if mid:
                    m = missions.get(mid)
                    return self._send_json(m or {"error": "not found"},
                                           200 if m else 404)
                return self._send_json(
                    [missions.summary(m) for m in missions.all_missions()])
            if path == "/api/learned":
                from memory import learned_store
                return self._send_json({
                    "stats": learned_store.stats(),
                    "findings": learned_store.search(
                        (qs.get("q") or [""])[0],
                        limit=min(int((qs.get("limit") or ["40"])[0]), 200),
                        origin=(qs.get("origin") or [""])[0]),
                })
            if path == "/api/notifications":
                from core import notifications
                return self._send_json({
                    "unread": notifications.unread(limit=20),
                    "recent": notifications.recent(limit=40),
                    "line": notifications.summary_line(),
                })
            if path == "/api/interests":
                from agent import interests
                return self._send_json(interests.all_interests())
            if path == "/api/policy":
                from core.policy import get_policy
                pol = get_policy()
                return self._send_json({
                    "mode": pol.mode,
                    "filesystem_jail": pol.jail_enabled,
                    "write_roots": [str(r) for r in pol.write_roots],
                    "auth": _auth_token is not None,
                    "sandbox": __import__("core.sandbox", fromlist=["describe"]).describe(),
                })
            if path == "/api/trace":
                trace = getattr(_agent, "last_trace", None)
                return self._send_json({"trace": trace})
            return self._send_json({"error": "not found"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            logger.exception("GET %s failed", path)
            try:
                self._send_json({"error": str(exc)}, 500)
            except Exception:
                pass

    def do_POST(self):
        if not self._auth_or_reject():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/chat":
                return self._api_chat()
            if path == "/api/missions":
                from agent import missions
                body = self._read_json()
                action = (body.get("action") or "create").lower()
                if action == "create":
                    return self._send_json(missions.create(
                        topic=body.get("topic", ""),
                        hours=float(body.get("hours", 1) or 1),
                        question=body.get("question", "")))
                mid = body.get("id", "")
                if action == "pause":
                    return self._send_json(missions.summary(missions.pause(mid)))
                if action == "resume":
                    return self._send_json(missions.summary(missions.resume(
                        mid, float(body.get("extend_hours", 0) or 0))))
                if action in ("finish", "cancel"):
                    # "Finish now" must produce the deliverable. This used to
                    # call missions.cancel(), which closed the mission and
                    # wrote nothing -- a user who wrapped up early lost the
                    # whole report. "cancel" is kept as an alias so older
                    # clients get the fixed behaviour, not the old one.
                    if _agent is None:
                        return self._send_json({"error": "agent unavailable"}, 400)
                    # Synthesis is an LLM call and can take a minute on local
                    # hardware, so it does not block the request. The
                    # completion notice tells the user when the report lands.
                    runner = missions.MissionRunner(_agent.tool_executor, llm=_agent.llm)
                    threading.Thread(
                        target=runner.finish, args=(mid,),
                        kwargs={"reason": "finished early by user"},
                        daemon=True).start()
                    out = missions.summary(missions.get(mid)) or {}
                    out["finishing"] = True
                    return self._send_json(out)
                if action == "discard":
                    return self._send_json(missions.summary(missions.discard(mid)))
                return self._send_json({"error": f"unknown action {action!r}"}, 400)
            if path == "/api/briefing/refresh":
                from agent.world_monitor import WorldMonitor
                import time as _t
                if _agent is None:
                    return self._send_json({"error": "agent unavailable"}, 400)
                monitor = WorldMonitor(_agent.tool_executor, llm=_agent.llm)
                return self._send_json(
                    monitor.scan_all(deadline=_t.time() + 240))
            if path == "/api/links/run":
                from agent.link_ingest import LinkIngestor
                if _agent is None:
                    return self._send_json({"error": "agent unavailable"}, 400)
                return self._send_json(
                    LinkIngestor(_agent.tool_executor, llm=_agent.llm).run())
            if path == "/api/curiosity/run":
                # Run one research session immediately, ignoring the idle
                # timer. Useful for trying it without waiting five minutes.
                from agent import curiosity_runtime
                return self._send_json(curiosity_runtime.run_once(_agent))
            if path == "/api/notifications":
                from core import notifications
                body = self._read_json()
                action = (body.get("action") or "").lower()
                if action == "dismiss_all":
                    return self._send_json({"dismissed": notifications.dismiss_all()})
                # The banner speaks in verbs ("view now", "later"); the store
                # speaks in statuses. Translate here so neither has to know
                # about the other.
                verbs = {"view": notifications.VIEWED,
                         "later": notifications.DEFERRED,
                         "dismiss": notifications.DISMISSED}
                status = verbs.get(action) or body.get("status", "viewed")
                return self._send_json(notifications.mark(body.get("id", ""), status))
            if path == "/api/interests":
                from agent import interests
                body = self._read_json()
                if (body.get("action") or "").lower() == "remove":
                    return self._send_json(
                        {"removed": interests.remove(body.get("topic", ""))})
                return self._send_json(
                    interests.add(body.get("topic", ""), body.get("note", "")))
            if path == "/api/digest":
                from agent import digest
                return self._send_json(digest.build(
                    hours=float(self._read_json().get("hours", 24) or 24)))
            if path == "/api/undo":
                from core import journal
                body = self._read_json()
                result = journal.undo(
                    entry_ids=body.get("entry_ids"),
                    task_id=body.get("task_id"),
                    count=int(body.get("count", 1)),
                )
                return self._send_json(result)
            if path == "/api/stop":
                if _agent is not None:
                    _agent.cancel_requested = True
                return self._send_json({"ok": True})
            if path == "/api/settings":
                body = self._read_json()
                settings = gui_store.load_settings()
                settings.update({k: v for k, v in body.items()
                                 if k in ("theme", "debug", "sidebar_collapsed")})
                gui_store.save_settings(settings)
                return self._send_json(settings)
            if path.startswith("/api/conversations/") and path.endswith("/rename"):
                return self._api_rename(path.split("/")[3])
            return self._send_json({"error": "not found"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            logger.exception("POST %s failed", path)
            try:
                self._send_json({"error": str(exc)}, 500)
            except Exception:
                pass

    def do_DELETE(self):
        if not self._auth_or_reject():
            return
        path = urlparse(self.path).path
        try:
            if path.startswith("/api/conversations/"):
                conv_id = path.rsplit("/", 1)[1]
                gui_store.delete_conversation(conv_id)
                index = [e for e in gui_store.load_index() if e.get("id") != conv_id]
                gui_store.save_index(index)
                return self._send_json({"ok": True})
            return self._send_json({"error": "not found"}, 404)
        except Exception as exc:
            logger.exception("DELETE %s failed", path)
            self._send_json({"error": str(exc)}, 500)

    # ---- static ------------------------------------------------------ #

    def _serve_index(self):
        index_path = _STATIC_DIR / "index.html"
        if not index_path.exists():
            return self._send_json({"error": "index.html missing"}, 500)
        body = index_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ---- chat (SSE) --------------------------------------------------- #

    def _api_chat(self):
        """
        POST {message, conversation_id?} → text/event-stream.

        Events:  event: progress   data: {"type": "status"|"plan"|"tool_start"|"tool_end", ...}
                 event: done       data: {"reply", "trace", "conversation", ...}
                 event: error      data: {"message"}

        The whole generation runs in a worker thread; this handler thread
        just drains an event queue into the socket, so a slow/blocked
        browser can't stall the agent.
        """
        body = self._read_json()
        message = (body.get("message") or "").strip()
        if not message:
            return self._send_json({"error": "empty message"}, 400)
        if _busy.is_set():
            return self._send_json({"error": "A response is already being generated."}, 409)

        conv_id = body.get("conversation_id") or ""
        conv = gui_store.load_conversation(conv_id) if conv_id else None
        if conv is None:
            conv = _new_conversation(message)

        # Edit-and-resend / regenerate: the client asks for the stored
        # message list to be cut back to N messages before this turn is
        # appended, so the persisted conversation matches what the user
        # sees after editing an earlier message.
        truncate_to = body.get("truncate_to")
        if isinstance(truncate_to, int) and 0 <= truncate_to <= len(conv["messages"]):
            conv["messages"] = conv["messages"][:truncate_to]

        events: "queue.Queue[tuple]" = queue.Queue()

        def on_event(evt: dict):
            events.put(("progress", evt))

        def worker():
            _busy.set()
            # Tell the scheduler the user is here, so background research
            # never competes with an active conversation.
            try:
                from core.scheduler import note_interaction
                note_interaction()
            except Exception:
                pass
            try:
                with _agent_lock:
                    prev_hook = getattr(_agent, "on_event", None)
                    _agent.on_event = on_event
                    try:
                        reply = _agent.run(message)
                    finally:
                        _agent.on_event = prev_hook
                trace = getattr(_agent, "last_trace", None)
                now = time.time()
                conv["messages"].append({"role": "user", "text": message, "ts": now})
                conv["messages"].append({"role": "assistant", "text": reply,
                                         "ts": time.time(), "trace": trace})
                gui_store.save_conversation(conv["id"], conv)
                _touch_index(conv)
                events.put(("done", {
                    "reply": reply,
                    "trace": trace,
                    "conversation_id": conv["id"],
                    "title": conv["title"],
                }))
            except Exception as exc:
                logger.exception("Agent run failed")
                events.put(("error", {"message": f"{type(exc).__name__}: {exc}"}))
            finally:
                _busy.clear()

        threading.Thread(target=worker, daemon=True).start()

        # SSE response
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        try:
            while True:
                try:
                    kind, payload = events.get(timeout=300)
                except queue.Empty:
                    kind, payload = "error", {"message": "Timed out waiting for the agent."}
                data = json.dumps(payload, default=str)
                self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode("utf-8"))
                self.wfile.flush()
                if kind in ("done", "error"):
                    break
        except (BrokenPipeError, ConnectionResetError):
            # Browser navigated away mid-stream; worker still finishes and
            # persists the conversation, so nothing is lost.
            logger.info("SSE client disconnected mid-generation")

    # ---- conversation management -------------------------------------- #

    def _api_rename(self, conv_id: str):
        body = self._read_json()
        title = (body.get("title") or "").strip()
        if not title:
            return self._send_json({"error": "empty title"}, 400)
        conv = gui_store.load_conversation(conv_id)
        if conv is not None:
            conv["title"] = title
            gui_store.save_conversation(conv_id, conv)
        index = gui_store.load_index()
        for e in index:
            if e.get("id") == conv_id:
                e["title"] = title
        gui_store.save_index(index)
        return self._send_json({"ok": True, "title": title})

    # ---- observability APIs (backlog: surface audit/graph/citations) --- #

    def _api_audit(self, qs):
        from core import audit
        limit = min(int((qs.get("limit") or ["100"])[0]), 500)
        tool = (qs.get("tool") or [None])[0]
        risk = (qs.get("risk") or [None])[0]
        return self._send_json(audit.recent(limit=limit, tool=tool, risk=risk))

    def _api_knowledge(self, qs):
        from memory import structured_store
        topic = (qs.get("topic") or [""])[0]
        limit = min(int((qs.get("limit") or ["50"])[0]), 200)
        entries = structured_store.search_knowledge_entries(topic, limit=limit)
        return self._send_json(entries)

    def _api_citations(self, qs):
        from memory import structured_store
        source = (qs.get("source") or [""])[0]
        if not source:
            return self._send_json({"error": "source parameter required"}, 400)
        return self._send_json(structured_store.citations_for_source(source))


# --------------------------------------------------------------------- #
#  Entry point                                                            #
# --------------------------------------------------------------------- #

def launch_web(agent, host: str = "127.0.0.1", port: int = 8321,
               open_browser: bool = True, auth: bool = None, token: str = ""):
    """
    Start the web interface and block until Ctrl+C.

    `auth=None` means "decide automatically": authentication is enabled
    whenever the server is bound to anything other than loopback, so
    exposing Arbiter to a network cannot silently leave it open.
    """
    global _agent, _auth_token
    _agent = agent

    loopback = host in ("127.0.0.1", "localhost", "::1")
    if auth is None:
        auth = (not loopback) or bool(cfg.get("web.require_auth", False))
    if auth:
        _auth_token = token or cfg.get("web.token", "") or secrets.token_urlsafe(24)
    else:
        _auth_token = None

    server = ThreadingHTTPServer((host, port), ArbiterHandler)
    server.daemon_threads = True
    url = f"http://{host}:{port}"
    if _auth_token:
        url_with_token = f"{url}/?token={_auth_token}"
        logger.info("Arbiter web interface at %s (auth enabled)", url)
        print(f"\n  Arbiter is running at  {url}")
        print(f"  Authentication is ON. Open:\n    {url_with_token}\n")
        if not loopback:
            print(f"  NOTE: bound to {host} (not loopback) — auth was enabled "
                  "automatically.\n")
        url = url_with_token
    else:
        logger.info("Arbiter web interface at %s", url)
        print(f"\n  Arbiter is running at  {url}\n  Press Ctrl+C to stop.\n")

    if open_browser:
        try:
            import webbrowser
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        except Exception:
            pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()
