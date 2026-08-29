"""
Transaction journal — undo, rollback, and replay for mutating tool calls.

The audit log (`core/audit.py`) records what happened. It cannot put
anything back. A 2026-08-03 external review put it exactly right: "if
run_command formats a drive, your audit trail is an epitaph, not a safety
net." That criticism was correct, and this module is the answer to it.

Before any mutating tool runs, the journal captures whatever is needed to
reverse it:

  write_file (new path)     -> inverse: delete the file
  write_file (overwrite)    -> back up prior bytes, inverse: restore them
  append_file               -> record prior length, inverse: truncate
  delete_file               -> move to the journal's trash, inverse: restore
  move_file                 -> inverse: move back
  copy_file                 -> inverse: delete the copy
  create_folder             -> inverse: remove it (only if still empty)

Entries live in SQLite (`logs/journal.db`) with backup blobs under
`logs/journal_backups/`, so undo survives a restart. Operations that cannot
be reversed (`run_command`, `run_python`, `kill_process`) are recorded as
*irreversible* — they are still journalled, so a replay or a post-mortem can
show them, but `undo` reports honestly that it cannot take them back rather
than pretending.

Deliberate scope limit, stated because the review was right to ask for it:
this reverses Arbiter's own filesystem actions. It cannot reverse what a
shell command did. Genuine containment for that is the sandbox work in
`tools/system/run_command.py`, not this module.
"""

import json
import os
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("journal")

_lock = threading.Lock()
_initialized = False

IRREVERSIBLE = {"run_command", "run_python", "kill_process", "close_application",
                "type_text", "mouse_click"}


def _journal_dir():
    return Path(cfg.get("logging.log_dir", "logs"))


def _db_path():
    return str(_journal_dir() / cfg.get("logging.journal_file", "journal.db"))


