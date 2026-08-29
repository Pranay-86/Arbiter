"""
Research missions — directed, long-running work with a deliverable.

"Search for research papers on X for the next 3 hours and report the
findings and the current work in the field."

That is a different shape from idle curiosity. It has a subject the user
chose, a duration the user set, and a report at the end. So it is not
budget-capped: **the user's duration is the budget.** The caps that exist
here stop runaway loops (a page read twice, a search repeated forever), not
useful work.

Missions run in slices. The scheduler calls `tick()` periodically; each
slice does a bounded amount of searching and reading, then returns. That
means a three-hour mission survives a restart, never blocks the interface,
yields immediately when the user starts typing, and can be paused.

Progress is visible throughout — a mission you cannot watch is
indistinguishable from a hung process.
"""

import json
import threading
import time
from pathlib import Path

from config.config_loader import cfg
from core.docx_writer import DocxBuilder
from core.logger import get_logger
from agent.research_core import Researcher, safe_filename
from memory import learned_store

logger = get_logger("missions")

_STORE_PATH = Path("gui_data") / "missions.json"
_lock = threading.RLock()

ACTIVE, PAUSED, COMPLETE, FAILED = "active", "paused", "complete", "failed"


# --------------------------------------------------------------------- #
#  Persistence
# --------------------------------------------------------------------- #

