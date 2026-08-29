"""
Learned knowledge — one place everything Arbiter finds on its own goes.

Before this module, autonomous research wrote to `structured_store` only.
That made findings browsable in a panel but invisible to ordinary
conversation, because chat recall reads the *vector* store. You could ask
"what did you learn about X" and get nothing, while a side panel showed the
answer. Findings were a separate exhibit rather than memory.

Everything written here lands in three places:

  1. the **vector store**, so normal chat retrieval surfaces it exactly like
     a remembered conversation — this is the part that makes it feel like
     the assistant knows something rather than filed something;
  2. the **structured store** (`knowledge_entries`), so it can be browsed,
     counted and filtered by topic;
  3. a **learned index** on disk, so the sources, timestamps and origin of
     each finding survive and can be shown with citations.

`origin` records where a finding came from — `mission`, `briefing`,
`links`, `curiosity` — so the briefing view can show world news without
mixing in a three-hour literature review.
"""

import json
import threading
import time
from pathlib import Path

from config.config_loader import cfg
from core.logger import get_logger
from memory import structured_store

logger = get_logger("learned_store")

_INDEX_PATH = Path("gui_data") / "learned_index.json"
_lock = threading.Lock()
_vector = None


def _vector_store():
    """Lazily built; sharing the singleton avoids loading the embedder twice."""
    global _vector
    if _vector is None:
        try:
            from memory.vector_store import VectorStore
            _vector = VectorStore()
        except Exception as exc:
            logger.warning("Vector store unavailable — findings will still be "
                           "stored, but chat recall will not see them: %s", exc)
            _vector = False
    return _vector or None


def set_vector_store(store):
    """Inject an existing VectorStore (the agent already has one)."""
    global _vector
    _vector = store


# --------------------------------------------------------------------- #
#  Index on disk
# --------------------------------------------------------------------- #

def _load_index() -> list:
    try:
        if _INDEX_PATH.exists():
            data = json.loads(_INDEX_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    except Exception as exc:
        logger.warning("Could not read learned index: %s", exc)
    return []


def _save_index(entries: list):
    try:
        _INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
        keep = int(cfg.get("learning.index_max_entries", 5000))
        _INDEX_PATH.write_text(json.dumps(entries[-keep:], indent=2),
                               encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not write learned index: %s", exc)


# --------------------------------------------------------------------- #
#  Writing
# --------------------------------------------------------------------- #

def remember(topic: str, content: str, origin: str = "curiosity",
             sources=None, title: str = "", extra: dict = None) -> dict:
    """
    Record one finding everywhere it needs to live.

    Returns the index entry. Never raises: a failure to remember must not
    take down a background job.
    """
    sources = [s for s in (sources or []) if s]
    entry = {
        "ts": time.time(),
        "topic": topic,
        "title": title or topic,
        "origin": origin,
        "content": content,
        "sources": sources,
    }
    if extra:
        entry.update(extra)

    # 1. Vector store — this is what makes it reachable from normal chat.
    try:
        store = _vector_store()
        if store is not None:
            # Phrase it as knowledge, not as a log line, so retrieval finds
            # it for a plain question rather than only for a meta-question.
            text = f"About {topic}: {content}"
            if sources:
                text += f"\n(source: {sources[0]})"
            store.add(text=text, metadata={"type": "learned", "origin": origin,
                                           "topic": str(topic)[:120]})
    except Exception as exc:
        logger.warning("Vector write failed for %r: %s", topic, exc)

    # 2. Structured store — browsable, countable.
    try:
        structured_store.add_knowledge_entry(
            topic=topic, summary=content,
            source=sources[0] if sources else origin)
    except Exception as exc:
        logger.warning("Structured write failed for %r: %s", topic, exc)

    # 3. Index — citations, origin, recency.
    try:
        with _lock:
            entries = _load_index()
            entries.append(entry)
            _save_index(entries)
    except Exception as exc:
        logger.warning("Index write failed for %r: %s", topic, exc)

    return entry


# --------------------------------------------------------------------- #
#  Reading
# --------------------------------------------------------------------- #

def recent(limit: int = 50, origin: str = "", since: float = 0.0) -> list:
    """Findings newest-first, optionally filtered by origin and age."""
    entries = _load_index()
    if origin:
        entries = [e for e in entries if e.get("origin") == origin]
    if since:
        entries = [e for e in entries if float(e.get("ts", 0)) >= since]
    return list(reversed(entries))[:limit]


def search(query: str, limit: int = 20, origin: str = "") -> list:
    """
    Plain substring search over what has been learned.

    Complements semantic recall rather than replacing it: sometimes you
    want every mention of an exact term, which embeddings are bad at.
    """
    needle = (query or "").lower().strip()
    if not needle:
        return recent(limit=limit, origin=origin)
    hits = []
    for entry in reversed(_load_index()):
        if origin and entry.get("origin") != origin:
            continue
        haystack = f"{entry.get('topic','')} {entry.get('title','')} {entry.get('content','')}".lower()
        if needle in haystack:
            hits.append(entry)
        if len(hits) >= limit:
            break
    return hits


def known_sources() -> set:
    """Every URL already processed — used to avoid re-reading the same page."""
    return {s for e in _load_index() for s in (e.get("sources") or [])}


def stats() -> dict:
    entries = _load_index()
    by_origin = {}
    for e in entries:
        by_origin[e.get("origin", "unknown")] = by_origin.get(e.get("origin", "unknown"), 0) + 1
    day_ago = time.time() - 86400
    return {
        "total": len(entries),
        "by_origin": by_origin,
        "last_24h": sum(1 for e in entries if float(e.get("ts", 0)) >= day_ago),
        "newest": entries[-1]["ts"] if entries else None,
    }
