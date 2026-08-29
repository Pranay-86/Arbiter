"""
Undo tools — the agent (and the user, via the GUI) can reverse what was done.

These exist so that "can you undo that" is a first-class capability rather
than something the user has to do by hand from a backup.
"""

from tools.tool_base import Tool
from core import journal


class ListChangesTool(Tool):

    name = "list_changes"
    description = (
        "List recent file changes Arbiter has made, newest first, showing "
        "which can be undone. Use before undoing anything."
    )
    parameters = {
        "limit": "int — how many entries to show (default 20)"
    }

    def execute(self, limit: int = 20) -> dict:
        try:
            limit = max(1, min(int(limit), 200))
        except (TypeError, ValueError):
            limit = 20
        entries = journal.recent(limit=limit)
        if not entries:
            return {"changes": [], "message": "No recorded changes to undo."}
        return {
            "changes": [
                {"id": e["id"], "tool": e["tool"],
                 "reversible": e["reversible"], "undone": e["undone"],
                 "parameters": e["parameters"]}
                for e in entries
            ],
            "count": len(entries),
        }


class UndoChangesTool(Tool):

    name = "undo_changes"
    description = (
        "Undo file changes Arbiter made — the most recent change, a specific "
        "entry id from list_changes, or everything from the current task. "
        "Restores overwritten and deleted files from backups."
    )
    parameters = {
        "count":    "int — how many recent changes to undo (default 1)",
        "entry_id": "int — optional: undo one specific entry from list_changes",
        "task_id":  "string — optional: undo every change made by one task",
    }

    def execute(self, count: int = 1, entry_id=None, task_id: str = "") -> dict:
        try:
            count = max(1, min(int(count), 100))
        except (TypeError, ValueError):
            count = 1

        ids = None
        if entry_id not in (None, "", 0):
            try:
                ids = [int(entry_id)]
            except (TypeError, ValueError):
                return {"error": f"entry_id must be a number, got {entry_id!r}"}

        result = journal.undo(entry_ids=ids, task_id=task_id or None, count=count)

        if not any(result.values()):
            return {"status": "nothing_to_undo",
                    "message": "There are no recorded changes left to undo."}

        parts = []
        if result["undone"]:
            parts.append(f"Undid {len(result['undone'])} change(s): "
                         + "; ".join(u["detail"] for u in result["undone"]))
        if result["skipped"]:
            parts.append(f"Could not reverse {len(result['skipped'])} "
                         f"irreversible operation(s): "
                         + ", ".join(s["tool"] for s in result["skipped"]))
        if result["failed"]:
            parts.append(f"{len(result['failed'])} undo(s) failed: "
                         + "; ".join(f"{f['tool']}: {f['error']}" for f in result["failed"]))

        return {"status": "undone" if result["undone"] else "partial",
                "summary": " ".join(parts), **result}
