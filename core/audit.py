"""
Durable audit trail for every tool the agent executes.

Since Arbiter runs with full autonomy (no human confirmation gate before
destructive actions), this module is the accountability mechanism: every
tool call — what was run, with what parameters, what happened — is written
to a local SQLite database that survives process restarts and can be
queried/reviewed after the fact.

This is intentionally dependency-free (stdlib sqlite3 only) and safe to
call from anywhere without needing a shared connection object.
"""

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("audit")

_lock = threading.Lock()
_initialized = False

# Tools considered destructive/high-risk — flagged distinctly in the log
# so a human reviewing audit.db can filter to what matters without reading
# every search_web call.
DESTRUCTIVE_TOOLS = {
    "run_command", "run_python", "delete_file", "kill_process",
    "move_file", "write_file", "append_file", "close_application",
    "zip_files",
}


def _db_path() -> str:
    log_dir = cfg.get("logging.log_dir", "logs")
    return os.path.join(log_dir, cfg.get("logging.audit_file", "audit.db"))


def _ensure_schema(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tool_executions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            tool TEXT NOT NULL,
            risk TEXT NOT NULL,
            parameters TEXT,
            status TEXT NOT NULL,
            error TEXT,
            result_preview TEXT
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_tool_executions_ts
        ON tool_executions (ts)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_tool_executions_tool
        ON tool_executions (tool)
    """)
    conn.commit()


def _connect() -> sqlite3.Connection:
    global _initialized
    path = _db_path()
    Path(os.path.dirname(path) or ".").mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    if not _initialized:
        _ensure_schema(conn)
        _initialized = True
    return conn


def record_tool_call(tool: str, parameters: dict, status: str,
                      error: str = None, result=None):
    """
    Record one tool execution. Safe to call unconditionally — any failure
    to write the audit log is swallowed (logged, not raised) so audit
    logging can never break the agent's actual task execution.
    """
    try:
        risk = "destructive" if tool in DESTRUCTIVE_TOOLS else "normal"
        params_json = json.dumps(parameters, default=str)[:4000]
        preview = json.dumps(result, default=str)[:1000] if result is not None else None

        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT INTO tool_executions "
                    "(ts, tool, risk, parameters, status, error, result_preview) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (time.time(), tool, risk, params_json, status, error, preview),
                )
                conn.commit()
            finally:
                conn.close()

        if risk == "destructive":
            logger.info("AUDIT [destructive] %s(%s) -> %s", tool, params_json, status)

    except Exception as exc:
        # Audit logging must never take the agent down.
        logger.warning("Audit log write failed: %s", exc)


def recent(limit: int = 50, tool: str = None, risk: str = None) -> list:
    """Query recent audit entries — useful for a CLI 'audit' command or review UI."""
    try:
        with _lock:
            conn = _connect()
            try:
                query = "SELECT ts, tool, risk, parameters, status, error FROM tool_executions"
                clauses, params = [], []
                if tool:
                    clauses.append("tool = ?")
                    params.append(tool)
                if risk:
                    clauses.append("risk = ?")
                    params.append(risk)
                if clauses:
                    query += " WHERE " + " AND ".join(clauses)
                query += " ORDER BY ts DESC LIMIT ?"
                params.append(limit)
                rows = conn.execute(query, params).fetchall()
            finally:
                conn.close()
        return [
            {"ts": r[0], "tool": r[1], "risk": r[2], "parameters": r[3],
             "status": r[4], "error": r[5]}
            for r in rows
        ]
    except Exception as exc:
        logger.warning("Audit log read failed: %s", exc)
        return []
