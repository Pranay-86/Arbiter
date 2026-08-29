"""
Tool: search everything Arbiter has taught itself.

Chat already recalls learned findings semantically through the vector
store, but a plain keyword search over the same material is a different and
sometimes better instrument — "show me every mention of X" is a question
embeddings answer badly.
"""

from tools.tool_base import Tool
from memory import learned_store


class RecallLearnedTool(Tool):

    name = "recall_learned"
    description = (
        "Search everything Arbiter has learned on its own — research "
        "missions, world briefings, ingested links and idle-time reading. "
        "Use when the user asks what you know or found out about something."
    )
    parameters = {
        "query":  "string — what to look for (blank = most recent findings)",
        "origin": "string — optional filter: mission | briefing | links | curiosity",
        "limit":  "int — how many findings to return (default 10)",
    }

    def execute(self, query: str = "", origin: str = "", limit: int = 10) -> dict:
        try:
            limit = max(1, min(int(limit), 50))
        except (TypeError, ValueError):
            limit = 10

        findings = learned_store.search(query, limit=limit, origin=origin or "")
        if not findings:
            return {"findings": [],
                    "message": f"Nothing learned about {query!r} yet."
                               if query else "Nothing learned yet."}

        return {
            "count": len(findings),
            "findings": [
                {"topic": f.get("topic"), "origin": f.get("origin"),
                 "learned": f.get("content", "")[:1200],
                 "sources": (f.get("sources") or [])[:3]}
                for f in findings
            ],
        }
