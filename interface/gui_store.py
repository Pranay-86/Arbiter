"""
Lightweight JSON-file persistence for the desktop GUI.

The previous GUI kept every conversation purely in memory — closing the
window discarded the entire sidebar history, which doesn't hold up as
"stable, clean management" for anything meant to be used day to day.
This module is intentionally Qt-free (importable and testable without
PyQt6 installed) so the persistence logic itself can be verified in
isolation from widget code.

Layout on disk (all under `gui_data/`, created lazily on first write):

    gui_data/
      index.json                 -- ordered list of {id, title, updated_ts}
      settings.json               -- small GUI preferences (debug mode, etc.)
      conversations/<id>.json    -- one file per conversation, full message log

The index exists so the sidebar can populate instantly on startup without
reading every conversation file — only the active conversation's full
message log needs to be loaded up front.
"""

import json
import time
from pathlib import Path
from typing import List, Optional

from core.logger import get_logger

logger = get_logger("gui_store")

_DATA_DIR      = Path("gui_data")
_CONV_DIR      = _DATA_DIR / "conversations"
_INDEX_PATH    = _DATA_DIR / "index.json"
_SETTINGS_PATH = _DATA_DIR / "settings.json"


def _ensure_dirs():
    try:
        _CONV_DIR.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        logger.warning("gui_store: could not create data directory: %s", exc)


# --------------------------------------------------------------------- #
#  Index (sidebar ordering/titles)                                       #
# --------------------------------------------------------------------- #

def load_index() -> List[dict]:
    _ensure_dirs()
    if not _INDEX_PATH.exists():
        return []
    try:
        data = json.loads(_INDEX_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as exc:
        logger.warning("gui_store: failed to read index.json: %s", exc)
        return []


def save_index(entries: List[dict]):
    _ensure_dirs()
    try:
        _INDEX_PATH.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.warning("gui_store: failed to write index.json: %s", exc)


# --------------------------------------------------------------------- #
#  Individual conversations                                              #
# --------------------------------------------------------------------- #

def load_conversation(conv_id) -> Optional[dict]:
    path = _CONV_DIR / f"{conv_id}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("gui_store: failed to read conversation %s: %s", conv_id, exc)
        return None


def save_conversation(conv_id, data: dict):
    _ensure_dirs()
    path = _CONV_DIR / f"{conv_id}.json"
    try:
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.warning("gui_store: failed to write conversation %s: %s", conv_id, exc)


def delete_conversation(conv_id):
    """
    Best-effort delete. Some mounted/sandboxed filesystems disallow
    unlink() entirely (observed during development) — guard so a delete
    attempt degrades to "leaves an orphaned file" rather than crashing
    the GUI. The conversation is always removed from index.json (the
    thing the sidebar actually reads) regardless of whether the on-disk
    file itself could be removed.
    """
    path = _CONV_DIR / f"{conv_id}.json"
    try:
        if path.exists():
            path.unlink()
    except Exception as exc:
        logger.warning(
            "gui_store: could not delete conversation file %s (filesystem may not "
            "support unlink) — removed from index only: %s", conv_id, exc
        )


# --------------------------------------------------------------------- #
#  Settings (debug mode, window size, etc.)                              #
# --------------------------------------------------------------------- #

def load_settings() -> dict:
    _ensure_dirs()
    if not _SETTINGS_PATH.exists():
        return {}
    try:
        data = json.loads(_SETTINGS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("gui_store: failed to read settings.json: %s", exc)
        return {}


def save_settings(settings: dict):
    _ensure_dirs()
    try:
        _SETTINGS_PATH.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.warning("gui_store: failed to write settings.json: %s", exc)


def now_ts() -> float:
    return time.time()
