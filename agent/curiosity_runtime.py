"""
Wiring between the scheduler, the Curiosity Engine and the interfaces.

Kept separate from both so that neither entry point needs to know how the
other is assembled, and so a single process-wide engine can be shared by
the CLI, the web API and the tests.
"""

from config.config_loader import cfg
from core.logger import get_logger
from core.scheduler import Scheduler
from agent.curiosity_engine import CuriosityEngine

logger = get_logger("curiosity_runtime")

_engine = None
_scheduler = None


def get_engine(agent=None):
    """The process-wide CuriosityEngine, built on first use."""
    global _engine
    if _engine is None and agent is not None:
        _engine = CuriosityEngine(agent.tool_executor, llm=agent.llm)
    return _engine


def start_curiosity(agent, force=False):
    """
    Start background research if it is enabled (or forced by --curiosity).

    Returns the Scheduler, or None when curiosity is off — callers pass the
    result straight to `stop_curiosity`, so None must be safe.
    """
    global _scheduler
    if force:
        cfg.config.setdefault("curiosity", {})["enabled"] = True
    if not cfg.get("curiosity.enabled", False):
        return None

    engine = get_engine(agent)
    idle = cfg.get("curiosity.idle_seconds", 300)

    def _work():
        """
        Decide whether background work may proceed right now.

        The first version required N seconds of no interaction before a
        mission could advance. That starved it: a real one-hour mission
        managed a single query in 53 minutes, because the user was *using*
        Arbiter — which is precisely the case "research while I work" is
        meant to serve.

        What actually needs protecting is the model, not the keyboard. One
        Ollama instance serialises requests, so a mission's LLM call would
        make a typed question wait. So the gate is now "is a reply being
        generated right now", and only self-directed reading waits for
        genuine idleness.
        """
        from agent import missions
        from core.scheduler import seconds_since_interaction

        # Never compete with a reply the user is waiting on.
        try:
            from interface import web_server
            if web_server._busy.is_set():
                return None
        except Exception:
            pass

        # Finalise anything past its deadline, even if it never got a tick.
        try:
            for overdue in missions.overdue_missions():
                logger.info("Finalising overdue mission %s", overdue["id"])
                engine.missions.finish(overdue["id"], reason="time budget reached")
        except Exception as exc:
            logger.warning("Could not finalise overdue missions: %s", exc)

        if missions.active_mission():
            return engine.run()          # a mission you asked for: no idle wait

        if seconds_since_interaction() < float(idle):
            return None
        return engine.run()

    # The scheduler's own idle gate is set to zero; `_work` applies the
    # right threshold per task type instead.
    _scheduler = Scheduler(_work, idle_seconds=0, poll_seconds=20,
                           name="learning").start()
    print(f"  [background learning: on — missions run while you work, "
          f"self-directed reading after {idle}s idle]")
    logger.info("Background learning scheduled (idle=%ss)", idle)
    return _scheduler


def stop_curiosity(scheduler=None):
    global _scheduler
    target = scheduler or _scheduler
    if target is not None:
        target.stop()
        _scheduler = None


def status() -> dict:
    """Everything the UI needs to show what background work is doing."""
    from agent import missions, link_ingest
    from memory import learned_store

    engine, sched = _engine, _scheduler
    active = missions.active_mission()
    return {
        "enabled": bool(cfg.get("curiosity.enabled", False)),
        "running": bool(sched and sched.running),
        "scheduler": sched.status() if sched else None,
        "last_activity": (engine.state.get("last_activity", {}) if engine else {}),
        "active_mission": missions.summary(active) if active else None,
        "missions": [missions.summary(m) for m in missions.all_missions()[-8:]],
        "links": link_ingest.status(),
        "learned": learned_store.stats(),
        "insights": engine.recent_insights(20) if engine else [],
    }


def run_once(agent=None) -> dict:
    """Do one unit of background work immediately, ignoring the idle timer."""
    engine = get_engine(agent)
    if engine is None:
        return {"error": "background learning is not available"}
    return engine.run()
