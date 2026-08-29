"""
Notifications — how background work tells you it finished.

The gap this closes was reported plainly: *"it finished but doesn't show me
any output."* A research mission wrote a report into a folder and nothing
ever mentioned it. Work the user cannot see is indistinguishable from work
that never happened.

Every notification carries the full result, not a pointer to it. When
Arbiter says a mission is done it can show you the report immediately —
"view now" must not mean "go and find a file".

Deliberately simple: a JSON list on disk, polled by the interface. No
websockets, no toast library, no dependency. Notifications survive a
restart, because a mission that completes while the app is closed still
needs to be reported when it opens.
"""

import json
import threading
import time
import uuid
from pathlib import Path

from core.logger import get_logger

logger = get_logger("notifications")

_PATH = Path("gui_data") / "notifications.json"
_lock = threading.Lock()

UNREAD, VIEWED, DEFERRED, DISMISSED = "unread", "viewed", "later", "dismissed"


def _load() -> list:
    try:
        if _PATH.exists():
            data = json.loads(_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    except Exception as exc:
        logger.warning("Could not read notifications: %s", exc)
    return []


def _save(items: list):
    try:
        _PATH.parent.mkdir(parents=True, exist_ok=True)
        _PATH.write_text(json.dumps(items[-200:], indent=2, default=str),
                         encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not save notifications: %s", exc)


def push(kind: str, title: str, summary: str = "", body: str = "",
         ref: str = "", actions=None, path: str = "") -> dict:
    """
    Raise a notification. `body` carries the whole result so "view now" is
    instant rather than a file hunt.
    """
    item = {
        "id": uuid.uuid4().hex[:12],
        "ts": time.time(),
        "kind": kind,                  # mission | briefing | interest | digest
        "title": title,
        "summary": summary,
        "body": body,
        "ref": ref,
        "path": path,
        "actions": actions or ["view", "later"],
        "status": UNREAD,
    }
    with _lock:
        items = _load()
        # One notification per thing. Re-finalising a mission (or a retry
        # after a crash) must not stack duplicates in front of the user.
        if ref:
            for existing in items:
                if existing.get("ref") == ref and existing.get("kind") == kind:
                    existing.update({"ts": time.time(), "title": title,
                                     "summary": summary, "body": body,
                                     "path": path, "status": UNREAD})
                    _save(items)
                    return existing
        items.append(item)
        _save(items)
    logger.info("Notification: %s — %s", kind, title)
    return item


def unread(limit: int = 20) -> list:
    return [i for i in reversed(_load())
            if i.get("status") in (UNREAD, DEFERRED)][:limit]


def recent(limit: int = 50) -> list:
    return list(reversed(_load()))[:limit]


def get(notification_id: str):
    return next((i for i in _load() if i.get("id") == notification_id), None)


def mark(notification_id: str, status: str) -> dict:
    """
    Update one notification. `later` keeps it in the unread list on purpose:
    deferring is not dismissing, and a report you asked to see later should
    still be waiting for you.
    """
    with _lock:
        items = _load()
        for item in items:
            if item.get("id") == notification_id:
                item["status"] = status
                item["acted_ts"] = time.time()
                _save(items)
                return item
        return {}


def dismiss_all() -> int:
    with _lock:
        items = _load()
        count = 0
        for item in items:
            if item.get("status") in (UNREAD, DEFERRED):
                item["status"] = DISMISSED
                count += 1
        _save(items)
    return count


def summary_line() -> str:
    """
    One sentence for the top of a conversation — the basis of proactive
    surfacing. Empty when there is genuinely nothing to say, because a
    greeting that always claims news is noise.
    """
    pending = unread(limit=10)
    if not pending:
        return ""
    by_kind = {}
    for item in pending:
        by_kind.setdefault(item.get("kind", "update"), []).append(item)

    parts = []
    for kind, items in by_kind.items():
        if kind == "mission":
            names = ", ".join(i["title"].replace("Research complete: ", "")
                              for i in items[:2])
            parts.append(f"{len(items)} research mission"
                         f"{'s' if len(items) > 1 else ''} finished ({names})")
        elif kind == "briefing":
            parts.append(items[0].get("summary") or "the briefing was updated")
        elif kind == "interest":
            parts.append(f"{len(items)} update"
                         f"{'s' if len(items) > 1 else ''} on topics you're watching")
        else:
            parts.append(items[0].get("title", "an update"))
    return "; ".join(parts)