def _backup_dir():
    d = _journal_dir() / "journal_backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _connect():
    global _initialized
    path = _db_path()
    Path(os.path.dirname(path) or ".").mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    if not _initialized:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS journal (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                task_id TEXT,
                tool TEXT NOT NULL,
                parameters TEXT,
                inverse TEXT,          -- JSON: {"op": ..., ...} or null
                reversible INTEGER NOT NULL,
                undone INTEGER NOT NULL DEFAULT 0,
                note TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_journal_ts ON journal (ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_journal_task ON journal (task_id)")
        conn.commit()
        _initialized = True
    return conn


# --------------------------------------------------------------------- #
#  Capturing the inverse (called BEFORE the tool runs)
# --------------------------------------------------------------------- #

def _backup(path: Path) -> str:
    """Copy `path` into the backup store, returning the backup filename."""
    name = f"{int(time.time()*1000)}-{uuid.uuid4().hex[:8]}-{path.name}"
    dest = _backup_dir() / name
    shutil.copy2(str(path), str(dest))
    return name


def plan_inverse(tool: str, params: dict):
    """
    Work out how to reverse `tool` with `params`, capturing any state that
    will be gone afterwards. Returns (inverse_dict_or_None, reversible_bool).
    Must be called *before* the tool executes.
    """
    p = params or {}
    try:
        if tool in ("write_file", "append_file"):
            target = Path(str(p.get("path", ""))).expanduser()
            if not target.exists():
                return {"op": "delete", "path": str(target)}, True
            if tool == "append_file":
                return {"op": "truncate", "path": str(target),
                        "length": target.stat().st_size}, True
            return {"op": "restore", "path": str(target),
                    "backup": _backup(target)}, True

        if tool == "delete_file":
            target = Path(str(p.get("path", ""))).expanduser()
            if target.is_file():
                return {"op": "restore", "path": str(target),
                        "backup": _backup(target)}, True
            if target.is_dir():
                # Archive the whole tree so a folder delete is reversible too.
                name = f"{int(time.time()*1000)}-{uuid.uuid4().hex[:8]}-{target.name}"
                archive = shutil.make_archive(str(_backup_dir() / name), "zip",
                                              str(target))
                return {"op": "restore_tree", "path": str(target),
                        "archive": os.path.basename(archive)}, True
            return None, True          # nothing there; delete is a no-op

        if tool == "move_file":
            src = str(p.get("source", p.get("path", "")))
            dst = str(p.get("destination", ""))
            return {"op": "move", "source": dst, "destination": src}, True

        if tool == "copy_file":
            dst = str(p.get("destination", ""))
            return {"op": "delete", "path": dst}, True

        if tool == "create_folder":
            return {"op": "rmdir", "path": str(p.get("path", ""))}, True

        if tool in ("download_file", "download_paper", "take_screenshot"):
            # Path is only known after the fact; recorded post-hoc by
            # `record()` via the tool's returned path.
            return {"op": "delete", "path": None}, True

    except Exception as exc:
        logger.warning("Could not plan inverse for %s: %s", tool, exc)
        return None, False

    return None, tool not in IRREVERSIBLE


# --------------------------------------------------------------------- #
#  Recording
# --------------------------------------------------------------------- #

def record(tool: str, params: dict, inverse, reversible: bool,
           task_id: str = "", result=None, note: str = "") -> int:
    """Write one journal entry. Returns its id (0 on failure)."""
    try:
        # Fill in a path we could only learn from the result.
        if inverse and inverse.get("op") == "delete" and not inverse.get("path"):
            produced = ""
            if isinstance(result, dict):
                produced = result.get("path") or result.get("file") or ""
            if produced:
                inverse = dict(inverse, path=str(produced))
            else:
                inverse, reversible = None, False

        with _lock:
            conn = _connect()
            try:
                cur = conn.execute(
                    "INSERT INTO journal (ts, task_id, tool, parameters, inverse,"
                    " reversible, undone, note) VALUES (?,?,?,?,?,?,0,?)",
                    (time.time(), task_id or "", tool,
                     json.dumps(params, default=str)[:4000],
                     json.dumps(inverse) if inverse else None,
                     1 if reversible else 0, note),
                )
                conn.commit()
                return cur.lastrowid
            finally:
                conn.close()
    except Exception as exc:
        logger.warning("Journal write failed for %s: %s", tool, exc)
        return 0


# --------------------------------------------------------------------- #
#  Undo
# --------------------------------------------------------------------- #

def _apply_inverse(inv: dict) -> str:
    """Execute one inverse operation. Returns a human-readable description."""
    op = inv.get("op")
    path = Path(str(inv.get("path", ""))).expanduser() if inv.get("path") else None

    if op == "delete":
        if path and path.exists():
            if path.is_dir():
                shutil.rmtree(str(path))
            else:
                path.unlink()
            return f"removed {path}"
        return f"nothing to remove at {path}"

    if op == "restore":
        backup = _backup_dir() / inv["backup"]
        if not backup.exists():
            raise FileNotFoundError(f"backup {backup} is missing")
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(backup), str(path))
        return f"restored {path}"

    if op == "restore_tree":
        archive = _backup_dir() / inv["archive"]
        if not archive.exists():
            raise FileNotFoundError(f"archive {archive} is missing")
        path.mkdir(parents=True, exist_ok=True)
        shutil.unpack_archive(str(archive), str(path))
        return f"restored folder {path}"

    if op == "truncate":
        with open(path, "r+b") as fh:
            fh.truncate(int(inv["length"]))
        return f"truncated {path} to {inv['length']} bytes"

    if op == "move":
        src = Path(str(inv["source"])).expanduser()
        dst = Path(str(inv["destination"])).expanduser()
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return f"moved {src} back to {dst}"

    if op == "rmdir":
        if path and path.is_dir():
            try:
                path.rmdir()
                return f"removed folder {path}"
            except OSError:
                return f"left {path} in place (no longer empty)"
        return f"nothing to remove at {path}"

    raise ValueError(f"unknown inverse operation {op!r}")


def _rows(where="", args=(), limit=50):
    with _lock:
        conn = _connect()
        try:
            return conn.execute(
                f"SELECT * FROM journal {where} ORDER BY id DESC LIMIT ?",
                (*args, limit)).fetchall()
        finally:
            conn.close()


def _mark_undone(entry_id):
    with _lock:
        conn = _connect()
        try:
            conn.execute("UPDATE journal SET undone = 1 WHERE id = ?", (entry_id,))
            conn.commit()
        finally:
            conn.close()


def undo(entry_ids=None, task_id=None, count=1) -> dict:
    """
    Reverse journalled operations, most recent first.

    Returns {"undone": [...], "skipped": [...], "failed": [...]} — never
    raises, because a partial undo still needs to report what it managed.
    """
    if entry_ids:
        rows = [r for r in _rows(limit=1000) if r["id"] in set(entry_ids)]
    elif task_id:
        rows = _rows("WHERE task_id = ? AND undone = 0", (task_id,), limit=1000)
    else:
        rows = _rows("WHERE undone = 0", (), limit=count)

    undone, skipped, failed = [], [], []
    for row in rows:
        if row["undone"]:
            continue
        if not row["reversible"] or not row["inverse"]:
            skipped.append({"id": row["id"], "tool": row["tool"],
                            "why": "irreversible operation"})
            continue
        try:
            desc = _apply_inverse(json.loads(row["inverse"]))
            _mark_undone(row["id"])
            undone.append({"id": row["id"], "tool": row["tool"], "detail": desc})
            logger.info("Undid journal entry %d (%s): %s", row["id"], row["tool"], desc)
        except Exception as exc:
            failed.append({"id": row["id"], "tool": row["tool"], "error": str(exc)})
            logger.warning("Undo failed for entry %d: %s", row["id"], exc)

    return {"undone": undone, "skipped": skipped, "failed": failed}


def recent(limit=50, task_id=None) -> list:
    """Journal entries, newest first — what the GUI and `list_changes` read."""
    try:
        rows = (_rows("WHERE task_id = ?", (task_id,), limit)
                if task_id else _rows(limit=limit))
        return [{"id": r["id"], "ts": r["ts"], "task_id": r["task_id"],
                 "tool": r["tool"], "parameters": r["parameters"],
                 "reversible": bool(r["reversible"]), "undone": bool(r["undone"]),
                 "inverse": json.loads(r["inverse"]) if r["inverse"] else None}
                for r in rows]
    except Exception as exc:
        logger.warning("Journal read failed: %s", exc)
        return []