def _load() -> list:
    try:
        if _STORE_PATH.exists():
            data = json.loads(_STORE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    except Exception as exc:
        logger.warning("Could not read missions: %s", exc)
    return []


def _save(missions: list):
    try:
        _STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _STORE_PATH.write_text(json.dumps(missions[-100:], indent=2, default=str),
                               encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not save missions: %s", exc)


def all_missions() -> list:
    with _lock:
        return _load()


def get(mission_id: str):
    return next((m for m in all_missions() if m.get("id") == mission_id), None)


def active_mission():
    """The one currently being worked on, if any. Oldest active wins."""
    return next((m for m in all_missions() if m.get("status") == ACTIVE), None)


def overdue_missions() -> list:
    """
    Active missions whose deadline has passed.

    A mission used to depend entirely on the scheduler calling `tick()` to
    notice its own deadline. With background learning off — or the machine
    simply busy — one could sit "active" past its deadline forever, which is
    exactly what a user sees as "it finished but produced nothing".
    """
    now = time.time()
    return [m for m in all_missions()
            if m.get("status") == ACTIVE and now >= float(m.get("deadline", 0))]


def _update(mission_id: str, **fields):
    with _lock:
        missions = _load()
        for m in missions:
            if m.get("id") == mission_id:
                m.update(fields)
                break
        _save(missions)


# --------------------------------------------------------------------- #
#  Creating
# --------------------------------------------------------------------- #

def create(topic: str, hours: float = 1.0, question: str = "",
           scholarly: bool = None) -> dict:
    """
    Start a mission. `hours` is the user's budget and is honoured as given.
    """
    topic = (topic or "").strip()
    if not topic:
        return {"error": "a mission needs a topic"}
    try:
        hours = max(0.05, float(hours))
    except (TypeError, ValueError):
        hours = 1.0

    if scholarly is None:
        # "research papers", "literature", "state of the art" -> use arXiv.
        low = f"{topic} {question}".lower()
        scholarly = any(w in low for w in
                        ("paper", "papers", "research", "literature", "arxiv",
                         "study", "studies", "publication", "state of the art"))

    mission = {
        "id": f"m{int(time.time())}{abs(hash(topic)) % 1000:03d}",
        "topic": topic,
        "question": question or
                    "Report the findings and what the current work in this field looks like.",
        "hours": hours,
        "scholarly": bool(scholarly),
        "status": ACTIVE,
        "created": time.time(),
        "deadline": time.time() + hours * 3600,
        "elapsed_working": 0.0,
        "queries_done": [],
        "queries_pending": [topic],
        "urls_seen": [],
        "findings": [],
        "report_path": "",
        "report": "",
    }
    with _lock:
        missions = _load()
        missions.append(mission)
        _save(missions)
    logger.info("Mission %s created: %r for %.2fh (scholarly=%s)",
                mission["id"], topic, hours, scholarly)
    return mission


def pause(mission_id: str):
    _update(mission_id, status=PAUSED)
    return get(mission_id)


def resume(mission_id: str, extend_hours: float = 0.0):
    m = get(mission_id)
    if not m:
        return None
    fields = {"status": ACTIVE}
    if extend_hours:
        fields["deadline"] = max(time.time(), m.get("deadline", 0)) + extend_hours * 3600
        fields["hours"] = m.get("hours", 0) + extend_hours
    _update(mission_id, **fields)
    return get(mission_id)


def cancel(mission_id: str):
    """
    Deprecated name kept for compatibility. Historically this marked a
    mission complete and wrote NOTHING -- the "Finish now" button called it,
    so a user asking to wrap up early lost the entire deliverable. See
    `finish_now()`; genuine abandonment is `discard()`.
    """
    return discard(mission_id)


def discard(mission_id: str):
    """Abandon a mission without producing a report. Deliberate, and rare."""
    _update(mission_id, status=COMPLETE, discarded=True,
            finish_reason="discarded by user")
    logger.info("Mission %s discarded without a report", mission_id)
    return get(mission_id)


# --------------------------------------------------------------------- #
#  Working
# --------------------------------------------------------------------- #

class MissionRunner:
    """Advances the active mission by one slice per `tick()`."""

    def __init__(self, executor, llm=None):
        self.researcher = Researcher(executor, llm=llm)

    def tick(self, slice_seconds: float = None) -> dict:
        mission = active_mission()
        if not mission:
            return {"idle": "no active mission"}

        if time.time() >= mission.get("deadline", 0):
            return self.finish(mission["id"], reason="time budget reached")

        slice_seconds = slice_seconds or float(
            cfg.get("learning.mission_slice_seconds", 120))
        slice_end = min(time.time() + slice_seconds, mission["deadline"])

        seen = set(mission.get("urls_seen", []))
        findings = list(mission.get("findings", []))
        pending = list(mission.get("queries_pending", []))
        done = list(mission.get("queries_done", []))
        started = time.time()

        while pending and time.time() < slice_end:
            query = pending.pop(0)
            if query in done:
                continue
            logger.info("Mission %s: query %r", mission["id"], query)
            new = self.researcher.study(
                topic=mission["topic"], query=query,
                scholarly=mission.get("scholarly", False),
                max_pages=int(cfg.get("learning.mission_pages_per_query", 4)),
                deadline=slice_end, seen_urls=seen, origin="mission")
            findings.extend(new)
            done.append(query)

            # Compound rather than repeat: ask what to look at next.
            if not pending and time.time() < slice_end:
                for follow_up in self.researcher.open_questions(
                        mission["topic"], findings):
                    if follow_up not in done and follow_up not in pending:
                        pending.append(follow_up)

        # If the model gave us nothing to follow, widen the net ourselves so
        # a long mission never stalls with time left on the clock.
        if not pending:
            for angle in ("recent advances", "open problems", "benchmarks",
                          "survey", "applications", "criticism limitations"):
                candidate = f"{mission['topic']} {angle}"
                if candidate not in done:
                    pending.append(candidate)
                    break

        _update(mission["id"],
                findings=findings, urls_seen=list(seen),
                queries_done=done, queries_pending=pending,
                elapsed_working=mission.get("elapsed_working", 0.0)
                                 + (time.time() - started),
                last_tick=time.time())

        if time.time() >= mission["deadline"]:
            return self.finish(mission["id"], reason="time budget reached")

        return {"mission": mission["id"], "findings": len(findings),
                "queries_done": len(done), "pending": len(pending),
                "minutes_left": round((mission["deadline"] - time.time()) / 60, 1)}

    # ---- the deliverable --------------------------------------------- #

    def finish(self, mission_id: str, reason: str = "") -> dict:
        """
        Produce the deliverable and close the mission.

        Always writes *something*: a mission with findings gets a synthesis,
        a mission with none says so plainly. Returning silently was the
        failure the user actually hit.
        """
        mission = get(mission_id)
        if not mission:
            return {"error": "no such mission"}
        if mission.get("status") == COMPLETE and mission.get("report"):
            return {"mission": mission_id, "status": COMPLETE,
                    "report": mission.get("report"),
                    "report_path": mission.get("report_path", ""),
                    "already_complete": True}
        findings = mission.get("findings", [])
        logger.info("Mission %s finishing (%s) with %d findings",
                    mission_id, reason, len(findings))

        report = ""
        if findings:
            report = self.researcher.synthesise(
                mission["topic"], findings, question=mission.get("question", ""))
        if not report:
            report = self._fallback_report(mission, findings)

        # Questions the mission could not answer -- what to pursue next.
        follow_ups = []
        try:
            follow_ups = self.researcher.open_questions(mission["topic"], findings)
        except Exception:
            pass

        path = self._write_report(mission, report, findings, follow_ups)

        # The report itself becomes memory, so chat can answer from it.
        learned_store.remember(
            topic=mission["topic"],
            content=report[:4000],
            origin="mission",
            sources=[f.get("url", "") for f in findings[:5]],
            title=f"Research report: {mission['topic']}",
            extra={"mission_id": mission_id, "report_path": path})

        _update(mission_id, status=COMPLETE, report=report, report_path=path,
                finished=time.time(), finish_reason=reason,
                follow_ups=follow_ups)

        # Tell the user. A deliverable they are never told about is not a
        # deliverable -- this is the gap behind "it finished but doesn't
        # show me any output".
        try:
            from core import notifications
            notifications.push(
                kind="mission",
                title=f"Research complete: {mission['topic']}",
                summary=(f"{len(findings)} sources reviewed"
                         + (f" · report saved" if path else "")),
                body=report,
                ref=mission_id,
                actions=["view", "later"],
                path=path)
        except Exception as exc:
            logger.warning("Could not raise completion notification: %s", exc)

        return {"mission": mission_id, "status": COMPLETE,
                "findings": len(findings), "report_path": path,
                "report": report, "follow_ups": follow_ups}

    @staticmethod
    def _fallback_report(mission, findings) -> str:
        """A real report even with no model available — never return nothing."""
        if not findings:
            return (f"# {mission['topic']}\n\n"
                    "No sources were gathered before this mission ended. "
                    "That usually means it was stopped very early, or that "
                    "search was unavailable while it ran.\n\n"
                    f"Searches attempted: "
                    f"{', '.join(mission.get('queries_done', [])) or 'none'}")
        lines = [f"# {mission['topic']}", "",
                 f"{len(findings)} sources reviewed.", ""]
        for f in findings[:30]:
            lines.append(f"## {f.get('title','(untitled)')}")
            lines.append(f.get("summary", ""))
            if f.get("url"):
                lines.append(f"Source: {f['url']}")
            lines.append("")
        return "\n".join(lines)

    @staticmethod
    def _write_report(mission, report_text, findings, follow_ups=None) -> str:
        # `cfg.get` only applies its default when the key is ABSENT. The
        # shipped config sets `reports_dir: ""`, so the default never fired
        # and reports were written to the working directory instead of the
        # Desktop -- which is why no "Arbiter Reports" folder ever appeared.
        configured = cfg.get("learning.reports_dir", "")
        out_dir = (Path(configured).expanduser() if str(configured).strip()
                   else Path.home() / "Desktop" / "Arbiter Reports")
        stamp = time.strftime("%Y-%m-%d %H%M")
        name = f"{stamp} {safe_filename(mission['topic'])}.docx"

        doc = DocxBuilder(f"Research report: {mission['topic']}")
        doc.paragraph(
            f"Prepared {time.strftime('%d %B %Y at %H:%M')} · "
            f"{len(findings)} sources · "
            f"{mission.get('hours', 0):.1f}h budget", quiet=True)
        if mission.get("question"):
            doc.paragraph(mission["question"], quiet=True)

        doc.heading("Findings")
        doc.markdown(report_text)

        doc.heading("Sources")
        for f in findings:
            if f.get("url"):
                doc.link(f.get("title") or f["url"], f["url"])

        if follow_ups:
            doc.heading("Questions this did not answer")
            for q in follow_ups:
                doc.bullet(q)

        doc.heading("What was searched")
        for q in mission.get("queries_done", []):
            doc.bullet(q)

        try:
            return doc.save(out_dir / name)
        except Exception as exc:
            logger.warning("Could not write mission report: %s", exc)
            return ""


def summary(mission: dict) -> dict:
    """Compact view for the API and the chat tool."""
    if not mission:
        return {}
    remaining = mission.get("deadline", 0) - time.time()
    return {
        "id": mission.get("id"),
        "topic": mission.get("topic"),
        "status": mission.get("status"),
        "findings": len(mission.get("findings", [])),
        "queries_done": len(mission.get("queries_done", [])),
        "hours": mission.get("hours"),
        "minutes_left": round(max(0, remaining) / 60, 1),
        "report_path": mission.get("report_path", ""),
        "created": mission.get("created"),
    }
