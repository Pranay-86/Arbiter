"""Chat-facing tools for standing interests."""

from tools.tool_base import Tool
from agent import interests


class WatchTopicTool(Tool):

    name = "watch_topic"
    description = (
        "Keep a standing watch on a subject and alert the user whenever "
        "something significant appears. Use when they say 'keep me posted "
        "on X', 'let me know when something happens with Y', or 'follow Z'."
    )
    parameters = {
        "topic": "string — the subject to watch",
        "note":  "string — optional: what specifically they care about",
    }

    def execute(self, topic: str = "", note: str = "") -> dict:
        if not topic.strip():
            return {"error": "Tell me what to watch."}
        watch = interests.add(topic.strip(), note)
        if watch.get("error"):
            return watch
        return {"status": "watching", "topic": watch["topic"],
                "message": f"I'll keep an eye on {watch['topic']!r} and tell "
                           f"you when something new comes up."}


class ListInterestsTool(Tool):

    name = "list_interests"
    description = ("List the subjects Arbiter is watching for the user, or "
                   "stop watching one.")
    parameters = {
        "stop": "string — optional: a topic to stop watching",
    }

    def execute(self, stop: str = "") -> dict:
        if stop.strip():
            ok = interests.remove(stop.strip())
            return {"stopped": stop, "found": ok,
                    "message": (f"No longer watching {stop!r}." if ok
                                else f"I wasn't watching {stop!r}.")}
        watching = interests.all_interests()
        if not watching:
            return {"interests": [],
                    "message": "Not watching anything yet. Say 'keep me "
                               "posted on X' to start."}
        return {"interests": [
            {"topic": i["topic"], "updates_found": i.get("hits", 0),
             "last_checked": i.get("last_checked")} for i in watching]}
