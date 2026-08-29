"""
Scheduled briefing — a Word digest of everything worth knowing, on a timer.

The briefing view answers "what is the world like now" when you go looking.
This is the other half: a document waiting for you at a time you choose,
without being asked. Missions finished, watched topics that moved, the
day's news by beat, and anything that contradicts what you already had.
"""

import json
import time
from pathlib import Path

from config.config_loader import cfg
from core.docx_writer import DocxBuilder
from core.logger import get_logger
from memory import learned_store

logger = get_logger("digest")

_STATE = Path("gui_data") / "digest_state.json"


def _last_run() -> float:
    try:
        if _STATE.exists():
            return float(json.loads(_STATE.read_text(encoding="utf-8")).get("last", 0))
    except Exception:
        pass
    return 0.0


def _record_run(path: str):
    try:
        _STATE.parent.mkdir(parents=True, exist_ok=True)
        _STATE.write_text(json.dumps({"last": time.time(), "path": path}),
                          encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not record digest run: %s", exc)


def is_due() -> bool:
    """
    True if the configured time of day has passed and today's digest hasn't
    been written yet.
    """
    if not cfg.get("learning.digest_enabled", False):
        return False
    at = str(cfg.get("learning.digest_at", "08:00"))
    try:
        hour, minute = (int(x) for x in at.split(":"))
    except Exception:
        hour, minute = 8, 0
    now = time.localtime()
    if (now.tm_hour, now.tm_min) < (hour, minute):
        return False
    # Once per day: not due if the last one was already written today.
    last = _last_run()
    if last:
        last_day = time.localtime(last)
        if (last_day.tm_year, last_day.tm_yday) == (now.tm_year, now.tm_yday):
            return False
    return True


def output_dir() -> Path:
    configured = cfg.get("learning.digest_dir", "")
    return (Path(configured).expanduser() if str(configured).strip()
            else Path.home() / "Desktop" / "Arbiter Briefings")


def build(hours: float = 24.0) -> dict:
    """Write the digest. Returns {path, sections, items}."""
    from agent import missions, interests
    from agent.world_monitor import briefing

    since = time.time() - hours * 3600
    world = briefing(hours=hours)
    finished = [m for m in missions.all_missions()
                if m.get("status") == "complete"
                and float(m.get("finished", 0)) >= since]
    learned = learned_store.recent(limit=200, since=since)
    watched = [e for e in learned if e.get("origin") == "interest"]

    stamp = time.strftime("%A %d %B %Y")
    doc = DocxBuilder(f"Briefing — {stamp}")
    doc.paragraph(f"Covering the last {hours:.0f} hours · "
                  f"{len(learned)} things learned", quiet=True)

    sections = 0

    if finished:
        sections += 1
        doc.heading("Research completed")
        for m in finished:
            doc.heading(m.get("topic", ""), level=2)
            doc.markdown((m.get("report") or "")[:2500])
            for q in (m.get("follow_ups") or [])[:4]:
                doc.bullet(f"Still open: {q}")

    if watched:
        sections += 1
        doc.heading("Topics you're watching")
        for entry in watched[:15]:
            doc.heading(entry.get("title") or entry.get("topic", ""), level=2)
            doc.paragraph((entry.get("content") or "")[:700])
            for src in (entry.get("sources") or [])[:1]:
                doc.link(src, src)

    if world.get("total"):
        sections += 1
        doc.heading("What happened in the world")
        for beat, items in world.get("beats", {}).items():
            doc.heading(beat, level=2)
            for item in items[:6]:
                doc.bullet(f"{item.get('title','')} — {item.get('summary','')[:220]}",
                           link=item.get("url", ""))

    if not sections:
        doc.heading("Nothing to report")
        doc.paragraph(
            "No missions finished, no watched topics moved, and no news was "
            "gathered in this period. If that's unexpected, check that "
            "background learning is enabled.")

    name = f"Briefing {time.strftime('%Y-%m-%d')}.docx"
    try:
        path = doc.save(output_dir() / name)
    except Exception as exc:
        logger.warning("Could not write digest: %s", exc)
        return {"error": str(exc)}

    _record_run(path)

    try:
        from core import notifications
        notifications.push(
            kind="digest", title=f"Your briefing for {stamp}",
            summary=(f"{len(finished)} mission(s) finished · "
                     f"{world.get('total', 0)} news items · "
                     f"{len(watched)} update(s) on watched topics"),
            body="", ref=f"digest-{time.strftime('%Y-%m-%d')}",
            actions=["view", "later"], path=path)
    except Exception as exc:
        logger.warning("Could not notify about the digest: %s", exc)

    logger.info("Digest written: %s", path)
    return {"path": path, "sections": sections, "items": len(learned),
            "missions": len(finished), "news": world.get("total", 0)}
