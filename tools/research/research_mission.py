"""
Tools for starting and checking research missions from ordinary chat.

"Research quantum error correction for the next 3 hours and report back"
should just work in conversation, which means the agent needs a tool for it.
"""

import re

from tools.tool_base import Tool
from agent import missions


# Plurals matter: "3 hours" was failing because \b after "hour" sits before
# the "s", which is a word character, so the boundary never matched.
_DURATION_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|days?|d)\b",
    re.IGNORECASE)


def parse_duration(text, default_hours=1.0) -> float:
    """'3 hours' -> 3.0, '90 minutes' -> 1.5, '2 days' -> 48.0."""
    if text is None:
        return default_hours
    if isinstance(text, (int, float)):
        return max(0.05, float(text))
    match = _DURATION_RE.search(str(text))
    if not match:
        try:
            return max(0.05, float(str(text).strip()))
        except (TypeError, ValueError):
            return default_hours
    value, unit = float(match.group(1)), match.group(2).lower()
    if unit.startswith(("hour", "hr", "h")):
        return max(0.05, value)
    if unit.startswith(("min", "m")):
        return max(0.05, value / 60.0)
    if unit.startswith(("day", "d")):
        return max(0.05, value * 24.0)
    return default_hours


class StartResearchMissionTool(Tool):

    name = "start_research_mission"
    description = (
        "Begin a long-running background research mission on a topic, for a "
        "duration the user chooses. Arbiter keeps searching and reading while "
        "you work, then produces a Word report with findings, the current "
        "state of the field, and sources. Use whenever the user asks to "
        "research something 'for the next N hours' or wants a report."
    )
    parameters = {
        "topic":    "string — what to research",
        "duration": "string — how long, e.g. '3 hours' or '90 minutes' (default 1 hour)",
        "question": "string — optional: what specifically to answer in the report",
    }

    def execute(self, topic: str = "", duration="1 hour", question: str = "") -> dict:
        if not topic or not topic.strip():
            return {"error": "Tell me what to research."}
        hours = parse_duration(duration)
        mission = missions.create(topic=topic.strip(), hours=hours,
                                  question=question or "")
        if mission.get("error"):
            return mission
        return {
            "status": "started",
            "mission_id": mission["id"],
            "topic": mission["topic"],
            "hours": round(hours, 2),
            "scholarly": mission["scholarly"],
            "message": (f"Researching {mission['topic']!r} for "
                        f"{hours:.1f}h. I'll keep working whenever the machine "
                        f"is idle and write a report when the time is up. Ask "
                        f"me for mission status any time."),
        }


class MissionStatusTool(Tool):

    name = "mission_status"
    description = (
        "Report on research missions — what is running, how far along it is, "
        "what has been found so far, and where finished reports were saved."
    )
    parameters = {
        "mission_id": "string — optional: a specific mission, else all recent ones",
    }

    def execute(self, mission_id: str = "") -> dict:
        if mission_id:
            mission = missions.get(mission_id)
            if not mission:
                return {"error": f"No mission with id {mission_id!r}."}
            data = missions.summary(mission)
            data["recent_findings"] = [
                {"title": f.get("title"), "summary": f.get("summary", "")[:300],
                 "url": f.get("url")}
                for f in mission.get("findings", [])[-5:]
            ]
            if mission.get("report"):
                data["report"] = mission["report"][:3000]
            return data

        all_of_them = missions.all_missions()
        if not all_of_them:
            return {"missions": [],
                    "message": "No research missions yet. Ask me to research "
                               "something for a set amount of time."}
        return {
            "active": [missions.summary(m) for m in all_of_them
                       if m.get("status") == "active"],
            "recent": [missions.summary(m) for m in all_of_them[-8:]],
        }
