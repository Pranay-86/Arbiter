"""
SQLite-backed structured store, complementing the Chroma vector store.

Chroma is good at "find me the semantically closest thing" but bad at
"show me everything from the last hour" or "list every knowledge entry
about X" — ordinary relational queries. This module is the source of
truth for structured data the project design calls for:

  - conversation history (queryable by time, not just similarity)
  - knowledge entries in the documented format: topic / source / summary / timestamp

It deliberately does not replace VectorStore — the two are complementary.
Semantic retrieval still goes through Chroma; anything that needs exact
recency ordering, counting, or browsing goes through here.
"""

import os
import sqlite3
import threading
import time
from pathlib import Path

from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("structured_store")

_lock = threading.Lock()
_initialized_paths = set()


def _db_path() -> str:
    return cfg.get("memory.sqlite_path", "memory_db/arbiter.sqlite3")


def _connect() -> sqlite3.Connection:
    path = _db_path()
    Path(os.path.dirname(path) or ".").mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    if path not in _initialized_paths:
        _ensure_schema(conn)
        _initialized_paths.add(path)
    return conn


def _ensure_schema(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            user_message TEXT NOT NULL,
            assistant_message TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS knowledge_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            topic TEXT NOT NULL,
            source TEXT,
            summary TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS citations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            source TEXT NOT NULL,
            citation_text TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_conversations_ts ON conversations (ts)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_ts ON knowledge_entries (ts)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_topic ON knowledge_entries (topic)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_citations_source ON citations (source)")
    conn.commit()


# --------------------------------------------------------------------- #
#  Conversation history
# --------------------------------------------------------------------- #

def add_conversation_turn(user_message: str, assistant_message: str):
    try:
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT INTO conversations (ts, user_message, assistant_message) "
                    "VALUES (?, ?, ?)",
                    (time.time(), user_message, assistant_message),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception as exc:
        logger.warning("Failed to persist conversation turn: %s", exc)


def recent_conversations(limit: int = 5) -> list:
    try:
        with _lock:
            conn = _connect()
            try:
                rows = conn.execute(
                    "SELECT ts, user_message, assistant_message FROM conversations "
                    "ORDER BY ts DESC LIMIT ?", (limit,),
                ).fetchall()
            finally:
                conn.close()
        return [dict(r) for r in reversed(rows)]
    except Exception as exc:
        logger.warning("Failed to read conversation history: %s", exc)
        return []


# --------------------------------------------------------------------- #
#  Knowledge entries (doc format: topic / source / summary / timestamp)
# --------------------------------------------------------------------- #

def add_knowledge_entry(topic: str, summary: str, source: str = ""):
    try:
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT INTO knowledge_entries (ts, topic, source, summary) "
                    "VALUES (?, ?, ?, ?)",
                    (time.time(), topic, source, summary),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception as exc:
        logger.warning("Failed to persist knowledge entry: %s", exc)


def search_knowledge_entries(topic_like: str = "", limit: int = 20) -> list:
    try:
        with _lock:
            conn = _connect()
            try:
                if topic_like:
                    rows = conn.execute(
                        "SELECT ts, topic, source, summary FROM knowledge_entries "
                        "WHERE topic LIKE ? ORDER BY ts DESC LIMIT ?",
                        (f"%{topic_like}%", limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT ts, topic, source, summary FROM knowledge_entries "
                        "ORDER BY ts DESC LIMIT ?", (limit,),
                    ).fetchall()
            finally:
                conn.close()
        return [dict(r) for r in rows]
    except Exception as exc:
        logger.warning("Failed to read knowledge entries: %s", exc)
        return []


# --------------------------------------------------------------------- #
#  Citations (doc Phase 4: "citation extraction")
# --------------------------------------------------------------------- #

def add_citations(source: str, citation_texts: list):
    if not citation_texts:
        return
    try:
        with _lock:
            conn = _connect()
            try:
                now = time.time()
                conn.executemany(
                    "INSERT INTO citations (ts, source, citation_text) VALUES (?, ?, ?)",
                    [(now, source, c) for c in citation_texts],
                )
                conn.commit()
            finally:
                conn.close()
    except Exception as exc:
        logger.warning("Failed to persist citations: %s", exc)


def citations_for_source(source: str, limit: int = 200) -> list:
    try:
        with _lock:
            conn = _connect()
            try:
                rows = conn.execute(
                    "SELECT ts, source, citation_text FROM citations "
                    "WHERE source = ? ORDER BY id ASC LIMIT ?",
                    (source, limit),
                ).fetchall()
            finally:
                conn.close()
        return [dict(r) for r in rows]
    except Exception as exc:
        logger.warning("Failed to read citations: %s", exc)
        return []
